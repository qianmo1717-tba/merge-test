# 基于 SVO 的高速公路匝道汇入控制实验

运行 full-20261210T060450381152Z，状态 complete。
计数窗口为 120–720 s，延长随访 300 s，主检验工况为 near_high。
驾驶员响应、SVO 真值和到车均来自合成仿真。未做实测外部验证。仿真后端为本地 Python，Vissim 许可、接口与外部路网尚未验证。

## 完成情况

| 阶段 | 状态 | 成功 | 失败 | 未完成 | 耗时（s） |
| --- | --- | --- | --- | --- | --- |
| data | success | – | – | – | 9.0 |
| calibrate | success | – | – | – | 2.4 |
| e1 | success | – | – | – | 7.1 |
| e2 | success | 240 | 0 | 0 | 14.1 |
| e3 | success | 720 | 0 | 0 | 1760.7 |

开发与正式种子分离。输入、模型和分片校验值保存在 manifest.json。软件失败按任务记录，仿真冲突及控制拒绝记录为事件。

## E0 公式复算与闭环

14/14 项数值断言通过。

| 场景 | 回放验收 | 后验更新 | 匝道车过断面 | 碰撞 | 越界 |
| --- | --- | --- | --- | --- | --- |
| showcase | 通过 | 1 | 1 | 0 | 0 |
| front_brake | 通过 | 0 | 1 | 0 | 0 |
| no_yield | 通过 | 0 | 1 | 0 | 0 |
| short_ramp | 通过 | 0 | 1 | 0 | 0 |

![单事件时空回放](figures/e0_space_time.png)

![主路跟驰链响应](figures/e0_disturbance.png)

![后验演进](figures/e0_posterior.png)

## E1 响应预测与角度识别

训练、验证、同模型测试和独立生成器测试的有效片段数分别为 6000、1500、3000、3000。 K/Y 的 GMM 分量为 [4, 2]，β=8.470，固定 SVO 为 21.29°。

| 生成器 | 模型 | n | Brier | NLL | ADE（m） | FDE（m） | 轨迹覆盖率 | 角度 MAE（°） | 角度覆盖率 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| independent | continuous | 3000 | 0.174 | 0.493 | 0.405 | 1.082 | 0.955 | 11.548 | 0.947 |
| independent | fixed | 3000 | 0.175 | 0.498 | 0.405 | 1.082 | 0.954 | – | – |
| independent | logit | 3000 | 0.187 | 0.528 | 0.407 | 1.087 | 0.953 | – | – |
| same | continuous | 3000 | 0.152 | 0.446 | 0.411 | 1.090 | 0.946 | 11.329 | 0.957 |
| same | fixed | 3000 | 0.153 | 0.449 | 0.411 | 1.090 | 0.947 | – | – |
| same | logit | 3000 | 0.168 | 0.487 | 0.414 | 1.093 | 0.945 | – | – |

角度误差和覆盖率在每位驾驶员最后一次观测更新后计算。同一事件的比较方法共用条件轨迹模型。

![临界角与让行曲线](figures/e1_critical_angle.png)

![概率校准](figures/e1_calibration.png)

![四秒轨迹及预测区间](figures/e1_trajectory.png)

## E2 独立事件闭环

| 场景 | 策略 | 事件 | 完成 | 换隙 | 拒绝 | 汇入选择 | 安全处置 | 碰撞 | 越界 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| front_brake | single_stage | 30 | 30 | 2 | 0 | 30 | 236 | 0 | 0 |
| front_brake | two_stage | 30 | 30 | 1 | 0 | 30 | 236 | 0 | 0 |
| match_speed | single_stage | 30 | 30 | 6 | 2 | 32 | 189 | 0 | 0 |
| match_speed | two_stage | 30 | 30 | 6 | 2 | 32 | 189 | 0 | 0 |
| no_yield | single_stage | 30 | 30 | 5 | 0 | 30 | 212 | 0 | 0 |
| no_yield | two_stage | 30 | 30 | 5 | 0 | 30 | 212 | 0 | 0 |
| short_ramp | single_stage | 30 | 22 | 0 | 19 | 41 | 1765 | 0 | 9 |
| short_ramp | two_stage | 30 | 22 | 0 | 19 | 41 | 1765 | 0 | 9 |

e2_summary.csv 给出两阶段减单阶段的配对估计和区间。等待差使用两种策略均完成汇入的事件。

## E3 连续来车与主路保护

