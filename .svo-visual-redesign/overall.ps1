$ErrorActionPreference='Stop'
$dir=(Get-Item '.svo-visual-redesign').FullName
$helpers=(Get-Content -Raw -LiteralPath (Join-Path $dir 'redesign.ps1')).Split('$app=New-Object -ComObject PowerPoint.Application',[StringSplitOptions]::None)[0]
. ([scriptblock]::Create($helpers))
$darkTeal='2D6270';$deepTeal='224F5C';$amber='BF650F';$orange='C66515';$crimson='A52221';$violet='4D5792'
$rim='78A8B3';$wash='F5FAFA';$mist='F1F5FA';$paleGold='FFF8F0'
function CenterText($s,$x,$y,$w,$h,$value,$size,$color=$deep,$bold=$true) {
 $null=Txt $s $x $y $w $h $value $size $color $bold 2
}
function Dotted($s,$x,$y,$w,$h,$fill,$lineColor) {
 $q=Rect $s $x $y $w $h $fill $lineColor
 $q.Line.DashStyle=4;$q.Line.Weight=[single]1.15
 return $q
}
function VText($s,$x,$y,$w,$value,$color) {
 $i=0
 foreach($ch in $value.ToCharArray()){
  CenterText $s $x ($y+19*$i) $w 20 ([string]$ch) 14 $color
  $i++
 }
}
function P($cx,$cy,$radius,$angle){
 $theta=$angle * [Math]::PI / 180.0
 return @([single]($cx+$radius*[Math]::Cos($theta)),[single]($cy+$radius*[Math]::Sin($theta)))
}
function RingArrow($s,$cx,$cy,$a,$b,$ro,$ri,$fill,$name) {
 $pts=[System.Collections.Generic.List[object]]::new()
 # The shaft occupies the annulus. The tip projects to the midpoint radius.
 $neck=$b-19
 for($i=0;$i -le 30;$i++){$pts.Add((P $cx $cy $ro ($a+($neck-$a)*$i/30)))}
 $pts.Add((P $cx $cy ($ro+10) $neck))
 $pts.Add((P $cx $cy (($ro+$ri)/2) ($b+1)))
 $pts.Add((P $cx $cy ($ri-11) $neck))
 for($i=0;$i -le 30;$i++){$pts.Add((P $cx $cy $ri ($neck-($neck-$a)*$i/30)))}
 $pts.Add((P $cx $cy $ro $a))
 $p0=$pts[0]
 $f=$s.Shapes.BuildFreeform(0,[single]$p0[0],[single]$p0[1])
 foreach($pt in $pts|Select-Object -Skip 1){
  $null=$f.AddNodes(0,0,[single]$pt[0],[single]$pt[1])
 }
 $q=$f.ConvertToShape();$q.Name=$name
 $q.Fill.Solid();$q.Fill.ForeColor.RGB=(RGBHex $fill)
 $q.Line.ForeColor.RGB=(RGBHex 'FFFFFF');$q.Line.Weight=[single]2
}
function RotatedLabel($s,$x,$y,$w,$h,$rot,$value,$size) {
 $q=Txt $s $x $y $w $h $value $size $white $true 2
 $q.Rotation=[single]$rot
}
function SideCard($s,$x,$y,$w,$label,$detail,$tone,$fill) {
 $null=Rect $s $x $y $w 48 $fill $tone
 CenterText $s ($x+2) ($y+3) ($w-4) 22 $label 15.5 $tone
 CenterText $s ($x+3) ($y+26) ($w-6) 17 $detail 10.5 $deep $false
}
function Cylinder($s,$x,$y,$w,$label){
 $q=Rect $s $x $y $w 48 'EDF5F6' $darkTeal 13
 $q.Line.Weight=[single]1.2
 CenterText $s ($x+3) ($y+11) ($w-6) 29 $label 15.5 $crimson
}
$app=New-Object -ComObject PowerPoint.Application
$source=(Get-Item -LiteralPath 'output/高速公路匝道汇入控制_两模块闭环技术方案汇报_答辩图解版.pptx').FullName
$dest=Join-Path (Get-Item output).FullName '高速公路匝道汇入控制_两模块闭环技术方案汇报_环形总览版.pptx'
$borrow=$null
foreach($wn in $app.Presentations){if($wn.FullName -eq $source){$borrow=$wn;break}}
$opened=$false
if($null -eq $borrow){$borrow=$app.Presentations.Open($source,-1,0,0);$opened=$true}
$draft=Join-Path $dir ('overall-'+[guid]::NewGuid().ToString('N')+'.pptx')
$borrow.SaveCopyAs($draft,24)
if($opened){$borrow.Close()}
$p=$app.Presentations.Open($draft,0,0,0)
try {
 $s=$p.Slides.Item(3)
 foreach($h in $s.Shapes){
  if($h.HasTextFrame -eq -1 -and $h.TextFrame.HasText -eq -1){
   $range=$h.TextFrame2.TextRange
   if($range.Text -eq '两个研究模块如何分工？'){$range.Text='高速公路匝道汇入控制总体框架'}
   if($range.Text -like '模块一建立驾驶员响应模型*'){$range.Text='驾驶员响应建模为博弈控制提供预测模型；执行后获取新观测，逐车更新偏好。'}
  }
 }
 ClearBody $s

 # Goals and the two outer guide rails.
 $null=Rect $s 125 124 830 36 $darkTeal
 CenterText $s 132 124 816 36 '研究目标   守住主路通行与安全约束，提高合流后下游断面通过量' 20 $white
 $null=Line $s 125 142 58 142 $darkTeal 1.1 $false $true
 $null=Line $s 58 142 58 177 $darkTeal 1.1 $true $true
 $null=Line $s 955 142 1022 142 $darkTeal 1.1 $false $true
 $null=Line $s 1022 142 1022 177 $darkTeal 1.1 $true $true
 foreach($x in 189,540,895){$null=Rect $s ($x-11) 163 22 19 $darkTeal '' 36}
 $null=Dotted $s 41 183 34 270 $white $darkTeal
 $null=Dotted $s 1005 183 34 270 $white $darkTeal
 VText $s 41 217 34 '交通状态与历史数据' $crimson
 VText $s 1005 217 34 '安全与主路通行检验' $crimson

 # Module 1 / the two interfaces used by the cycle.
 $null=Rect $s 88 185 205 122 $white $darkTeal
 SideCard $s 95 192 191 'K／Y 响应策略' 'IDM 名义响应 + SVO／Logit' $violet $mist
 SideCard $s 95 250 191 '动作内轨迹分布' 'GMM 残差拟合 + GMR 条件预测' $violet $mist
 $null=Dotted $s 88 318 205 53 $wash $darkTeal
 CenterText $s 94 319 193 25 '提供两类模型接口' 14.8 $deepTeal
 CenterText $s 93 344 195 21 '动作概率与条件轨迹似然' 11.6 $crimson
 $null=Line $s 190 372 190 388 $darkTeal 1.4 $true $true
 $null=Rect $s 88 392 205 58 $paleRed $crimson 9
 CenterText $s 91 400 199 21 '主路驾驶员' 15 $deepTeal
 CenterText $s 91 422 199 21 '响应建模（模块一）' 15 $deepTeal

 # Main cycle / all three arrows are native PowerPoint vector shapes.
 $null=Rect $s 318 187 443 265 '' $darkTeal
 $cx=540;$cy=316;$ro=119;$ri=76
 RingArrow $s $cx $cy 154 274 $ro $ri $orange '闭环 1：实测更新偏好'
 RingArrow $s $cx $cy 274 394 $ro $ri $crimson '闭环 2：博弈选择间隙'
 RingArrow $s $cx $cy 34 154 $ro $ri $violet '闭环 3：规划与执行'
 $null=Rect $s 475 251 130 130 $darkTeal '' 9
 CenterText $s 481 268 118 21 '模块二' 13 'D6E8EF'
 CenterText $s 481 290 118 30 '匝道汇入' 21 $white
 CenterText $s 481 323 118 30 '博弈与控制' 19.5 $white
 RotatedLabel $s 396 237 124 23 309 '实测更新 SVO' 14.2
 RotatedLabel $s 570 242 113 23 58 '博弈选隙' 15.1
 RotatedLabel $s 486 403 109 23 0 '规划与执行' 15.2

 $null=Dotted $s 327 195 90 33 $paleGold $amber
 CenterText $s 328 195 88 33 '真实轨迹' 13 $amber
 $null=Dotted $s 661 195 91 33 $paleGold $amber
 CenterText $s 662 195 89 33 '候选推演' 13 $amber
 $null=Dotted $s 327 405 89 33 $mist $violet
 CenterText $s 328 405 87 33 '首步反馈' 13 $violet
 $null=Dotted $s 661 405 91 33 $mist $violet
 CenterText $s 662 405 89 33 '安全可行' 13 $violet
 $null=Line $s 296 339 315 339 $darkTeal 2.0 $true
 $null=Line $s 764 339 784 339 $darkTeal 2.0 $true

 # Right wing / trajectory output and traffic-system validation.
 $null=Rect $s 788 185 205 122 $white $darkTeal
 SideCard $s 795 192 191 '自车控制输出' '目标间隙、参考轨迹与首步指令' $deepTeal $wash
 SideCard $s 795 250 191 '主路交通影响' '沿 B → C → D 评估扰动传播' $deepTeal $wash
 $null=Dotted $s 788 318 205 53 $wash $darkTeal
 CenterText $s 794 319 193 25 '固定断面配对验证' 14.8 $deepTeal
 CenterText $s 793 344 195 21 '分来源通过数与同批车辆延误' 11.6 $crimson
 $null=Line $s 890 372 890 388 $darkTeal 1.4 $true $true
 $null=Rect $s 788 392 205 58 $paleRed $crimson 9
 CenterText $s 791 400 199 21 '检验主路通过数不降' 14.3 $deepTeal
 CenterText $s 791 422 199 21 '且同批主路延误不增' 14.3 $deepTeal

 # Bottom summary / preserve the figure's cylindrical outcomes.
 $null=Rect $s 50 480 980 69 'F1F7F7' $rim 9
 $null=Rect $s 526 453 28 19 $darkTeal '' 36
 Cylinder $s 104 484 170 '响应概率与轨迹'
 Cylinder $s 455 484 170 '安全汇入决策'
 Cylinder $s 805 484 170 '下游断面验证'
 $null=Line $s 282 515 447 515 $darkTeal 1.5 $true
 $null=Line $s 633 515 797 515 $darkTeal 1.5 $true
 CenterText $s 292 488 145 19 '更新后验、推演候选' 12 $crimson
 CenterText $s 643 488 144 19 '执行并评估影响' 12 $crimson
 CenterText $s 40 546 1000 17 '图 1   面向高速公路合流区的驾驶员响应建模与匝道汇入博弈控制' 10.3 $muted $false

 $p.SaveAs($dest,24)
 $s.Export((Join-Path $dir 'overall-preview.png'),'PNG',1400,788)
 $issues=@(foreach($h in $s.Shapes){
  if($h.Rotation -eq 0 -and $h.HasTextFrame -eq -1 -and $h.TextFrame.HasText -eq -1){
   $r=$h.TextFrame2.TextRange
   if($r.BoundWidth -gt $h.Width+3 -or $r.BoundHeight -gt $h.Height+4){
    "$($h.Name): $($r.Text) $([int]$r.BoundWidth)/$([int]$h.Width) $([int]$r.BoundHeight)/$([int]$h.Height)"
   }
  }
 })
 "Slide count $($p.Slides.Count), framework slide text box issues $($issues.Count)"
 $issues
 $dest
}finally{$p.Close()}

