$ErrorActionPreference='Stop'
$root=(Get-Location).Path
$dir=(Get-Item (Join-Path $root '.svo-visual-redesign')).FullName
$helpers=(Get-Content -Raw -LiteralPath (Join-Path $dir 'redesign.ps1')).Split('$app=New-Object -ComObject PowerPoint.Application',[StringSplitOptions]::None)[0]
. ([scriptblock]::Create($helpers))
function Section($s,$x,$y,$w,$h,$title,$color,$fill) {
 $null=Rect $s $x $y $w $h $fill $edge
 $null=Rect $s $x $y $w 29 $color
 $null=Txt $s ($x+10) $y ($w-20) 29 $title 15 $white $true 2
}
function Node($s,$x,$y,$w,$h,$label,$line1,$line2,$tone,$fill,$sz=15) {
 $null=Rect $s $x $y $w $h $fill $edge 5
 $null=Txt $s ($x+7) ($y+6) ($w-14) 22 $label $sz $tone $true 2
 if($line1){$null=Txt $s ($x+7) ($y+32) ($w-14) 18 $line1 12.3 $deep $false 2}
 if($line2){$null=Txt $s ($x+7) ($y+52) ($w-14) 18 $line2 12.3 $muted $false 2}
}
function Formula($s,$x,$y,$w,$h,$v,$tone=$navy,$fill=$white,$sz=17) {
 $null=Rect $s $x $y $w $h $fill $edge
 $null=Txt $s ($x+4) $y ($w-8) $h $v $sz $tone $true 2
}
function Foot($s,$tag,$msg) {
 $null=Rect $s 40 518 1000 35 $paleBlue
 $null=Rect $s 40 518 142 35 $navy
 $null=Txt $s 40 518 142 35 $tag 13.5 $white $true 2
 $null=Txt $s 196 518 831 35 $msg 13.5 $navy $true
}
function FlowArrow($s,$x1,$y1,$x2,$y2,$tone=$blue) {
 $null=Line $s $x1 $y1 $x2 $y2 $tone 2.2 $true
}
function NoteLine($s,$x,$y,$w,$text,$tone=$muted,$size=12.2) {
 $null=Txt $s $x $y $w 22 $text $size $tone $false 2
}

