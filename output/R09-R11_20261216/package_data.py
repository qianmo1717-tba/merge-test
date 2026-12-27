from pathlib import Path
import gzip, json, csv, hashlib, zipfile, sys, collections, os
import numpy as np
base=Path(__file__).resolve().parent
os.chdir(base.parent.parent/'merge_experiment')
R=Path('runs')
def read(f):return json.loads(f.read_text(encoding='utf-8-sig'))
def active(s):
 d=R/s
 return d/read(d/'active.json')['version']
def rows(f):
 with f.open(encoding='utf-8-sig',newline='') as g:return list(csv.DictReader(g))
def log(f):
 with gzip.open(f,'rt',encoding='utf-8') as g:return json.load(g)
def sha(f):
 with f.open('rb') as g:return hashlib.file_digest(g,'sha256').hexdigest()
def write(f,rr):
 rr=list(rr)
 with f.open('w',encoding='utf-8-sig',newline='') as g:
  w=csv.DictWriter(g,fieldnames=list(dict.fromkeys(k for r in rr for k in r)))
  w.writeheader()
  w.writerows(rr)
def pack(name,paths,level=5):
 out=base/(name+'.zip')
 with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=level) as z:
  entries=[]
  for target,f in sorted(paths.items()):
   assert f.is_file() and not target.startswith(('/','..'))
   z.write(f,target,compress_type=zipfile.ZIP_STORED if f.suffix in ['.gz','.png'] else None)
   entries.append(sha(f)+'  '+target)
  z.writestr('SHA256_'+name+'.txt','\n'.join(entries)+'\n')
 with zipfile.ZipFile(out) as z:assert z.testzip() is None
 print(name,len(entries),out.stat().st_size,flush=True)
def put(paths,f):paths[f.as_posix()]=f
def add(paths,dir,glob="**/*",accept=lambda f:True):
 for f in dir.glob(glob):
  if f.is_file() and accept(f):put(paths,f)
D=active("round11-develop")
E=active("round10-event")
assert D.name=="a10794259adac1" and E.name=="1b4a4ef0dc3a8f"
summary=base/'derived'
summary.mkdir(exist_ok=True)
if sys.argv[1]=='extras':
 p={}
 for k in ['event','safety','background','physical','pressure','admission','regression','capacity','windows','micro']:
  add(p,active('round10-'+k),accept=lambda f:f.name.endswith(('.json.gz','.gz','.meta','.json','.csv','.py','.sha256')) and not f.name.endswith('.pkl.gz'))
 add(p,R/'round9-equal-service',accept=lambda f:not f.name.endswith('.pkl.gz'))
 for sub in ['development_shards','counterfactual_shards']:
  add(p,R/'round9-diagnosis'/sub,accept=lambda f:f.name.endswith('json.gz'))
 pack('02_R09_R10_raw',p,2)
 p={}
 for d in [D,*[x.parent for x in (R/'round11-safety').glob('*/completion.json')],active("round11-replay"),active("round11-smoke")]:
  add(p,d,accept=lambda f:f.suffix not in ['.bin','.pkl','.pt'] and not f.name.endswith('.pkl.gz'))
 pack('03_R11_logs',p,2)
 for i,scene in enumerate(('near_high','low_high'),4):
  p={}; ledger=rows(D/'run_ledger.csv')
  for r in ledger:
   if r['task'].startswith(scene) and r['arm'] in ('FULL_AP','TRACK_AP'):
    for suffix in ('.bin','.json','.gz'):put(p,(D/r['file']).with_suffix(suffix))
  assert len(p)==60
  put(p,D/'run_ledger.csv')
  pack('0'+str(i)+'_R11_physics_'+scene,p,1)
 sys.exit()
