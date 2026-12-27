$ErrorActionPreference='Stop'
$review=(Get-Item '.svo-visual-redesign').FullName
$helpers=(Get-Content -Raw (Join-Path $review 'redesign.ps1')).Split('$app=New-Object -ComObject PowerPoint.Application',[StringSplitOptions]::None)[0]
. ([scriptblock]::Create($helpers))
function Label($slide,$x,$y,$width,$height,$value,$size,$color=$deep,$bold=$false,$alignment=1){
 $null=Txt $slide $x $y $width $height $value $size $color $bold $alignment
}
function Block($slide,$x,$y,$width,$height,$color){
 $null=Rect $slide $x $y $width $height $color
}
function Rule($slide,$x,$y,$endX,$endY,$tone,$weight=1.0,$endArrow=$false,$dashed=$false){
 $null=Line $slide $x $y $endX $endY $tone ([double]$weight) $endArrow $dashed
}
function Vehicle($slide,$asset,$x,$y){
 $null=$slide.Shapes.AddPicture((Join-Path $review "vehicle-$asset.png"),0,-1,$x,$y,49,19)
}
function MergePath($slide,$x,$y,$width,$rise,$color){
 $f=$slide.Shapes.BuildFreeform(0,[single]$x,[single]$y)
 for($step=1;$step -le 18;$step++){
  $t=$step/18.0
  $px=[single]($x+$width*$t)
  $py=[single]($y-$rise*(3*$t*$t-2*$t*$t*$t))
  $null=$f.AddNodes(0,0,$px,$py)
 }
 $q=$f.ConvertToShape()
 $q.Fill.Visible=0
 $q.Line.ForeColor.RGB=(RGBHex $color)
 $q.Line.Weight=[single]2.2
 $q.Line.DashStyle=4
 $q.Line.EndArrowheadStyle=3
}
function Metric($slide,$x,$tone,$fill,$name,$math,$desc){
 Block $slide $x 385 320 87 $fill
 Block $slide $x 385 320 4 $tone
 Label $slide ($x+14) 395 290 19 $name 14 $tone $true
 Label $slide ($x+14) 423 126 37 $math 22 $tone $true
 Label $slide ($x+133) 423 177 37 $desc 11.5 $deep
}
$app=New-Object -ComObject PowerPoint.Application
$src=(Get-Item -LiteralPath 'output/高速公路匝道汇入控制方案汇报_接口精简版.pptx').FullName
$dest=Join-Path (Get-Item output).FullName '评价指标_下游断面通过量与主路延误_单页.pptx'
$deck=$app.Presentations.Open($src,-1,-1,0)
try{
 if($deck.Slides.Count -ne 16){throw 'Unexpected source slide count'}
 for($i=$deck.Slides.Count;$i -ge 1;$i--){if($i -ne 14){$deck.Slides.Item($i).Delete()}}
 $s=$deck.Slides.Item(1)
 for($i=$s.Shapes.Count;$i -ge 1;$i--){
  $shape=$s.Shapes.Item($i)
  if($shape.Top -ge 78 -and $shape.Top -lt 561){$shape.Delete()}
 }
 Label $s 40 87 990 30 '连续来车配对实验   ·   两组使用同一到车序列、下游供给与计数窗口' 16.5 $navy $true

 # Road diagram and measurement point share one background.
 Block $s 40 130 1000 211 'F1F6F9'
 Label $s 59 138 535 28 '合流结束后，在固定断面按车辆来源计数' 19 $navy $true
 Block $s 60 182 635 68 'DCE7EE'
 Rule $s 60 182 695 182 'A2B5C3' 1.3
 Rule $s 60 214 695 214 'A2B5C3' 1.1 $false $true
 Rule $s 60 250 695 250 'A2B5C3' 1.3
 Rule $s 60 298 426 298 'A2B5C3' 1.4
 Rule $s 426 298 532 250 'A2B5C3' 1.4
 Label $s 72 219 96 23 '主路来源' 12.7 $blue $true
 Label $s 72 265 96 23 '匝道来源' 12.7 $red $true
 Vehicle $s 3 185 225
 Vehicle $s 3 311 225
 Vehicle $s 3 557 188
 Vehicle $s 4 193 271
 MergePath $s 250 280 249 45 $red
 Rule $s 367 196 454 196 '647F96' 1.6 $true
 Label $s 365 167 98 17 '行驶方向' 10.6 $muted
 Rule $s 617 176 617 258 $red 2.5
 Label $s 552 259 130 22 '下游固定断面' 13.3 $red $true 2
 Label $s 61 309 630 21 '同一断面位于合流区末端与下一出入口之间，每辆车按唯一编号计一次。' 11.6 $muted
 Rule $s 716 151 716 319 'BECDD9' 1.0

 Label $s 738 143 282 26 '下游总通过量' 16.5 $navy $true
 Block $s 738 179 282 52 $navy
 Label $s 745 179 268 52 'Qᴰ = 3600(Nᴹ + Nᴿ) / T' 17.7 $white $true 2
 Label $s 739 241 280 20 'Nᴹ、Nᴿ 分别为主路、匝道来源车辆数' 11.8 $deep
 Label $s 739 265 282 20 'T 为计数窗口时长（秒），Qᴰ 单位为辆／小时' 10.9 $deep
 Label $s 739 293 280 20 '同批主路车按统一进出时刻计算延误' 11.8 $deep

 Label $s 40 350 220 22 '待验证的三项判据' 16 $navy $true
 Label $s 266 350 772 22 'Δ 表示所提方法相对于配对基线的变化' 11.8 $muted $false 3
 Metric $s 40 $blue 'EDF4FB' '断面收益' 'ΔQᴰ > 0' '下游总通过量提高'
 Metric $s 380 $teal 'EBF5F3' '主路通过数' 'ΔNᴹ ≥ 0' '主路来源车辆通过数不降'
 Metric $s 720 $red 'FAF1ED' '主路平均延误' 'ΔD̄ᴹ ≤ 0' '同批主路车辆平均延误不增'

 Block $s 40 494 1000 51 'F4F7FA'
 Block $s 40 494 142 51 'DFEAF4'
 Label $s 51 498 121 23 '虚拟算例' 14 $navy $true 2
 Label $s 51 521 121 17 '单车计算过程' 10.7 $muted $false 2
 $example=@(@('52.5%','首次接近前的让行预测'),@('25.2°','新观测后的 SVO 后验均值'),@('55.0%','重评汇入时的让行预测'))
 for($i=0;$i -lt $example.Count;$i++){
  $x=198+280*$i
  Label $s $x 499 67 38 $example[$i][0] 17.5 $blue $true
  Label $s ($x+72) 499 185 38 $example[$i][1] 10.9 $deep
  if($i -lt 2){Rule $s ($x+246) 519 ($x+266) 519 '87A4BA' 1.2 $true}
 }

 $deck.SaveAs($dest,24)
 $s.Export((Join-Path $review 'metrics-redesign.png'),'PNG',1200,675)
 $issues=@(foreach($sh in $s.Shapes){
   if($sh.HasTextFrame -eq -1 -and $sh.TextFrame.HasText -eq -1){
    $r=$sh.TextFrame2.TextRange
    if($r.BoundWidth -gt $sh.Width+2 -or $r.BoundHeight -gt $sh.Height+4){$r.Text}
   }
 })
 "Slides $($deck.Slides.Count), text box issues $($issues.Count)"
 $issues
}finally{$deck.Close()}

