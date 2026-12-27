$ErrorActionPreference='Stop'
$d=(Get-Item '.svo-visual-redesign').FullName
. ([scriptblock]::Create((Get-Content -Raw (Join-Path $d 'redesign.ps1')).Split('$app=New-Object -ComObject PowerPoint.Application',[StringSplitOptions]::None)[0]))
function T($s,$x,$y,$w,$h,$t,$sz,$c=$deep,$b=$false,$a=1){$null=Txt $s $x $y $w $h $t $sz $c $b $a}
function PanelFill($s,$x,$y,$w,$h,$c){$null=Rect $s $x $y $w $h $c}
function L($s,$x,$y,$xx,$yy,$c,$wt=1.5,$arr=$false,$ds=$false){$null=Line $s $x $y $xx $yy $c ([double]$wt) $arr $ds}
function curve($s,$x,$y,$w,$h,$mode,$c,$dash=$false){
 $f=$null
 for($i=0;$i -le 45;$i++){
  $t=$i/45.0
  $v=switch($mode){
   'K' {0.17*$t+0.04*[math]::Sin(2*[math]::PI*$t)}
   'Y' {0.08*$t+0.68*$t*$t}
   'Z' {0.08*$t+0.64*$t*$t+0.018*[math]::Sin(12*$t)}
   'D' {10*[math]::Pow($t,3)-15*[math]::Pow($t,4)+6*[math]::Pow($t,5)}
  }
  $px=[single]($x+$w*$t);$py=[single]($y+$h*$v)
  if($i -eq 0){$f=$s.Shapes.BuildFreeform(0,$px,$py)}else{$null=$f.AddNodes(0,0,$px,$py)}
 }
 $q=$f.ConvertToShape();$q.Fill.Visible=0;$q.Line.ForeColor.RGB=(RGBHex $c);$q.Line.Weight=[single]2.8
 if($dash){$q.Line.DashStyle=4}
}
function initPage($s,$num){
 for($i=$s.Shapes.Count;$i -ge 1;$i--){
  $q=$s.Shapes.Item($i)
  if($q.Top -ge 78 -and $q.Top -lt 559){$q.Delete()}
  elseif($q.Id -eq 6){$q.TextFrame2.TextRange.Text=$num}
 }
}
function car($s,$id,$x,$y,$w,$h){$null=$s.Shapes.AddPicture((Join-Path $d "vehicle-$id.png"),0,-1,$x,$y,$w,$h)}
$src=(Get-Item 'output/高速公路匝道汇入控制方案汇报_接口精简版.pptx').FullName
Add-Type -AssemblyName System.IO.Compression.FileSystem
$fs=[IO.File]::Open($src,'Open','Read','ReadWrite');$z=New-Object IO.Compression.ZipArchive($fs)
try{foreach($i in 3,4){[IO.Compression.ZipFileExtensions]::ExtractToFile($z.GetEntry("ppt/media/image$i.png"),(Join-Path $d "vehicle-$i.png"),$true)}}finally{$z.Dispose();$fs.Close()}
$app=New-Object -ComObject PowerPoint.Application
$p=$app.Presentations.Open($src,-1,-1,0)
try{
 for($n=$p.Slides.Count;$n -ge 1;$n--){if($n -notin 11,13){$p.Slides.Item($n).Delete()}}
 $s=$p.Slides.Item(1);initPage $s '11'
 T $s 41 85 1000 35 '同一段后车减速轨迹，在正常跟驰和主动让行两种解释下各有多大可能？' 20 $navy $true
 PanelFill $s 40 132 532 273 'F0F5F9'
 T $s 58 142 489 26 '后车速度随时间的变化' 16 $navy $true
 T $s 63 177 105 22 '速度 v' 11 $muted
 L $s 90 354 90 207 $muted 1.4 $true
 L $s 90 354 530 354 $muted 1.4 $true
 L $s 90 273 518 273 'CBD8E5' 1 $false $true
 curve $s 103 221 390 143 'K' $blue $true
 curve $s 103 221 390 143 'Y' $teal $true
 curve $s 103 221 390 143 'Z' $red
 T $s 442 355 99 19 '观测时间 t' 11 $muted $false 3
 L $s 62 385 86 385 $blue 2 $false $true
 T $s 92 373 120 24 'K  跟驰预测' 12 $deep
 L $s 215 385 239 385 $teal 2 $false $true
 T $s 245 373 120 24 'Y  让行预测' 12 $deep
 L $s 365 385 390 385 $red 2
 T $s 396 373 167 24 '新增观测 z（示意）' 12 $deep
 T $s 601 137 433 30 '从运动证据到逐车偏好' 19 $navy $true
 $rows=@(@('对齐情境','用上轮已执行的接近动作、主路前车状态解释 z。'),@('计算两种似然','用 K、Y 各自的轨迹分布评估同一段观测。'),@('逐角度加权','各角度对 K、Y 赋权不同，得到各自的观测似然 Lₖ。'))
 for($i=0;$i -lt 3;$i++){
  $y=179+$i*73;PanelFill $s 601 $y 5 48 (@($blue,$teal,$red)[$i])
  T $s 618 ($y-2) 409 24 $rows[$i][0] 15 $navy $true
  T $s 618 ($y+23) 416 22 $rows[$i][1] 12.2 $deep
 }
 PanelFill $s 40 423 1000 79 $navy
 T $s 59 429 478 20 '每个角度对实测轨迹的解释力' 12 'D2E6FA'
 T $s 59 452 497 38 'Lₖ = Σᵦ P(b | c, θₖ) p(z | c, b)' 20 $white $true
 L $s 557 437 557 487 '80A5C9' 1
 T $s 580 429 418 20 '先验 × 似然，再归一化' 12 'D2E6FA'
 T $s 580 452 445 38 'w′ₖ = wₖ Lₖ / Σⱼ wⱼ Lⱼ' 20 $white $true
 T $s 44 514 995 34 '按后车 ID 保存整条后验分布。若 K 与 Y 对观测的解释力接近，各角度的相对权重变化也小。' 15 $deep $true
 $s=$p.Slides.Item(2);initPage $s '13'
 T $s 41 84 1000 31 '决策输入' 15 $navy $true
 T $s 145 84 875 31 '目标间隙 A–B、允许汇入时间窗、参考位置与速度、前后车预测轨迹。' 16 $deep
 PanelFill $s 40 129 1000 182 'F0F4F6'
 L $s 61 153 1019 153 '9AABB6' 1.4
 L $s 61 218 1019 218 'A3AFB9' 1.3 $false $true
 L $s 61 281 748 281 '9AABB6' 1.4
 L $s 748 281 1019 221 '9AABB6' 1.4
 PanelFill $s 555 162 241 49 'D4EAE2'
 T $s 560 163 230 17 '目标间隙 A–B' 11 $teal $true 2
 car $s 3 438 177 59 23;car $s 3 870 177 59 23
 T $s 414 154 109 19 '主路后车 B' 11 $deep $true 2
 T $s 844 154 112 19 '目标前车 A' 11 $deep $true 2
 car $s 4 139 242 62 24
 T $s 98 224 141 18 '匝道自车 E' 11 $red $true 2
 L $s 202 253 259 253 $red 3 $true
 curve $s 260 253 417 -61 'D' $blue $true
 T $s 259 257 158 21 '执行当前控制步' 11 $red $true
 T $s 622 228 340 20 '虚线为后续规划轨迹，下一周期重新计算' 11 $blue
 T $s 62 287 928 17 '俯视示意    接近阶段沿加速车道调速；获准汇入后，纵向位置与横向位移在同一时间轴上规划。' 11 $muted
 L $s 535 332 535 461 'CCD8DE' 1.2
 T $s 43 326 456 27 '纵向 MPC   跟踪间隙与参考车速' 17 $navy $true
 T $s 43 359 479 21 '状态为位置 s、速度 v、加速度 a，控制量为加加速度 j。' 12.5 $deep
 T $s 43 383 476 20 '跟踪位置和速度，同时惩罚加速度与加加速度。' 12.5 $deep
 PanelFill $s 43 414 474 41 $paleBlue
 T $s 50 417 463 35 'J = Σₕ [wₛ(s − s_ref)² + wᵥ(v − v_ref)² + wₐa² + wⱼj²]' 13 $blue $true 2
 T $s 555 326 464 27 '横向五次曲线   平顺进入目标车道' 17 $teal $true
 T $s 555 359 477 21 '起终点各给定横向位置、速度、加速度，共六个边界条件。' 12.3 $deep
 T $s 555 383 474 20 '给定横移时长后求解曲线系数，与纵向轨迹合成。' 12.5 $deep
 PanelFill $s 555 414 484 41 $paleTeal
 T $s 562 417 470 35 'd(τ) = b₀ + b₁τ + b₂τ² + b₃τ³ + b₄τ⁴ + b₅τ⁵' 16 $teal $true 2
 PanelFill $s 40 474 1000 73 $navy
 T $s 55 485 153 47 '执行判据' 18 $white $true
 T $s 197 480 822 26 '全程校验车身占用、前后净距与动力学约束。通过后执行首步并采集新观测。' 14 $white $true
 T $s 197 512 825 22 '轨迹不可行时重选候选；若规划改变后车可见的接近动作，则重新预测后车响应。' 12 'DAEBFA'
 $dest=Join-Path (Get-Item output).FullName '第11与13页_偏好推断与轨迹控制.pptx'
 $p.SaveAs($dest,24)
 foreach($s in $p.Slides){
  $s.Export((Join-Path $d "pair-review-$($s.SlideIndex).png"),'PNG',1080,608)
  foreach($q in $s.Shapes){if($q.HasTextFrame -eq -1 -and $q.TextFrame.HasText -eq -1){$r=$q.TextFrame2.TextRange;if($r.BoundWidth -gt $q.Width+2 -or $r.BoundHeight -gt $q.Height+4){"fit $($r.Text)"}}}
 }
}finally{$p.Close()}



