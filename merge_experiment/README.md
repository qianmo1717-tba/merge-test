# 高速公路匝道汇入控制实验

基于社会价值取向（SVO）的单匝道混合交通实验。环境生成主路车辆和匝道到车，控制器仅使用可观测状态决策。实验数据和结果由配置、模型和随机种子确定。

## 运行

在本目录使用 Python 3.11。新环境可按以下命令安装。OSQP 固定为 1.0.4，该版本通过了本机 Windows 的导入检查。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\run.ps1 -m pytest -q
.\run.ps1 -m merge_exp.cli verify-case --output data/fixtures.json
.\run.ps1 -m merge_exp.cli run --config configs/smoke.yaml --stage all
.\run.ps1 -m merge_exp.cli run --config configs/pilot.yaml --stage all
.\run.ps1 -m merge_exp.cli run --config configs/full.yaml --stage all --resume
~~~

当前项目环境复用 Anaconda Python 3.11 的科学计算包。PowerShell 启动脚本为本次命令临时配置基础解释器的 DLL 目录及源码路径。各次运行的 `requirements-lock.txt` 记录主要包的实际版本。

`run` 支持 `data`、`calibrate`、`e1`、`e2`、`e3` 和 `all`。单独请求实验阶段时自动准备所需数据和模型。恢复可由冻结输入自动匹配，也可用 `--run-id` 指定。每个任务验证来源、配置、模型和分片哈希。结果位于 `runs/<run_id>/`。汇总可单独重建。

~~~powershell
.\run.ps1 -m merge_exp.cli report --run-dir runs/<run_id>
~~~

## 结果

- `fixtures.json` 记录给定算例及闭环回放验收。
- `data/` 保存训练、验证和两组留出集，`models/` 保存标定诊断和可重建的模型参数。
- `shards/` 保存逐种子逐策略的车辆、到车清单、控制、穿越及冲突事件。
- `events/`、`seed_metrics.csv` 和 `paired_summary.csv` 可用于复算断面及统计指标。
- `figures/` 和 `report.md` 包含图表、删失与失败统计，并列明断面代理和外部验证范围。

## 第二轮

第二轮配置继承第一轮冻结设置并按 SHA-256 复用模型和数据工件。R0 源码快照在项目改动前导出到 `runs/round2-r0/source/`。再次执行 R0 时，现行源码版本与第一轮不同时会输出归档读回及差异标识。

~~~powershell
.\run.ps1 -m pytest -q
.\run.ps1 -m merge_exp.cli verify-case
.\run.ps1 tools/round2_diagnostics.py replay --out runs/round2-r0-replay --source-snapshot runs/round2-r0/source
.\run.ps1 -m merge_exp.cli run --config configs/round2_smoke.yaml --stage all --resume
.\run.ps1 -m merge_exp.cli run --config configs/round2_safety.yaml --stage e2 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round2_e2.yaml --stage e2 --resume
.\run.ps1 tools/round2_diagnostics.py audit-proxy --config configs/round2_e3.yaml --out runs/round2-proxy-replay --spots-per-scene 10
.\run.ps1 -m merge_exp.cli run --config configs/round2_e3.yaml --stage e3 --resume
~~~

指定 E2、E3 运行时，清单里的 “partial” 表示该目录只运行了请求的阶段。对应 240、300 或 720 个任务的成功总数以阶段记录为准。

- `baseline_replay.csv`、`baseline_timeline.csv` 和 `baseline_trace.csv` 保存原种子对照、失败时刻与物理轨迹。
- `safety_audit.csv` 分列受影响事件、事件次数、初始可行性、已校验回退及无可行控制时的最小风险动作。
- `branch_audit.csv` 的 summary 行按任务汇总有效后验更新、预案一致率和不同续策，branch 行包含证据分组、后验及重算的 P(Y)。
- `proxy_audit.csv` 对照候选与确定性基线的代理及微观结果，`snapshot_inventory.csv` 报告抽样覆盖，`proxy_chain_events.csv` 保存 B/C/D 的跟驰、急减速和穿越轨迹。候选首段固定后使用共用的确定性跟驰与汇入策略。
- `ramp_funnel.csv` 按计数窗预约 ID 统计入网、横移开始、汇入与断面通过，环节等待均值随可用样本量输出。

用明确的阶段目录生成跨轮报告。

~~~powershell
.\run.ps1 tools/round2_diagnostics.py compare --out runs/round2-review --r0 runs/round2-r0 --safety-run runs/<round2-safety> --e2-run runs/<round2-e2> --audit runs/<round2-proxy> --e3-run runs/<round2-e3>
~~~

