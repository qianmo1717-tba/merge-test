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

const fig={};for(const n of [3,4,5,7,11,12])fig[n]=await fs.readFile(build+'/paper'+n+'.png');
function pic(n,x,y,w,h){slide.images.add({name:'文献插图 '+n,blob:fig[n],contentType:'image/png',position:{left:x,top:y,width:w,height:h},fit:'contain'});}
function pane(x,y,w,h,title,col=blue){shape(title+'边框',x,y,w,h,'#FFFFFF','#A2BED9',1.7);band(title,x,y,w,col);}
function para(x,y,w,title,arr){rule(title+'线',x,y+7,5,28,blue);txt(title,x+15,y,w-18,40,25,{color:blue,bold:true});lines(arr,x+15,y+47,w-28,20,31);}
function caption(t,x,y,w){txt(t,x,y,w,29,17,{color:'#44759A'});}
function matrix(x,y,w,headers,rows,parts,rh=46){let pos=0;headers.forEach((t,i)=>{let cw=w*parts[i];shape(t,x+pos,y,cw-1,39,navy);label(t,x+pos+3,y,cw-7,39,{color:C.white,bold:true,size:18});pos+=cw;});rows.forEach((row,j)=>{let p=0;row.forEach((t,i)=>{let cw=w*parts[i];shape('单元',x+p,y+40+j*rh,cw-1,rh-1,j%2?'#F5F8FA':'#E9F1F9');label(t,x+p+2,y+40+j*rh,cw-4,rh-1,{size:18,color:i?C.ink:blue,bold:!i});p+=cw;});});}
function titleSlide(){shape('深蓝封面',0,0,1440,408,'#112F68');rule('橙色强调',61,88,8,188,'#EAAB57');txt('毕业设计技术方案汇报',93,53,1230,45,26,{color:'#C5DDF3',bold:true});txt('基于社会价值取向博弈的',90,115,1290,79,54,{color:C.white,bold:true});txt('高速公路匝道汇入决策与控制',90,201,1290,90,63,{color:C.white,bold:true});txt('混合交通条件下，如何利用后车的真实响应，选择汇入间隙与时机？',93,319,1250,56,27,{color:'#E6F1FA'});traffic(76,479,827);band('研究对象',974,453,396);lines(['匝道自动驾驶车 E','主路前车 A、目标后车 B','受扰动传播影响的后续车辆 C、D'],988,523,390,20,39);rule('页脚线',74,712,1295,2,blue);txt('陶柏安　　2026 年 12 月',76,728,900,47,23,{color:navy});note('从目标后车的驾驶偏好讲起，最后在下游断面检验通行收益。');}titleSlide();
start('1　合流场景与评价边界','匝道车选择动作，主路驾驶人自主响应；一次成功汇入，还需要接受整段主路交通流的检验。');
pane(52,179,762,483,'车辆角色与固定观测断面');traffic(72,274,714);matrix(69,454,729,['对象','模型读取的信息','作用'],[['E 匝道车','剩余车道、速度','选择接近与汇入时机'],['B 主路后车','实际前车 A、可见动作','跟驰或舒适让行'],['C、D 后车','各自的实际前车','推演制动扰动传播']],[.19,.40,.41],44);
pane(830,179,558,483,'主路优先如何进入研究设计');para(852,252,515,'先做时空可达性粗筛',['剩余车道和自车调速能力限定可到达的位置。','与前后车占用范围重叠的候选先剔除。']);para(852,388,515,'再检查主路通行代价',['比较主路来源车通过数及同批车辆延误，','保留后车不让行时仍有安全退路的候选。']);para(852,521,515,'最后检验断面收益',['相同到车、相同下游供给和计数窗口下，','比较主路与匝道来源车辆的总通过量。']);strip('研究目标是在守住主路通行与安全约束的前提下，提高合流区下游固定断面的总通过量。');note('断面位于下一出入口之前，车辆按唯一编号去重。');
start('2　三模块如何形成闭环','模块二提出候选，模块一预测后车如何响应；模块三检验所选方案能否由自车实际执行。');
for(const [x,w] of [[57,384],[528,384],[998,384]])shape('模块轮廓',x,203,w,263,C.white,'#A2BED9',1.6);
const xs=[57,528,998],ww=384;
block(xs[0],203,ww,'模块一　交互对象建模',['观测车距、相对速度和加速度','用实际前车解释正常跟驰','估计后车偏好与两类响应'],blue);
block(xs[1],203,ww,'模块二　两阶段汇入博弈',['筛选可达间隙与接近方式','推演后车及其后方车队','观测后再选汇入、换隙或等待'],teal);
block(xs[2],203,ww,'模块三　自车轨迹控制',['纵向调速并生成横向轨迹','检验整车占用和制动需求','可行时执行首步控制'],navy);
arrow(452,294,65,27,blue);arrow(921,294,65,27,teal);
box('返回各候选的响应概率与轨迹',64,415,373,48,{fill:pale,stroke:blue,color:blue,bold:true,size:20});box('传递动作、间隙、时间窗和速度',534,415,373,48,{fill:mint,stroke:teal,color:teal,bold:true,size:20});box('返回执行状态与真实车辆观测',1004,415,373,48,{fill:pale,stroke:navy,color:navy,bold:true,size:20});
path('不可行回路',717,469,474,64,[M(473,0),L(473,62),L(1,62),L(1,1)],{stroke:orange,width:2.4});shape('反馈箭头',709,466,18,19,orange,'none',0,'upArrow');txt('轨迹不可行：回到模块二重选',747,536,500,43,21,{color:orange,bold:true});
path('真实观测回路',250,469,1030,155,[M(1029,0),L(1029,154),L(1,154),L(1,1)],{stroke:blue,width:2.4});shape('观测回流箭头',242,466,18,19,blue,'none',0,'upArrow');txt('执行首步后：把实际动作和新增观测送回模块一，更新后车偏好',348,578,870,40,22,{color:blue,bold:true});
strip('每个周期都重新评估候选；预测分支用于比较方案，实际观测用于更新偏好。');note('第一次接近动作也要经过规划和安全检验。目标间隙发生变化时，交互对象切换为新间隙的后车。');

