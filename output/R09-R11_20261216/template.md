# 高速公路合流控制｜第九至十一轮数据交接

整理日期为 2026 年 12 月 16 日。数据来自本地 merge_experiment 工程。全部结论限于合成交通仿真。本次只读取既有结果、核对哈希、提取记录和复算统计，未重新仿真。第十二轮仍暂停。

## 给接手分析者的任务说明

请先解压 01 主包，读取其中的报告和 CSV。请用实际记录核对以下四项，给出复核表、可追溯的首个差异和不能判断的事项。先区分轮次、策略、开发样本与正式样本，再做归因。仅在逐帧、原始分片或复现需要时使用补充包。

| 工作 | 直接入口 | 要核查的内容 |
|---|---|---|
| 12 月 16 日研究资产 | runs/round9-review/report.md、runs/round10-review/report.md、configs/、tools/、src/merge_exp/ | 结合第四版已有文档，区分行为、偏好、选隙、控制、准入和安全检查。这里提供第九至十一轮工程证据，未覆盖全部早期研究资料。 |
| 12 月 17 日偏好作用 | derived/R10_C4_C5_180.csv、derived/R10_C4_1822.csv、derived/R10_commands.csv | 从概率、候选、首选到实发 jerk、启动、完成和通过依次定位差异。 |
| 12 月 18 日控制归因 | derived/R11_AP_pairs.csv、derived/R11_AP_commands.csv、derived/R11_vehicles.csv、derived/R11_summary.csv | 对齐工况、种子、tick 和车号，核查两臂命令及逐车服务差异，并列出六臂对照。 |
| 12 月 19 日安全 | runs/round9-diagnosis/、runs/round10-safety/、runs/round10-physical/、runs/round10-background/、runs/round11-safety/ | 检查真实车序、前后净距、应急动作、队首交接和限流背景。区分历史记录、重放、构造探针与新做的测试。 |

## 1. 第十轮的两个分母

原复盘目录保存在 runs/round10-review/。event_pairs.csv 共 1,440 条配对记录，来自六类各 30 个独立事件、每事件 9 臂 C0 至 C8、8 个对照。decision_trace.csv 含候选、观测与选择。branch_paths.csv 共 9,110 行，C4 至 C8 每臂各 1,822 个组合。重复评估和不同分支不能按独立事件计数。

- C4 对 C5 在 180 个事件中有 5 个首选序列不同，种子为 102044、102054、102057、102132、102144。changed_command 与 changed_launch 在该对照中均为 0。五例已单列在 derived/R10_changed_choice_5.csv。
- 只有 C4 的 1,822 个组合全部未分化。C5、C6、C7、C8 的分化数分别为 2、1、2、3。不能把 C4 的零分化外推到所有臂。C4 相对 C3 的安全完成少 13 个属于另一个对照。
- 事件版本为 runs/round10-event/1b4a4ef0dc3a8f/。derived/R10_commands.csv 从各臂 trace 提取，列 choice_key 是本周期选择的车对，真实横移需再看原始 shifts。02 包的 shards/每个种子一个 .json.gz，解压后为九个对象的列表。trace 字段顺序为 tick、E 里程、速度、横向位置、jerk、选择车对、执行原因、主路车辆列表。
- 独立准入恢复没有通过，连续消融与 P3 确认未启动。verification.json 中的 pass 指复算一致性。限流组有 6/20 项涉及匝道的净距不足，关闭匝道的 50/50 个参照任务也存在主路净距不足。分别审计，不能抵扣，也不能将净距不足等同碰撞。

## 2. 第十一轮开发记录

runs/round11-review/ 原目录只有 initial_inventory.json 和 resolved_config.yaml，未见第十一轮完整总报告。实际连续交通数据位于 runs/round11-develop/a10794259adac1/，含两个工况、每工况 10 个种子 110101 至 110110、六臂，共 120 项。seed_metrics.csv 是逐任务指标，run_ledger.csv 给出文件名、样本数、外生输入及日志和物理记录哈希。以下汇总是本次交接复算，不能充当正式恢复或最终确认。

| 臂 | 近饱和新车全程 | 匝道过线 | 主路过线 | 低需求新车全程 | 匝道过线 | 主路过线 |
|---|---:|---:|---:|---:|---:|---:|
| W10_A1 | 0 | 5 | 2446 | 25 | 108 | 1516 |
| W10_AP | 0 | 5 | 2446 | 16 | 101 | 1517 |
| TRACK_A1 | 0 | 7 | 2445 | 66 | 147 | 1518 |
| TRACK_AF | 0 | 7 | 2445 | 65 | 148 | 1519 |
| TRACK_AP | 0 | 7 | 2445 | 64 | 148 | 1518 |
| FULL_AP | 0 | 7 | 2445 | 64 | 148 | 1518 |

