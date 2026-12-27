"""Post-run contrasts, all labelled separately from gates."""
import numpy as np
from round12_common import *
import pandas as pd
import matplotlib.pyplot as plt
from merge_exp.metrics import save_figure


def supplementary(stages):
    notes=[]
    def read(name,cols=None):
        return pd.read_csv(REVIEW/(name+".csv"),low_memory=False,usecols=cols)
    def figure(fig,name):
        save_figure(fig,REVIEW/"figures",name)
        notes.append(f"![{name}](figures/{name}.png)")
    if "paired-release" in stages:
        diff=stages["paired-release"]["summary"]
        notes.append(f'开发中，20个 TRACK_AP 分片按原始位置和下一步前车状态复算。保留有时段的记录与每5秒无时段抽样，共 {diff["rows"]} 条，下一步速度不同 {diff["different"]} 条。仅表示调速生效。')
        reg=read("paired_release")
        fig,ax=plt.subplots(1,2,figsize=(10,3.6))
        reg["changed"]=reg.change.abs()>1e-8
        tab=reg.groupby(["scene","seed"]).changed.mean().unstack(0)
        tab.plot.bar(ax=ax[0],color=["#296a72","#c58a38"])
        ax[0].set(ylabel="同状态速度改变比例",xlabel="开发种子")
        for scene,sub in reg.groupby("scene"):
            vals=sub.loc[sub.changed,"change"]
            ax[1].hist(vals,bins=np.linspace(-.6,.6,49),alpha=.65,label=scene)
        ax[1].legend()
        ax[1].set(xlabel="新减旧的下一步速度差（m/s）",ylabel="记录数")
        figure(fig,"handover")
    if "opportunity" in stages:
        shots=read("snapshots")
        cuts=read_json(directory("opportunity")/"strata.json")
        notes.append(f'开发保持前缀有 {cuts["n"]} 个可分组状态。|D| 的原始三分位切点为 {cuts["cuts"]}，接近机器精度。保留登记值，不将微小差距解释为实质分层。留出预设200个槽位，实际取得 {shots[shots.split=="test"].tick.count()} 个。')
        rows=[]
        tab=read("window_matches")
        tab["extra"]=tab.extra.eq(True).astype(int)
        for (limit,budget),t in tab[tab.split.eq("test")].dropna(subset=["limit"]).groupby(["limit","budget"]):
            a,b=[t[t["mode"]==k].groupby(["scene","seed"])[["hits","references","delivered","missed_k","extra"]].sum() for k in ("FULL","POST")]
            assert a.index.equals(b.index)
            assert (a.references==b.references).all()
            idx=np.random.default_rng(9142).integers(0,len(a),size=(10000,len(a)))
            den=a.references.to_numpy()[idx].sum(1)
            delta=(a.hits-b.hits).to_numpy()[idx].sum(1)
            if den.sum()>0:
                est=delta[den>0]/den[den>0]
                rows.append(dict(limit=limit,budget=budget,pairs=len(a),usable=len(est),metric="recall",
                    estimate=(a.hits-b.hits).sum()/a.references.sum(),lower=np.quantile(est,.025),upper=np.quantile(est,.975)))
            for k in ("delivered","missed_k","extra"):
                rows.append(dict(limit=limit,budget=budget,pairs=len(a),metric=k,**ci(a[k].astype(float)-b[k].astype(float))))
        write_csv(REVIEW/"search_pairs.csv",rows)
        notes.append("按工况和种子整体配对重抽样，保留同一行程内相关快照。召回差按总命中差除以总参照数，分母为零的重抽样不定义。见 [同预算配对](search_pairs.csv)。")
        df=read("opportunity_identity")
        sub=df[df.seed.ge(128101) & df.support.eq("both")]
        if len(sub):
            notes.append(f'留出双支持候选中，固定对手有可计算切换阈值 {sub.threshold.notna().sum()} 条，阈值落在 [0,1] 的有 {sub.threshold.between(0,1).sum()} 条，固定对手翻转 {sub.fixed_flip.eq(True).sum()} 条。仅Y有粗窗口 {((sub.qk<=1e-10)&(sub.qy>1e-10)).sum()} 条。')
    if "recovery" in stages:
        df=read("seed_metrics")
        reg=df[(df.stage=="recovery") & (df.arm=="FULL_AP")]
        calls=read("policy_calls")
        full=calls[(calls.stage=="recovery") & (calls.arm=="FULL_AP")]
        branch=read("branch_paths",["stage","task","seed","scene","tick","ego","arm","qk","qy","gap","split","chosen","change","support"])
        branch=branch[(branch.stage=="recovery") & (branch.arm=="FULL_AP")]
        branch["positive"]=branch.gap.gt(1e-10)
        branch["changed"]=branch.change.abs().gt(1e-10)
        branch["supported"]=branch.support.eq("both")
        for k,group in branch.groupby("scene"):
            sub=full[full.scene==k]
            notes.append(f'{k} 的 FULL_AP 有 {len(group)} 条预测，其中双支持 {group.supported.sum()} 条，改变机会概率超过10⁻¹⁰ 的有 {group.changed.sum()} 条，正机会 {group.positive.sum()} 条。启动核验 {int(sub.launch_checks.sum())} 次，上下界冲突 {int(sub.empty_band.sum())} 次，动力学失败 {int(sub.dynamic.sum())} 次，实发启动 {int(sub.launch.sum())} 次。核验数含同一目标的多个加速度尝试。')
        trips=read("vehicle_funnel")
        trips=trips[(trips.stage=="recovery") & (trips.arm=="FULL_AP")]
        fig,axes=plt.subplots(1,2,figsize=(11,3.8))
        for scene,ax in zip(["near_high","low_high"],axes):
            for (src,cohort),g in trips[trips.scene==scene].groupby(["source","cohort"]):
                hit=np.sort(g.crossing.dropna().to_numpy())
                ax.step(hit,np.arange(1,len(hit)+1)/10,where="post",label=src+" "+cohort)
            ax.set(xlabel="物理时间（秒）",ylabel="平均累计过线数",title=scene)
            ax.legend(fontsize=7)
        figure(fig,"cohorts")
        cuts=read("constraint_trace")
        near=cuts[(cuts.stage=="recovery") & cuts.task.str.startswith("near_high") & cuts.task.str.endswith("FULL_AP")]
        if not near.empty:
            fig,axes=plt.subplots(1,2,figsize=(11,3.8))
            ax=axes[0]
            ax.scatter(near.room,near.width,color="#246f71",alpha=.45)
            ax.axhline(0,color="k",lw=.8)
            ax.set(xlabel="车身前缘至末端（米）",ylabel="诊断带宽（米）",title="首个冲突或最窄时刻")
            ax=axes[1]
            subset=near[near.width<0]
            ax.scatter(subset.upper,subset.lower,c=np.where(subset.road_active,"#d0792f","#246f71"))
            ax.plot([300,550],[300,550],"k--")
            ax.set(xlabel="位置上界（米）",ylabel="位置下界（米）",title="橙色表示道路末端约束生效")
            figure(fig,"bounds")
            notes.append("每车每类原因只取首条记录，分别试四个加速度目标。上下界重构用实际位置、速度和保守前后车运动，不将负宽度次数当作独立车辆数。")
        reg=reg.groupby("scene")[["slope","q_area","occupied","initial_head","external720","pending720","main_hard_braking_steps","follower_hard_braking_steps","follow_chain"]].mean()
        reg.to_csv(REVIEW/"queue_means.csv")
        for name,r in reg.iterrows():
            notes.append(f'{name} 平均积压斜率 {r.slope:.4f} 辆/秒，总等待面积均值 {r.q_area:.1f} 车秒，窗初队首占用均值 {r.initial_head:.1f} 秒，窗末平均未汇入 {r.pending720:.1f} 辆，含外部排队 {r.external720:.1f} 辆。')
    return "\n\n".join(notes)

