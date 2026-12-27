from pathlib import Path
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.text import WD_ALIGN_PARAGRAPH

doc = Document()
section = doc.sections[0]
section.page_width, section.page_height = Inches(8.27), Inches(11.69)
section.top_margin, section.bottom_margin = Inches(0.75), Inches(0.69)
section.left_margin = section.right_margin = Inches(0.85)
section.header_distance = section.footer_distance = Inches(0.36)
doc.core_properties.title = '高速公路匝道汇入控制方案汇报讲稿'

for key, east, size in [('Normal','宋体',12),('Title','微软雅黑',19),('Subtitle','微软雅黑',10),('Heading 1','微软雅黑',14),('Heading 2','微软雅黑',12)]:
    style = doc.styles[key]
    style.font.name='Times New Roman' if key=='Normal' else 'Microsoft YaHei'
    style.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),east)
    style.font.size=Pt(size)
    style.font.color.rgb=RGBColor.from_string('182430' if key=='Normal' else '163C65')
    fmt=style.paragraph_format
    fmt.space_after=Pt(6)
    fmt.space_before=Pt(0 if key in ['Normal','Title','Subtitle'] else 10)
    fmt.line_spacing=1.22 if key=='Normal' else 1.12
    if key in ['Heading 1','Heading 2']:style.font.bold=True

for border in doc.styles['Title'].element.xpath('./w:pPr/w:pBdr/w:bottom'):
    border.set(qn('w:val'),'nil')
footer=section.footer.paragraphs[0]
footer.alignment=WD_ALIGN_PARAGRAPH.RIGHT
fr=footer.add_run('技术方案汇报讲稿  /  ')
fr.font.size=Pt(9)
fr.font.color.rgb=RGBColor.from_string('53687B')
field=OxmlElement('w:fldSimple')
field.set(qn('w:instr'),'PAGE')
footer._p.append(field)

doc.add_paragraph('高速公路匝道汇入控制方案汇报讲稿','Title')
doc.add_paragraph('陶柏安　　约 10–12 分钟　　页码对应 12 月 8 日上传的 16 页 PPT','Subtitle')

def slide(number, title, *paras, cue=None):
    doc.add_heading(f'第 {number:02d} 页　{title}',2)
    if cue:
        p=doc.add_paragraph()
        p.paragraph_format.keep_with_next=True
        p.paragraph_format.space_after=Pt(4)
        r=p.add_run('【'+cue+'】')
        r.font.color.rgb=RGBColor.from_string('4F6C86')
        r.font.size=Pt(10)
    for line in paras:doc.add_paragraph(line)

slide(1,'开场',
'各位老师好，我是陶柏安。我的毕业设计题目是《基于社会价值取向博弈的高速公路匝道汇入决策与控制》。我研究的是混合交通场景下的自动驾驶匝道车。它要根据主路后车的反应选择汇入间隙和时机，同时保护主路通行。')
slide(2,'研究场景与目标',
'图中 E 是自动驾驶匝道车。选 A 和 B 之间的间隙时，A 是目标前车，B 是直接交互的主路后车。如果 B 减速，扰动还可能沿跟驰关系传给 C 和 D。方案由 E 主动调速并选择间隙，主路车辆按照各自的驾驶策略自主响应。',
'所以，评价要看两个尺度。对单车，检查剩余加速车道和调速能力是否允许 E 到达目标间隙，横移时前后净距是否足够。对交通流，在合流结束后的固定断面比较总通过量、主路来源车通过数和同批主路车延误。我的目标是在守住安全和主路通行的前提下，提高下游总通过量。',cue='沿图指出 E、A–B 间隙和下游断面')
slide(3,'两个模块的分工',
'第一个模块建立主路驾驶员的响应模型。给定当前情境和社会价值取向，也就是 SVO 角度，它给出正常跟驰 K 和有限让行 Y 的发生概率。给定一种响应，它还会给出后车可能的轨迹，以及这类响应对实际观测的解释程度。',
'第二个模块用真实轨迹估计后车偏好，再用同一份后验比较不同接近动作。选定动作后，控制器生成轨迹并执行首步，然后把新观测带回下一轮。')
slide(4,'模块间的数据传递',
'请看这张图里的两条路径。执行前，我输入候选间隙和接近动作，调用模块一预测后车的跟驰和让行轨迹，并检查各分支还有哪些安全后续。执行后，我把真实收到的后车轨迹和刚才实际采取的动作对应起来，用它更新该车的 SVO。换到另一个间隙，如果直接交互的后车也变了，就读取新后车自己的后验。',cue='指向图中首步执行回到真实观测的箭头')