if sys.argv[1]=='derive':
 results={}
 for d in [D,E,active('round11-safety'),active('round10-physical'),active('round10-background'),active('round12-audit')]:
  files=read(d/'completion.json')['files']
  for name,h in files.items():
   assert sha(d/name)==h,(d,name)
  results[d.as_posix()]=len(files)
 print('SHA256',results,flush=True)
 events=rows(E/'run_ledger.csv')
 assert len(events)==180
 with (summary/'R10_commands.csv').open('w',encoding='utf-8-sig',newline='') as g:
  w=csv.writer(g)
  w.writerow('seed scenario arm tick ego_s ego_v ego_d jerk choice_key reason'.split())
  for entry in events:
   p=E/entry['file']
   assert sha(p)==entry['sha256']
   trials=log(p)
   assert sorted(t['arm'] for t in trials)==['C'+str(i) for i in range(9)]
   for t in trials:
    for row in t['trace']:w.writerow([t['seed'],t['kind'],t['arm'],*row[:7]])
 events10=rows(R/'round10-review/event_pairs.csv')
 paths=rows(R/'round10-review/branch_paths.csv')
 c45=[r for r in events10 if r['contrast']=='C4-C5']
 c4=[r for r in paths if r['arm']=='C4']
 assert len(c45)==180 and len(c4)==1822
 write(summary/'R10_C4_C5_180.csv',c45)
 write(summary/'R10_C4_1822.csv',c4)
 write(summary/'R10_changed_choice_5.csv',[r for r in c45 if r['changed_choice']=='True'])
 results['C4-C5']={k:sum(r[k]=='True' for r in c45) for k in ['changed_choice','changed_command','changed_launch']}
 results['C4_split']=sum(r['differentiated']=='True' for r in c4)
 ledger=rows(D/'run_ledger.csv')
 metrics=rows(D/'seed_metrics.csv')
 assert len(metrics)==len(ledger)==120
 groups=collections.defaultdict(list)
 index={r['task']:r for r in metrics}
 pairs=collections.defaultdict(dict)
 vehicles=[]; windows=[]; forecasts=[]; evidence=[]; summary11=[]
 for item in ledger:
  task=item['task']; p=D/item['file']; a=item['arm']; m=index[task]
  assert sha(p)==item['sha256'] and sha(p.with_suffix('.bin'))==item['physical_sha'] and p.with_suffix('.bin').stat().st_size==48*int(item['samples'])
  x=log(p); group=task.rsplit('-',1)[0]
  assert x['task']==task
  tags=dict(task=task,scene=m['scene'],seed=x['seed'],arm=a)
  vehicles.extend({**tags,**v} for v in x['records'])
  groups[m['scene'],a].append(m)
  def inside(v):return v is not None and 120<=v<720
  checks=dict(main=sum(v['source']=='M' and inside(v['crossing']) for v in x['records']),ramp=sum(v['source']=='R' and inside(v['crossing']) for v in x['records']))
  for k,ts in [('chain5',['scheduled','admitted','start','merged','crossing']),('chain',['scheduled','admitted','head','start','merged','crossing'])]:
   checks[k]=sum(v['source']=='R' and all(inside(v[t]) for t in ts) for v in x['records'])
  assert all(int(m[k])==n for k,n in checks.items()),task
  if a in ('FULL_AP','TRACK_AP'):
   pairs[group][a]=p
   windows.extend({**tags,**v} for v in x['windows'])
   for b in x['branches']:
    (forecasts if b['kind']=='forecast' else evidence).append({**tags,**b})
 for (scene,arm),g in sorted(groups.items()):
  assert len(g)==10
  summary11.append(dict(scene=scene,arm=arm,n=len(g),**{k:sum(int(r[k]) for r in g) for k in ['window_booking','new_entry','chain5','chain','ramp','main','pending720','unsafe']}))
 write(summary/'R11_summary.csv',summary11)
 write(summary/'R11_vehicles.csv',vehicles)
 write(summary/'R11_AP_windows.csv',windows)
 write(summary/'R11_FULL_forecasts.csv',forecasts)
 write(summary/'R11_FULL_evidence.csv',evidence)
 paired=[]
 with (summary/'R11_AP_commands.csv').open('w',encoding='utf-8-sig',newline='') as g:
  w=csv.writer(g);w.writerow('scene seed tick ego_FULL jerk_FULL reason_FULL searched_FULL ms_FULL ego_TRACK jerk_TRACK reason_TRACK searched_TRACK ms_TRACK difference'.split())
  for key,group in sorted(pairs.items()):
   f,t=[group[k] for k in ('FULL_AP','TRACK_AP')]
   x,y=log(f),log(t)
   assert x['schedule']==y['schedule']
   scene=x['scene']['name'];seed=x['seed']
   a,b=[{c[0]:c[1:] for c in z['decisions']} for z in (x,y)]
   assert len(a)==len(x['decisions']) and len(b)==len(y['decisions'])
   diff=collections.defaultdict(list)
   for tick in sorted(set(a)|set(b)):
    u=a.get(tick,[None]*5);v=b.get(tick,[None]*5)
    label='only_TRACK' if tick not in a else 'only_FULL' if tick not in b else 'different_head' if u[0]!=v[0] else 'jerk' if abs(u[1]-v[1])>1e-9 else 'same'
    diff[label].append(tick)
    w.writerow([scene,seed,tick,*u,*v,label])
   vals=[np.memmap(p.with_suffix('.bin'),dtype='<f8',mode='r').reshape(-1,6) for p in (f,t)]
   i,j=vals;n=min(len(i),len(j)); d=np.flatnonzero((i[:n]!=j[:n]).any(1))
   firsttick=int(i[d[0],0]) if len(d) else (None if len(i)==len(j) else int(max(vals,key=len)[n,0]))
   info=dict(scene=scene,seed=seed,first_jerk_tick=next(iter(diff['jerk']),None),first_jerk_s=diff['jerk'][0]/10 if diff['jerk'] else None,first_physical_tick=firsttick,physical_equal=firsttick is None)
   for name in ['same','jerk','different_head','only_FULL','only_TRACK']:info[name]=len(diff[name])
   for name in ['ramp','main','chain5','chain','pending720']:info['delta_'+name]=int(index[x['task']][name])-int(index[y['task']][name])
   paired.append(info)
 write(summary/'R11_AP_pairs.csv',paired)
 results.update(pairs=len(paired),different_jerk=sum(r['jerk']>0 for r in paired),physical_equal=sum(r['physical_equal'] for r in paired),forecasts=len(forecasts),changed_p=sum(abs(r['p_y']-r['prior'])>1e-10 for r in forecasts),differing_totals=sum(any(r['delta_'+k] for k in ['ramp','main','chain5','chain','pending720']) for r in paired))
 (summary/'checks.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
 print(results,flush=True)
 print([r['seed'] for r in c45 if r['changed_choice']=='True'])
 print([(r['scene'],r['arm'],r['chain5'],r['ramp'],r['main']) for r in summary11])
 sys.exit()
if sys.argv[1]=='core':
 p={}
 f=summary/'R10_commands.csv'
 with f.open('r+b') as stream:
  first=stream.readline()
  if b' shift ' in first:raise RuntimeError(first)
  if b',shift,' in first:
   data=stream.read()
   stream.seek(0)
   stream.write(first.replace(b',shift,',b',choice_key,')+data)
 for k in (9,10,11):add(p,R/f'round{k}-review')
 for d in [R/'round9-diagnosis',R/'round9-equal-service']:
  add(p,d,'*.*',lambda f:f.suffix in ('.csv','.json'))
  add(p,d/'figures')
 put(p,R/'round8-recovery/shards/e3-low_high-91107-w11.json.gz')
 for d in sorted(R.iterdir()):
  if not d.is_dir() or not d.name.startswith(('round10-','round11-')) or not (d/'active.json').exists():continue
  put(p,d/'active.json')
  for a in ([x.parent for x in d.glob('*/completion.json')] if d.name=='round11-safety' else [active(d.name)]):
   add(p,a,'*.*',lambda f:f.suffix in ('.csv','.json','.txt') and (f.stat().st_size<4500000 or f.name=='window_trace.csv') and not (f.name.startswith(('same-','independent-')) and f.suffix=='.csv'))
   add(p,a/'source','**/*.py')
   add(p,a/'figures')
 for f in active('round12-audit').glob('*.csv'):p['audit_of_R11/'+f.name]=f
 for f in summary.iterdir():
  if f.is_file():p['derived/'+f.name]=f
 for f in Path('tools').glob('round*.py'):
  if f.name.startswith(('round9','round10','round11')):put(p,f)
 for pattern in ['test_round10*.py','test_round11*.py','test_round9*.py']:add(p,Path('tests'),pattern)
 for f in Path('configs').glob('*.yaml'):
  if f.name!='round12.yaml':put(p,f)
 add(p,Path('src/merge_exp'),'**/*.py',lambda f:'round12' not in f.name)
 for f in [Path('pyproject.toml'),Path('README.md'),Path('run.ps1'),R/'round10-final-tests.log',R/'round10-fixtures.json',R/'round11-fixtures.json']:put(p,f)
 for glob in ('*第九轮*md','*第十轮*md','*第十一轮*md','round11_protocol.json','round11_preflight.py'):
  for f in base.parent.glob(glob):p['plans/'+f.name]=f
 lines=['| 工况 | 种子 | 首次同车 jerk 不同（秒） | 不同命令周期数 | 首次物理差异（秒） |','|---|---:|---:|---:|---:|']
 for r in rows(summary/'R11_AP_pairs.csv'):
  v=r['first_physical_tick']
  lines.append('| '+' | '.join([r['scene'],r['seed'],r['first_jerk_s'] or '—',r['jerk'],str(int(v)/10) if v else '—'])+' |')
 guide=(base/'template.md').read_text(encoding='utf-8-sig').replace('{pairs}','\n'.join(lines))
 note=base/'00_交接说明.md'
 note.write_text(guide,encoding="utf-8")
 p[note.name]=note
 p['derived/package_data.py']=Path(__file__).resolve()
 p['derived/template.md']=base/'template.md'
 index=base/'file_index.csv'
 write(index,[dict(path=k,bytes=v.stat().st_size,sha256=sha(v)) for k,v in sorted(p.items())])
 p['file_index.csv']=index
 pack('01_R09_R11_review',p,6)
 files=sorted(base.glob('0*.zip'))
 assert len(files)==5
 for f in files:print(f.name,round(f.stat().st_size/1e6,2))
 (base/'SHA256.txt').write_text(''.join(sha(f)+'  '+f.name+'\n' for f in files),encoding='utf8')

