"""Read-only R12 protocol, R11 tables and algebra checks. No simulation or imports of project code."""
import csv, hashlib, json, math
from pathlib import Path
from collections import Counter
from itertools import product

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / 'merge_experiment'
P = json.loads((HERE / 'round12_protocol.json').read_text(encoding='utf-8-sig'))

def check(ok, tag):
    if not ok:
        raise ValueError(tag)
    print('OK', tag)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def read(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))

def historical():
    src = Path(P['source_doc'])
    check(sha(src) == P['source_sha256'], 'Word source SHA256')
    root = ROOT / P['baseline']
    check(sha(root/'seed_metrics.csv') == P['metrics_sha256'], 'R11 CSV SHA256')
    rows = read(root/'seed_metrics.csv')
    ledger = read(root/'run_ledger.csv')
    jobs = {(sc,str(seed),arm) for sc,seed,arm in product(P['demand_vph'],range(110101,110111),P['design']['recovery']['arms'])}
    check(len(rows)==len(ledger)==120 and jobs=={(r['scene'],r['seed'],r['arm']) for r in rows}
          and {r['task'] for r in rows}=={r['task'] for r in ledger}
          and len({r['task'] for r in ledger})==120, 'R11 development keys')
    for r in ledger:
        log=root/r['file']
        raw=log.with_suffix('.bin')
        if (log.stat().st_size+raw.stat().st_size!=int(r['size']) or raw.stat().st_size!=48*int(r['samples'])
                or sha(log)!=r['sha256'] or sha(raw)!=r['physical_sha']):
            raise ValueError(r['task'])
    check(True,'R11 paired log and physics sizes and SHA256')
    ref = {
      'near_high': [[0,0,5,2446,783],[67,0,3,2446,785],[0,0,7,2445,779],[131,0,7,2445,779],[132,0,7,2445,779],[132,0,7,2445,779]],
      'low_high': [[36,25,108,1516,391],[241,16,101,1517,399],[83,66,147,1518,343],[361,65,148,1519,345],[353,64,148,1518,346],[353,64,148,1518,346]]}
    for s, expected in ref.items():
        for arm, target in zip(P['design']['recovery']['arms'], expected):
            sub = [r for r in rows if r['scene']==s and r['arm']==arm]
            vals = [sum(int(r[k]) for r in sub) for k in ('new_entry','chain5','ramp','main','pending720')]
            check(vals==target,f'{s} {arm} {vals}')
        x = {r['seed']:r for r in rows if r['scene']==s and r['arm']=='FULL_AP'}
        y = {r['seed']:r for r in rows if r['scene']==s and r['arm']=='TRACK_AP'}
        print('Seed-level differences FULL_AP vs TRACK_AP',s,{k:sum(x[n][k]!=y[n][k] for n in x) for k in ('chain5','ramp','main','pending720','deadline')})

def design():
    blocks={k:set(range(lo,hi+1)) for k,(lo,hi) in P['ranges'].items()}
    check(len(set().union(*blocks.values()))==sum(map(len,blocks.values())), 'No overlap within proposed R12 blocks')
    check(set(P['data']['initializations'])<=blocks['models'], 'Model seed scope')
    for stage,spec in P['design'].items():
        seeds=sorted(blocks['development' if stage=='develop' else stage])
        cells=spec['cells']
        tasks={(n,c,a) for i,n in enumerate(seeds) for c in cells for a in spec['arms'] if stage!='event' or c==cells[i//30]}
        check(len(tasks)==spec['tasks'], f'{stage} {len(tasks)}')
    check(len(blocks['micro'])==P['service']['dev']+P['service']['test'], 'Micro states')
    check(len(blocks['confirm'])>=30, 'Primary confirmation pairs')

def algebra():
    tol=P['search']['identity_atol']
    close=lambda a,b: abs(a-b)<tol
    def gap(p,k,y):
        return (1-p)*k+p*y
    for k,y,a,b in product([0,.15,.85,1], repeat=4):
        x=gap(b,k,y)-gap(a,k,y)
        if not (close(x,(b-a)*(y-k)) and abs(x)<=abs(b-a)+tol):
            raise ValueError((k,y,a,b))
    check(True,'Eq. 23a/b including D<0 and D=0')
    r=gap(.5,.55,.65)
    cut=(r-.15)/.70
    check(close(r,.6) and close(cut,9/14) and all(close(gap(p,.15,.85),v) for p,v in
        [(.3,.36),(.55,.535),(.75,.675),(cut,.6)]),'Eq. 23c and section 5 example')
    check(gap(.7,.85,.15)<.6<gap(.2,.85,.15),'Negative slope reverses ranking')
    check(close(1/(1+math.exp(math.cos(math.pi/4)-math.sin(math.pi/4))),.5),'Equal positive costs, theta=45 deg')

if __name__=='__main__':
    design()
    algebra()
    historical()
    print('PASS: selected R11 artifacts and R12 design only. No R12 simulations executed.')