## 第三轮

所有正式组继承第二轮冻结模型与道路参数。P0 和 P3 保留原两阶段与确定性控制。P1 和 P2 使用 10 秒上游预瞄、0.5 秒候选间隔和同一前缘、净距及首步安全条件。A2 准入第二辆实体匝道车，第二辆按真实前车跟驰。AB 消融保留真实后验更新，仅用窗口起点的后验替代续段的分支后验。

~~~powershell
.\run.ps1 -m pytest -q
.\run.ps1 -m merge_exp.cli verify-case
.\run.ps1 tools/round3_diagnostics.py replay --source-snapshot runs/round3-t0/source --scenario near_high --seed 20006 --out runs/round3-replay-20006
.\run.ps1 tools/round3_diagnostics.py summarize-t0 --out runs/round3-t0
.\run.ps1 -m merge_exp.cli run --config configs/round3_smoke.yaml --stage all --resume
.\run.ps1 -m merge_exp.cli run --config configs/round3_diagnosis.yaml --stage e3 --resume --run-id round3-t1-diagnosis
.\run.ps1 -m merge_exp.cli run --config configs/round3_dev.yaml --stage e3 --resume --run-id round3-t1-t2-dev
.\run.ps1 tools/round3_diagnostics.py audit-proxy --config configs/round3_main.yaml --out runs/round3-t3-replay
.\run.ps1 tools/round3_diagnostics.py posterior --audit runs/round3-t3 --config configs/round3_dev.yaml --out runs/round3-posterior-replay
.\run.ps1 -m merge_exp.cli run --config configs/round3_main.yaml --stage e3 --resume --run-id round3-t4-old
.\run.ps1 -m merge_exp.cli run --config configs/round3_admission.yaml --stage e3 --resume --run-id round3-t2-official
.\run.ps1 -m merge_exp.cli run --config configs/round3_confirm.yaml --stage e3 --resume --run-id round3-t4-confirm
.\run.ps1 tools/round3_diagnostics.py review --out runs/round3-review --old runs/round3-t0 --dev runs/round3-t1-t2-dev --main runs/round3-t4-old --admission runs/round3-t2-official --confirm runs/round3-t4-confirm --proxy runs/round3-t3 --posterior runs/round3-posterior
~~~

T0 的第二轮精确源码存放在 `runs/round3-t0/source/`，原运行文件始终只读。第三轮旧工况的主工况四策略重跑。其余五工况的 P0 和 P3 通过源码兼容回放、冻结设置及 SHA-256 检查后引用第二轮档案，第三轮清单保留每一份引用的哈希与来源。新种子确认和 A2 对照均执行仿真。归档的停车累计由原决策采样区间估计，其余按物理步累计。

- `head_blocking.csv` 和 `gap_failure.csv` 记录名义可行性变化、候选约束与实际队首停车。T0 的 `first_gap_loss.csv` 记录采样命中的首次连续失去可行证据。
- `safety_audit.csv`、`branch_audit.csv` 和 `branch_policies.csv` 保留车辆安全、观测更新与续策分化。反事实回放另输出 `paired_branch_states.csv`。
- `admission_effect.csv` 提供 2×2 主效应、交互及其他机制对照，`ramp_funnel.csv` 保留预约、入网、横移和过线拆分。
- `proxy_audit.csv` 区分原代理、IDM 链式预测、经校准判断和微观真值。冻结残差界先来自开发组，再由留出组判断放行、拒绝及弃权。


## 第四轮启动实验

E0 复用第二轮精确源码并复跑第三轮 P1/P3。E1 在第一轮冻结数据上用 3 个训练种子训练条件 CVAE，再用验证目标选择部署检查点。两组留出数据以同一动作先验、残差表示及一秒速度增量口径比较 GMM 与 CVAE。

~~~powershell
.\run.ps1 -m pytest -q
.\run.ps1 -m merge_exp.cli verify-case
.\run.ps1 tools/round3_diagnostics.py replay --source-snapshot runs/round3-t0/source --out runs/<new-round4-archive-replay>
.\run.ps1 tools/round3_diagnostics.py short-ramp --config configs/round3_main.yaml --out runs/<new-round4-short-ramp>
.\run.ps1 tools/round4_diagnostics.py --out runs/<new-round4-baseline> --workers 4
.\run.ps1 tools/round4_replay_candidates.py --diagnostics runs/<new-round4-baseline> --out runs/<new-round4-counterfactual> --workers 4
.\run.ps1 -m merge_exp.cli run --config configs/round4_e1.yaml --stage e1 --resume
~~~

