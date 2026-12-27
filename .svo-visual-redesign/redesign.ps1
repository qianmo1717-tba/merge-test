$ErrorActionPreference='Stop'
function RGBHex($v) {
 $n=[Convert]::ToInt32($v.TrimStart('#'),16)
 return (($n -shr 16) -bor ($n -band 0xff00) -bor (($n -band 0xff) -shl 16))
}
$navy='0B3472';$blue='164C91';$teal='0E6370';$deep='112C46';$muted='45627C'
$red='9B422F';$paleBlue='EFF5FD';$paleTeal='EAF5F4';$paleRed='FBF0EC'
$white='FFFFFF';$edge='A8C0DC';$light='F7F9FC';$gray='D9E5F0'
function Rect($s,$x,$y,$w,$h,$f,$border='', $kind=1) {
 $q=$s.Shapes.AddShape($kind,$x,$y,$w,$h)
 if($f){$q.Fill.Solid();$q.Fill.ForeColor.RGB=(RGBHex $f)}else{$q.Fill.Visible=0}
 if($border){$q.Line.ForeColor.RGB=(RGBHex $border);$q.Line.Weight=0.8}else{$q.Line.Visible=0}
 return $q
}
function Txt($s,$x,$y,$w,$h,$t,$sz,$color=$deep,$bold=$false,$align=1) {
 $q=$s.Shapes.AddTextbox(1,$x,$y,$w,$h)
 $q.Line.Visible=0;$q.Fill.Visible=0
 $tf=$q.TextFrame2;$tf.MarginLeft=0;$tf.MarginRight=0;$tf.MarginTop=0;$tf.MarginBottom=0
 $tf.AutoSize=0;$tf.WordWrap=0;$tf.VerticalAnchor=3
 $r=$tf.TextRange;$r.Text=$t;$r.Font.Name='Microsoft YaHei';$r.Font.NameFarEast='Microsoft YaHei';$r.Font.Size=[single]$sz
 $r.Font.Bold=([int]$bold * -1);$r.Font.Fill.ForeColor.RGB=(RGBHex $color)
 $r.ParagraphFormat.Alignment=$align
 $q.Width=[single]$w;$q.Height=[single]$h;$q.Left=[single]$x;$q.Top=[single]$y
 return $q
}
function Line($s,$x,$y,$tx,$ty,$c,$weight=1.6,$arrow=$false,$dash=$false) {
 $q=$s.Shapes.AddLine($x,$y,$tx,$ty)
 $q.Line.ForeColor.RGB=(RGBHex $c);$q.Line.Weight=$weight
 if($arrow){$q.Line.EndArrowheadStyle=3}
 if($dash){$q.Line.DashStyle=4}
 return $q
}
function Banner($s,$x,$y,$w,$left,$right,$col) {
 $null=Rect $s $x $y $w 33 $col
 $null=Txt $s ($x+15) $y ($w-28) 33 $left 16 $white $true
 if($right){$null=Txt $s ($x+16) $y ($w-34) 33 $right 12 $white $false 3}
}
function Card($s,$x,$y,$w,$h,$id,$title,$l1,$l2,$tone,$fill) {
 $null=Rect $s $x $y $w $h $fill $edge
 $null=Rect $s $x $y 4 $h $tone
 $null=Rect $s ($x+13) ($y+12) 24 23 $tone
 $null=Txt $s ($x+13) ($y+12) 24 23 $id 12 $white $true 2
 $null=Txt $s ($x+46) ($y+10) ($w-52) 26 $title 17 $tone $true
 $null=Txt $s ($x+13) ($y+40) ($w-23) 21 $l1 12.4 $deep
 $null=Txt $s ($x+13) ($y+65) ($w-23) 20 $l2 12.4 $muted
}
function StepStrip($s,$x,$y,$w,$names,$tone,$fill,$sz=11.4) {
 $gap=18
 $cw=($w-($names.Count-1)*$gap)/$names.Count
 for($i=0;$i -lt $names.Count;$i++){
  $px=$x+$i*($cw+$gap)
  $null=Rect $s $px $y $cw 24 $fill $edge
  $null=Txt $s ($px+3) $y ($cw-6) 24 $names[$i] $sz $tone $true 2
  if($i -lt $names.Count-1){$null=Line $s ($px+$cw+3) ($y+12) ($px+$cw+$gap-4) ($y+12) $tone 1.2 $true}
 }
}
function ClearBody($s) {
 for($j=$s.Shapes.Count;$j -ge 1;$j--){
  $h=$s.Shapes.Item($j)
  if($h.Top -ge 124 -and $h.Top -lt 569){$h.Delete()}
 }
}
function FullHeader($s,$n) {
 $accent=$blue
 if($n -in 7..12){$accent=$teal}
 if($n -in 13..14){$accent=$red}
 $nav=@('场景与框架','驾驶员响应','博弈与控制','验证设计','文献依据')
 $focus=0
 if($n -in 5..6){$focus=1}elseif($n -in 7..12){$focus=2}elseif($n -in 13..14){$focus=3}elseif($n -eq 15){$focus=4}
 $null=Rect $s 0 0 1080 5 $navy
 $null=Rect $s 38 24 4 41 $accent
 $chapter=@('研究框架','模块一','模块二','验证设计','附录')
 $null=Rect $s 927 28 113 25 $accent
 $null=Txt $s 927 28 113 25 $chapter[$focus] 12 $white $true 2
 $null=Rect $s 40 564 1000 1 $gray
 for($i=0;$i -lt 5;$i++){
  $fx=480+98*$i
  if($i -eq $focus){$null=Rect $s $fx 575 88 18 $accent;$fc=$white}
  else{$null=Rect $s $fx 575 88 18 $paleBlue;$fc=$muted}
  $null=Txt $s $fx 575 88 18 $nav[$i] 9.5 $fc ($i -eq $focus) 2
 }
}
$app=New-Object -ComObject PowerPoint.Application
$dir=(Get-Item '.svo-visual-redesign').FullName
$source=(Get-Item -LiteralPath 'output/高速公路匝道汇入控制_两模块闭环技术方案汇报.pptx').FullName
$dest=Join-Path (Get-Item output).FullName '高速公路匝道汇入控制_两模块闭环技术方案汇报_科研图版.pptx'
$borrow=$null
foreach($wn in $app.Presentations){if($wn.FullName -eq $source){$borrow=$wn;break}}
if($null -eq $borrow){$borrow=$app.Presentations.Open($source,-1,0,0);$opened=$true}else{$opened=$false}
$draft=Join-Path $dir ('draft-'+[guid]::NewGuid().ToString('N')+'.pptx')
$borrow.SaveCopyAs($draft,24)
if($opened){$borrow.Close()}
$p=$app.Presentations.Open($draft,0,0,0)
try {
 foreach($s in $p.Slides){
  if($s.SlideIndex -eq 1){continue}
  foreach($q in $s.Shapes){
   if($q.Top -ge 17 -and $q.Top -lt 26 -and $q.HasTextFrame -eq -1 -and $q.TextFrame.HasText -eq -1){
    $q.Left=[single]51;$q.Width=[single]865
    $tr=$q.TextFrame2.TextRange
    $tr.Font.Size=[single][Math]::Min($tr.Font.Size,32)
   }
  }
  FullHeader $s $s.SlideIndex
 }
 $s=$p.Slides.Item(1)
 $null=Rect $s 0 0 1080 7 '2765A5'
 $null=Rect $s 70 284 940 2 '7AABDF'
 $null=Txt $s 70 315 650 21 '研究场景  /  匝道自车与主路目标后车' 12 $navy $true
 $null=Rect $s 740 495 128 29 $blue
 $null=Txt $s 740 495 128 29 '驾驶员响应建模' 12 $white $true 2
 $null=Rect $s 881 495 138 29 $teal
 $null=Txt $s 881 495 138 29 '汇入博弈与控制' 12 $white $true 2

 $s=$p.Slides.Item(3)
 ClearBody $s
 $null=Rect $s 40 138 481 329 'F8FAFD' $edge
 $null=Rect $s 560 138 480 329 'F8FCFC' $edge
 Banner $s 40 138 481 '模块一　主路驾驶员响应建模' '给定偏好' $blue
 Banner $s 560 138 480 '模块二　匝道汇入博弈与控制' '偏好未知' $teal
 Card $s 54 184 453 92 'A' '两类名义响应与 SVO 权衡' '实际前车 → IDM 跟驰 K 或有限让行 Y' '比较后车制动代价与匝道车节省的等待时间' $blue $paleBlue
 Card $s 54 289 453 92 'B' '两类动作内的轨迹波动' '历史轨迹 → 名义加速度残差 → 分支 GMM' '在线用 GMR 生成动作条件轨迹及观测似然' $blue $paleBlue
 Card $s 574 184 452 92 'A' '逐车偏好推断与两阶段博弈' '用后车新增实测轨迹更新 SVO 分布' '用同一后验比较候选，选择汇入、换隙或等待' $teal $paleTeal
 Card $s 574 289 452 92 'B' '轨迹规划与首步执行' '收到目标间隙、时间窗和参考速度后规划轨迹' '执行首步调速或横移，获取下一轮真实观测' $teal $paleTeal
 $null=Line $s 523 326 555 326 $blue 2.6 $true
 $null=Line $s 523 223 555 223 $blue 2.6 $true
 $null=Rect $s 54 401 453 50 $white $edge
 $null=Txt $s 64 403 433 20 '选 K／Y 的概率    P(b | c, θ)' 14 $blue $true 2
 $null=Txt $s 64 425 433 20 '给定动作的观测似然    p(z | c, b)' 14 $blue $true 2
 $null=Rect $s 574 401 452 50 $white $edge
 $null=Txt $s 582 403 435 20 '观测接口    按车辆 ID 存储偏好后验' 14 $teal $true 2
 $null=Txt $s 582 425 435 20 '控制接口    传递首步指令与可行性反馈' 14 $teal $true 2
 $null=Rect $s 40 499 1000 48 $navy
 $null=Txt $s 55 499 970 48 '模型接口为偏好推断与候选推演共用；执行后的真实轨迹进入下一周期。' 16 $white $true 2

 $s=$p.Slides.Item(4)
 ClearBody $s
 Banner $s 67 135 945 '本轮观测与预测' '实测更新信念，推演比较候选' $blue
 Card $s 67 183 274 94 '1' '读取新增实测' '已执行动作对应的情境 cₜ₋₁' '后车新增轨迹 zₜ' $red $paleRed
 Card $s 404 183 274 94 '2' '更新逐车 SVO' '调用两类动作的观测似然' '按车辆 ID 得到后验 πᵢ,ₜ' $red $paleRed
 Card $s 740 183 272 94 '3' '推演可达候选' '改变接近动作 u，复用同一后验' '预测 K／Y 与 B、C、D 轨迹' $blue $paleBlue
 $null=Line $s 346 230 399 230 $red 2.4 $true
 $null=Line $s 683 230 735 230 $blue 2.4 $true
 $null=Line $s 876 278 876 342 $blue 2.4 $true
 $null=Txt $s 750 289 110 33 '概率与轨迹' 11 $blue $true 3
 Card $s 740 345 272 94 '4' '求两阶段博弈' '在观测分支内选可行后续' '守住安全与主路约束再评分' $teal $paleTeal
 Card $s 404 345 274 94 '5' '规划并执行首步' '纵向 MPC 与横向轨迹校验' '不可行则回到候选筛选' $teal $paleTeal
 Card $s 67 345 274 94 '6' '获取真实反馈' '记录实际执行的动作和车况' '读取本轮执行后后车的反应' $red $paleRed
 $null=Line $s 735 392 684 392 $teal 2.4 $true
 $null=Line $s 399 392 347 392 $teal 2.4 $true
 $null=Line $s 66 402 49 402 $red 1.7 $false $true
 $null=Line $s 49 402 49 242 $red 1.7 $false $true
 $null=Line $s 49 242 64 242 $red 1.7 $true $true
 $null=Txt $s 73 456 944 27 '首次接触该车时使用先验；换隙导致目标变化时，按新后车 ID 取其已有后验或初始化。' 14 $muted $false 2
 $null=Rect $s 67 499 945 48 $navy
 $null=Txt $s 77 499 923 48 '只有已执行动作之后的新增实测会写入后验。预测分支只参与候选价值计算。' 16 $white $true 2

 $s=$p.Slides.Item(5)
 StepStrip $s 62 479 446 @('历史实测','去掉名义加速度','GMM 学习残差系数') $blue $paleBlue
 StepStrip $s 572 479 444 @('GMR 条件查询','抽样并积分','输出候选轨迹') $teal $paleTeal
 $s=$p.Slides.Item(6)
 StepStrip $s 63 472 954 @('情境 c 与可行集','SVO 成本差 ΔJ','Logit 选择概率','K／Y 概率接口') $blue $paleBlue 12
 $s=$p.Slides.Item(8)
 StepStrip $s 578 460 431 @('后车 B','跟驰车 C','跟驰车 D','下游断面') $teal $paleTeal 11
 $s=$p.Slides.Item(10)
 StepStrip $s 60 467 951 @('实测新轨迹 z','K／Y 似然加权','逐角度归一化','存回车辆 ID') $red $paleRed 12
 $s=$p.Slides.Item(12)
 StepStrip $s 63 469 954 @('目标间隙与时窗','纵向调速／横向曲线','全过程安全校验','执行首步并测量') $teal $paleTeal 12
 $s=$p.Slides.Item(13)
 StepStrip $s 57 463 961 @('配对到车','固定断面计数','分主路／匝道来源','检查主路延误') $red $paleRed 12
 $s=$p.Slides.Item(14)
 StepStrip $s 60 464 956 @('偏好预测质量','观测后的决策收益','扰动对断面流率的影响') $red $paleRed 12

 $p.SaveAs($dest,24)
 foreach($s in $p.Slides){$s.Export((Join-Path $dir "final-$($s.SlideIndex).png"),'PNG',1000,563)}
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
