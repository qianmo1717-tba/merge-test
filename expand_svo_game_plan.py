import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt


source, destination = map(Path, sys.argv[1:])
document = Document(source)
original = list(document.paragraphs)


def anchor(prefix):
    return next(item for item in original if item.text.startswith(prefix))


def insert(before, text, style='Normal', page=False):
    p = before.insert_paragraph_before(text, style)
    if page:
        p.paragraph_format.page_break_before = True
        p.paragraph_format.space_before = Pt(0)
    return p


def token(text):
    run = OxmlElement('m:r')
    value = OxmlElement('m:t')
    value.set(qn('xml:space'), 'preserve')
    value.text = text
    run.append(value)
    return run


def fraction(numerator, denominator):
    result = OxmlElement('m:f')
    for tag, value in [('m:num', numerator), ('m:den', denominator)]:
        part = OxmlElement(tag)
        part.append(token(value))
        result.append(part)
    return result


def equation(before, *terms):
    p = insert(before, '')
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(6)
    math = OxmlElement('m:oMath')
    math.extend(token(term) if isinstance(term, str) else term for term in terms)
    p._p.append(math)


def table(before, title, widths, rows):
    insert(before, title, 'Table caption')
    block = document.add_table(rows=0, cols=len(widths))
    block.style = 'Table Grid'
    block.autofit = False
    for column, width in zip(block.columns, widths):
        column.width = Cm(width)
    for index, row in enumerate(rows):
        entry = block.add_row()
        properties = entry._tr.get_or_add_trPr()
        properties.append(OxmlElement('w:cantSplit'))
        if index == 0:
            properties.append(OxmlElement('w:tblHeader'))
        for cell, width, value in zip(entry.cells, widths, row):
            cell.width = Cm(width)
            p = cell.paragraphs[0]
            p.style = 'Matrix body'
            p.add_run(value).bold = index == 0
            if index == 0:
                p.paragraph_format.keep_with_next = True
                shade = OxmlElement('w:shd')
                shade.set(qn('w:fill'), 'E7EFF7')
                cell._tc.get_or_add_tcPr().append(shade)
    before._p.addprevious(block._tbl)


role = anchor('场景与车辆角色')
insert(role, '计算顺序为离线标定与拟合，在线读取新观测和更新 SVO，枚举接近候选并推演后车响应，检查主路影响和汇入可行性，求解自车轨迹并执行首步。仿真评价用持续来车检验下游断面收益。')

