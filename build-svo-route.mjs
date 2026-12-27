import fs from 'node:fs/promises';import {pathToFileURL} from 'node:url';const [runtime,build,output]=process.argv.slice(2);const {Presentation,PresentationFile}=await import(pathToFileURL(runtime).href);const deck=Presentation.create({slideSize:{width:1440,height:900}});const slide=deck.slides.add();
slide.background.fill = '#FFFFFF';
const C={ink:'#24313A', border:'#36414A', gray:'#657489', sage:'#627453', terra:'#A66054',
  grayLight:'#EDF1F5', greenLight:'#EDF2E9', roseLight:'#FAEFEB', white:'#FFFFFF',
  red:'#AA5549', blue:'#45647A', gold:'#956D34', goldLight:'#F6EEDC', muted:'#516069', road:'#F0F2F3'};
function shape(name,x,y,w,h,fill='none',stroke='none',width=0,geometry='rect'){
  return slide.shapes.add({name,geometry,position:{left:x,top:y,width:w,height:h},
    fill,line:{fill:stroke,width,style:'solid'}});
}
function label(value,x,y,w,h,{size=19,bold=false,color=C.ink,align='center',name=value}={}){
  const el=shape(name,x,y,w,h,'none','none',0,'textbox');
  el.text=value;
  el.text.style={typeface:'Microsoft YaHei',fontSize:size,bold,color,alignment:align,
    verticalAlignment:'middle',wrap:'none',insets:0};
  return el;
}
function box(value,x,y,w,h,{fill=C.white,stroke=C.border,color=C.ink,size=18,bold=false}={}){
  shape(value+' 框',x,y,w,h,fill,stroke,1);
  label(value,x+4,y,w-8,h,{size,bold,color});
}
function path(name,x,y,w,h,commands,{stroke=C.border,fill='none',width=2}={}){
  slide.shapes.add({name,geometry:'custom',position:{left:x,top:y,width:w,height:h},fill,
    line:{fill:stroke,width,style:'solid'},customPaths:[{width:w,height:h,commands}]});
}
const M=(x,y)=>({moveTo:{x,y}});
const L=(x,y)=>({lineTo:{x,y}});
const B=(x1,y1,x2,y2,x,y)=>({cubicBezTo:{x1,y1,x2,y2,x,y}});
function rule(name,x,y,w,h=1,fill=C.border){shape(name,x,y,w,h,fill);}
function arrow(x,y,w,h,fill=C.sage,dir='right',name='流程箭头'){
  shape(name,x,y,w,h,fill,'none',0,dir==='down'?'downArrow':dir==='left'?'leftArrow':'rightArrow');
}
function dash(name,x,y,w,color=C.muted){
  const cmds=[];
  for(let i=0;i<w;i+=17)cmds.push(M(i,1),L(Math.min(i+10,w),1));
  path(name,x,y,w,2,cmds,{stroke:color,width:1.25});
}
const mainCar=await fs.readFile(build+'/main.png'), rampCar=await fs.readFile(build+'/ramp.png');
function car(name,x,y){
 const isE=name==='E';
 slide.images.add({name:'车辆 '+name,blob:isE?rampCar:mainCar,contentType:'image/png',position:{left:x-2,top:y-2,width:56,height:25},fit:'contain'});
 label(name,x+12,isE?y+22:y-28,26,21,{size:16,bold:true,color:isE?C.red:C.blue});
}
function road(name,x,y,w,{detector=false}={}){
  shape(name+' 主路',x,y,w,66,C.road);
  rule(name+' 主路上边线',x,y,w,1.4);
  rule(name+' 主路下边线',x,y+65,w,1.4);
  dash(name+' 主路车道线',x,y+32,w);
  const rampW=Math.round(w*.65);
  path(name+' 匝道路面',x,y+65,rampW,61,[
    M(0,27),L(rampW*.42,27),B(rampW*.65,27,rampW*.80,7,rampW,0),
    B(rampW*.83,25,rampW*.66,58,rampW*.42,58),L(0,58),{close:{}}],
    {stroke:C.muted,fill:'#F5F0E7',width:1.2});
  if(detector){
    const sx=x+w-50;
    path('下游固定断面',sx,y-4,3,77,[M(1,0),L(1,77)],{stroke:C.red,width:3});
    label('下游断面',sx-46,y+70,94,24,{size:16,bold:true,color:C.red});
  }
}
function header(value,x,y,w,h,fill){
  shape(value+' 色带',x,y,w,h,fill,C.border,1.3);
  label(value,x+10,y,w-20,h,{size:25,bold:true,color:C.white});
}