低需求按 W10_A1 → TRACK_A1 → TRACK_AF → TRACK_AP → FULL_AP 顺序，新车全程完成数增量为 +41、−1、−1、0。近饱和 FULL_AP 比 W10_A1 多 2 辆匝道过线、少 1 辆主路过线，新车全程仍为零。这组顺序对照不能单独证明 SVO 的因果收益。

按共同场景、种子、tick 和队首 ID，对 FULL_AP 与 TRACK_AP 比较实发 jerk，差值绝对值大于 1e−9 记差异。20 对输入预约逐项一致，14 对至少有一次 jerk 不同，仅 4 对的全车物理记录逐行完全相同。20 对新车全程、两来源过线数与窗末积压逐种子相同。FULL_AP 的 3,095 条预测中，1,910 条让行概率与先验相差超过 1e−10。概率、命令与交通量要分别报告。

### 两臂首次差异索引

{pairs}

表中空缺记为“—”。物理记录采用原文件的逐行精确比较，微小浮点差异也可触发，不能直接解释成可见驾驶差异。

- derived/R11_AP_commands.csv 包括两臂全部队首控制周期，jerk_FULL 和 jerk_TRACK 为实发纵向 jerk，ms 是执行耗时。difference 按同车命令差、不同队首和单臂存在分别编码。derived/R11_AP_windows.csv 保存目标窗与执行原因。derived/R11_FULL_forecasts.csv 和 R11_FULL_evidence.csv 保存预测与实际证据。
- derived/R11_vehicles.csv 覆盖全部 120 个任务。计数窗为 [120,720) 秒，断面为 800 米，物理步长 0.1 秒，控制周期 0.2 秒，时刻为 tick × 0.1 秒。chain5 要求 scheduled、admitted、start、merged、crossing 全部在窗内，chain 另含 head。两者都已从日志核对。AP_pairs 各 delta 指 FULL_AP 减 TRACK_AP。
- 03 包各开发任务的 .gz 为 gzip 压缩的 JSON，decisions 依次为 tick、队首 ID、jerk、原因、是否搜索、毫秒。windows、branches、response_history、records、schedule、events 分别保留窗口、分支、环境响应、车辆记录、外生预约和安全事件。
- 04、05 包分别含近饱和与低需求的两臂原始物理记录，每包 20 个任务，均附相应日志、元数据和账本。每个 .bin 无表头，按小端 float64 六列读取。每行依次为 tick、records 的零基索引、纵向里程 s、速度 v、加速度 a、横向坐标 d。索引与同名 .gz 的 records 对应。不要跨任务按裸行号辨认车辆。

```python
import gzip, json, numpy as np
from pathlib import Path
p = Path("runs/round11-develop/a10794259adac1/shards/near_high-110101-FULL_AP.gz")
with gzip.open(p, "rt", encoding="utf-8") as stream:
    raw = json.load(stream)
a = np.memmap(p.with_suffix(".bin"), dtype="<f8", mode="r").reshape(-1, 6)
vehicle_ids = np.array([r["id"] for r in raw["records"]])
print(a[0], vehicle_ids[int(a[0, 1])])
```

## 3. 历史安全事件的边界

W11 是历史策略标签。低需求 91107 的 R0009 在 284.4 秒把位于后方 20.62 米的 M0061 指定为前车，286.7 秒记录净距违规。见 runs/round9-diagnosis/historical_safety_event.json、historical_minimum_counterexample.json、safety_timeline.csv、safety_partial_state_probe.csv 及 runs/round8-recovery/shards/e3-low_high-91107-w11.json.gz。原历史记录缺完整逐步主路状态，无法确认同轨重放。292.2 秒启动的检查点来自另一条重跑路径。保留了元数据和可读复演结果，未附可执行的 pickle 文件。

第十一轮安全回归有两个版本。502b712b0a25ca 的 326 项中背景未通过、限流异常 9 项，eb6d5d1fc91ac9 记录通过、限流异常 0 项。两版本都保留，按 completion.json、manifest.json 和 source/ 判别，避免混用。此结论仅适用于各自覆盖的样本。

## 4. 使用顺序和可复核范围

01 是首选上传包。保留第九至十一轮 review 目录原件、关键阶段表格及运行时源码快照，附本次 derived/ 提取表、代码、配置和相关执行方案。audit_of_R11/ 来自后续对第十一轮的只读复核，不计为第十二轮正式实验。原报告中的部分链接指向其他批次，主包只含关键证据。02 是第九轮部分原始诊断和第十轮事件、准入、压力等分片。03 是第十一轮开发、安全回归等日志。04、05 仅在需要逐物理步核对两臂时使用。不同包在同一根目录解压即可，重复的原文件内容相同。

每包根目录有对应的 SHA256 文件清单。derived/checks.json 记录本次哈希复核范围和关键统计。复盘需要的相关源码随包提供，冻结版本优先使用对应运行目录 source/。未包含虚拟环境、训练权重、全部早期批次及所有臂的物理二进制，材料用途是数据复核，无法仅凭这些文件保证从零复现全部历史仿真。