gmm = anchor('三　GMM')
insert(gmm, '从车辆轨迹计算双方成本', 'Heading 2')
insert(gmm, '固定当前状态和 E 的一个候选接近动作 u，从同一初始状态分别滚动推演 K（正常跟驰）与 Y（有限主动让行）。前车走势、初始条件、比较窗口及归一化尺度保持一致。B 的预测只使用截至预测时点可感知的状态与 E 的接近信号。后车 C 的跟驰余量不足时，额外让行减速须通过安全筛选。')
equation(gmm, 'aᴷ(h) = aᴵᴰᴹ(xᴷₕ)，    aʸ(h) = aᴵᴰᴹ(xʸₕ) − δa(h)')
equation(gmm, 'vₕ₊₁ = vₕ + aₕΔt，    sₕ₊₁ = sₕ + vₕΔt + ½aₕ(Δt)²')
insert(gmm, 'h 为预测步，xᴷₕ 与 xʸₕ 是两个分支分别滚动得到的跟驰状态。额外让行减速 δa 从 E 的接近可感知、且制动可行时开始，按预设幅度、时长和加加速度限制变化。K 使用实际前车关系，E 进入后再根据实际占用更新。按该规则生成的各时刻加速度，就是分支 b 的名义序列 aᵇ。')
equation(gmm, 'Dᴮ(u,b) = ∑ₕ max(0, vᴷᴮ(h) − vᵇᴮ(h))Δt')
equation(gmm, 'Aᴮ(u,b) = ∑ₕ [max(0, aᴷᴮ(h) − aᵇᴮ(h))]²Δt')
equation(gmm, 'Cᴮ(u,b) = w_d ', fraction('Dᴮ(u,b)', 'D_ref'), ' + w_a ', fraction('Aᴮ(u,b)', 'A_ref'))
insert(gmm, 'Dᴮ 表示相对 K 的正向速度损失累计，量纲为米。若整个窗口内该分支都比 K 慢，它就是少走的距离。Aᴮ 是额外制动强度的平方累计，量纲为 m²/s³，较强的额外制动受到更大惩罚。参考尺度 D_ref、A_ref 具有相应的量纲，w_d、w_a 是权重。以正常跟驰为参考时，Cᴮ(u,K)=0，意指 K 的相对额外成本为零。')
equation(gmm, 'Cᴱ(u,b) = ', fraction('Tᴱ(u,b)', 'T_ref'), ' + λ_miss I_miss(u,b)')
insert(gmm, 'Tᴱ 是从当前时刻到目标间隙内最早可安全完成汇入的时间。沿预测轨迹搜索可行横移，联合检查自车纵向可达性、剩余车道长度和横移全过程的前后净距。窗内找不到可行时刻时，取等待时间为统一窗长，置 I_miss=1 并叠加 λ_miss；否则 I_miss=0。T_ref 用于归一化时间。这里的 E 成本是 B 根据可见条件对让行效果的估计。')
insert(gmm, '从综合成本推导让行概率', 'Heading 2', page=True)
equation(gmm, 'Jᴮ(b | u, θᴮ) = cos(θᴮ) Cᴮ(u,b) + sin(θᴮ) Cᴱ(u,b)')
equation(gmm, 'Δᴮ = Cᴮ(u,Y) − Cᴮ(u,K)，    Gᴱ = Cᴱ(u,K) − Cᴱ(u,Y)')
equation(gmm, 'Jᴮ(Y) − Jᴮ(K) = Δᴮ cos(θᴮ) − Gᴱ sin(θᴮ)')
insert(gmm, 'Δᴮ 是 B 让行增加的归一化成本，Gᴱ 是 E 因让行省下的归一化成本。0° 时 B 只计自身成本，45° 时对两项成本给出相同权重。模型为每个可行动作赋予 exp(−βJ) 权重，β>0 控制选择概率对成本差的敏感度。成本整体放大与增大 β 的效果相同，因此比较不同角度前先固定成本尺度，并用交互样本标定共用 β。')
equation(gmm, 'Pᴮ(Y | u,θᴮ) = ', fraction('exp(−βJᴮ(Y))', 'exp(−βJᴮ(Y)) + exp(−βJᴮ(K))'))
insert(gmm, '分子分母同除以 exp(−βJᴮ(Y))。分母中的 K 项变成 exp[β(Jᴮ(Y)−Jᴮ(K))]，得到二元响应的概率公式。')
equation(gmm, 'Pᴮ(Y | u,θᴮ) = ', fraction('1', '1 + exp[β(Jᴮ(Y) − Jᴮ(K))]'), '，    Pᴮ(K) = 1 − Pᴮ(Y)')
insert(gmm, '两种动作都可行时，成本差小于零对应 Y 的概率大于 50%，差等于零时各占 50%。只有 K 可行时，对可行集归一化，K 的概率为 1。若仿真实现中两种预设动作都不可行，该推演进入安全处置。')
table(gmm, '表 2　从轨迹推演到让行概率的示意算例', (4.9, 5.7, 5.65), [
    ('计算项', 'K 正常跟驰', 'Y 有限让行'),
    ('B 的速度序列（m/s）', '20，20，20，20', '19.5，19，19.5，20'),
    ('B 的代价计算', '相对额外成本为 0', 'Dᴮ=2 m，Aᴮ=0.5 m²/s³'),
    ('E 最早安全汇入时间', '4 s', '2 s'),
    ('归一化成本（Cᴮ，Cᴱ）', '（0，1.00）', '（0.20，0.50）'),
])
insert(gmm, '示意步长为 1 s。D_ref=10 m，A_ref=2.5 m²/s³，两个权重各为 0.5。T_ref=4 s，两个分支都能在窗口内完成汇入。由此 Δᴮ=0.20、Gᴱ=0.50。取 θᴮ=30° 时，成本差约为 −0.0768。示意取 β=5，得到 Pᴮ(Y)≈59.5%，Pᴮ(K)≈40.5%。')

