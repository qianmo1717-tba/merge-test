"""Render evidence by population and gate, including failed and unstarted experiments."""
from pathlib import Path
from collections import Counter
from statistics import median
import matplotlib.pyplot as plt
import pandas as pd
from merge_exp.metrics import save_figure
from round10_common import *


def table(headers,rows):
    return ["| "+" | ".join(headers)+" |","|"+"---|"*len(headers)]+[
        "| "+" | ".join(str(x) for x in row)+" |" for row in rows]+[""]


def interval_text(r,d=4):
    if r is None or pd.isna(r["estimate"]):
        return "缺配对"
    return f"{r['estimate']:+.{d}f} [{r['lower']:+.{d}f}, {r['upper']:+.{d}f}]"


def figures(stages,metrics,arms,events,pairs):
    folder=REVIEW/"figures"
    def save(fig,name):
        fig.tight_layout()
        save_figure(fig,folder,name)
        plt.close(fig)
    if "a" in stages:
        loc=directory("a")
        cal=pd.read_csv(loc/"calibration.csv")
        y=pd.read_csv(loc/"action_scores.csv")
        fig,axes=plt.subplots(1,2,figsize=(10,4))
        for split,color in (("same","#4c78a8"),("independent","#da7946")):
            p=cal[(cal.split==split)&(cal.model=="gmm")]
            axes[0].plot(p.pred,p.observed,"o-",label=split,color=color)
            g=y[(y.split==split)&(y.model=="gmm")].groupby("order").mean(numeric_only=True)
            axes[1].plot(g.index,(g.brier_online-g.brier_frozen)*1000,"o-",color=color)
        axes[0].plot([0,1],[0,1],"--",color="0.65")
        axes[0].set(xlabel="Predicted yield probability",ylabel="Observed fraction")
        axes[0].legend()
        axes[1].axhline(0,color="0.6")
        axes[1].set(xlabel="Observation number",ylabel="Brier difference × 1000")
        fig.suptitle("Held-out GMM • 600 drivers × 5 interactions per generator")
        save(fig,"calibration")
        t=pd.read_csv(loc/"predictor_means.csv")
        fig,axes=plt.subplots(1,3,figsize=(11,4))
        for ax,k,label in zip(axes,["obs_nll","ade_m","coverage"],["1 s NLL (nat)","ADE (m)","95% band coverage"]):
            t.pivot(index="split",columns="model",values=k).plot.bar(ax=ax,rot=0,legend=False,color=["#2d7481","#d5a459","#7d618c"])
            ax.set(ylabel=label,xlabel="")
        axes[0].legend(fontsize=8)
        fig.suptitle("Prediction • 3,000 events per generator, averaged over three fits")
        save(fig,"coverage")
    if "event" in stages:
        fig,(ax,dax)=plt.subplots(1,2,figsize=(12,4))
        idx=np.arange(len(arms))
        for col,offset,key in (("#406b88",-.25,"probability_changed"),("#47a591",0,"completed"),("#db834a",.25,"crossed")):
            ax.bar(idx+offset,arms[key],.24,color=col,label=key)
        ax.set(xticks=idx,xticklabels=arms.index,ylabel="Events (of 180 per arm)",title="Isolated event outcomes • common initial geometry")
        ax.legend()
        w=pd.read_csv(REVIEW/"candidate_replay.csv")
        reason=w.reason.value_counts()
        dax.barh(["Nominated","Ordered","Nonempty band","Safe replay"],
                 [len(w),len(w)-reason.get("order",0),len(w)-reason.get("order",0)-reason.get("empty_band",0),int(w.safe.sum())],
                 color="#2a747e")
        dax.invert_yaxis()
        dax.set(title="D0 • 54 development states",xlabel="Proposals (including repeated plans)")
        save(fig,"funnel")
        # The first branch-sensitive event shows a realized choice of A–B followed by B–C.
        seed=102031
        trial=unpack(directory("event")/"shards"/f"{seed}.json.gz")
        fig,axes=plt.subplots(1,2,figsize=(11,4.5),sharey=True)
        for axis,arm in zip(axes,["C3","C4"]):
            row=next(r for r in trial if r["arm"]==arm)
            t=[v for v in row["trace"] if v[0]<=60]
            axis.plot([a[0]*.1 for a in t],[a[1] for a in t],label="E",lw=2,color="#b4442b")
            for ident in ("A","B","C"):
                obs=[(a[0]*.1,c[1]) for a in t for c in a[7] if c[0]==ident]
                if obs:
                    axis.plot(*zip(*obs),label=ident)
            for d in row["decisions"]:
                if d["kind"]=="chosen":
                    axis.axvline(d["tick"]*.1,color=".7",ls=":",lw=.7)
                    axis.text(d["tick"]*.1+.05,.95,"-".join(d["key"]),
                              transform=axis.get_xaxis_transform(),va="top",fontsize=9)
            axis.set(xlabel="Time (s)",title=arm)
        axes[0].set_ylabel("Position (m)")
        axes[1].legend(loc="lower right")
        fig.suptitle(f"One paired event • {seed}, actual choices at dotted lines")
        save(fig,"branch")
    if "admission" in stages:
        q=pd.read_csv(REVIEW/"queue_balance.csv")
        q=q[q.task.str.startswith("near_high")]
        q["arm"]=q.task.str.split("-").str[-1]
        fig,axes=plt.subplots(1,3,figsize=(11,4))
        for a,g in q.groupby("arm"):
            v=g.groupby("t").mean(numeric_only=True)
            for ax,k in zip(axes,["external","internal","merges"]):
                ax.plot(v.index,v[k],label=a)
                ax.set(xlabel="Time (s)",ylabel=k+" (vehicles)")
        axes[0].legend()
        fig.suptitle("Independent near-high • mean of 10 seeds per arm")
        save(fig,"queues")
        fig,axes=plt.subplots(1,3,figsize=(11,4))
        subset=pairs[(pairs.stage=="admission")&(pairs.scenario=="near_high")]
        for ax,m,title in zip(axes,["flow","main","main_time"],["Total flow (veh/h)","Main crossings (veh/600 s)","Main time (s/veh)"]):
            s=subset[subset.metric==m].dropna(subset=["estimate"])
            labels=s.contrast.tolist()
            ax.axvline(0,color=".6",lw=1)
            if len(s):
                ax.errorbar(s.estimate,range(len(s)),xerr=[s.estimate-s.lower,s.upper-s.estimate],fmt="o",color="#2a747e",capsize=3)
            ax.set(yticks=range(len(s)),yticklabels=labels,xlabel=title)
        fig.suptitle("Admission contrasts • 10 paired seeds, 95% cluster intervals")
        save(fig,"admission_effects")