doc.add_page_break()
doc.add_heading('主路响应建模与候选筛选',1)
slide(5,'K／Y 名义响应与轨迹分布',
'先看后车怎样运动。正常跟驰 K 以 B 的真实前车为输入，用 IDM 生成名义轨迹。有限让行 Y 在同样的跟驰基础上叠加舒适范围内的额外减速。这样，前车刹车引起的正常减速，本身就能在 K 分支里得到解释。',
'实际驾驶还会有反应时延和制动幅度差异。我从历史实测加速度中减去对应动作的名义加速度，把整段残差压缩成一组时序系数，再按 K、Y 分别训练高斯混合模型。在线给定车况和动作，通过高斯混合回归抽取整组系数，重建加速度并积分得到轨迹。这个动作条件分布也用来给新观测计算似然。')
slide(6,'SVO 加权成本与让行概率',
'再看后车怎样选择。后车会考虑自己的速度损失和额外制动，也可能考虑匝道车的等待时间和错失间隙的代价。SVO 角度越大，模型赋予匝道车代价的相对权重越大。把两类成本按余弦和正弦加权，再把跟驰与让行的成本差交给 Logit，就得到让行概率。',
'两种动作都可行，并且让行会增加后车成本、节约匝道车成本时，两种成本正好相等的角度就是临界角。提前匹配车速可以降低后车额外制动的代价，因此有可能降低这个临界角。若让行不可行，直接把其概率设为零。')
slide(7,'不完全信息下的接近动作',
'在交互中，E 先选择一个后车能看到的接近动作，B 再根据自己的偏好和当时的可行动作作出响应。E 看不到 B 的真实角度，所以用当前的角度分布加权，得到每个接近候选的让行概率。比较同一辆 B 时，角度后验是共用的，变化的是 E 的动作以及它给双方带来的代价。',
'以这一页的虚拟算例为例，主动匹配车速和继续观察，对应的让行预测分别是百分之五十二点五和百分之三十点四。下一步还要看各自会产生多大的间隙，以及会对主路产生什么影响。')
slide(8,'可达性、安全与主路通行约束',
'我先用剩余车道、调速能力和最晚切入时刻做可达性粗筛，再对横移全过程逐步检查前后净距、车身占用和所需制动。对主路，我把 B 的轨迹作为 C 的前车输入，再沿跟驰关系推到 D，估计扰动传播和过断面时刻。',
'相对同一基线，我要求可信分支的主路来源车通过数不降，同批主路车的预期平均延误不增。对纳入安全检验的代表分支，也要逐一确认还有可行的后续动作。')