online = anchor('在线由轨迹反推连续角度')
insert(online, '轨迹残差、基函数与系数的拟合', 'Heading 3')
equation(online, 'Δa(h) = a_meas(h) − aᵇ(h)，    Δa(h) ≈ ∑ⱼ φⱼ(h)rⱼ = Φ(h)r')
insert(online, 'a_meas 是实测或仿真的加速度。用它逐时刻减去同一动作的名义序列得到轨迹残差。正残差表示实际加速度高于参考值，例如实际为 −0.4、参考为 −0.6 时，虽然车辆在减速，但减速较轻，残差为 +0.2 m/s²。')
insert(online, 'φⱼ 是预先选定的基函数，Φ(h) 是这些函数在第 h 步的取值。选定采样时刻后，把每个时刻的 Φ(h) 叠成矩阵 Φ，每一行是一个时刻，每一列是一个基函数。r 是每条样本自己的系数向量，在同一采样窗口内共用一组 r。入门实现可以选 φ₀(t)=1、φ₁(t)=t，得到截距和斜率。有多个减速阶段时，可以用固定时间节点和阶数生成 B 样条基函数。')
equation(online, 'r̂ = arg minᵣ ‖Δa − Φr‖₂²')
insert(online, '最小二乘选择一组系数，使实际残差点与拟合曲线的平方误差之和最小。轨迹残差是实际加速度与名义加速度的差。拟合误差是轨迹残差与 Φr 的差。平方使正负误差都计入目标。')
table(online, '表 3　三点示意与直线拟合', (5.25, 3.67, 3.67, 3.66), [
    ('归一化时间 t', '0', '0.5', '1'),
    ('Y 名义加速度（m/s²）', '−0.2', '−0.6', '−0.4'),
    ('样本加速度（m/s²）', '0', '−0.4', '−0.7'),
    ('轨迹残差（m/s²）', '+0.2', '+0.2', '−0.3'),
    ('最小二乘拟合值', '0.283', '0.033', '−0.217'),
])
insert(online, 'Φ 的三行是 [1,0]、[1,0.5]、[1,1]。最小二乘得 r≈(0.283,−0.500)。')

online.paragraph_format.page_break_before = True
workflow = anchor('按实施顺序，这一块可以分成两条流程')
online = workflow
insert(online, '连续角度的网格权重与观测似然', 'Heading 3')
insert(online, '仿真中 B 的角度可从 0° 到 45° 连续抽取，例如 27.3°。初版在短时交互期间固定驾驶员角度，在线以 0°、5°、…、45° 等网格代表点近似其后验。对 10 个代表点可先各赋 0.1 的离散权重。网格间距是数值设置，辨识精度还取决于观测提供的信息。')
insert(online, '似然表示给定一个动作或角度后，已经看到的观测与该假设有多吻合。如果输入 z 是某个具体加速度读数，似然用概率密度。如果 z 描述“加速度落在一段区间”，则可用区间概率。GMM 从整段轨迹分布提取对应时刻或观测段的分布，并可叠加测量误差。')
equation(online, 'Lₖ = Pᴮ(K | c,θₖ)p(z | c,K) + Pᴮ(Y | c,θₖ)p(z | c,Y)')
equation(online, 'π_new(θₖ) = ', fraction('π_old(θₖ)Lₖ', '∑ₗ π_old(θₗ)Lₗ'))
insert(online, '先用某角度下的 K、Y 概率，对这段观测在两种动作下的似然加权。再把得到的角度似然 Lₖ 与旧权重相乘，最后用全部网格点的乘积之和归一化。下次观测以这组新权重为起点。')
table(online, '表 4　三个角度的权重更新示意', (3.25, 3.25, 3.25, 3.25, 3.25), [
    ('候选角度', '旧权重', '事件似然', '两项相乘', '新权重'),
    ('15°', '1/3', '0.20', '0.0667', '16.7%'),
    ('25°', '1/3', '0.40', '0.1333', '33.3%'),
    ('35°', '1/3', '0.60', '0.2000', '50.0%'),
])
insert(online, '假设 E 接近后看到 A 速度稳定、B 平缓减速并拉开间隙。在示意模型中，某个角度如果更容易选 Y，而这类轨迹又在 Y 下更常见，它的权重会上升。A 急刹或 B 只有 K 可行时，各角度的似然可能接近。连续读数若来自同一次减速，应考虑时间关联，例如用新短段的联合或条件似然，避免把同一次响应当成多次独立证据。')
insert(workflow, '离线训练与在线运行顺序', 'Heading 2', page=True)
workflow.style = 'Normal'
workflow.clear()
workflow.add_run('表 3 中直接连接首尾的平方误差为 0.0625，最小二乘约为 0.0417。离线由拟合得到 (x,b,r̂)。在线用高斯混合回归（GMR）查询 p(r|x,b)，每个分支抽一组 r，整段共享系数以保留各时刻的关联。')
start = original.index(anchor('离线训练'))
end = original.index(anchor('数据与检验'))
for p in original[start:end]:
    p.paragraph_format.space_after = Pt(4)
    if p.style.name == 'Normal (Web)' or not p.text.strip():
        p._p.getparent().remove(p._p)