离线时空搜索在可见内侧相邻车对上使用参考 IDM 固定轨迹筛查 K 窗口。微观回放从原策略到达同一快照后逐步送入候选前缀，再用当时的前后车和既有 MPC、安全守卫复核横移。本阶段记录实际得到横移证据的候选和回退原因。历史结束后的确认种子仍待冻结。E1 留出成绩、离线窗口和微观回放各自保留分母。

E1 的 “partial” 表示该运行使用 E1 专项配置。阶段成功状态、模型校验和、各留出数据哈希及报告在运行目录内。启动阶段综合记录见 [第四轮启动报告](runs/round4-start/report.md)。

### 第四轮闭环与确认

冒烟运行同时校验四个公式回放、冻结 E1 引用及 E2/E3 的实际闭环。开发组仅使用 `81001–81010` 和预留的单事件开发种子。代理校准和留出各先取六工况各 10 个独立快照。确认前用登记脚本核对代理选择和任务矩阵。

~~~powershell
.\run.ps1 -m merge_exp.cli run --config configs/round4_smoke.yaml --stage all --resume
.\run.ps1 -m merge_exp.cli run --config configs/round4_dev.yaml --stage all --resume
.\run.ps1 tools/round4_proxy_audit.py --config configs/round4_old.yaml --out runs/<new-round4-proxy>
.\run.ps1 tools/round4_same_state.py --config configs/round4_dev.yaml --baseline runs/round4-start/baseline/opportunity_snapshots.json --out runs/<new-round4-same-state>
.\run.ps1 tools/round4_register.py --proxy-audit runs/<new-round4-proxy> --development runs/<round4-dev-run> --out runs/<new-round4-registration>
.\run.ps1 -m merge_exp.cli run --config configs/round4_e2.yaml --stage e2 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round4_old.yaml --stage e3 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round4_confirm.yaml --stage e3 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round4_det.yaml --stage e3 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round4_extended.yaml --stage e3 --resume
~~~

确认主对照使用 M2-C-O 和 P3，并同时登记 M2-G-O 与 P3。M2-Det 追加组与主确认使用相同的窗和种子，持续到车另设 1,200 秒计数时长及前 10 个已登记种子。E2 的固定、在线与情境 Logit 对照通过不同实际执行路径共享同一候选与安全层。正式矩阵的时延与异常不会从分片中剔除。


## 第五轮

R5-0 重算第四轮正式分片并登记新种子。R5-1 在原短匝道样本上比较 L0、L1、L2，冻结分类和 200 ms 正式截止，同时单列关闭墙钟的对照。R5-2 在同一采样停车与横移检查上运行 D00、D10、D01、D11。D11F 是开发期的直接汇入备选对照。独立恢复数据用于预先登记的闸门。

~~~powershell
.\run.ps1 -m pytest -q
.\run.ps1 -m merge_exp.cli verify-case
.\run.ps1 tools/round5_baseline.py --out runs/<new-round5-baseline>
.\run.ps1 -m merge_exp.cli run --config configs/round5_stop.yaml --stage e2 --resume
.\run.ps1 -m merge_exp.cli run --config configs/round5_recovery_dev.yaml --stage e2 --resume
.\run.ps1 tools/round5_candidate_audit.py --config configs/round5_recovery_dev.yaml --out runs/<new-round5-candidate>
.\run.ps1 tools/round5_proxy_audit.py --config configs/round5_recovery_dev.yaml --out runs/<new-round5-proxy>
~~~

停车通过后，旧版本的 R5-1 源码按清单保存在 runs/round5-stop/source。恢复正式运行的登记和已用种子见 runs/round5-recovery-registration。道路和统计定义由各自运行的冻结配置记录。开放间隙筛选把可见边界外的车辆表示为保守边界状态，横移启动时重新复核。阶段闸门与独立复算见 runs/round5-review。

## 第六轮

第六轮沿用 A1 与采样停车，复算第五轮历史运行并在正式 D11 重建状态上诊断图搜索。B00、B01、B10、B11 分别关闭或启用候选走廊筛查与自然 K 直接备选。正式 80 个独立连续到车任务依赖对齐闸门。交互增量与最终确认依赖独立恢复闸门。