| 工况 | 策略 | 种子 | 总流率（辆/h） | 主路通过 | 匝道通过 | 主路删失 | 匝道相关碰撞 | 匝道越界 | MPC 不可行时首步 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| low_high | deterministic | 30 | 1065.0 | 151.5 | 26.0 | 0 | 0 | 0 | 156 |
| low_high | single_stage | 30 | 1056.4 | 151.4 | 24.6 | 0 | 0 | 0 | 27 |
| low_high | two_stage | 30 | 1056.4 | 151.4 | 24.7 | 0 | 0 | 0 | 33 |
| low_high | unprotected | 30 | 1058.2 | 151.4 | 25.0 | 0 | 0 | 0 | 26 |
| low_low | deterministic | 30 | 1055.0 | 147.9 | 27.9 | 0 | 0 | 0 | 106 |
| low_low | single_stage | 30 | 1039.6 | 147.9 | 25.3 | 0 | 0 | 1 | 39 |
| low_low | two_stage | 30 | 1042.2 | 148.2 | 25.5 | 0 | 0 | 0 | 59 |
| low_low | unprotected | 30 | 1039.2 | 148.1 | 25.1 | 0 | 0 | 0 | 23 |
| near_high | deterministic | 30 | 1473.6 | 243.7 | 1.9 | 0 | 0 | 0 | 10 |
| near_high | single_stage | 30 | 1473.0 | 243.7 | 1.8 | 0 | 0 | 0 | 8 |
| near_high | two_stage | 30 | 1472.8 | 243.7 | 1.7 | 0 | 0 | 0 | 8 |
| near_high | unprotected | 30 | 1472.6 | 243.7 | 1.7 | 0 | 0 | 0 | 5 |
| near_low | deterministic | 30 | 1456.6 | 240.9 | 1.9 | 0 | 0 | 0 | 3 |
| near_low | single_stage | 30 | 1456.2 | 240.8 | 1.9 | 0 | 0 | 0 | 0 |
| near_low | two_stage | 30 | 1456.2 | 240.8 | 1.9 | 0 | 0 | 0 | 0 |
| near_low | unprotected | 30 | 1455.4 | 240.8 | 1.7 | 0 | 0 | 0 | 9 |
| supply_high | deterministic | 30 | 1213.0 | 201.4 | 0.8 | 0 | 0 | 0 | 26 |
| supply_high | single_stage | 30 | 1213.8 | 201.6 | 0.7 | 0 | 0 | 0 | 0 |
| supply_high | two_stage | 30 | 1213.8 | 201.7 | 0.6 | 0 | 0 | 0 | 0 |
| supply_high | unprotected | 30 | 1213.6 | 201.5 | 0.7 | 0 | 0 | 0 | 4 |
| supply_low | deterministic | 30 | 1211.4 | 201.1 | 0.8 | 0 | 0 | 0 | 10 |
| supply_low | single_stage | 30 | 1212.6 | 201.4 | 0.7 | 0 | 0 | 0 | 0 |
| supply_low | two_stage | 30 | 1212.4 | 201.4 | 0.7 | 0 | 0 | 0 | 2 |
| supply_low | unprotected | 30 | 1212.4 | 201.3 | 0.8 | 0 | 0 | 0 | 9 |

主工况采用三项单侧 Bonferroni 区间，完整主路平均延误要求配对的同批车辆全部通过。删失时的受限随访结果和完成车辆诊断列于 paired_summary.csv。

| 主工况指标 | 有效配对 | 估计 | 单侧下界 | 单侧上界 |
| --- | --- | --- | --- | --- |
| delta_total_flow | 30 | -0.800 | -2.000 | 0.200 |
| delta_main_count | 30 | 0.033 | 0.000 | 0.133 |
| delta_main_delay | 30 | -0.008 | -0.023 | 0.009 |

主工况联合验收 **未达到或证据不足**。

高级策略记录的跨断面代理评估占比为 100.0%（116133/116133）。决策端以车距、预测到达时刻和连续服务车头时距估计 60 s 断面变化。事后流率与删失由微观仿真的固定断面记录计算。

![流率配对差值](figures/e3_throughput.png)

## 实现口径与局限

- 候选接近使用加速度目标作局部预测。横移开始后滚动求解 OSQP，并在 0.1 s 物理步检查实际车身占用。执行期安全违规和求解不可行均保留在记录中。
- 主路约束在断面代理上判断，尚缺逐候选 60 s 微观跟驰反事实。两阶段接近至少需要一个在样本中通过几何检查的汇入续策。
- 仿真采用离线运行。超时统计使用 200 ms 门槛，冻结配置中的 enforce_deadline 控制是否执行超时回退。
- 未入网、计数窗后通过和随访结束仍未通过的车辆均保留。合成结果适用于冻结的道路、需求和驾驶行为设置。

## 可复核文件

- frozen_config.yaml、requirements-lock.txt、manifest.json、fixtures.json。
- models/calibration.json、models/parameters.json、seed_metrics.csv、paired_summary.csv。
- events/vehicles.csv、events/crossings.csv、events/decision_events.jsonl、events/hazards.csv。
- shards/ 保存逐任务原始数据、到车和回放记录。