def render(cfg,stages):
    folder=REVIEW
    verification=read_json(folder/"verification.json")
    assert verification["versions"]=={k:v["version"] for k,v in stages.items()}
    loc=directory("a")
    scores=pd.read_csv(loc/"predictor_factorial.csv")
    means=pd.read_csv(loc/"predictor_means.csv")
    flow=pd.read_csv(folder/"seed_metrics.csv")
    pairs=pd.read_csv(folder/"paired_summary.csv")
    events=pd.read_csv(folder/"event_pairs.csv")
    all_arms=pd.read_csv(folder/"window_funnel.csv")
    arms=all_arms.groupby("arm").sum(numeric_only=True)
    figures(stages,flow,arms,events,pairs)
    def rel(key,file):
        return f"../round10-{key}/{stages[key]['version']}/{file}"
    def src(key,file,label):
        return f"[{label}]({rel(key,file)})"
    def score(split,contrast,metric):
        row=scores[(scores.split==split)&(scores.contrast==contrast)&(scores.metric==metric)].iloc[0]
        return interval_text(row,6)
    def paired(scene,contrast,metric):
        d=pairs[(pairs.stage=="admission")&(pairs.scenario==scene)&(pairs.contrast==contrast)&(pairs.metric==metric)]
        return interval_text(d.iloc[0],3) if len(d) else "未启动"
    adm=stages.get("admission",{})
    tested=bool(adm)
    recovered=adm.get("recovered",False)
    reason="独立恢复未通过" if tested else "共同安全回归或准入前置条件未满足"
    gates=dict(historical_exact_replay="unknown",current_controller_regression=stages.get("regression",{}).get("passed",False),
               recovery=adm or dict(status="not_started"),continuous=dict(status="not_started",reason=reason),
               confirmation=dict(status="not_started",reason=reason),stages=stages)
    gates["scope"]="restricted head and ramp followers. See extended main-road checks separately."
    if "physical" in stages:
        gates["whole_network_clearance"]=not bool(stages["physical"]["background_deficit_runs"] or stages["physical"]["ramp_deficit_runs"])
    write_json(folder/"gates.json",gates)
    title="独立恢复未通过" if tested and not recovered else "阶段结果"
    lines=["# 高速公路匝道汇入控制第十轮实验报告","",f"## {title}","",
        "本轮使用本地合成仿真。主路自主跟驰，匝道只允许队首横移。保持 300–550 米匝道、800 米断面、900 米出口，双路持续预约至 1020 秒。计数窗 [120,720) 秒，随访 300 秒。主组使用全路段当前占用。物理步 0.1 秒，整周期 0.2 秒，截止 200 毫秒。",""]
    if tested:
        for name,text in (("near_high","近饱和"),("low_high","低需求")):
            a=adm["scenes"][name]
            lines.extend([f"{text}的窗内新预约全链路种子为 AP {a['ap']}/10、A1 {a['a1']}/10。AP 减 A1 的匝道过线合计差 {a['ramp_delta']:+d} 辆，新预约全链路差 {a['chain_delta']:+d} 辆。队首 300 秒限制占用有 {a['head_pairs']}/10 个可配对种子。AP 有 {a['relay_seeds']} 个种子出现两次安全汇入并交给已等待第三车。",""])
        lines+=["近饱和 697 辆窗内新预约车中，AP 让 72 辆入网，A1 为 0。AP 网外少 187 辆，网内多 187 辆，窗末合计仍为 823 辆。两组过线各 5 辆，均为旧预约。主要效果是排队位置转移。AP 与 AF 的新增全链路、过线、总积压、总等待面积均相同。低需求 AP 的新增全链路从 A1 的 59 辆降至 48 辆，未达到持平要求。","",
            "安全结论限于已回归路径。主路原有车对出现净距不足。下游受限时，扩展跟踪还发现汇入完成后与匝道来源车辆相关的净距不足。详见 S 节。",""]
    lines+=["[完整登记](registry.json) · [运行清单](run_ledger.csv) · [阶段判定](gates.json) · [复算](verification.json)","","## 执行范围与复算",""]
    entries=[]
    for key,size,desc in [("audit",13,"历史分片"),("smoke",1,"冒烟批次"),("data",4,"训练、验证和两套留出"),("a",6000,"驾驶员响应"),("b",6000,"同批预测事件"),("safety",36,"短匝道及控制场景"),("capacity",98,"开发及需求扫描"),("windows",10,"动态回放种子"),("regression",98,"多车分片复核"),("event",1620,"隔离事件臂"),("admission",80,"独立准入"),("pressure",60,"压力组"),("micro",60,"等服务任务"),("continuous",120,"连续消融"),("confirm",60,"P3 配对臂")]:
        entries.append([key,desc,size,size if key in stages else 0,0 if key in stages else size,
                        src(key,"completion.json","已核验") if key in stages else reason])
    for k,n,desc in (("physical",140,"复演正式与压力分片"),("budget",18000,"非批量条件预测调用")):
        if k in stages:
            entries.append([k,desc,n,n,0,src(k,"completion.json","已核验")])
    if "background" in stages:
        n=stages["background"]["controls"]
        entries.append(["background","关闭匝道对照",n,n,0,src("background","completion.json","已核验")])
    lines+=table(["阶段","单位","计划","完成","跳过","状态"],entries)
    write_csv(folder/"task_status.csv",[dict(stage=k,unit=u,planned=n,completed=c,failed=0,skipped=s,pending=0,
              reason=reason if s else "",formal=k in ("admission","continuous","confirm")) for k,u,n,c,s,st in entries])
    lines+=["[任务核对](task_status.csv)按阶段列出分母，失败的旧版本保留在日志中。正式准入按受限 W10×AP 对受限 W10×A1 冻结，C 的探索结果不用于重选独立组。",""]
    lines += [f"表中各行使用各自分母。A/B 使用同一批事件，开发扫描的 400 档复用 6 个开发任务。最终原始分片清单 {verification['files']} 项，后验更新复算 {verification['updates']} 条。早期运行失败及续跑见[错误日志](failures.log)。",
       "", "第九轮近饱和 10 个种子窗初外部等待 91 辆，窗内新预约 678 辆，入网 29 辆，窗末等待 740 辆。过线 31 辆均为窗前预约。至 1020 秒，该新增批次入网 3 辆，汇入和过线各 2 辆。44 条接力中 35 条完成，完成者间隔中位数 71.2 秒，9 条右删失。第三轮 A2 的 P0/P1 过线差区间均跨零。第四轮 CVAE−GMM 独立生成器 NLL 差为 −0.00131 [−0.01071, 0.00851]。",
       "", "旧积压图将 warmup 与 pre_window 混用，本轮按预约时间重新分组。分钟边界在上一物理步之后预约、尚未进入仿真队列的车辆列入 pending_tick。先前分片的物理输入和控制代码核验后复用，重算汇总。",
       "",src("audit","figures/corrected_backlog.png","第九轮更正图")+" · "+src("audit","corrected_backlog.csv","分批积压"),"",
       "## A 与 B　偏好和轨迹预测","",
       "训练 6,000 个合成事件、验证 1,500 个，两个留出各 600 名驾驶员，每人 5 个事件。各初始化先按事件平均，再按驾驶员配对重抽样 10,000 次。主网格为 1°，另存 0.5° 和 0.1° 结果。K/Y 共同使用二次基、条件内 64 条样本和一秒速度差密度。独立生成器对时距、制动幅度、延迟、噪声和偏好响应关系做了改变。",
       ""]
    lines+=table(["生成器","在线−冻结 Brier","在线−Logit Brier","CVAE−GMM NLL"],[
        [s,score(s,"online-frozen","brier"),score(s,"online-logit","brier"),score(s,"cvae-gmm","obs_nll")] for s in ("same","independent")])
    scores_by_driver=pd.read_csv(loc/"action_scores.csv")
    independent=scores_by_driver[(scores_by_driver.split=="independent") & (scores_by_driver.model=="gmm")]
    observations=[]
    for number,group in independent.groupby("order"):
        observations.append([number,group.driver.nunique(),f"{group.brier_online.mean():.6f}",
                             f"{(group.brier_online-group.brier_frozen).mean():+.6f}",
                             f"{group.loss_online.mean():.5f}",f"{group.angle_mae.mean():.2f}",
                             f"{group.covered.mean():.2%}",f"{group.width.mean():.2f}"])
    lines+=["独立生成器的 GMM 按同一驾驶员的交互次序汇总。让行概率在每次观测前计算，角度误差、95% 后验覆盖和区间宽度在更新后计算。每名驾驶员有 5 个完整观测，首次决策使用群体先验。",""]
    lines+=table(["观测次序","驾驶员数","在线 Brier","在线−冻结","动作对数损失","角度绝对误差 °","真角覆盖","宽度 °"],observations)
    lines+=[src("a","action_scores.csv","逐事件动作评分")+" · "+src("a","by_observation.csv","按初态和观测分层"),""]
    lines+=table(["独立生成器","一秒 NLL","ADE 米","FDE 米","覆盖率","区间宽度 米","无效质量","推理 ms"],[
        [r.model,*[f"{v:.5f}" for v in (r.obs_nll,r.ade_m,r.fde_m,r.coverage,r.band_m,r.physical_invalid,r.inference_ms)]]
        for r in means[means.split=="independent"].itertuples()])
    if "budget" in stages:
        b=stages["budget"]
        lines += [f"补充单事件等时诊断覆盖独立组 3,000 个事件 × 3 次初始化。GMM、CVAE 的单次 K/Y 双条件耗时中位数分别为 {b['gmm']['median_ms']:.3f}、{b['cvae']['median_ms']:.3f} 毫秒。200 毫秒下各超时 {b['gmm']['miss200']}、{b['cvae']['miss200']} 次。另取 2 毫秒做敏感性检查，各超时 {b['gmm']['miss2']}、{b['cvae']['miss2']} 次。逾时以共同高斯密度补计，2 毫秒下 NLL 配对差为 {interval_text(b['diagnostic_nll'],6)}。此项仅覆盖预测与采样，未计入规划，额外预算不参与模型选择。", "",src("budget","unbatched.csv","逐次推理")+" · "+src("budget","protocol.json","诊断口径"),""]
    lines+=["在线后验相对冻结先验的独立留出 Brier 差区间跨零。CVAE 的动作内密度和位置误差在该生成器上较低，物理无效权重略高。计时含批量条件推理和单事件评价，不能直接外推车端时延。弱交互段另拟合了 IDM 作为核查，预测使用两模型共同的原名义 IDM。合成真角仅作诊断，实测轨迹和外部仿真待验证。","",
        src("data","dataset_manifest.json","数据登记")+" · "+src("data","model_manifest.json","模型和初始化")+" · "+src("a","predictor_factorial.csv","预测器交叉对照")+" · "+src("a","posterior_trace.csv","逐车后验"),
        "","![偏好校准](figures/calibration.png)","","![预测覆盖](figures/coverage.png)","","## S　安全范围","",
        "历史 W11 的 R0009 在 284.4 秒将仍处于后方 20.62 米的 M0061 指定为前车，后界为虚拟车。286.6 秒守卫报告无可靠动作，286.7 秒发生净距违规。缺失的历史完整状态使同轨重放保持 unknown。",
        "", "新控制器只允许已形成正确顺序的相邻实体车对进入横移，所有启动经过受限 MPC 和 0.1 秒扫掠，续行重算并复核缓存。该限制会舍弃无实体前后界和等待换序的立即启动机会。原直接备选未接入。60 个重建探针在启动前拒绝，22 个初始可行短匝道和 6 个受控场景通过队首回归。另 7 个初始不可行与 1 个未定样本保留分层。多车核查覆盖开发分片的跟驰、交接和车序。",
        "",src("safety","gate_safety.json","队首回归")+" · "+src("safety","safety_timeline.csv","物理步轨迹")+" · "+src("regression","gate_safety.json","多车回归")+" · [异常记录](safety_audit.csv)",
        "","## C　隔离单事件","",
        "每臂 180 个事件，六种初态各 30 个。C0 为受限实车对参照。C1/C2 分别用冻结及在线后验后置评分，C3 使用在线前置排序，C4 加入分支，C5 冻结先验，C6/C7 切换 CVAE，C8 改用旧主路规则。隔离样本含短余量初始风险，分母保留全部任务。",""]
    if "physical" in stages:
        neighbors=pd.read_csv(folder/"all_neighbors.csv")
        neighbors["case"]=neighbors.task.str.split("-").str[0]
        extended=["### 汇入后的跟驰和主路背景风险","",
            "用保存的队首命令和相同预约重放物理过程，逐 ID 核对入网、接管、横移、完成、过线、出口和留存轨迹。按 0.1 秒重新检查横移期间的车序和主路相邻车辆。M–M 指两辆主路来源车。R 相关指至少一辆来自匝道。每对车每步各计一次，连续不足可能来自同一事件。",""]
        extended+=table(["工况","任务","横移核查步","错序步","R 相关净距不足任务","M–M 净距不足任务","M–M 不足步"],[
            [scene,len(g),int(g.lateral_checks.sum()),int(g.wrong_order_steps.sum()),int((g.ramp_neighbor_deficit_steps.fillna(0)>0).sum()),
             int((g.main_pair_deficit_steps>0).sum()),int(g.main_pair_deficit_steps.sum())] for scene,g in neighbors.groupby("case")])
        extended+=["下游限流 1,200 辆/小时的压力组中，106002、106005、106010 三个种子的 A1 和 AP 均出现汇入后的净距不足，共 6/20 个任务、307 个车对步，最小安全余量 −0.844 米。106002 在 250.2 秒首次出现 M0081 跟随 R0000 的净距不足。原计数在完成横移后结束匝道身份跟踪，漏掉了这类风险。此压力条件未通过扩展安全检查。独立准入组 80 个任务的 R 相关不足为零。",""]
        if "background" in stages:
            bg=stages["background"]
            extended+=[f"关闭匝道并保持主路预约与出口供给后，{bg['with_reference_deficit']}/{bg['controls']} 个参照任务也有 M–M 净距不足。与对应参照相比，140 个含匝道任务中有 {bg['deficit_increase']} 个不足步数增加，{bg['deficit_decrease']} 个减少。主路来源车对碰撞步数在关闭匝道和原任务中分别为 {bg['reference_collision']}、{bg['observed_collision']}。主路模型本身存在背景风险。净距违规与物理碰撞按不同条件计数。","",src("background","background.csv","关闭匝道对照")+" · [逐任务净距与车序](all_neighbors.csv)",""]
        i=lines.index("## C　隔离单事件")
        lines[i:i]=extended
    lines+=table(["臂","概率改变","安全汇入","过线","有安全异常","更新数","超时"],[[a,int(r.probability_changed),int(r.completed),int(r.crossed),180-int(r.safe),int(r.updates),int(r.deadline)] for a,r in arms.iterrows()])
    fault=pd.read_csv(folder/"safety_audit.csv")
    bad=fault[fault.stage=="event"]
    lines+=[f"安全异常全部来自短匝道的 {bad.task.str.split('-').str[0].nunique()} 个共同初态，共 {len(bad)} 个任务。以同一采样紧急停车模型查初始退出条件，{int((bad.initial_stop=='unsafe').sum())} 个任务无法在末端前停稳。该分类不证明所有替代轨迹均不可行。异常留在分母中，C 仅作探索性对照。",""]
    lines+=table(["配对","候选池变","首选序列变","实际命令变","横移启动变","安全完成差"],[
        [label,int(g.changed_pool.sum()),int(g.changed_choice.sum()),int(g.changed_command.sum()),int(g.changed_launch.sum()),int(g.completion_delta.sum())]
        for label,g in events.groupby("contrast")])
    lines+=["实际命令按共同跟踪时段内首个不同 jerk 计，启动变化包括车对或启动时刻不同。未发现可归因于在线偏好的稳定通行增益。隔离实现按一秒非重叠证据窗更新前缀，前四秒评估交互，此后采用受限确定性策略。每 0.2 秒重算可执行动作。机会分配和分支采用有限前缀、两种名义响应与局部延迟近似，故 C 组结果限于该实现。C4 相对 C5 有 5 个事件改变首选序列，C6 相对 C4 有 4 个，但这些变化均未改变横移启动。C4 相对 C3 改变了 14 个事件的启动结果，安全完成少 13 个。",
       "", "[分歧配对](event_pairs.csv) · [决策轨迹](decision_trace.csv) · [机会与兑现](window_funnel.csv)","","![机会与执行](figures/funnel.png)","","![实际交互轨迹](figures/branch.png)","","## D0　供给和机会损失",""]
    paths=pd.read_csv(folder/"branch_paths.csv")
    branch_rows=[]
    for arm,group in paths.groupby("arm"):
        chosen=group[group.chosen]
        branch_rows.append([arm,len(group),len(chosen),chosen.observed_bin.count(),
                            int(group.differentiated.sum()),int(chosen.differentiated.sum())])
    effect=pairs[(pairs.contrast=="C4-C3") & (pairs.metric=="completion_delta")].iloc[0]
    small=events.loc[events.contrast=="C2-C1","max_jerk_difference"].max()
    details=["### 观测后是否给出不同动作","",
             "每行统计车对与加速度前缀的组合，同一事件可重复决策。若至少两个权重达到 10⁻¹² 的有效观测档给出不同建议，计一次分支动作分化。实测档要求选中后一秒仍可取得对应车辆的证据。",""]
    details+=table(["臂","已评分组合","选中","有实测档","分化组合","选中且分化"],branch_rows)
    details+=["C4 的 1,822 个组合均未出现分支动作分化。其余四臂共 8 个组合发生分化，实际观测均落在低档，建议均为保持。图中 102031 在 0 秒首选 A–B，C4 的三档权重为 0.184、0.161、0.655，均建议延迟。1 秒时取得 B 的中档证据后，C4 滚动重选 B–C，C3 仍选 A–B。两臂均未启动横移。","",
              f"C4 相对 C3 的安全完成率差为 {100*effect.estimate:+.2f} 个百分点，95% 配对区间 [{100*effect.lower:+.2f}, {100*effect.upper:+.2f}]。该差值反映前瞻评分和滚动选择的综合变化，无法归因于按观测分档执行不同动作。C4 对 C5、C6 对 C4 的实际命令均无差异。C2 对 C1 有 9 对超过 10⁻⁷ m/s³ 的命令差异，最大绝对差为 {small:.6f} m/s³，横移启动与过线均无变化。","",
              "[分支权重、首选与实测证据](branch_paths.csv)",""]
    index=lines.index("## D0　供给和机会损失")
    lines[index:index]=details
    w=stages["windows"]
    primary=w["recall"][0]
    rr=pd.read_csv(folder/"candidate_replay.csv").reason.value_counts()
    lines += [f"按首次拒绝原因，启动时指定的实体车对次序或相邻关系未成立 {rr['order']} 条，位置带为空 {rr['empty_band']} 条，动态求解失败 {rr['dynamic']} 条。分母含重复目标和不同搜索方法。W10 常规启动网格按 3 个控制周期即 0.6 秒取点，加密组为 0.2 秒，受限横移时长为 3 秒。这里的限时组只考察 W10 网格的 28 毫秒子预算，不含连续控制器的外层预筛。",""]
    lines+=[f"主工况没有显式下游接收上限，硬上界未知。10 个开发种子的 {w['states']} 个状态产生 {w['proposals']} 条提名记录，{w['safe']} 条动态回放安全汇入。以车对、相同离散启动时刻、对齐速度差 ≤1 m/s 匹配后，可执行唯一机会 {primary['unique']} 个，限时命中 {primary['hits']} 个。0.5 和 2 m/s 的结果见复算表。样本有限，命中率不能解释为整段道路容量。",
            "",src("windows","candidate_replay.csv","动态回放")+" · "+src("windows","search_audit.csv","有限搜索与位置带")+" · "+src("capacity","demand_scan.csv","四档需求扫描"),""]
    lines+=table(["匝道需求 辆/h","臂","预约","实际入网","汇入","过线","窗末未汇入"],[
        [rate,a,*[int(g[k].sum()) for k in ("window_booking","entries","merges","ramp","pending720")]]
        for (rate,a),g in pd.read_csv(directory("capacity")/"demand_scan.csv").groupby(["rate","arm"])])
    lines+=["各档均为 3 个开发种子合计，主路需求固定为 1,450 辆/小时。","", "## D1　多车准入与预调速",""]
    lines+=["四臂使用同一受限 W10 队首控制器。A1 只准一辆在网，A2 最多两辆，AF 按实际空间容纳多车，AP 在 AF 基础上给后车预调速。横移中以剩余时长估计释放时间，否则按剩余里程与车速估算并限制在 3–9 秒，后续每个车位加 3 秒。该实现用单一预计时刻近似释放区间。","",
            "预约、入网、启动、完成汇入和过线五个时刻全部落在 [120,720) 秒才计入新全链路。独立组固定 103001–103010。两工况各需至少 5/10 个种子完成新全链路。近饱和还要求过线与新全链路总数均提高、队首占用配对中位差小于零，至少两个种子完成两车汇入后第三车接管，其中至少一条链能验证自然保持跟驰 K。低需求 A1 已达 5/10，故 AP 两项总数均需持平或提高。安全要求另见 S 节。",""]
    for stage,title in (("capacity","开发"),("admission","独立")):
        if stage not in stages:
            continue
        g=flow[(flow.stage==stage)&(~flow.task.str.startswith("scan"))]
        lines+=["### "+title+"组","","下表为每臂 10 个种子的合计。队列为 720 秒边界，面积单位为辆·秒。",""]
        lines+=table(["工况","臂","新预约入网","新全链路","过线","网外","合计未汇入","等待面积","急刹步","原安全计数"],[
            [s,a,*[int(round(part[k].sum())) for k in ("new_entry","chain","ramp","external720","pending720","q_area","follower_hard_braking_steps","unsafe")]]
            for (s,a),part in g.groupby(["scene","arm"])])
    if tested:
        lines+=table(["近饱和配对","过线差 辆","总积压差 辆","等待面积差 辆·秒","主路时间差 秒/车"],[
            [label,*[paired("near_high",label,m) for m in ("ramp","pending720","q_area","main_time")]]
            for label in ("AF-A1","AF-A2","AP-AF","AP-A1")])
        lines+=["独立近饱和 AP 的 663 次启动复核中，457 次位置带为空，106 次车序或相邻关系不满足，90 次动态求解失败，10 次启动成功。计数覆盖整个仿真，D0 固定状态提名另计。AP 后车实际变速 23,900 个物理步。AP、A1 窗内主路通过数均为 2,446 辆。队首占用可配对的 4 个种子中位差为 0 秒，6 个缺对，未达到改善标准。至 1,020 秒两臂仍无窗内新预约车过线。","",
                f"低需求 AP 相对 A1 的同批主路行程时间配对差为 {paired('low_high','AP-A1','main_time')} 秒/辆（均差及 95% 区间），队首占用的 10 个配对种子中位差为 {adm['scenes']['low_high']['median']:+.2f} 秒。","",
                "表内安全计数为原控制器口径，全车道复演另见 S 节。[分段等待、删失及接管](service_intervals.csv)","",
                "网外等待减少需结合网内存量、总等待面积和新增预约全链路共同判断。未发生新接管的种子保留缺失，不能作为队首占用改善。后续车的急制动按物理步计，区别于碰撞、越界、净距和未校验首步。","",
                "![准入与累计汇入](figures/queues.png)","","![主路与流量](figures/admission_effects.png)",""]
    if "pressure" in stages:
        lines+=["### 压力组","","主窗保持 600 秒，长窗延至 1200 秒，局部感知和下游供给 1200 辆/小时分别单列。",""]
        pressure=flow[flow.stage=="pressure"].copy()
        pressure["case"]=pressure.task.str.split("-").str[0]
        lines+=table(["组","臂","主窗过线","主窗全链路","720 秒后过线","原安全计数"],[
            [s,a,*[int(g[k].sum()) for k in ("ramp","chain","observed_cross","unsafe")]]
            for (s,a),g in pressure.groupby(["case","arm"])])
        if "physical" in stages:
            lines+=["长窗复演 1,200 秒前的实际命令，随后继续双路到车至 1,500 秒。下列各列为每臂 10 个种子的匝道过线合计，单位为辆。主窗随访与长窗有重叠。局部感知下两组主窗过线均为 0。限流组原始计数漏掉汇入后风险，详见 S 节。",""]
            lines+=table(["长窗臂","[120,720)","[720,1020)","[120,1200)","[1200,1500)"],[
                [arm,int(g.R_120_720.sum()),int(g.R_720_1020.sum()),int(g.R_120_720.sum()+g.R_720_1200.sum()),int(g.R_1200_1500.sum())]
                for arm,g in neighbors[neighbors["case"]=="long"].groupby("arm")])
    micro=stages["micro"]
    lines+=["[逐车记录](vehicle_funnel.csv) · [队列守恒](queue_balance.csv) · [接力](relay_trace.csv) · [配对区间](paired_summary.csv) · [运行时](runtime.csv)","",
        "## D2 与 F　等服务和最终确认","",
        f"60 个任务中 20 个用于开发，40 个独立留出。留出中至少两条提名 {micro['two']} 个，两条安全执行 {micro['two_safe']} 个，双路径共同履约 {micro['shared']} 个。H0/H1 各自达到目标 {micro['h0_goal']}/40、{micro['h1_goal']}/40，在线首选共同履约 {micro['online_equal']} 个，其中不同首选且可比较主路延误 {micro['comparable']} 个。唯一共同履约为 104043，60 秒时 R0002 为队首，R0003 等待。两种规则均选择同一条路径，等服务延误差不可估。其余 39 个留出任务中 38 个没有候选，1 个未捕获目标状态。",
        "",reason+"，连续消融的 120 个任务及同权限 P3 的 30 对正式任务均未启动。预留种子 107001–107030 未进入仿真。正式判据要求总流率差单侧下界大于 0、主路通过数差单侧下界至少为 0、同批主路延误差单侧上界至多为 0，并满足安全要求。三项均无同权限 P3 配对估计，联合验收未验证。","",
        "[微观服务明细](service_pairs.csv) · [逐种子指标](seed_metrics.csv)","","## 复跑入口","",
        "    .\\run.ps1 tools/round10.py --stage all --config configs/round10.yaml --workers 2 --resume",
        "    .\\run.ps1 tools/round10.py --stage verify --config configs/round10.yaml --resume",
        "    .\\run.ps1 tools/round10.py --stage report --config configs/round10.yaml --resume",""]
    atomic(folder/"report.md",("\n".join(lines)).encode("utf8"))
    print("Round 10 report:",folder/"report.md",flush=True)