~~~powershell
.\run.ps1 tools/round6_audit.py --out runs/round6-diagnosis --workers 3
.\run.ps1 -m merge_exp.cli run --config configs/round6_smoke.yaml --stage all --resume --run-id round6-smoke-v3
.\run.ps1 -m merge_exp.cli run --config configs/round6_alignment.yaml --stage e2 --resume --run-id round6-alignment-development-v3
.\run.ps1 tools/round6_review.py --alignment
.\run.ps1 tools/round6_review.py --register
.\run.ps1 -m merge_exp.cli run --config configs/round6_recovery.yaml --stage e3 --resume --run-id round6-recovery
.\run.ps1 tools/round6_proxy.py --out runs/round6-proxy
.\run.ps1 tools/round6_review.py --out runs/round6-review
~~~

历史运行目录用于只读验证。第六轮预登记保存正式源码、输入哈希、80 项任务及每个配对的到车表哈希。队首重启与实际次车入网按车辆 ID 串联。结果和依赖判定见 [第六轮总报告](runs/round6-review/report.md)。

## 第七轮

R7-1 从同一 720 秒检查点分叉，保持主路与匝道的既有排队和控制状态，只改变新增预约流。R7-3 四臂持续注入至 1020 秒，正式计数窗仍为 [120,720)。C00 保留 B11，C10 启用提前接近，C01 启用主路扰动筛查，C11 启用两者。

~~~powershell
.\run.ps1 tools/round7_audit.py --out runs/round7-diagnosis
.\run.ps1 tools/round7_demand.py --out runs/round7-demand --workers 6
.\run.ps1 tools/round7_local.py
.\run.ps1 -m merge_exp.cli run --config configs/round7_smoke.yaml --stage all --resume --run-id round7-smoke
.\run.ps1 tools/round7_develop.py --out runs/round7-development --near 4 --low 2 --workers 2
.\run.ps1 tools/round7_develop.py --out runs/round7-development --sensitivity --workers 2
.\run.ps1 -m merge_exp.cli run --config configs/round7_development.yaml --stage e2 --resume --run-id round7-safety-final
.\run.ps1 tools/round7_mainline.py --out runs/round7-mainline --workers 4
.\run.ps1 tools/round7_cost_attribution.py
.\run.ps1 tools/round7_register.py
.\run.ps1 -m merge_exp.cli run --config configs/round7_recovery.yaml --stage e3 --resume --run-id round7-recovery
.\run.ps1 tools/round7_review.py --out runs/round7-review
~~~

复跑 R7-1 的原始批次时，使用其注册清单对应的源码。已完成分支分片在 `runs/round7-demand`。正式恢复之前固定控制配置、评审判据、源码与到车哈希。交互及最终联合确认受独立恢复闸门约束。交付见 [第七轮总报告](runs/round7-review/report.md)。

## 第八轮

第八轮在双路持续来车下复用完整物理和控制检查点。W00、W01 对应第七轮的基线与提前接近。W10 使用实车对窗口生成，W11 再加重新锚定和等待余量。主配置使用当前全路段占用，单列局部感知对照。

~~~powershell
.\run.ps1 tools/round8_audit.py --phase baseline --out runs/round8-window-audit
.\run.ps1 tools/round8_audit.py --phase capture --out runs/round8-window-audit --workers 6
.\run.ps1 tools/round8_audit.py --phase windows --out runs/round8-window-audit --workers 4
.\run.ps1 -m merge_exp.cli run --config configs/round8_smoke.yaml --stage all --resume --run-id round8-smoke
.\run.ps1 -m merge_exp.cli run --config configs/round8_development.yaml --stage e2 --resume --run-id round8-safety-final
.\run.ps1 tools/round8_pilot.py --out runs/round8-window-pilot --ending 480 --near 5 --low 2 --workers 4
.\run.ps1 tools/round8_witness.py
.\run.ps1 tools/round8_guard.py
.\run.ps1 tools/round8_register.py
.\run.ps1 -m merge_exp.cli run --config configs/round8_recovery.yaml --stage e3 --resume --run-id round8-recovery
.\run.ps1 tools/round8_equal_service.py --out runs/round8-equal-service --workers 6
.\run.ps1 tools/round8_review.py --out runs/round8-review
~~~

通过独立恢复闸门时，可以运行 `tools/round8_equal_continuous.py`、`tools/round8_interaction.py` 和 `tools/round8_confirm.py --register`。最后一个入口根据已通过的恢复臂生成 `configs/round8_confirm.yaml`，正式执行后用 `tools/round8_confirm.py` 复算联合判据。最终判定及运行证据见 [第八轮总报告](runs/round8-review/report.md)。
