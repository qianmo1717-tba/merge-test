import fs from 'node:fs/promises';import {pathToFileURL} from 'node:url';const [runtime,build,output]=process.argv.slice(2);const {Presentation,PresentationFile}=await import(pathToFileURL(runtime).href);const deck=Presentation.create({slideSize:{width:1440,height:810}});let slide=deck.slides.add();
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



const blue='#104E94',navy='#173F74',teal='#106B7B',orange='#AF5D20', pale='#EDF4FB',mint='#EAF5F4',sand='#FFF3E5';let num=1;
function txt(t,x,y,w,h=42,size=24,opt={}){return label(t,x,y,w,h,{size,align:'left',...opt});}
function band(t,x,y,w,col=blue){shape(t+'底色',x,y,w,49,col);txt(t,x+12,y+1,w-24,47,24,{bold:true,color:C.white,align:'center'});}
function lines(a,x,y,w,size=23,gap=39,col=C.ink){a.forEach((t,i)=>txt(t,x,y+i*gap,w,gap,size,{color:col}));}
function start(title,sub){slide=deck.slides.add();slide.background.fill=C.white;num++;txt(title,50,28,1340,65,40,{bold:true,color:blue});rule('标题线',50,100,1340,5,blue);txt(sub,54,113,1327,60,23,{color:C.muted});rule('页底线',50,757,1340,1,'#BFCCDA');txt('高速公路混合交通合流研究',53,765,650,28,16,{color:C.muted});txt(String(num).padStart(2,'0'),1328,765,60,28,17,{align:'right',color:blue});}
function note(t){slide.speakerNotes.text=t+'　依据：《基于社会价值取向博弈的高速公路匝道汇入控制方案_公式推导与算例》及《三模块闭环技术路线图》。';}
function strip(t,y=681){shape('结论底色',52,y,1336,54,pale);txt(t,70,y,1300,54,23,{bold:true,color:blue,align:'center'});}
function row(y,tag,heading,body,col=blue){shape(tag,62,y,156,106,col);txt(tag,70,y,140,106,23,{bold:true,align:'center',color:C.white});txt(heading,252,y+2,1125,41,27,{bold:true,color:col});txt(body,252,y+48,1125,48,22);rule('行分隔',250,y+100,1121,1,'#D2DEE7');}
function block(x,y,w,title,arr,col=blue){band(title,x,y,w,col);lines(arr,x+15,y+69,w-28,22,41);}
function traffic(x,y,w){road('主路与加速车道',x,y,w,{detector:true});car('C',x+26,y+37);car('B',x+w*.27,y+37);car('A',x+w*.71,y+37);car('E',x+w*.22,y+94);const cw=w*.24;path('自车汇入方向',x+w*.22+55,y+47,cw,58,[M(0,57),B(cw*.5,57,cw*.5,2,cw,1)],{stroke:C.red,width:3});arrow(x+w*.22+48+cw,y+42,19,12,C.red);}
shape('封面上边',0,0,1440,18,blue);txt('毕业设计技术方案汇报',70,76,1220,60,28,{color:teal,bold:true});
txt('基于社会价值取向博弈的',66,174,1315,91,61,{color:blue,bold:true});txt('高速公路匝道汇入决策与控制',66,265,1321,92,61,{color:blue,bold:true});
rule('分隔',72,394,1296,3,blue);txt('混合交通场景中的后车响应预测、两阶段选隙与滚动轨迹控制',72,413,1296,61,30);
traffic(75,524,814);lines(['匝道自动驾驶车 E','主路人工驾驶车 A、B、C'],957,550,415,24,47,navy);txt('陶柏安　　2026 年 12 月',75,725,1300,44,22,{color:C.muted});note('核心问题是能否在保持主路通行效率的情况下，提高固定下游断面的总通过量。');
start('1　研究问题与评价边界','同一个合流动作可能帮助匝道车，也可能迫使主路车队减速。研究同时观察这两种影响。');
band('控制范围与车辆角色',55,190,741);traffic(77,296,692);lines(['E 选择接近动作和目标间隙，B 自主响应。','A 是 B 的实际前车，C 跟随 B；减速可向后传播。'],74,495,710,22,47);band('在同一断面判断通行收益',826,190,559,teal);
lines(['固定位置：合流结束后、下一出入口前。','固定计数窗：按车辆来源分组，跨车道去重。','主路约束：来源车通过数不降，','　　　　　同批主路车延误不增。','改善目标：提高主路与匝道合计通过量。'],844,274,532,22,62);
strip('局部选隙先满足安全与主路约束；是否增加断面通过量，由连续交通流对照实验检验。');note('主路优先在可行性筛选中体现。虚拟投影用于比较纵向位置，车辆实际占道关系决定其跟驰前车。');
start('2　三模块如何形成闭环','模块二提出候选，模块一预测后车如何响应；模块三检验所选方案能否由自车实际执行。');
const xs=[57,528,998],ww=384;
block(xs[0],203,ww,'模块一　交互对象建模',['观测车距、相对速度和加速度','用实际前车解释正常跟驰','估计后车偏好与两类响应'],blue);
block(xs[1],203,ww,'模块二　两阶段汇入博弈',['筛选可达间隙与接近方式','推演后车及其后方车队','观测后再选汇入、换隙或等待'],teal);
block(xs[2],203,ww,'模块三　自车轨迹控制',['纵向调速并生成横向轨迹','检验整车占用和制动需求','可行时执行首步控制'],navy);
arrow(452,294,65,27,blue);arrow(921,294,65,27,teal);
box('返回各候选的响应概率与轨迹',64,415,373,48,{fill:pale,stroke:blue,color:blue,bold:true,size:20});box('传递动作、间隙、时间窗和速度',534,415,373,48,{fill:mint,stroke:teal,color:teal,bold:true,size:20});box('返回执行状态与真实车辆观测',1004,415,373,48,{fill:pale,stroke:navy,color:navy,bold:true,size:20});
path('不可行回路',717,469,474,64,[M(473,0),L(473,62),L(1,62),L(1,1)],{stroke:orange,width:2.4});shape('反馈箭头',709,466,18,19,orange,'none',0,'upArrow');txt('轨迹不可行：回到模块二重选',747,536,500,43,21,{color:orange,bold:true});
path('真实观测回路',250,469,1030,155,[M(1029,0),L(1029,154),L(1,154),L(1,1)],{stroke:blue,width:2.4});shape('观测回流箭头',242,466,18,19,blue,'none',0,'upArrow');txt('执行首步后：把实际动作和新增观测送回模块一，更新后车偏好',348,578,870,40,22,{color:blue,bold:true});
strip('每个周期都重新评估候选；预测分支用于比较方案，实际观测用于更新偏好。');note('第一次接近动作也要经过规划和安全检验。目标间隙发生变化时，交互对象切换为新间隙的后车。');
start('3　后车建模：同一次减速可能有两种解释','先建立正常跟驰基线，再判断后车是否为匝道车额外让出了空间。');
block(62,200,634,'K　正常跟驰',['用智能驾驶员模型（IDM）描述 B 跟随 A。','当前车 A 减速或间距缩短时，B 也可能制动。','将这一部分作为 K 的参考加速度。'],blue);
block(746,200,632,'Y　舒适减速让行',['在相同跟驰基线上加入有限的额外减速。','检查 B 是否有足够净距、制动能力和舒适余量。','只有可行的响应才进入后续概率计算。'],teal);
rule('分隔',63,434,1315,1,'#C6D2DF');txt('后车如何权衡自身代价与匝道车收益？',67,452,1300,50,29,{color:blue,bold:true});
txt('Jᵢ(b) = cos(θᵢ) Cᵢ(b) + sin(θᵢ) Cᴱ(b)',69,517,686,69,35,{bold:true,color:navy});lines(['θᵢ 是主路驾驶人 i 的连续偏好角，短时交互内视作固定。','两项分别为该响应下后车自身与匝道车的归一化成本。'],755,510,626,19,44);
strip('后车的额外减速只有在结合实际前车与匝道接近状态后，才能作为让行证据。');note('项目研究范围取 θ∈[0°,45°]。仿真可连续采样角度；真实驾驶人的角度不可直接观测。各成本先按固定尺度归一化。');
start('4　偏好估计：用实际轨迹更新 SVO 分布','后车选择哪种响应由博弈成本决定；每种响应内部的速度与加速度差异由 GMM 描述。');
row(196,'离线拟合','按 K、Y 分别拟合高斯混合模型（GMM）','从历史加速度中减去动作参考轨迹，将整段残差压缩为时序系数，与间距、相对速度等特征联合拟合。');
row(338,'在线预测','对每种接近方式查询后车可能的运动轨迹','用高斯混合回归（GMR）得到条件残差分布，抽取整段系数，加回参考轨迹并积分得到位置和速度。',teal);
row(480,'观测更新','比较新增观测在不同偏好角下出现的可能性','按各角度给出的 K、Y 概率混合观测似然，用贝叶斯更新得到 θ 的后验分布及可信区间。',navy);
strip('只用已执行且后车可见的动作更新后验。若两种响应都能解释观测，就保留不确定性。');note('用 EM 拟合联合分布，留出集条件负对数似然、覆盖率及 BIC 辅助选型。exiD 只能检验可观测行为预测，真实轨迹没有 SVO 真值。');
start('5　交互决策：先安全接近，观察后再选隙','匝道车先行动，主路后车根据可见动作和自身偏好作出概率响应。');
block(57,193,388,'第一阶段　选接近动作',['依据剩余车道、可调速度','和前后车占用范围粗筛间隙。','对每个候选推演 K、Y 分支，','保留后车不让行时的安全退路。'],blue);
block(526,193,388,'主路后车　选择响应',['可行响应的成本越低，','其被选中的概率越大。','按真实跟驰关系推演 C、D，','估计制动会向后传播多远。'],teal);
block(995,193,388,'第二阶段　按观测决策',['新观测改变对 B 的偏好判断。','间隙持续可用时选择汇入；','否则选择可达的其他间隙，','或等待下一次机会。'],navy);
arrow(453,297,63,26,blue);arrow(922,297,63,26,teal);
shape('阈值背景',58,485,1324,134,sand);txt('让行临界角',81,510,246,60,28,{color:orange,bold:true});txt('θ* = arctan(Δᵢ / Gᴱ)',344,510,389,60,32,{color:orange,bold:true});lines(['Δᵢ 是后车额外成本，Gᴱ 是匝道车因让行减少的成本。','两者均为正且 K、Y 均可行时，超过临界角更倾向于让行。'],750,494,609,18,46);
strip('不同接近动作会改变让行代价，因此同一驾驶人面对不同候选间隙也可能作出不同响应。');note('由 J(Y)−J(K)=Δᵢcosθ−Gᴱsinθ 推导阈值。自车比较候选时，对观测分支计算可行后续选择的最大收益，再按预测概率加权。');
start('6　轨迹执行：确认间隙在整个汇入过程中可用','决策模块传入当前动作、目标间隙、可用时间窗和参考速度。');
block(55,193,633,'纵向运动　模型预测控制（MPC）',['以位置、速度和加速度为状态，以加加速度为控制量。','在目标时间窗匹配间隙位置和速度，同时约束加减速。'],blue);
block(751,193,632,'横向运动　Frenet 五次多项式',['连接当前车道与目标车道，设置横向起终点条件。','合成纵向与横向运动，获得带时间戳的车身轨迹。'],teal);
band('联合检查　车身时空占用、前后净距、后车所需制动与自车舒适性',58,420,1323,navy);
lines(['可行：执行首步控制，再读取车速、加速度和净距。','不可行：返回博弈层调整时间窗、换隙或等待。'],79,496,1270,25,62);
strip('若规划后可见的接近动作明显变化，重新预测后车响应，再进行安全检查。');note('纵向检查控制输入及变化率，横向检查曲率及横向加速度；保守响应也必须有可行后续。');
start('7　通行评价：从后车制动追踪到下游断面','按入口来源分别统计主路车辆和匝道车辆，并以同一批主路车的延误检查扰动代价。');
traffic(67,241,779);lines(['主路车 B 减速后，C、D 按各自实际前车跟驰。','固定断面设在合流结束点之后、下一出入口之前。'],70,456,779,22,52);
band('同一窗口 T 内的断面流率',884,192,499);txt('Qᴰ = 3600 (Nᴹ + Nᴿ) / T',898,263,472,82,30,{bold:true,color:blue,align:'center'});lines(['Nᴹ、Nᴿ 为主路及匝道来源的通过数。','T 以秒计，Qᴰ 单位为辆／小时。','按车号唯一计数，覆盖断面全部车道。'],894,370,484,21,56);
strip('验收需同时满足：总通过量提高、主路来源通过数不降、同批主路车延误不增。');note('保持背景到车、种子、窗口、下游供给一致。窗口末未通过的车辆单列，并延长跟踪同批车辆以避免截尾偏差。');
start('8　验证设计：三个研究命题分别设置对照','固定候选集合、安全约束和控制器，逐项检验偏好建模、观察后决策与主路保护的作用。');
const cols=[62,377,893],ws=[308,509,484];['研究命题','成对对照','主要指标'].forEach((t,i)=>band(t,cols[i],187,ws[i],i===1?teal:blue));
const table=[['偏好能解释让行吗？','连续 SVO 对比固定 SVO、','同等容量的无 SVO 预测器。','让行概率校准、分支覆盖率；','仿真中检验角度估计误差。'],['观察后重选有价值吗？','两阶段博弈对比单阶段博弈，','复用相同的响应预测器。','完成率、错判可汇入率、','等待时间与 P95 计算耗时。'],['局部改善能传到断面吗？','与基线进行多随机种子配对，','离线移除主路约束做消融。','总流率、主路通过数、同批延误、','急减速传播与加加速度。']];
table.forEach((r,i)=>{let y=248+i*128;shape('表行',62,y,1315,112,i%2?C.white:pale);txt(r[0],76,y+17,297,74,23,{bold:true,color:blue});lines(r.slice(1,3),391,y+12,490,21,41);lines(r.slice(3),907,y+12,455,20,41);});
strip('按低需求、接近饱和和下游供给受限分组报告配对差及置信区间，明确方法适用的工况。');note('真实数据与仿真承担不同验证任务。预先固定权重、预热时长、计数窗口、渗透率和跟踪规则。');
start('9　文献依据与方案落点','从已读文献中选取与三个模块直接相关的方法，并说明本设计准备检验的问题。');
row(187,'偏好建模','Schwarting 等的 SVO；Deng 等的社会偏好不确定性建模','借鉴对自身与他人收益的权衡方式；本研究检验可见接近动作能否改变让行临界角和响应概率。');
row(324,'交互与控制','信念估计的层级合流博弈；博弈与分支 MPC 的车道汇入研究','借鉴按对手响应展开候选分支的方法；本研究比较观察后允许重选与一次选定间隙的差异。',teal);
row(461,'数据与传播','Moers 等的 exiD 轨迹数据；Li 等的换道扰动级联研究','用实测轨迹检验行为预测，以仿真跟踪局部制动向后传播及其对固定断面通过量的影响。',navy);
strip('实施顺序：固定间隙验证响应机制，再接入轨迹似然、两阶段决策和连续交通流评价。');
note('主要文献：Schwarting et al., Social behavior for autonomous vehicles (2019)；Deng et al., Eliminating Uncertainty of Driver’s Social Preferences for Lane Change Decision-Making in Realistic Simulation Environment；Distributed interactive decision-making based on hierarchical games with belief estimation for automated vehicles in on-ramp merging；Automated Lane Merging via Game Theory and Branch Model Predictive Control；Moers et al., The exiD Dataset (2022)；Li et al., Mitigating cascading effects of vehicle lane changes (2025)。');
await fs.mkdir(build+'/report',{recursive:true});await (await PresentationFile.exportPptx(deck)).save(output);for(const [i,s] of deck.slides.items.entries()){const pic=await deck.export({slide:s,format:'png',scale:.5});await fs.writeFile(build+'/report/'+String(i+1).padStart(2,'0')+'.png',new Uint8Array(await pic.arrayBuffer()));}