execution = anchor('五　主路通行条件')
threshold_explanation = anchor('当 Y、K 都可行且')
equation(threshold_explanation, 'Δᴮ cos(θ*) = Gᴱ sin(θ*)  ⇒  tan(θ*) = ', fraction('Δᴮ', 'Gᴱ'))
insert(execution, '按同一后验比较候选并生成轨迹分支', 'Heading 2', page=True)
equation(execution, 'Pₜ(Y | u) = ∑ₖ πₜ(θₖ) Pᴮ(Y | u,θₖ)')
insert(execution, '同一周期评估同一辆 B 时，几个候选共享由现有真实观测估计的 SVO 后验 πₜ。现在接近与晚一点接近会给 B 带来不同的可见条件和成本，因此即使角度权重相同，K、Y 概率也可不同。若候选换到 B–C，直接交互的后车变为 C，调用 C 自己的后验。')
table(execution, '表 5　同一 B 的 SVO 后验在两个候选中的应用', (4.25, 4.0, 4.0, 4.0), [
    ('E 的候选动作', '较低角度选 Y', '较高角度选 Y', '总让行概率'),
    ('现在接近', '20%', '50%', '38%'),
    ('晚一点接近', '40%', '70%', '58%'),
])
insert(execution, '示意取较低角度权重 40%、较高角度权重 60%。例如现在接近的总让行概率为 0.4×20%+0.6×50%=38%。晚一点接近虽然可能使 B 更愿意让行，还要检查剩余车道是否足够、让出的间隙出现得是否及时。')
equation(execution, 'p(θₖ,b,j | u) = πₜ(θₖ) Pᴮ(b | u,θₖ) wⱼ(x(u),b)')
insert(execution, '分支生成顺序为角度网格点、K 或 Y 响应、动作内的 GMM 分量 j。对每个分量抽一整组 r，算出 aᵇ+Φr，再积分得到 B 的位置和速度。可用分层抽样或保留代表分支，按实际跟驰关系推演 C、D；必查的保守响应单独用于安全筛选。')
insert(execution, 'E 先枚举短时接近动作，再比较各候选在不同观测下能否安全进入、换隙或延后。用同一套风险和主路约束去筛选，保留至少一个安全后续动作。随后执行选定方案的首步。只有收到与已执行且 B 可见的动作对应的新观测，才更新 B 的 SVO 后验。推演轨迹用于评价候选。')
insert(execution, '第一阶段是匝道车短时接近，第二阶段的决策是 E 看见 B 的实际响应后再选择后续动作。B 在两阶段之间依据已经可见的状态作出响应。第四节的让行临界角解释 B 的成本排序，第五节的分支价值公式用于求解 E 该如何接近和选隙。')

# Keep numbering in the retained plan consistent with the inserted examples.
caption = anchor('表 2　研究假设')
for run in caption.runs:
    if '表 2' in run.text:
        run.text = run.text.replace('表 2', '表 6')

document.save(destination)