start('3　SVO 如何改变后车的让行倾向','文献展示已知偏好角如何改变行动；本方案进一步从实际前车和后车的运动中推断未知偏好。');
pane(52,179,754,482,'文献读图　相同初始状态下的三组 SVO');pic(5,68,255,721,258);caption('Crosato 等，图 10。上排为 SAC，下排为 PPO；色块深浅表示时间推进。',69,521,727);
matrix(68,564,721,['0°','40°','80°'],[['车辆先行','减速让行','更早减速']],[.333,.333,.334],44);
pane(822,179,566,482,'将“偏好”引入主路后车响应');para(841,248,528,'每辆主路车有自己的 θᵢ',['当前间隙由 B 直接响应；短时交互内，','把 B 的偏好视为固定的连续隐变量。']);para(841,378,528,'比较跟驰 K 与让行 Y 的成本',['IDM 根据实际前车 A 计算正常跟驰基线。','Y 在该基线上加入可承受的额外减速。']);shape('成本底色',841,511,525,108,pale);txt('Jᵢ(b) = cos θᵢ · Cᵢ(b) + sin θᵢ · Cᴱ(b)',851,519,504,43,24,{bold:true,color:blue});txt('两项分别表示后车自身与匝道车的归一化成本。',852,573,505,30,18);
strip('图中角度来自车辆与行人的文献实验。本项目研究主路驾驶人的连续偏好，仿真范围设为 0° 至 45°。');note('Crosato 等，图10，图像来自用户上传的文献汇报。真实轨迹没有可直接读取的偏好标签。');
start('4　从后车运动估计偏好，再预测下一步','同一次减速既可能来自前车，也可能出于让行。需要比较新观测在两种响应下分别有多大可能。');
pane(52,179,609,482,'文献依据　驾驶差异与轨迹预测');pic(3,66,239,271,257);pic(4,342,250,301,220);caption('图 4　期望时距分布',75,500,266);caption('图 8　后车位置预测范围',345,500,300);
lines(['Deng 等用时距区分仿真驾驶风格，','并利用双方运动历史预测后车的位置范围。','本项目用动作条件分布描述同一响应内的波动。'],74,543,570,19,31);
pane(677,179,711,482,'本方案　离线拟合与在线更新');para(700,248,656,'离线：分别拟合 K、Y 的轨迹残差',['历史加速度减去各自的参考加速度，将整段残差用少量系数表示。','用高斯混合模型（GMM）拟合交通状态与残差系数的联合分布。']);para(700,383,656,'预测：对每种候选接近方式查询后车响应',['用高斯混合回归查询条件分布，抽取整段残差并加回参考轨迹。','结合博弈给出的 K、Y 概率，得到带权的后车轨迹分支。']);para(700,518,656,'更新：用已执行动作和新增观测修正偏好',['比较不同 θ 下的观测似然，更新偏好角分布与可信区间。','两种响应都能解释观测时，保留不确定性。']);strip('模块一向决策层返回的是每个候选对应的响应概率和轨迹分布。');note('Deng 等，图4及图8，DOI 10.1109/TITS.2024.3512784。图中的时距表示驾驶风格，不能直接作为 SVO 真值。');
start('5　两阶段博弈：先选接近方式，再作汇入决定','主路后车只根据能看到的接近动作作出响应。匝道车把第一次观测作为下一次决策的依据。');
pane(52,179,790,482,'从可达间隙到条件决策');traffic(79,259,735);matrix(69,445,753,['阶段','自车使用的信息','可选动作'],[['接近前','剩余距离、相对速度、后车偏好','匹配速度接近／暂缓'],['接近后','实际速度及车距变化','汇入／换隙／等待'],['分支筛选','安全退路及主路代价','剔除不可行候选']],[.19,.47,.34],52);
pane(858,179,530,482,'后车何时更倾向于让行？');para(878,249,492,'比较两种响应的成本',['Δᵢ 表示后车让行增加的自身成本。','Gᴱ 表示让行给匝道车减少的成本。']);shape('临界角底色',878,380,490,78,sand);label('θ* = arctan(Δᵢ / Gᴱ)',884,382,480,74,{size:32,bold:true,color:orange});para(878,478,490,'接近方式会移动临界角',['当两项均为正且 K、Y 都可行时，θᵢ 超过','临界角，Y 的成本更低，让行概率随之上升。']);strip('若提前匹配速度降低了后车的让行代价，同一驾驶人也可能对新的接近动作作出不同响应。');note('阈值仅用来解释选择概率，不能代替可行性约束。两阶段决策比较每个观测分支中可行后续选择的期望收益。');
start('6　自车轨迹控制：将目标间隙变成可执行运动','决策层给出动作、间隙、时间窗和参考速度；控制层需要同时验证横向换道与纵向调速。');
pane(52,179,745,482,'文献读图　同时观察位置与速度');pic(11,66,259,351,249);pic(12,424,259,356,249);caption('位置轨迹与换道起止位置',76,516,348);caption('自车与邻车的速度变化',437,516,345);lines(['联合读图时，同时查看车身何时进入目标车道、','前后车在这段时间内是否需要明显加速或制动。'],75,561,698,21,34);
pane(813,179,575,482,'本方案　纵横向合成与联合检验');para(834,248,531,'纵向 MPC 匹配速度与位置',['以位置、速度、加速度为状态，以加加速度为控制量。','在预测时域内跟踪参考，并约束急加速和急制动。']);para(834,384,531,'横向五次多项式生成换道运动',['在 Frenet 坐标系设置横向位置、速度、加速度边界。','按同一时间轴合成车身轨迹，检查净距和占用。']);para(834,520,531,'可行时只执行第一步',['若轨迹改变后车可见的接近动作，则重新预测。','原候选不可行时，返回决策层换隙、延后或等待。']);strip('规划失败反馈给模块二；执行后的新观测反馈给模块一。两条反馈分别处理可行性和偏好不确定性。');note('位置与速度图来自用户旧汇报第14页，Deng 等，DOI 10.1109/TITS.2024.3512784。其曲线用于说明读图方法。');
start('7　从局部交互追踪到下游断面','同一次换道会同时影响近邻和更远的跟驰车辆。评价时需要保留车辆的实际前后关系。');
pane(52,179,692,482,'文献读图　换道扰动如何向后传播');pic(7,67,247,659,267);caption('Li 等，换道车辆及其邻车的超边示意；引自旧汇报第 11 页。',70,520,653);lines(['先定位发生交互的车辆，再跟踪受影响的后续车辆。','本方案让 C、D 各自根据实际前车跟驰，逐车推演制动。'],71,562,648,20,35);
pane(760,179,628,482,'本方案　固定计数窗内的成对比较');label('Qᴰ = 3600 (Nᴹ + Nᴿ) / T',782,248,580,58,{size:31,color:blue,bold:true});caption('Nᴹ、Nᴿ 分别为主路和匝道来源车辆数，T 以秒计。',782,306,580);
matrix(779,363,592,['比较项目','目标或约束'],[['总断面流率','高于基线'],['主路来源车通过数','不低于基线'],['同批主路车延误','不高于基线']],[.50,.50],54);lines(['计数覆盖全部车道；按车号去重。','窗末未通过的同批车辆继续跟踪。'],784,586,581,19,28);strip('仅当三项指标同时得到配对实验支持时，才对相应工况作出通行改善结论。');note('Li 等，Mitigating cascading effects of vehicle lane changes。固定预热、到车序列、下游供给与随机种子。');
start('8　实验验证：每个研究命题怎样被检验','将偏好识别、观察后重选和断面收益分别对照，才能判断效果来自哪个模块。');
pane(52,179,1336,482,'研究命题、消融对照与观测指标');
matrix(70,250,1300,['待验证命题','成对对照','主要指标'],[['偏好能否解释让行','连续 SVO ／固定 SVO ／同容量无 SVO 模型','概率校准、轨迹覆盖率、仿真角度误差'],['观察后重选是否有益','两阶段与单阶段，共用预测器和候选集','汇入完成率、误判率、等待时间、计算 P95'],['局部改善能否传至断面','完整方法对比基线；离线移除主路约束','分来源通过数、同批延误、急减速及舒适性']],[.23,.38,.39],68);
para(76,516,615,'实测轨迹与仿真分工',['exiD 轨迹用于验证可观测的响应与预测误差。','独立仿真中连续抽样 θ，检验偏好估计和反事实分支。']);para(737,516,628,'配对回放控制条件',['统一需求、渗透率、下游容量、预热和评价窗口。','按低需求、近饱和、供给受限三组报告差值和置信区间。']);strip('固定候选、安全约束和规划器，避免把模型容量增加或更宽松的安全边界当成方法收益。');note('所有指标均为拟评价指标，尚未报告实验结果。');
start('9　研究贡献与实施顺序','三项可检验的研究问题依次对应驾驶人偏好、两车交互及车队通行。');
pane(52,179,795,482,'文献基础与本项目的具体落点');matrix(68,251,763,['依据','本项目准备检验的问题'],[['Schwarting、Crosato：SVO','接近方式能否改变让行临界角？'],['Deng：行为预测与驾驶差异','连续偏好是否改善响应概率校准？'],['层级合流博弈、分支 MPC','新观测能否改善后续间隙选择？'],['Moers：exiD；Li：级联扰动','减少后车制动能否带来断面收益？']],[.45,.55],64);caption('已有方法用于构造对照；模型贡献通过分项实验验证。',74,584,745);
pane(863,179,525,482,'实施安排与阶段产出');para(882,247,482,'第一步　单间隙交互实验',['固定车况并连续改变偏好角，','核对 K／Y 的成本差和临界角。']);para(882,375,482,'第二步　标定预测器与决策器',['拟合残差分布，接入观测更新，','比较单阶段与两阶段策略。']);para(882,503,482,'第三步　连续车流对照',['接入滚动轨迹控制，固定基线和工况，','统计分来源断面流量及同批车辆延误。']);strip('最终交付是一套可复现的闭环控制方案，并说明其在何种混合交通工况下有效。');note('主要依据包括 Social behavior for autonomous vehicles；Deng 等社会偏好与换道决策研究；层级信念估计的匝道合流博弈；Automated Lane Merging via Game Theory and Branch Model Predictive Control；exiD；Li 等换道级联效应研究。');
await fs.mkdir(build+'/dense',{recursive:true});await (await PresentationFile.exportPptx(deck)).save(output);for(const [i,s] of deck.slides.items.entries()){const pic=await deck.export({slide:s,format:'png',scale:.5});await fs.writeFile(build+'/dense/'+String(i+1).padStart(2,'0')+'.png',new Uint8Array(await pic.arrayBuffer()));}
