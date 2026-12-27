"""Chinese, stage-aware report produced only from verified outputs."""
from round12_common import *
import pandas as pd
import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from merge_exp.metrics import save_figure
from collections import Counter
from statistics import mean
import ast

def data(name,cols=None):
    return pd.read_csv(REVIEW/(name+".csv"),usecols=cols,low_memory=False)


def fmt(x):
    if pd.isna(x):
        return "缺失"
    if isinstance(x,(float,np.floating)):
        return f"{x:.5g}"
    return str(x)


def make_table(df,names):
    lines=["| "+" | ".join(names.split())+" |","|"+" --- |"*len(df.columns)]
    assert len(names.split())==len(df.columns),names
    for r in df.itertuples(index=False,name=None):
        lines.append("| "+" | ".join(map(fmt,r))+" |")
    return "\n".join(lines)


def draw(fig,name):
    save_figure(fig,REVIEW/"figures",name)
    return f"![{name}](figures/{name}.png)"


def path_case(row,mode):
    task=row.task
    raw=unpack(directory(row.stage)/"shards"/(task+".gz"))
    trips=[v for v in raw["records"] if v["source"]=="R"]
    def target(v):
        if mode=="success":
            return inside(v["scheduled"]) and inside(v["crossing"])
        if mode=="stock":
            return inside(v["crossing"])
        return v["head"] is not None and v["head"]<720 and (v["merged"] or 1e6)>=720
    i=next((i for i,v in enumerate(trips) if target(v)),None)
    if i is None:
        return None
    t=trips[i]
    second=trips[i+1] if i+1<len(trips) else None
    forecasts=[b for b in raw["branches"] if b["kind"]=="forecast" and b["ego"]==t["id"] and b["tick"]<7200]
    proposal=next((b for b in forecasts if b["chosen"]),next((b for b in forecasts if b["pair"]==t.get("pair")),next(iter(forecasts),None)))
    timeline=[x for x in raw["windows"] if x["ego"]==t["id"] and x["tick"]<7200]
    trial=next((x for x in timeline if "due" in x),None)
    comment=f'{row.scene} 种子 {row.seed}，{t["id"]} '
    def ts(x):
        return f"{x:.2f} s" if x is not None else "未发生"
    if proposal:
        b=proposal
        comment+=f'在 {b["tick"]*.1:.1f} s 评估 {"/".join(b["pair"])}，让行概率从先验 {b["prior"]:.4f} 到 {b["p_y"]:.4f}，qK 与 qY 分别为 {fmt(b["qk"])}、{fmt(b["qy"])}，机会概率 {b["gap"]:.4f}。此候选{"被选为共同前缀" if b["chosen"] else "未被选为共同前缀"}，该周期实发 jerk 为 {b["command"]:.3f} m/s³。'
    else:
        comment+="窗内及此前未形成有支持的条件预测。"
    comment+=f'首个目标启动时刻 {ts(trial["due"]*.1) if trial else "无记录"}。实际预约、入网、接管、启动、汇入和过线依次为 '+ "、".join(ts(t[k]) for k in ("scheduled","admitted","head","start","merged","crossing"))+"。"
    if t.get("pair"):
        comment+='实际车对 '+"/".join(t["pair"])+'，环境响应 '+str(t.get("response") or "未知")+"。"
    if second:
        comment+=f'后车 {second["id"]} 入网 {ts(second["admitted"])}，接管 {ts(second["head"])}。'
    return comment