doc.add_page_break()
doc.add_heading('两阶段选隙与真实观测反馈',1)
slide(9,'观测分支与接近动作评价',
'E 决定怎么接近之前，要预先算清楚接近之后有哪些选择。对每一个候选接近动作，先预测可能看到的后车反应。每类预测观测对应一个分支，在分支内先检查汇入、换隙和等待，找出最优的可行后续，再用各分支的出现概率对收益加权。公式里先取最大值，再对分支求和，说的就是这个顺序。',
'方案可按轨迹对跟驰和让行的支持程度，把预测观测归成低、中、高证据。PPT 用“有无较强减速证据”的两分支算例演示加权。这个例子里，匹配车速的加权示意值更高，E 先在匝道里执行调速首步。实际比较先看预计下游总通过数，相同时再权衡等待和舒适性成本。')
slide(10,'实测轨迹与 SVO 后验更新',
'动作执行后，E 收到后车 B 的新增轨迹。B 在减速，可能是因为 A 先刹车，也可能是在主动让行。我用刚才实际执行的动作和当时车况，分别计算这段观测在 K、Y 两类响应下的似然。每一个 SVO 角度对 K、Y 的赋权不同，因此对同一段轨迹的解释程度也不同。旧权重乘上各自的似然，再统一归一化，就得到这辆车的新后验。',
'右侧是虚拟算例。观测后，角度均值从二十二点五度变成二十五点二度。下一轮选隙使用的是按后车编号保存的完整角度分布。',cue='先指两类响应的似然，再指右下角均值的变化')
slide(11,'观测证据与下一轮选隙',
'左图画的是机制示意。若新增速度曲线更符合有限让行轨迹，原先就更容易预测到 Y 的角度会获得更多相对权重。若 K 和 Y 对这段观测的解释程度接近，后验变化就小。拿到新后验和当前车距后，我会重新检查目标间隙。即使观测支持让行，也要等到净距、可达性和主路约束都满足，才执行汇入。')
slide(12,'由选隙结果生成可执行轨迹',
'博弈模块输出目标间隙、允许汇入时间窗和参考速度。接近阶段，E 在匝道内保持本车道，用纵向模型预测控制，也就是 MPC，调节车速。选定汇入后，纵向 MPC 跟踪参考位置和速度，横向用五次曲线连接两条车道。横移起点和终点分别给定位置、速度、加速度，合起来确定六个边界条件。')

doc.add_page_break()
doc.add_heading('执行判据与验证设计',1)
slide(13,'联合校验与首步执行',
'图里实线是本周期真正执行的首步，虚线是后续规划。纵向调速和横移轨迹放在同一个时间轴上，逐时刻检查车身占用、前后净距和动力学约束。可行时执行首步，然后根据新观测滚动重规划。若轨迹不可行，就回到候选筛选。若规划改变了 B 能看到的接近动作，也要重新预测 B 的响应。',cue='沿实线到虚线指一次即可')
slide(14,'下游断面通过量与主路延误',
'连续来车实验使用配对设计。所提方法和基线使用同一到车序列、下游供给和计数窗口，在合流结束后、下一个出入口前的固定断面计数。每辆车按来源计一次。主路和匝道来源通过数相加，再按窗口长度折算成小时通过量。主路延误按同一批车辆、统一的进出位置比较。',
'相对基线，我要检验三项判据。第一，下游总通过量提高。第二，主路来源通过数不降。第三，同批主路车的平均延误不增。底部三项数字是单车虚拟算例，用来串起接近前的预测、观测后的角度更新和重新评估。')
slide(15,'对照实验与结语',
'我计划做三组对照。第一，比较连续 SVO、固定 SVO 和同容量的无 SVO 模型，看跟驰与让行的概率是否更准确、预测轨迹是否能覆盖真实轨迹。第二，在相同预测器和约束下比较单阶段和两阶段，检验新观测能否提高汇入完成率、减少误判或等待。第三，比较完整方法、基线以及移除主路保护约束的对照，检验局部制动扰动是否会影响断面收益。各组按低需求、接近饱和和下游供给受限的工况报告配对差与置信区间。',
'我的汇报到这里。接下来我会先检验后车响应预测和偏好更新，再开展连续来车条件下的闭环验证。谢谢各位老师，欢迎批评指正。')
slide(16,'文献依据（备答）',
'SVO 的正弦和余弦加权参考 Schwarting 等，轨迹不确定性建模借鉴 Deng 等，车队扰动的建模参考 Li 等。我在这个汇入场景里把两类动作概率、轨迹似然、后验更新和主路通行约束连进同一个滚动决策过程。')

doc.add_heading('答辩前核对',2)
doc.add_paragraph('第 10 页贝叶斯公式分母应按 j 求和，写成 Σⱼ πₒₗ𝒹(θⱼ)Lⱼ。第 11 页页眉写的是间隙重评，正文仍是偏好更新，因此讲稿用这页完成从证据到重选间隙的过渡。第 14 页的 55.0%／60.0% 与第 7 页及现有算例版本的 52.5%／55.0% 口径不一致，讲稿只口述三个节点的含义。')

out=Path('output/高速公路匝道汇入控制方案_逐页汇报讲稿.docx')
doc.save(out)
print(out.resolve())

