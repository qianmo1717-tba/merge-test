from itertools import product
from round11_common import *
import round10_common as old
from round10_control import Head,Shift
from round11_control import Controller
from round11_legacy import simulate


def capture(cfg,source):
    raw=unpack(source)
    decisions={x[0]:x for x in raw["decisions"]}
    launches={round(x["start"]*10):x for x in raw["records"] if x["start"] is not None}
    labels={}
    seen=set()
    for t,i,j,reason,search,ms in raw["decisions"]:
        if reason=="approach" and i not in seen:
            labels[t]="future"
            seen.add(i)
        if t in launches:
            labels[t]="launch"
    selected={}
    class Playback(Head):
        def decide(self,view,begin):
            self.reset(view.ego.id)
            t=view.tick
            if t%2==0:
                assert decisions[t][1]==self.owner
                self.command=decisions[t][2]
                if t in launches:
                    self.shift=Shift(tuple(launches[t]["pair"]),t,3.,0.,[])
            return self.command
    ctrl=Playback()
    def save(state):
        t=state[0]
        if t in decisions and not ctrl.shift and (t%50==0 or t in labels):
            selected[t]=state
    new=simulate(cfg,raw["scene"],raw["seed"],"AP",controller=ctrl,save=save)
    assert new["trace"]==raw["trace"] and new["balances"]==raw["balances"]
    bins=[[],[],[],[]]
    for t,state in selected.items():
        if t%50 or not state[3]:
            continue
        e=state[3][0]
        k=3 if decisions[t][3]=="approach" else 0 if e.v<.25 else 1 if e.v<8 else 2
        bins[k].append(t)
    ids=[]
    while len(ids)<12 and any(bins):
        for group in bins:
            if group and len(ids)<12:
                ids.append(group.pop(0))
    return [(t,selected[t],labels.get(t,"stride"),t in ids) for t in sorted(set(ids)|set(labels)) if t in selected],raw


def replay(cfg,resume=True):
    src=old.directory("admission")
    out=run_dir("replay",cfg,["replay","control","legacy"],[src/"completion.json",ROOT/"tools/round10_control.py"])
    if reuse(out,resume):
        return
    table=[]
    indices=[]
    logs=[]
    for r in csv_rows(src/"run_ledger.csv"):
        if not r["task"].startswith("near_high") or r["arm"]!="AP":
            continue
        assert fingerprint(src/r["file"])==r["sha256"]
        states,raw=capture(cfg,src/r["file"])
        seed=raw["seed"]
        for t,state,label,stride in states:
            key=f"{seed}-{t}"
            file=out/"shards"/(key+".gz")
            lock=file.with_suffix(".sha256")
            if resume and file.exists() and lock.exists() and fingerprint(file)==lock.read_text():
                rows,trace=unpack(file)
            else:
                rows=[]
                trace=[]
                for factors in ["".join(x) for x in product("01",repeat=3)]+["dense"]:
                    head=Controller("TRACK",seed,factors="111" if factors=="dense" else factors,dense=factors=="dense")
                    sim=simulate(cfg,raw["scene"],seed,"AP",stop=(t+300)*.1,controller=head,initial=state)
                    trip=next((x for x in sim["records"] if x["head"] is not None),None)
                    assert trip
                    first=next((v for v in head.trace if "due" in v),{})
                    success=trip["merged"] is not None and not sim["events"] and not head.counts["no_safe_step"]
                    same=bool(success and tuple(trip["pair"])==first.get("pair") and round(trip["start"]*10)==first.get("due"))
                    rows.append(dict(seed=seed,snapshot=t,arm=factors,ego=trip["id"],kind=label,
                         launch=trip["start"],pair=trip.get("pair"),merged=trip["merged"],success=success,same=same,
                         old_filter=first.get("legacy"),first_due=first.get("due"),first_pair=first.get("pair"),
                         first_v=first.get("v"),counts=dict(head.counts),faults=sim["events"]))
                    trace.extend(dict(seed=seed,snapshot=t,arm=factors,**v) for v in head.trace)
                pack(file,[rows,trace])
                atomic(lock,fingerprint(file).encode())
            indices.append(dict(seed=seed,tick=t,kind=label,stride=stride,ego=rows[0]["ego"],source=r["sha256"],sha256=fingerprint(file)))
            table.extend(rows)
            logs.extend(trace)
        print("factorial",seed,len(indices),len(table),flush=True)
    write_csv(out/"snapshot_index.csv",indices)
    write_csv(out/"tracking_factorial.csv",table)
    write_csv(out/"window_trace.csv",logs)
    complete(out,dict(states=len(indices),tasks=len(table),success=sum(x["success"] for x in table)))


if __name__=="__main__":
    replay(config(ROOT/"configs/round11.yaml"))