def render(cfg):
    verify=read_json(REVIEW/"verification.json")
    registry=read_json(REVIEW/"registry.json")
    gates=read_json(REVIEW/"gates.json")
    stages=registry["stages"]
    assert verify["differences"]==0 and verify["status"]=="pass"
    mpl.rcParams.update({"font.family":["Microsoft YaHei","DejaVu Sans"],"axes.unicode_minus":False,"axes.spines.top":False,"axes.spines.right":False,
        "axes.grid":True,"grid.alpha":.2,"font.size":10,"figure.facecolor":"white"})
    lines=["# 高速公路匝道汇入控制｜第十二轮实验报告","技术方案第三版 · 本地 Python 合成仿真 · 2026 年 12 月 13 日"]
    add=lines.append
    status=data("task_status")
    gate=gates.get("FULL_AP")
    add("## 结果摘要")
    if gate:
        add("独立恢复"+("通过。" if gate["passed"] else "**未通过**。")+"恢复主比较固定为 FULL_AP 减 W10_A1。总流率的独立联合验收"+("未启动。" if gates["confirmation"].get("status")=="not_started" else str(gates["confirmation"])))
        g=pd.DataFrame([dict(scene=k,**gate[k]) for k in ("near_high","low_high")])
        add(make_table(g,"工况 完成种子 基准完成种子 匝道过线差 全程差 有效队首对 队首中位差秒 接力种子 自然KK 通过"))
        add("每工况10个配对种子。完成至少5个为必要条件。近饱和还要求两项总数均严格增加、10对队首时长差中位数小于零、至少2个接力种子及至少1条可验证的自然双K。低需求按原基准是否已达5个种子判定。")
    else:
        add("独立恢复尚未形成经复核的完整结果。")
    add(f'物理记录复算 {verify["physical"]} 份，留出后验 {verify["posterior"]} 条，在线观测 {verify["observations"]} 条，预测 {verify["forecasts"]} 条。复算范围和分母见下表。阶段单位不同，表内数量不可合并当作独立样本。')
    add(make_table(status[["stage","planned","completed","skipped","reason"]].fillna("—"),"阶段 计划 完成 跳过 原因"))
    add("开发180项含七臂140、旧单时刻20和背景20。恢复140项含六臂120与背景20。固定菜单和旧换隙复演分别单列。连续消融与确认只有在恢复通过后才有资格解封。")
    add("## 1　从历史失效开始")
    a=stages["audit"]["summary"]
    add(f'第十一轮120份日志与轨迹逐车复算。20对 FULL_AP 与 TRACK_AP 有 {a["commands"]} 对实发命令不同，{a["identical"]} 对物理状态全程完全相同。{a["forecasts"]} 次预测中有 {a["changed"]} 次让行概率偏离先验。即使控制不同，也可能在到达断面之前重新汇合，或共同错过计数窗。')
    replay=data("candidate_replay")
    rr=replay.dropna(subset=["arm"]).copy()
    rr["ok"]=rr.success.astype(str)=="True"
    rt=rr.groupby(["scene","arm"]).agg(n=("ok","size"),passed=("ok","sum"),changed=("first_command_diff","count")).reset_index()
    add(make_table(rt,"工况 回放 有效状态 30秒汇入 命令有差异"))
    add("同一外生流下按物理记录重建队列、动作和车辆。原控制取归档后续，干预在分叉时重建控制器，原内部搜索缓存不完整。首次减速按加速度小于 −0.05 m/s²，停车按速度低于0.25 m/s。缺失快照保留，近饱和另含窗初和最长占用反例。")
    add("## 2　偏好与轨迹预测")
    means=data("predictor_means")
    model=data("model_factorial")
    add("合成训练6000、验证1500。每种留出600名新驾驶员各5个事件，初始化121011、121012、121013，控制用预先指定的首个模型。先预测再更新，按驾驶员汇总初始化与重复事件，配对重抽样10000次，以下区间均为双侧95%。")
    add(make_table(means[means.model!="gaussian"][["split","model","brier_online","brier_frozen","obs_nll","ade_m","fde_m","width","covered","physical_invalid"]],"生成器 模型 在线Brier 冻结Brier 联合NLL ADE米 FDE米 角宽度° 覆盖 无效质量"))
    selected=model[model.contrast.isin(["online-frozen","cvae-online-frozen","interaction","online-oracle","joint-speed"]) & (model.metric=="brier")]
    add(make_table(selected[["split","contrast","estimate","lower","upper"]],"生成器 对照 配对差 下界 上界"))
    add("两套生成器的在线减冻结 Brier 区间均跨零。现有数据无法确认在线SVO的独立预测增益。间隙观测扣除共同前车位移，与速度残差联合建模。合成标签仅作训练及评价，未使用未来真实意图。")
    cal=data("calibration")
    fig,axes=plt.subplots(1,2,figsize=(10,3.6))
    for ax,(key,g) in zip(axes,cal.groupby("split")):
        ax.plot([0,1],[0,1],"--",color="#9da8ae")
        for m,p in g.groupby("model"):
            ax.plot(p.pred,p.observed,"o-",label=m)
        ax.legend()
        ax.set(xlabel="预测让行概率",ylabel="实际让行率",title=key,xlim=(0,1),ylim=(0,1))
    add(draw(fig,"calibration"))
    if "opportunity" in stages:
        add("## 3　机会、搜索和执行")
        op=data("opportunity_identity")
        hold=op[op.split=="test"] if "split" in op and "test" in set(op.split) else op[op.seed>=128101]
        both=hold[hold.support=="both"]
        add(f'留出集共有 {len(both)} 个双动作有支持候选，其中 D 非零 {int((both.D.abs()>1e-12).sum())}，机会概率随偏好改变超过 10⁻¹⁰ 的有 {int((both.change.abs()>1e-10).sum())} 个。式（23b）最大残差 {fmt(both.residual.max())}。此处单位为候选，不能按候选独立推断。')
        win=data("window_matches")
        q=win[win.seed.ge(128101)&win["limit"].eq(1.)]
        q=q.copy()
        q["extra"]=q.extra.eq(True).astype(int)
        tab=q.groupby(["budget","mode"])[["references","nominees","hits","executed","delivered","missed_k","natural","extra"]].sum().reset_index()
        tab["recall"]=tab.hits/tab.references
        add(make_table(tab,"预算 模式 参照 提名 命中 命中且执行 兑现 错失K K支持 参照外执行 召回"))
        add("对照采集使用 TRACK_AP。10秒预瞄，0.5秒粗提名，0.2秒对齐。离线加密候选经同状态动态回放验证，按车对、启动时间相交及速度差进行最大基数一对一匹配。主口径1 m/s，0.5和2 m/s见明细。参照为空时召回缺失。自然机会列按保持前缀有K支持计算，与环境实测K标签分开。")
        fig,axes=plt.subplots(1,2,figsize=(10,3.5))
        axes[0].hist(both.D,bins=31,color="#207572")
        axes[0].set(xlabel="D = qY − qK",ylabel="候选数",title="保持条件样本的机会敏感性")
        axes[1].scatter(both.p_y-both.prior,both.change,s=12,alpha=.45,c=both.D,cmap="coolwarm")
        axes[1].set(xlabel="让行概率变化",ylabel="机会概率变化",title="同候选分解")
        add(draw(fig,"opportunities"))
    if "event" in stages:
        add("## 4　事件与分支")
        ep=data("event_pairs")
        et=ep.groupby("contrast").agg(n=("seed","size"),first=("command","sum"),start=("start","sum"),candidate=("branch","sum"),control=("other","sum"),change=("complete","sum")).reset_index()
        add(make_table(et,"比较 事件数 命令不同 启动不同 BRANCH安全完成 对照完成 完成差"))
        add("六类各30个。命令按同一初始事件逐周期对齐，启动按横移时刻及真实车对判断。原始类别仅表示生成器，条件预测不必具有相应的可用窗口。")
        if "fixed" in stages:
            fx=data("fixed_menu")
            assert fx.groupby(["seed","tick"]).menu.nunique().max()==1
            scan=data("response_scan")
            changes=scan.groupby(["seed","tick"]).p25.agg(lambda a:a.max()-a.min())
            add(f"共同加密菜单记录 {len(fx)} 次评分，固定25°改变前缀的 {len(changes)} 个状态里有 {(changes>1e-10).sum()} 个响应概率变化。单独扫描角度和可见信号见 response_scan.csv。")
        if "switch" in stages:
            sw=data("switch13")
            sw=sw[sw.loss]
            add(f"第十轮13个损失事件中，C3/C4 同时复现 {(sw.C3_reproduced & sw.C4_reproduced).sum()} 个。首次差异处共同候选单独换评分发生翻转 {sw.score_only_flip.sum()} 个，剩余不能仅据标签归因为观测分支。")
        branch=data("branch_paths",["stage","arm","chosen","actions","split","shared","branch","tick","task","command"])
        online=data("online_evidence",["stage","arm","accepted","suggestion","issued","tick","task","bin","supported"])
        live=branch[branch.stage=="event"]
        seen=online[online.stage=="event"]
        ready=live[live.actions.ne("[]") & live.actions.notna()]
        add(f'事件中 {len(ready)} 份预测有具体续策，{ready["split"].sum()} 份跨档动作不同，{ready.chosen.sum()} 份被选作前缀。实测落档 {len(seen)} 次，有建议 {seen.suggestion.notna().sum()} 次，复核后采纳 {seen.accepted.eq(True).sum()} 次。菜单内价值增加不足以证明实际交通增益。')
        fig,axes=plt.subplots(1,2,figsize=(11,4))
        ef=ep.groupby("kind")[["branch","other"]].mean()
        ef.plot.barh(ax=axes[0],color=["#21736c","#d7a64d"])
        axes[0].set(xlabel="安全完成率",ylabel="",title="BRANCH 与各对照平均值")
        z=seen.groupby("arm").agg(建议=("suggestion","count"),采纳=("accepted",lambda x:x.eq(True).sum()))
        z.plot.barh(ax=axes[1],color=["#888fb6","#27716b"])
        axes[1].set(xlabel="次数",ylabel="",title="落档建议与执行复核")
        add(draw(fig,"branches"))
    if "micro" in stages:
        service=data("service_pairs")
        add("## 5　等服务留出")
        subset=service[service.split=="holdout"]
        add(f'先开发20个状态，留出40个，A1与AP各半。捕获 {len(subset[subset.status!="not_captured"])}，双提名 {(subset.nominations>=2).sum()}，存在两条安全路径 {subset.two_safe.sum()}，存在双履约 {subset.two_goal.sum()}，两规则首选均履约且同批过线 {subset.matched.sum()}，其中不同首选且主路可比 {subset.delay.count()}。')
        add("按预选首选配对，H1 减 H0 同批主路通行时间差为 "+(fmt(subset.delay.mean())+" 秒。" if subset.delay.count() else "不可估。")+("仅有一个可比案例，不能作总体推断。" if subset.delay.count()==1 else ""))
    if "develop" in stages:
        df=data("seed_metrics")
        add("## 6　连续交通与接管")
        for k in ("develop","recovery","stress","continuous","confirm"):
            sub=df[(df.stage==k)&(df.arm!="background")]
            if sub.empty:
                continue
            add("### "+dict(develop="开发批次",recovery="独立恢复",stress="压力诊断",continuous="连续消融",confirm="同权限确认")[k])
            cols=["window_booking","new_entry","chain5","chain","ramp","main","pending720","relay","double_k","unsafe"]
            if k=="stress":
                cols+=["cross_120_1200","cross_1200_1500"]
            table=sub.groupby(["condition","arm"])[cols].sum().reset_index()
            add(make_table(table,"工况 控制臂 新预约 新入网 五时刻 六时刻 匝过线 主过线 窗末积压 接力 双K 异常"+(" 长窗匝过线 长窗随访" if k=="stress" else "")))
        add("常规统计为 [120,720) 秒，随访至1020秒。长窗另列 [120,1200) 秒，随访至1500秒。五时刻核对预约、入网、启动、汇入和断面，六时刻增加实际接管。各工况按种子合计，过线含旧预约。主路始终持续到车，背景未从违规中抵扣。")
        if gate:
            focus=df[df.stage=="recovery"]
            full=focus[focus.arm=="FULL_AP"]
            contrasts=data("paired_summary")
            relevant=contrasts[(contrasts.stage=="recovery") & contrasts.metric.isin(["chain5","ramp","main","main_time"]) &
                    contrasts.contrast.isin(["FULL_AP-TRACK_AP","FULL_AP-W10_A1","TRACK_AP-TRACK_AF"])]
            add(make_table(relevant[["scene","contrast","metric","complete","estimate","lower","upper"]],"场景 配对 指标 有效 均差 下界 上界"))
            add("主路 main_time 为相同预约批次入网至断面时长，配对自由流项相消。主路单项与匝道服务不等时只能联合描述。评估主路保护还需等服务比较或同权限确认。")
            cases={}
            for key,label in (("success","窗内新车完成"),("stock","包含窗前预约的过线"),("failure","队首停滞")):
                for row in full.sort_values(["scene","seed"],ascending=[False,True]).itertuples():
                    example=path_case(row,key)
                    if example:
                        break
                if key=="stock" and cases.get("success"):
                    continue
                cases[key]=example
                add("**"+label+"**　"+(example or "零例。"))
            write_json(REVIEW/"examples.json",cases)
            q=data("queue_balance")
            q=q[q.stage.eq("recovery")].merge(focus[["task","arm","scene"]],on="task")
            fig,axes=plt.subplots(2,2,figsize=(11,7))
            for j,scene in enumerate(["near_high","low_high"]):
                for arm,c in zip(["W10_A1","TRACK_AP","FULL_AP"],["#8b859d","#c87a32","#10736a"]):
                    xx=q[(q.scene==scene)&(q.arm==arm)].groupby("t")[["outside","internal","crossed"]].sum()/10
                    axes[0,j].plot(xx.index,xx.outside+xx.internal,label=arm,color=c)
                    axes[1,j].plot(xx.index,xx.crossed,label=arm,color=c)
                axes[0,j].set(title=scene,ylabel="平均未汇入车辆数")
                axes[1,j].set(xlabel="仿真时间（秒）",ylabel="匝道累计过线均值")
                axes[0,j].legend()
                for ax in axes[:,j]:
                    ax.axvspan(120,720,color="#2f8785",alpha=.06)
            add(draw(fig,"queues"))
            fig,axes=plt.subplots(1,2,figsize=(11,4))
            for ax,scene in zip(axes,["near_high","low_high"]):
                a=focus[focus.scene.eq(scene)&focus.arm.isin(["W10_A1","TRACK_AF","TRACK_AP","FULL_AP"])]
                a.pivot(index="seed",columns="arm",values="chain5").plot.bar(ax=ax)
                ax.set(title=scene,xlabel="恢复种子",ylabel="窗内新车完成数")
            add(draw(fig,"paired"))
    from round12_details import supplementary
    add("### 补充诊断与归因")
    add(supplementary(stages))
    add("## 7　安全、时限与复核")
    saf=data("safety_audit")
    tim=data("runtime")
    call=data("policy_calls")
    ss=saf.groupby("stage").agg(records=("task","size"),bad=("unsafe",lambda x:(x>0).sum()),collision=("collision_steps","sum"),gap=("gap_steps","sum"),bounds=("bounds","sum"),unchecked=("unchecked","sum"),wrong=("wrong","sum"))
    ss=ss.join(tim.groupby("stage").agg(late=("late","sum"),fallback=("fallback","sum"),peak=("maximum","max")))
    add(make_table(ss.reset_index(),"阶段 记录 有异常记录 碰撞步 净距步 越界步 未核验 车序异样 超时 回退 最大毫秒"))
    reg=pd.read_csv(directory("safety")/"regression.csv")
    add(make_table(reg.groupby("stratum").agg(n=("seed","size"),unsafe=("unsafe",lambda x:(x>0).sum())).reset_index(),"回归分层 数量 有异常"))
    add("短匝道初始不可停及不确定组保留，不能作为安全通过案例。第十轮限流三种子及无匝道背景分别复演。历史 R0009 旧状态不能完整恢复，60个车序探针用于验证错误方向会被拒，原事故轨迹仍未知。")
    add("实际控制串行，时限200 ms，模型预热。每个分片记录时延分位数，超时丢弃过期方案。时限统计取队首开始处理至命令返回，外层仿真到车入队及写日志未计入。失去续策与应急首步分开保留在 policy_calls.csv。")
    add("## 8　证据边界与复现")
    add("本轮的条件轨迹模型覆盖4秒，其后按名义加速度延拓残差速度和位移。在线每动作8个样本，离线64个。对手前车使用运动学预测，跟随车按离散跟驰推进。在线只精查有限真实车对、前缀与证据档代表轨迹，仍按实测状态重新认证。未搜索的状态不等于不可行。")
    add("实现限制包括每档选取保守代表路径、局部通行数估计及有限纵向目标搜索，未证明全体连续扰动共用可行续策。对齐沿用滚动目标跟踪，最迟发车用于回放诊断。多时段来自目标窗和当前已启动横移，空集按正常跟驰。旧单时刻对照是同种子独立闭环。没有可证的同窗容量硬上界，容量余量未知。未使用实测轨迹或 Vissim。")
    add("重跑入口为项目根目录下的 `./run.ps1 tools/round12.py --stage all --config configs/round12.yaml --workers 2 --resume`。按配置、源码、模型和分片哈希复用。独立执行复核与出图时分别用 `--stage verify` 和 `--stage report`。")
    add("版本与来源见 [登记清单](registry.json)、[分片账本](run_ledger.csv)、[判据](gates.json)、[独立复核](verification.json) 和 [故障记录](failures.log)。")
    add(" · ".join(f'[{k}](../round12-{k}/{v["folder"]}/completion.json)' for k,v in stages.items()))
    atomic(REVIEW/"report.md","\n\n".join(lines).encode())
    print(REVIEW/"report.md")