$app=New-Object -ComObject PowerPoint.Application
$source=(Get-Item 'output/高速公路匝道汇入控制_两模块闭环技术方案汇报_科研图版.pptx').FullName
$ref='C:/Users/tba/Desktop/科研/电动车/万人计划青年拔尖人才（蓝）.pptx'
$dest=Join-Path (Get-Item output).FullName '高速公路匝道汇入控制_两模块闭环技术方案汇报_答辩图解版.pptx'
$borrow=$null
foreach($wn in $app.Presentations){if($wn.FullName -eq $source){$borrow=$wn;break}}
$opened=$false
if($null -eq $borrow){$borrow=$app.Presentations.Open($source,-1,0,0);$opened=$true}
$draft=Join-Path $dir ('illustrated-'+[guid]::NewGuid().ToString('N')+'.pptx')
$borrow.SaveCopyAs($draft,24)
if($opened){$borrow.Close()}
$p=$app.Presentations.Open($draft,0,0,0)
try{
 $old=$p.Slides.Item(1)
 $imported=$p.Slides.InsertFromFile($ref,0,1,1)
 if($imported -ne 1){throw "Cover slide import returned $imported"}
 $old.Delete()
 $cover=$p.Slides.Item(1)
 $map=@{
   'TextBox 14'=@(("基于社会价值取向博弈的"+[char]13+"高速公路匝道汇入决策与控制"),54)
   'TextBox 19'=@('汇报人  陶柏安',19)
   'TextBox 20'=@('高速公路混合交通合流研究',18)
   'TextBox 21'=@('2026 年 12 月',16)
 }
 $bg=@($cover.Shapes | Where-Object Name -eq 'Picture 8')[0]
 $fx=$p.PageSetup.SlideWidth/$bg.Width
 $fy=$p.PageSetup.SlideHeight/$bg.Height
 $originX=$bg.Left
 $originY=$bg.Top
 foreach($q in $cover.Shapes){
  if([Math]::Abs($fx-1) -gt 0.005 -or [Math]::Abs($fy-1) -gt 0.005){
   $x=$q.Left;$y=$q.Top;$w=$q.Width;$h=$q.Height
   $q.LockAspectRatio=0
   $q.Width=[single]($w*$fx);$q.Height=[single]($h*$fy)
   $q.Left=[single](($x-$originX)*$fx);$q.Top=[single](($y-$originY)*$fy)
  }
  if($map.ContainsKey($q.Name)){
   $tf=$q.TextFrame2;$tf.AutoSize=0;$tf.WordWrap=0;$tf.VerticalAnchor=3
   $r=$tf.TextRange;$r.Text=$map[$q.Name][0]
   $r.Font.Size=[single]($map[$q.Name][1]);$r.ParagraphFormat.Alignment=2
   if($q.Name -eq 'TextBox 14'){
    $r.Font.NameFarEast='SimSun';$r.Font.Name='SimSun';$r.Font.Bold=-1
    $q.Left=[single]56;$q.Width=[single]968
   }
  }
 }
 if(@($cover.Shapes|Where-Object {$map.ContainsKey($_.Name)}).Count -ne 4){throw 'Cover layout text boxes missing'}
 $cover.Shapes.Item('TextBox 17').Delete()
 $band=$cover.Shapes.Item('Rectangle 9')
 if($band.Fill.Type -eq 1){$band.Fill.ForeColor.RGB=(RGBHex '064D95')}
 $intent=Txt $cover 190 42 700 46 '毕业设计技术方案汇报' 19 '202733' $true 2

 # Module 1 / separate the offline learning and online trajectory construction.
 $s=$p.Slides.Item(5);ClearBody $s
 Section $s 40 132 1000 170 '离线标定   从历史片段学习 K／Y 各自的轨迹波动' $blue $paleBlue
 Node $s 56 173 212 78 '① 建立名义响应' 'K：按实际前车做 IDM 跟驰' 'Y：附加有限舒适减速度' $blue $white
 Node $s 306 173 210 78 '② 提取加速度残差' '历史实测减去动作 b 的' '名义响应 aᵇ' $blue $white
 Node $s 555 173 210 78 '③ 拟合时序系数' '用最小二乘拟合整段 r' '一组 r 表示一条时序残差' $blue $white
 Node $s 806 173 218 78 '④ 训练分支 GMM' '按 K、Y 分组学习' '交通特征 x 与系数 r 的联合分布' $blue $white
 FlowArrow $s 274 212 302 212;FlowArrow $s 521 212 551 212;FlowArrow $s 770 212 802 212
 Formula $s 56 261 430 28 'aᴷ = aᴵᴰᴹ     aʸ = aᴵᴰᴹ − δa' $blue $white 16
 Formula $s 504 261 520 28 'Δa(h) = aₘₑₐₛ(h) − aᵇ(h) ≈ Φ(h)r' $blue $white 16
 Section $s 40 321 1000 176 '在线查询   给定当前交通条件，生成动作内轨迹与观测似然' $teal $paleTeal
 Node $s 56 362 280 76 '输入交通特征与动作' '按当前状态和可见接近信号构建 x' '查询给定动作 b 的 p(r | x, b)' $teal $white
 Node $s 400 362 280 76 '抽取整组系数并还原加速度' '每条预测轨迹抽取一组 r' '未来各预测步共享这组系数' $teal $white
 Node $s 744 362 280 76 '动力学积分得到轨迹' '由加速度积分得到速度与位置' '动作内分布用于计算观测似然' $teal $white
 FlowArrow $s 341 401 395 401 $teal;FlowArrow $s 685 401 739 401 $teal
 Formula $s 260 453 560 30 'a(h) = aᵇ(h) + Φ(h)r' $teal $white 17
 Foot $s '输出接口 A' '向模块二提供动作条件轨迹及 p(z | c, b)，供偏好推断与候选推演共用。'

 # Two costs converge into the SVO-weighted angle response.
 $s=$p.Slides.Item(6);ClearBody $s
 Section $s 40 132 1000 367 '由双方成本得到 K／Y 响应概率' $blue 'F7FAFE'
 Node $s 60 177 419 74 '后车 B 的自身成本 Cᴮ' '相对正常跟驰的累计速度损失与额外制动' 'Dᴮ、Aᴮ 分别衡量速度损失与制动惩罚' $blue $paleBlue 16
 Node $s 601 177 419 74 '匝道车 E 的汇入成本 Cᴱ' '最早安全完成汇入的时间 Tᴱ' 'I_miss 标记是否错失目标间隙' $teal $paleTeal 16
 Formula $s 61 258 418 30 'Cᴮ = w_d Dᴮ/D_ref + w_a Aᴮ/A_ref' $blue $white 15
 Formula $s 601 258 419 30 'Cᴱ = Tᴱ/T_ref + λ_miss I_miss' $teal $white 15
 $null=Line $s 268 288 268 305 $blue 1.8;FlowArrow $s 268 305 366 305 $blue
 $null=Line $s 810 288 810 305 $teal 1.8;FlowArrow $s 810 305 713 305 $teal
 Formula $s 368 297 342 35 'Jᴮ(b) = Cᴮ(b) cos θ + Cᴱ(b) sin θ' $navy $paleBlue 15.5
 FlowArrow $s 540 333 540 348 $blue
 Formula $s 63 351 429 39 'ΔJᴮ = Δᴮ cos θ − Gᴱ sin θ' $navy $white 16
 FlowArrow $s 502 371 568 371 $blue
 Formula $s 579 351 439 39 'P(Y | c, θ) = 1 / [1 + exp(βΔJᴮ)]' $teal $white 16
 NoteLine $s 62 400 430 'Δᴮ：B 让行多付出的成本；Gᴱ：E 节省的成本'
 NoteLine $s 578 400 440 '只有 K 可行时，令 P(K) = 1，P(Y) = 0'
 Formula $s 206 441 668 37 'θ* = arctan(Δᴮ/Gᴱ)    ·    Δᴮ、Gᴱ > 0 且 K/Y 皆可行' $red $paleRed 16
 Foot $s '输出接口 B' '给定可见情境 c 与假设角度 θ，返回 K／Y 概率，由模块二对逐车后验加权。'

 # Feasibility gates and the actual following chain.
 $s=$p.Slides.Item(8);ClearBody $s
 Section $s 40 132 1000 58 '候选接近动作 × 后车代表性轨迹   ·   先验证可行性，再比较收益' $navy $paleBlue
 NoteLine $s 56 163 965 '保留 K 正常跟驰、较早让行、较晚让行等代表轨迹，逐个核验后续动作。'
 Section $s 40 215 310 251 '门槛一   接近动作可达' $blue $paleBlue
 Section $s 385 215 310 251 '门槛二   全过程安全' $teal $paleTeal
 Section $s 730 215 310 251 '门槛三   主路通行保护' $red $paleRed
 FlowArrow $s 353 340 380 340;FlowArrow $s 698 340 725 340 $teal
 Node $s 55 256 280 76 '匝道还有多长？' '剩余加速车道 × 自车调速能力' '确定最晚可切入时刻' $blue $white
 Node $s 55 352 280 83 '候选有没有安全退路？' '核对 E 与前后车的时空占用' 'B 维持跟驰时仍可安全等待或改选' $blue $white
 Formula $s 400 265 280 39 'm前(h) = g前(h) − d前(h)' $teal $white 15
 Formula $s 400 319 280 39 'm后(h) = g后(h) − d后(h)' $teal $white 15
 NoteLine $s 394 373 294 '检查每一预测步的前后净距余量'
 NoteLine $s 394 402 294 '同时检查车身占用与所需制动'
 StepStrip $s 745 269 279 @('B','C','D','断面') $red $white 12
 NoteLine $s 736 302 298 '沿实际跟驰链推演主路扰动'
 Formula $s 745 339 279 38 'ΔNᴹ ≥ 0     E[ΔD̄ᴹ] ≤ 0' $red $white 16
 NoteLine $s 737 385 295 '可信分支通过数不降；同批预期延误不增' $muted 11.4
 NoteLine $s 737 417 295 '短窗口可延长推演或用局部扰动指标' $muted 11.4
 NoteLine $s 51 478 977 '安全检验分支均需保留安全后续。局部扰动按实际前车逐级传递至下游断面。' $navy 13
 Foot $s '可行后续集合' '通过约束的汇入、换隙或等待动作进入收益比较。'

 # A tree links the observation cases to the illustrative numerical values.
 $s=$p.Slides.Item(9);ClearBody $s
 Formula $s 40 132 1000 41 'V(u) = Σₒ P(o | u, πₜ) × maxᵥ∈F(u,o) R(u, v, o)' $navy $paleBlue 19
 NoteLine $s 40 181 1000 'o 为预计新观测，v 为观测后的动作，F 为可行后续。先求各分支最佳后续，再比较首阶段动作。' $muted 13
 Section $s 40 220 1000 252 '两阶段分支计算   ·   同一后验比较两种接近方式（虚拟算例）' $blue 'F7FAFE'
 $null=Txt $s 57 255 200 24 '第一阶段｜接近动作' 13 $blue $true 2
 $null=Txt $s 313 255 224 24 '潜在观测｜较强减速 z' 13 $red $true 2
 $null=Txt $s 567 255 224 24 '潜在观测｜其余情形' 13 $teal $true 2
 $null=Txt $s 853 255 169 24 '加权价值' 13 $blue $true 2
 foreach($y in 290,353) {
  $choose=($y -eq 290)
  $tag=if($choose){'u₁  匹配车速'}else{'u₂  继续观察'}
  $strong=if($choose){'51.5% × 0.70'}else{'38.2% × 0.40'}
  $other=if($choose){'48.5% × 0.15'}else{'61.8% × 0.22'}
  $value=if($choose){'0.433'}else{'0.289'}
  Formula $s 57 $y 200 47 $tag $blue $paleBlue 15
  Formula $s 313 $y 224 47 $strong $red $paleRed 17
  Formula $s 567 $y 224 47 $other $teal $paleTeal 17
  $vfill=if($choose){$paleTeal}else{$white}
  Formula $s 853 $y 169 47 $value $navy $vfill 19
  FlowArrow $s 263 ($y+24) 308 ($y+24)
  $null=Txt $s 540 ($y+5) 23 38 '+' 17 $blue $true 2
  FlowArrow $s 797 ($y+24) 848 ($y+24)
 }
 NoteLine $s 58 419 963 '示例中 z 表示 B 的平均加速度低于 −1.0 m/s²。P(z | u) = 0.20 P(K | u) + 0.80 P(Y | u)。' $muted 12.4
 NoteLine $s 51 479 977 '示例用标量收益演示。实际选隙先比较下游总通过量，再比较匝道等待和舒适性。' $navy 13
 Foot $s '首阶段选择' '算例选 u₁。在加速车道内由纵向 MPC 执行首步调速，再收集后车的新观测。'

 # Observable evidence, model likelihood and the Bayesian posterior.
 $s=$p.Slides.Item(10);ClearBody $s
 Section $s 40 132 695 366 '真实轨迹如何成为后车 SVO 的识别证据' $blue $paleBlue
 Section $s 759 132 281 366 '同一算例   约 2 s 后实测' $red $paleRed
 Node $s 53 180 195 75 '上一轮可见情境' '已执行动作与主路车况' '情境 c 对应真实 u₁' $blue $white
 Node $s 289 180 194 75 '本轮新增轨迹' '记录目标后车的' '位置、速度与加速度' $red $white
 Node $s 524 180 198 75 '两类解释并存' '正常跟驰 K' '有限让行 Y' $teal $white
 FlowArrow $s 252 217 284 217;FlowArrow $s 488 217 520 217 $red
 Formula $s 53 275 669 36 'p(z | c, θ) = Σᵦ P(b | c, θ) p(z | c, b, θ)' $blue $white 18
 Formula $s 53 323 669 31 'p(z | c, b, θ) = p(z | c, b)' $teal $white 16
 NoteLine $s 60 362 658 '给定情境和动作，动作内波动由对应 GMM 描述。角度通过动作概率进入观测似然。' $muted 11.6
 Formula $s 53 405 669 42 'wₜ₊₁,ₖ = wₜ,ₖ Lₖ / Σⱼ wₜ,ⱼ Lⱼ' $red $white 18
 NoteLine $s 62 457 651 'Lₖ 是这段新增轨迹在第 k 个角度下的似然。' $muted 12.7
 $heads=@('车辆','纵向位置','速度')
 for($i=0;$i -lt 3;$i++){
  $cx=772+$i*85
  $null=Rect $s $cx 182 83 24 $red
  $null=Txt $s $cx 182 83 24 $heads[$i] 11 $white $true 2
 }
 $rows=@(@('A','148 m','24 m/s'),@('B','112 m','22 m/s'),@('E','131 m','24 m/s'))
 for($i=0;$i -lt 3;$i++){
  for($j=0;$j -lt 3;$j++){
   $cx=772+$j*85;$cy=210+$i*30
   $null=Rect $s $cx $cy 83 28 $white $edge
   $null=Txt $s $cx $cy 83 28 $rows[$i][$j] 12 $deep ($i -eq 1) 2
  }
 }
 NoteLine $s 769 321 259 'B 平均加速度约 −1.5 m/s²' $red 13
 Formula $s 774 360 251 54 '22.5°  →  25.2°' $red $white 22
 NoteLine $s 766 431 264 '451 个角度网格点同时更新'
 NoteLine $s 766 456 264 '图中数字为更新前后的后验均值'
 Foot $s '真实观测回路' '按车辆 ID 保存完整后验分布，下一轮依据同一分布比较候选。'

 # Dual control streams and the shared safety decision.
 $s=$p.Slides.Item(12);ClearBody $s
 Section $s 40 132 1000 368 '由可行汇入决策生成同一时间轴上的纵横向轨迹' $navy 'F7FAFE'
 Node $s 367 168 346 77 '接收博弈决策' '目标间隙／允许时间窗' '参考位置与速度、周车代表性轨迹' $blue $white
 $null=Line $s 540 245 540 256 $blue 1.7
 $null=Line $s 296 256 783 256 $blue 1.7
 FlowArrow $s 296 256 296 275;FlowArrow $s 783 256 783 275 $teal
 Node $s 62 278 464 74 '纵向调速   ·   MPC' '状态为 s 位置、v 速度、a 加速度，输入为加加速度 j' '在车身占用、净距与动力学约束内跟踪参考' $blue $paleBlue
 Node $s 554 278 464 74 '横向换道   ·   五次曲线' '起点和终点各给定位置、速度、加速度' '匝道内接近阶段保持本车道' $teal $paleTeal
 Formula $s 62 359 464 44 'Jᴱ = Σₕ [wₛ(s − s_ref)² + wᵥ(v − v_ref)² + wₐ a² + wⱼ j²]' $blue $white 12.8
 Formula $s 554 359 464 44 'd(τ) = b₀ + b₁τ + b₂τ² + b₃τ³ + b₄τ⁴ + b₅τ⁵' $teal $white 15
 $null=Line $s 294 404 294 419 $blue 1.8
 $null=Line $s 784 404 784 419 $teal 1.8
 $null=Line $s 294 419 784 419 $blue 1.8
 FlowArrow $s 540 419 540 432
 Formula $s 319 434 442 44 '统一检查前后净距、车身占用与舒适性' $navy $paleBlue 15.3
 NoteLine $s 65 447 246 '可行 → 执行首步并采集新观测' $teal 11.3
 NoteLine $s 769 447 246 '不可行 → 退回候选筛选与求解' $red 11.3
 Foot $s '闭环反馈' '若规划改变后车可见的接近动作，重新推演并检查；真实执行后的观测进入下一周期。'

 $p.SaveAs($dest,24)
 foreach($s in $p.Slides){$s.Export((Join-Path $dir "illustrated-$($s.SlideIndex).png"),'PNG',1000,563)}
 $issues=@(foreach($s in $p.Slides){foreach($q in $s.Shapes){
  if($q.HasTextFrame -eq -1 -and $q.TextFrame.HasText -eq -1){
   $r=$q.TextFrame2.TextRange
   if($r.BoundWidth -gt $q.Width+3 -or $r.BoundHeight -gt $q.Height+5){
    "page $($s.SlideIndex): $($r.Text.Substring(0,[Math]::Min(55,$r.Text.Length))) width $([int]$r.BoundWidth)/$([int]$q.Width) height $([int]$r.BoundHeight)/$([int]$q.Height)"
   }
  }
 }})
 "Rendered $($p.Slides.Count) slides, text box issues $($issues.Count)"
 $issues
 $dest
}finally{$p.Close()}