label('基于社会价值取向博弈的高速公路匝道汇入控制',28,8,1384,62,{size:38,bold:true});
shape('对象与博弈面板',26,80,1388,468,C.white,C.border,1.5);
rule('面板边界',635,80,1.3,468);
header('一　主路后车的偏好与响应',26,80,609,51,C.gray);
header('二　不完全信息下的两阶段汇入博弈',635,80,779,51,C.sage);
label('主路后车 B 观察匝道车 E 的接近动作',45,142,566,35,{size:21,bold:true});
road('目标间隙',61,194,328);
car('C',72,232);car('B',161,232);car('A',316,232);car('E',94,290,'#CE7163');
label('目标间隙',211,228,103,28,{size:17,bold:true,color:C.blue});
path('接近动作',148,252,96,50,[M(0,49),B(48,49,48,2,94,1)],{stroke:C.red,width:2.5});
arrow(233,246,15,12,C.red);
box('K　正常跟驰',412,197,201,42,{fill:C.grayLight,bold:true});
box('Y　舒适减速让行',412,252,201,42,{fill:C.greenLight,bold:true});
label('A 为目标间隙前车，B 为后车，C 跟随 B',45,332,566,25,{size:17,color:C.muted});
rule('偏好模型分隔',48,361,562,1,'#C5CBCF');
label('SVO 加权成本　Jᵢ(b) = Cᵢ(b) cos θᵢ + Cᴱ(b) sin θᵢ',40,368,580,36,{size:21,bold:true});
label('θᵢ ∈ [0°, 45°]；Cᵢ 为后车成本，Cᴱ 为匝道车成本',40,405,580,28,{size:17,color:C.muted});
label('按响应 b 拟合 GMM，得到新观测 z 的似然 p(z | b, c)',39,444,582,27,{size:19});
label('πₜ(θ) ∝ πₜ₋₁(θ) ∑ P(b | c, θ) p(z | b, c)',39,478,582,33,{size:22,bold:true,color:C.blue});
label('πₜ 表示观测后的偏好分布，c 含交通状态与可见接近动作',37,512,586,25,{size:16,color:C.muted});
label('先筛选可达间隙，再比较后车对不同接近动作的响应',653,143,738,35,{size:21,bold:true});
box('E 调速接近或等待',661,198,213,53,{fill:C.greenLight,bold:true});
arrow(879,215,27,18,C.sage);
box('B 以一定概率选 K / Y',912,198,240,53,{fill:C.greenLight,bold:true});
arrow(1156,215,26,18,C.sage);
box('E 观测后再决策',1188,198,202,53,{fill:C.greenLight,bold:true});
label('剩余车道与调速能力',653,261,231,29,{size:17,color:C.muted});
label('按可行动作的成本计算',907,261,249,29,{size:17,color:C.muted});
label('汇入、换隙或等待',1180,261,219,29,{size:17,color:C.muted});
rule('博弈关系分隔',661,308,727,1,'#C5CBCF');
label('后车响应概率',659,329,172,35,{size:21,bold:true,color:C.sage,align:'left'});
label('P(b | c, θ) ∝ exp[−β Jᵢ(b)]',839,327,540,39,{size:25,bold:true});
label('只对可行响应 K、Y 归一化，β 控制后车对成本差的敏感度',659,372,730,26,{size:18,color:C.muted});
rule('二阶段决策分隔',661,415,727,1,'#D9DEDA');
label('自车两阶段决策',659,432,184,35,{size:21,bold:true,color:C.sage,align:'left'});
label('V(u) = ∑ₒ P(o | u, πₜ) maxᵥ R(u, v, o)',840,431,548,39,{size:23,bold:true});
label('u 为接近动作，o 为新观测，v 为观测后的可行选择，R 为收益',655,478,742,28,{size:18,color:C.muted});
label('比较各可行接近动作的期望收益 V(u)，选择收益最高者',652,509,748,26,{size:19,bold:true});
shape('控制面板',26,563,1388,285,C.white,C.border,1.5);
header('三　自车轨迹控制与下游断面评价',26,563,1388,49,C.terra);
box('纵向 MPC',45,646,170,39,{fill:C.roseLight,bold:true});
box('横向五次多项式',45,700,170,39,{fill:C.roseLight,bold:true});
label('状态 (s, v, a)，控制量 j',224,646,210,39,{size:18});
label('横移 d(t) = ∑ₖ₌₀⁵ cₖ tᵏ',224,700,210,39,{size:18});
arrow(445,678,35,22,C.terra);
box('联合检查',490,657,135,60,{fill:C.roseLight,bold:true});
label('车身占用、净距、制动与舒适性',45,766,580,39,{size:20,bold:true,color:C.terra});
rule('评价分隔',650,624,1,200,'#CDD2D5');
road('执行与检测',681,647,376,{detector:true});car('C',694,683);car('B',783,683);car('A',934,683);car('E',714,743,'#CE7163');
path('执行轨迹',766,695,110,59,[M(0,58),B(57,58,60,1,108,1)],{stroke:C.red,width:2.5});arrow(866,689,16,12,C.red);
label('按实际跟驰关系推演制动扰动',670,798,399,29,{size:17,color:C.muted});
label('同一到车条件下与基线对照',1074,629,322,33,{size:20,bold:true});
box('约束　主路来源车通过数不降',1075,677,321,39,{fill:C.greenLight,size:18});
box('约束　同批主路车延误不增',1075,724,321,39,{fill:C.greenLight,size:18});
box('目标　提高下游断面总通过量',1075,771,321,42,{fill:C.goldLight,stroke:C.gold,bold:true,size:18});
label('滚动反馈　执行首步控制，读取新的车速与车距，再更新偏好分布和候选间隙',37,856,1366,35,{size:21,bold:true,color:C.blue});
slide.speakerNotes.text='θᵢ 在单次交互中视为固定。K 以 IDM 为参考，Y 在其上叠加有限舒适减速。分别拟合动作内残差得到观测似然。贝叶斯更新使用实际已执行且对手可见的线索以及新到达的观测。两阶段价值式中，v 在安全且满足主路约束的后续选择中取最大值。纵向状态是位置、速度、加速度，j 是加加速度。横向轨迹是五次多项式。来源：用户提供的汇入控制方案及车辆俯视参考图。';
await fs.mkdir(build,{recursive:true});await (await PresentationFile.exportPptx(deck)).save(output);const png=await deck.export({slide,format:'png',scale:1});await fs.writeFile(build+'/svo-route.png',new Uint8Array(await png.arrayBuffer()));
