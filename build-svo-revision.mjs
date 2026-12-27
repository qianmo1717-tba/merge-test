import fs from 'node:fs/promises';import {pathToFileURL} from 'node:url';const [runtime,build,output,source]=process.argv.slice(2);const {FileBlob,PresentationFile}=await import(pathToFileURL(runtime).href);const deck=await PresentationFile.importPptx(await FileBlob.load(source));
const original=deck.slides.items.slice();
let slide=original[1];
slide.background.fill = '#FFFFFF';
const C={ink:'#24313A', border:'#36414A', gray:'#173F74', sage:'#136E80', terra:'#A95F23',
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



const blue='#104E94',navy='#173F74',teal='#106B7B',orange='#AF5D20', pale='#EDF4FB',mint='#EAF5F4',sand='#FFF3E5';let num=2;
function txt(t,x,y,w,h=42,size=24,opt={}){return label(t,x,y,w,h,{size,align:'left',...opt});}
function band(t,x,y,w,col=blue){shape(t+'底色',x,y,w,49,col);txt(t,x+12,y+1,w-24,47,24,{bold:true,color:C.white,align:'center'});}
function lines(a,x,y,w,size=23,gap=39,col=C.ink){a.forEach((t,i)=>txt(t,x,y+i*gap,w,gap,size,{color:col}));}
function start(title,sub){slide=deck.slides.add();slide.background.fill=C.white;num++;txt(title,50,28,1340,65,40,{bold:true,color:blue});rule('标题线',50,100,1340,5,blue);txt(sub,54,113,1327,60,23,{color:C.muted});rule('页底线',50,757,1340,1,'#BFCCDA');txt('高速公路混合交通合流研究',53,765,650,28,16,{color:C.muted});txt(String(num).padStart(2,'0'),1328,765,60,28,17,{align:'right',color:blue});}
function note(t){slide.speakerNotes.text=t+'　依据：《基于社会价值取向博弈的高速公路匝道汇入控制方案_公式推导与算例》与《高速公路匝道汇入控制_完整交互虚拟运行案例_含计算公式》。';}
function strip(t,y=681){shape('结论底色',52,y,1336,54,pale);txt(t,70,y,1300,54,23,{bold:true,color:blue,align:'center'});}
function row(y,tag,heading,body,col=blue){shape(tag,62,y,156,106,col);txt(tag,70,y,140,106,23,{bold:true,align:'center',color:C.white});txt(heading,252,y+2,1125,41,27,{bold:true,color:col});txt(body,252,y+48,1125,48,22);rule('行分隔',250,y+100,1121,1,'#D2DEE7');}
function block(x,y,w,title,arr,col=blue){band(title,x,y,w,col);lines(arr,x+15,y+69,w-28,22,41);}
function traffic(x,y,w){road('主路与加速车道',x,y,w,{detector:true});car('C',x+26,y+37);car('B',x+w*.27,y+37);car('A',x+w*.71,y+37);car('E',x+w*.22,y+94);const cw=w*.24;path('自车汇入方向',x+w*.22+55,y+47,cw,58,[M(0,57),B(cw*.5,57,cw*.5,2,cw,1)],{stroke:C.red,width:3});arrow(x+w*.22+48+cw,y+42,19,12,C.red);}

const fig={};for(const n of [3,4,5,7,11,12])fig[n]=await fs.readFile(build+'/paper'+n+'.png');
function pic(n,x,y,w,h){slide.images.add({name:'文献插图 '+n,blob:fig[n],contentType:'image/png',position:{left:x,top:y,width:w,height:h},fit:'contain'});}
function pane(x,y,w,h,title,col=blue){shape(title+'边框',x,y,w,h,'#FFFFFF','#A2BED9',1.7);band(title,x,y,w,col);}
function para(x,y,w,title,arr){rule(title+'线',x,y+7,5,28,blue);txt(title,x+15,y,w-18,40,25,{color:blue,bold:true});lines(arr,x+15,y+47,w-28,20,31);}
function caption(t,x,y,w){txt(t,x,y,w,29,17,{color:'#44759A'});}
function matrix(x,y,w,headers,rows,parts,rh=46){let pos=0;headers.forEach((t,i)=>{let cw=w*parts[i];shape(t,x+pos,y,cw-1,39,navy);label(t,x+pos+3,y,cw-7,39,{color:C.white,bold:true,size:18});pos+=cw;});rows.forEach((row,j)=>{let p=0;row.forEach((t,i)=>{let cw=w*parts[i];shape('单元',x+p,y+40+j*rh,cw-1,rh-1,j%2?'#F5F8FA':'#E9F1F9');label(t,x+p+2,y+40+j*rh,cw-4,rh-1,{size:18,color:i?C.ink:blue,bold:!i});p+=cw;});});}

const proof = build + '/revision';
await fs.mkdir(proof,{recursive:true});
for(let i=0;i<original.length;i++){
  const preview=await deck.export({slide:original[i],format:'png',scale:0.38});
  await fs.writeFile(proof+'/before-'+String(i+1).padStart(2,'0')+'.png',new Uint8Array(await preview.arrayBuffer()));
}

function formula(value,x,y,w,{size=30,h=60,fill=pale}={}){
  shape('公式背景',x,y,w,h,fill);
  const el=label(value,x+10,y,w-20,h,{size,bold:true,color:navy,name:'公式 '+value});
  return el;
}
function stage(message,txt2,y=681){
  shape('阶段输出背景',52,y,1336,54,pale);
  shape('输出标记背景',52,y,170,54,navy);
  label(message,62,y,150,54,{size:21,bold:true,color:C.white});
  txt(txt2,240,y,1123,54,21,{bold:true,color:blue});
}
function pair(left,right){
  pane(52,179,656,479,left);
  pane(732,179,656,479,right,teal);
}
function step(x,y,w,k,title,details){
  shape(title+'底板',x,y,w,106,'#F0F5FA','#A2BED9',1);
  shape(title+'序号',x+12,y+12,33,30,navy);
  label(k,x+12,y+12,33,30,{size:18,bold:true,color:C.white});
  txt(title,x+54,y+6,w-63,43,23,{bold:true,color:blue});
  lines(details,x+13,y+48,w-26,18,24);
}
start('三个模块的定义与分工','以匝道自车 E 为控制对象，主路目标后车 B 的响应由模型预测，并随实测轨迹更新。');
const modules=[
  {x:52,color:blue,title:'模块一　交互对象建模',question:'主路后车会怎样响应？',items:[
    ['定义',['描述目标后车 B 的驾驶偏好、','跟驰或让行行为及轨迹波动。']],
    ['主要功能',['用 SVO 计算响应概率，用 GMM 描述','动作内轨迹，用实测更新偏好。']],
    ['输入与输出',['输入车况、候选动作及新增观测。','输出偏好后验和带概率的预测轨迹。']],
  ]},
  {x:504,color:teal,title:'模块二　交互与汇入决策',question:'自车应该何时、从哪里汇入？',items:[
    ['定义',['在后车偏好未知时，求解匝道自车','与主路后车的两阶段交互决策。']],
    ['主要功能',['筛选可达间隙，比较接近方式，','观测后再决定汇入、换隙或等待。']],
    ['输入与输出',['输入车况与后车响应预测。','输出动作、目标间隙、时间窗和参考速度。']],
  ]},
  {x:956,color:navy,title:'模块三　轨迹规划与控制',question:'自车怎样安全执行选定动作？',items:[
    ['定义',['把接近或汇入决策转换成带时间的','自车轨迹与当前周期控制指令。']],
    ['主要功能',['用纵向 MPC 调速，汇入时生成横向','换道轨迹，联合检查后执行首步。']],
    ['输入与输出',['输入决策指令及周车轨迹。','输出控制指令、可行性与执行反馈。']],
  ]},
];
for(const {x,color,title,question,items} of modules){
  const w=432;
  pane(x,180,w,478,title,color);
  shape(question+'底色',x+13,243,w-26,54,pale);
  label(question,x+18,243,w-36,54,{size:23,bold:true,color});
  for(const [i,[heading,detail]] of items.entries()){
    const y=309+i*109;
    txt(heading,x+20,y,w-40,31,21,{bold:true,color});
    lines(detail,x+20,y+34,w-40,19,27);
    if(i<2)rule(heading+'分隔线',x+20,y+98,w-40,1,'#CCDDEB');
  }
}
stage('模块间接口','模块一提供预测，模块二选择动作，模块三负责执行。执行后的实测轨迹回到模块一。');
note('三个模块是按职责编号。一次在线决策首先由模块二提出候选，再向模块一查询预测。模块三执行后，新的轨迹观测用于模块一更新偏好。下一页按实际调用顺序展示。');

start('2　三模块在一次汇入中的调用顺序','模块二提出问题，模块一返回预测，模块三执行所选动作并把实测反馈给下一轮。');
band('执行前　比较每个接近候选',52,179,1336);
step(53,248,299,'1','模块二提出候选',['输入当前车况与剩余车道','输出候选间隙 g 与接近 u']);
step(397,248,299,'2','模块一预测后车',['用当前 SVO 分布推演','返回各候选的概率与轨迹']);
step(741,248,299,'3','模块二选接近动作',['筛安全与主路影响','按各观测分支比较价值']);
step(1085,248,299,'4','模块三执行接近',['规划匝道内调速','只执行当前周期首步']);
for(const x of [359,703,1047])arrow(x,284,30,20,blue);
arrow(1225,359,22,27,teal,'down');
band('收到新观测后　再次判断能否汇入',52,387,1336,teal);
step(53,455,410,'7','模块三规划并执行汇入',['纵向 MPC 与横向换道联合检查','执行首步后继续观测']);
step(512,455,410,'6','模块二重评间隙',['用新状态与新偏好再次查询预测','在汇入、换隙、等待中选当前动作']);
step(971,455,413,'5','模块一更新偏好',['输入已执行动作与新增实测轨迹','输出该后车的 SVO 后验']);
for(const x of [471,930])arrow(x,492,32,20,teal,'left');
txt('轨迹不可行时返回模块二重选。收到新的实测轨迹后，模块一按车辆 ID 更新偏好。',72,595,1300,54,23,{bold:true,color:orange});
stage('输入与输出','离线标定的 IDM 和 GMM 在预测与更新时共用。每个候选沿着同一计算链比较。');
note('第 1 步依据剩余车道、调速能力及前后车占用进行可达性粗筛。第 5 步只有用实际已执行的动作和新观测才能更新真实后验，第一阶段的观测分支只产生假设后验。');

start('3　模块一如何从历史轨迹得到 K／Y 预测','用实际前车解释正常减速，再学习正常跟驰和有限让行各自的轨迹波动。');
pair('离线标定　由历史轨迹拟合动作内分布','在线查询　从系数分布生成多条轨迹');
para(72,242,615,'① 建立两类名义加速度',['K 以 B 的实际前车为输入使用 IDM。','Y 叠加受制动与舒适约束的有限减速 δa。']);
formula('aᴷ = aᴵᴰᴹ       aʸ = aᴵᴰᴹ − δa',73,370,614);
para(72,450,615,'② 拟合历史加速度残差',['用实测加速度减去该动作的名义加速度。','用最小二乘拟合整段系数 r，再按 K／Y 分别拟合 GMM。']);
formula('Δa(h) = aₘₑₐₛ(h) − aᵇ(h) ≈ Φ(h)r',73,570,614,{size:27});
para(751,242,614,'③ 用 GMR 查询条件分布',['输入当前交通特征 x，分别查询 K、Y 两种模式。','得到条件分布 p(r | x, b)，从中抽取整组系数。']);
formula('a(h) = aᵇ(h) + Φ(h)r',752,370,614);
para(751,450,614,'④ 将加速度积分成速度和位置',['同一条轨迹在各预测步共享同一组 r。','各动作内的多条轨迹也用于计算观测似然。']);
caption('历史实测用于拟合。在线新增实测用于更新 SVO。',766,603,577);
stage('模块一输出','各候选下 K／Y 的多条轨迹。动作发生的概率由下一步的 SVO 成本计算。');
note('弱匝道交互片段标定 IDM。历史交互样本可用真实标签或依前车与间隙变化构造软标签。离线以联合 GMM 学习 (x,r)，在线 GMR 为高斯条件化。Deng 等（2025）第 IV-B 节提供 GMM 预测的先例。DOI 10.1109/TITS.2024.3512784。');

start('4　模块一如何用 SVO 给响应分支赋权','同一个后车面对不同接近方式时，额外制动代价和匝道车的汇入机会都会变化。');
pair('从候选轨迹计算双方成本','从两类响应成本得到让行概率');
formula('Jᴮ(b) = Cᴮ(b) cos θ + Cᴱ(b) sin θ',73,245,614,{size:28});
para(72,316,615,'主路后车成本 Cᴮ',['Dᴮ 为相对 K 的累计速度损失，Aᴮ 为额外制动平方累计。']);
formula('Cᴮ = w_d Dᴮ/D_ref + w_a Aᴮ/A_ref',73,402,614,{size:23,h:50});
para(72,465,615,'匝道自车成本 Cᴱ',['Tᴱ 为最早安全完成汇入时间，I_miss 标记错失间隙。']);
formula('Cᴱ = Tᴱ/T_ref + λ_miss I_miss',73,549,614,{size:23,h:50});
formula('Jᴮ(Y) − Jᴮ(K) = Δᴮ cos θ − Gᴱ sin θ',752,245,614,{size:26});
formula('P(Y | c, θ) = 1 / [1 + exp(β[Jᴮ(Y) − Jᴮ(K)])]',752,322,614,{size:22});
lines(['Δᴮ 是 B 让行增加的成本，Gᴱ 是 E 节省的成本。','两者为正且 K、Y 均可行时，成本相等给出临界角。'],752,401,616,20,39);
formula('θ* = arctan(Δᴮ / Gᴱ)',752,504,614,{fill:sand});
caption('Y 不可行时，其响应概率为 0。',761,595,590);
stage('模块一输出','每个候选按 B 的当前 SVO 分布加权，得到总体 K／Y 概率及对应的预测轨迹。');
note('SVO 加权形式见 Schwarting 等，PNAS 2019，式 1。指数响应形式见同文式 5。https://doi.org/10.1073/pnas.1820676116。只有两个动作均可行时才使用右侧二项 Logit。若角度越过临界角，则 Y 成本更低。');

start('5　虚拟案例中如何比较两个接近动作','E 在加速车道内以 20 m/s 行驶，B 以 25 m/s 从主路后方接近。');
pane(52,179,674,479,'初始状态与两个候选');
traffic(76,261,620);
matrix(71,426,635,['动作','E 的速度安排','后续机会'],[['u₁','约 2 s 内加速至 24 m/s','争取 A–B'],['u₂','以约 20 m/s 继续观察','重评后续间隙']],[.13,.53,.34],50);
caption('示意车位。初始剩余加速车道约 160 m。',78,590,610);
pane(750,179,638,479,'同一偏好分布下的候选预测',teal);
matrix(771,246,596,['动作','Δᴮ','Gᴱ','θ*','预测让行概率'],[['u₁','0.15','0.40','20.6°','52.5%'],['u₂','0.30','0.40','36.9°','30.4%']],[.14,.16,.16,.20,.34],58);
formula('P(Y | u, πₜ) = Σₖ wₜ,ₖ P(Y | c(u), θₖ)',771,428,596,{size:25});
lines(['B 的初始 SVO 使用 0° 至 45° 均匀先验。','用 0.1° 的 451 个网格点做数值加权。'],776,507,584,21,37);
stage('案例设定','两种候选的成本差用于演示计算。E 使用当前偏好分布预测 B 的响应。');
note('虚拟运行案例第 1–2 节及附录 B.1。A、B、C、E 的初始纵向投影位置分别为 100、65、38、87 m。两种响应均可行时取 β=8。连续均匀先验用梯形积分，端点半权。');

start('6　模块二先检查候选有无安全后续','每个候选接近动作都要考虑 B 正常跟驰、较早让行、较晚让行等代表轨迹。');
pair('从可达性粗筛到全过程净距检查','从后车制动到主路通行约束');
para(72,239,615,'① 接近动作可达性',['按剩余加速车道、调速能力、最晚切入时刻筛选。','核对 E 与主路前后车的时空占用。']);
para(72,362,615,'② 后续动作可行性',['对计划横移的每个时刻算前、后净距余量。','同时检查车身占用和所需制动。']);
formula('m前(h) = g前(h) − d前(h)',73,486,614,{size:27,h:53});
formula('m后(h) = g后(h) − d后(h)',73,553,614,{size:27,h:53});
para(752,239,613,'③ 沿实际跟驰链推演',['B 的预测轨迹作为 C 的前车输入。','继续向后推演 D，估计扰动与过断面时间。']);
formula('ΔNᴹ ≥ 0            E[ΔD̄ᴹ] ≤ 0',752,378,614,{size:29,h:63});
lines(['可信分支的主路来源车通过数相对基线不降。','同批主路车辆的预期平均延误相对基线不增。','预测窗较短时可延长推演或使用局部扰动指标。'],753,468,610,20,35);
stage('可行后续集合','每个安全检验分支均须有安全后续。收益只在满足相应约束的后续动作间比较。');
note('g 是预测实际净距，d 是所需最小净距。前后余量须满足设定阈值。主路通过数以纳入检查的可信分支比较，延误对车辆和分支求平均。代理指标需要在连续车流中用断面实数验证。');

start('7　第一阶段先选怎么接近','在每个未来观测分支中先选最佳可行后续，再按该观测出现的概率比较候选。');
formula('V(u) = Σₒ P(o | u, πₜ) × maxᵥ∈F(u,o) R(u, v, o)',52,181,1336,{size:34,h:77});
lines(['o 为预计新观测，v 为观测后的动作，F 为可行后续集合。','实际方案先比较预计下游总通过量，再比较匝道等待与舒适性成本。'],69,268,1295,22,39);
matrix(53,379,1333,['接近动作','看到较强减速证据 z','其余情形','算例加权价值'],[['u₁ 匹配车速','51.5% × 0.70','48.5% × 0.15','0.433'],['u₂ 继续观察','38.2% × 0.40','61.8% × 0.22','0.289']],[.22,.29,.26,.23],68);
caption('z 表示 B 平均加速度低于 −1.0 m/s²。用 GMM 给出的动作内概率计算 P(z | u) = 0.20 P(K | u) + 0.80 P(Y | u)。',68,572,1284);
caption('表中按“有无 z”比较后续动作，采用标量示意收益。',68,610,1284);
stage('首次执行','选择 u₁ 并交给模块三。纵向 MPC 在加速车道内调速，E 此时继续保持本车道。');
note('算例设 P(z|K)=0.20、P(z|Y)=0.80。结合初次预测 P(Y|u₁)=0.524790、P(Y|u₂)=0.304051 算出 P(z|u₁) 和 P(z|u₂)。表中 0.70 等是虚拟案例设定，正式模型以收益向量按字典序比较。');

start('8　收到实测轨迹后，逐角度更新 SVO','看到 B 减速后，把这段轨迹在正常跟驰和有限让行下的可能性都算进去。');
pane(52,179,802,479,'条件全概率与贝叶斯更新');
formula('p(z | c, θ) = Σᵦ P(b | c, θ) p(z | c, b, θ)',71,239,764,{size:29});
formula('p(z | c, b, θ) = p(z | c, b)',71,315,764,{size:29,fill:sand});
lines(['模型假设：给定情境 c 和动作 b，动作内波动由该类 GMM 描述。','角度 θ 通过响应概率 P(b | c, θ) 进入观测似然。'],72,391,754,20,35);
formula('wₜ₊₁,ₖ = wₜ,ₖ Lₖ / Σⱼ wₜ,ⱼ Lⱼ',71,478,764,{size:29});
caption('Lₖ 为第 k 个角度对这段新增实测轨迹的似然。',76,555,750);
pane(878,179,510,479,'案例中约 2 s 后的实测',teal);
matrix(895,245,475,['车','纵向位置','速度'],[['A','148 m','24 m/s'],['B','112 m','22 m/s'],['E','131 m','24 m/s']],[.18,.41,.41],47);
lines(['B 平均加速度约 −1.5 m/s²，观测到 z。','451 点同时更新，后验均值由','22.5° 升至 25.2°。'],894,467,481,20,34);
stage('模块一回传','真实后验按车辆 ID 保存。更新使用已执行的 u₁ 和新增实测，下一轮保留全部角度权重。');
note('先对未被直接观测到的 K/Y 响应边际化。第二式是条件独立的建模假设。演示中 P(z|K)=0.20，P(z|Y)=0.80，使用同一段新观测完成一次更新。若 A 急刹，需重新根据实际前车解释 B 的减速。');

start('9　第二阶段用新状态重评间隙','第一次接近后，E 已与主路前车速度接近，可以用新的轨迹预测检查整段横移。');
pair('重新提交汇入候选','条件满足时选择 A–B');
para(71,241,620,'更新后的输入',['E 约 24 m/s，B 约 22 m/s。','前后纵向中心距约 17 m 和 19 m，净距须扣除车长。','调用 B 的完整后验，重新计算当前汇入候选的成本。']);
formula('Δᴮ = 0.12          Gᴱ = 0.32',72,397,615,{size:28});
formula('P(Y | 汇入候选, 新后验) ≈ 55.0%',72,474,615,{size:27,fill:mint});
caption('此处概率是新状态下的预测，K 与 Y 都须接受检查。',78,567,602);
para(751,241,615,'检查通过',['向模块三传入目标前后车 ID、时间窗、参考位置和速度，','并传入用于检查的周车轨迹分支。']);
para(751,364,615,'原间隙失效',['重评等待或其他间隙。若改选 B–C，直接交互后车是 C，','调用 C 的偏好后验及其响应模型。']);
para(751,487,615,'汇入后更新跟驰关系',['E 实际进入目标车道后，B 的前车按照实际占用更新。','C 继续按它的实际前车跟驰。']);
stage('决策输出','案例设定安全和主路约束检查通过，E 选择汇入 A–B。');
note('附录 C、D。给定新成本与新后验，继续用加权 Logit 预测 55.0%。17 m、19 m 是中心距。案例只演示决策衔接，真实可行性依赖逐步求解。');

start('10　模块三把两次决策变成可执行轨迹','先执行匝道内的接近动作。获得汇入决定后，再联合规划纵向调速与横向换道。');
pair('纵向 MPC 跟踪目标间隙','横向曲线与滚动执行');
para(73,238,610,'纵向状态与控制量',['状态为位置 s、速度 v、加速度 a，控制量为加加速度 j。','上层提供参考位置、速度和允许时间窗。']);
formula('Jᴱ = Σₕ [wₛ(s − s_ref)² + wᵥ(v − v_ref)²',73,376,614,{size:24,h:51});
formula('                + wₐ a² + wⱼ j²]',73,425,614,{size:24,h:51});
lines(['在车身占用、净距和车辆动力学约束内，','优化跟踪精度与加减速平顺性。'],76,516,609,21,39);
formula('d(τ) = b₀ + b₁τ + b₂τ² + b₃τ³ + b₄τ⁴ + b₅τ⁵',752,247,614,{size:23});
para(751,325,614,'六个边界条件确定曲线',['横移起点与终点的横向位置、速度和加速度。','纵横向共享同一时间轴，联合检查安全与舒适性。']);
para(751,465,614,'执行首步并重算',['不可行时反馈模块二重选。','若规划改变了后车可见的接近动作，重新预测后检查。']);
stage('控制反馈','执行状态和实际观测进入下一周期。');
note('附录 D.1。MPC 采用第三阶纵向状态递推。正文字母 ref 表示参考量，横向 τ 为局部时间。每周期只执行首步。');

start('11　从单车闭环到下游断面验证','单次案例说明计算过程，连续来车配对实验检验主路保护与断面收益。');
pane(52,179,713,479,'虚拟案例中的三个计算节点');
matrix(70,263,677,['计算值','出现的阶段','参与计算的数据'],[['52.5%','第一次接近前','均匀先验与 u₁ 的候选成本'],['25.2°','新观测后的后验均值','已执行 u₁、实测响应和先验'],['55.0%','第二次评估汇入','新车况、新成本及整条后验']],[.17,.35,.48],74);
caption('概率、角度和后续预测对应不同的计算环节。',74,557,654);
pane(790,179,598,479,'实际验收用连续来车配对实验',teal);
formula('Qᴰ = 3600 (Nᴹ + Nᴿ) / T',809,241,559,{size:29});
lines(['在合流结束后、下一出入口前的固定断面计数。','Nᴹ 和 Nᴿ 按车辆来源分组，每个车号计数一次。','对同批主路车按统一入口与出口时刻计算延误。'],811,332,554,19,35);
formula('ΔQᴰ > 0      ΔNᴹ ≥ 0      ΔD̄ᴹ ≤ 0',809,473,559,{size:27,fill:mint});
caption('同一到车序列、下游供给和计数窗口。',810,566,550);
stage('待验证目标','下游总流率增加，主路来源车通过数不降，同批主路车平均延误不增。');
note('虚拟运行案例第 7 节与附录 D.2。T 为计数窗秒数，Qᴰ 单位为辆/小时。对窗末未通过车辆按相同规则延长追踪。');

start('12　实验对照与方法依据','通过分项对照检验偏好预测、观测后重选及主路通行保护带来的差异。');
pane(52,179,1336,479,'研究命题、对照设置与检验指标');
matrix(70,247,1300,['研究命题','配对或消融对照','主要指标'],[
 ['后车偏好能否提高响应预测质量','连续 SVO、固定 SVO、同容量无 SVO 模型','概率校准、轨迹覆盖率、仿真角度估计误差'],
 ['新观测是否改善后续选隙','两阶段与单阶段，共用候选、预测器和安全约束','完成率、误判率、等待时间、计算耗时'],
 ['局部扰动是否影响断面收益','完整方法对比基线，离线移除主路保护约束','分来源通过数、同批车辆延误、舒适性']
],[.27,.36,.37],59);
lines(['SVO 参考 Schwarting 等。GMM 轨迹预测参考 Deng 等。扰动传播参考 Li 等。','按低需求、接近饱和和下游供给受限分别报告配对差与置信区间。'],73,506,1293,20,40);
stage('汇报重点','两类响应的轨迹似然怎样更新连续 SVO，以及这次更新能否改变后续选隙。');
note('Schwarting et al. 2019 DOI 10.1073/pnas.1820676116。Deng et al. DOI 10.1109/TITS.2024.3512784。Li et al. DOI 10.1016/j.trc.2024.104971。实际轨迹用于验证可观测行为，独立仿真用于检验偏好真值和反事实响应。');

start('附录　文献方法与本方案公式的对应关系','驾驶偏好、轨迹预测、车队扰动各有文献基础。公式的场景含义由本方案定义。');
pair('GMM 轨迹预测与观测似然','车队扰动与主路约束');
pic(4,82,244,596,205);
caption('Deng 等，图 8，目标车道后车的预测位置与不确定范围。',80,456,602);
para(74,497,618,'本方案如何使用',['按 K/Y 拟合参考轨迹的加速度残差。','按条件全概率和动作内似然更新连续 SVO。','SVO 的正弦和余弦加权形式参考 Schwarting 等。']);
pic(7,757,245,608,205);
caption('Li 等，换道车辆及其相邻车辆的超边示意。',760,456,597);
para(751,497,615,'本方案如何使用',['沿实际跟驰关系推演后车扰动。','用分来源断面计数与同批主路车延误筛选候选。']);
note('左图：Deng et al., Eliminating Uncertainty of Driver’s Social Preferences for Lane Change Decision-Making in Realistic Simulation Environment, Fig. 8, DOI 10.1109/TITS.2024.3512784。右图：Li et al., Mitigating cascading effects of vehicle lane changes, DOI 10.1016/j.trc.2024.104971。SVO 加权与指数响应形式：Schwarting et al., Social behavior for autonomous vehicles，式 1 与式 5，DOI 10.1073/pnas.1820676116。');

for(const old of original.slice(2))deck.delete(old.id.startsWith('sl/')?old.id:'sl/'+old.id);
for(const [i,s] of deck.slides.items.entries()){
  const preview=await deck.export({slide:s,format:'png',scale:.62});
  await fs.writeFile(proof+'/'+String(i+1).padStart(2,'0')+'.png',new Uint8Array(await preview.arrayBuffer()));
}
await (await PresentationFile.exportPptx(deck)).save(output);

