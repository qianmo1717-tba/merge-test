import fs from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const [runtime, build, output] = process.argv.slice(2);
const { Presentation, PresentationFile } = await import(pathToFileURL(runtime).href);
const deck = Presentation.create({slideSize:{width:1440,height:900}});
const slide = deck.slides.add();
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
function car(name,x,y,color='#70838C'){
  shape(name+' 车身',x,y,50,22,color,C.border,.75,'roundRect');
  shape(name+' 车窗',x+12,y+3,25,16,'#DCE6E8','none',0,'roundRect');
  rule(name+' 车窗分隔',x+31,y+3,1,16,color);
  label(name,x+12,y+1,19,20,{size:14,bold:true,color:'#22343F'});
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

label('基于 GMM 的高速公路匝道汇入控制框架',34,18,1372,54,{size:36,bold:true});
shape('上半区外框',34,87,1372,362,C.white,C.border,1.5);
rule('上半区模块分隔',715,87,1.4,362);
header('模块一  主路交互车辆建模',34,87,681,46,C.gray);
header('模块二  双方交互与间隙决策',715,87,691,46,C.sage);

label('观察目标后车 B 与其实际前车 A',56,145,378,24,{size:18,bold:true,align:'left'});
road('交互识别示意',56,180,340);
car('B',113,218);
car('A',282,218);
car('E',139,275,'#C88071');
label('匝道自车',60,277,74,19,{size:14,color:C.muted});
path('匝道接近轨迹',191,229,71,56,[M(0,55),B(35,53,24,6,70,1)],{stroke:C.red,width:2});
arrow(252,224,15,10,C.red,'right','接近方向');
label('目标后车',107,194,78,18,{size:14,color:C.muted});
label('实际前车',270,194,77,18,{size:14,color:C.muted});

box('车距、相对速度与加速度',427,150,264,38,{fill:C.grayLight});
arrow(547,192,22,15,C.gray,'down');
box('IDM 基线与加速度残差',427,211,264,38,{fill:C.grayLight});
arrow(547,253,22,15,C.gray,'down');
box('贝叶斯更新 B 的 SVO 概率',427,272,264,38,{fill:C.grayLight,bold:true});
rule('对象模型内分隔线',55,326,638,1,'#BAC4CB');
box('按 SVO 拟合 GMM',57,343,188,44,{fill:C.grayLight,bold:true});
arrow(252,355,24,20,C.gray);
box('用 GMR 查询条件分布',282,343,193,44,{fill:C.grayLight,bold:true});
arrow(481,355,22,20,C.gray);
box('加回 IDM 得到多条轨迹',510,343,182,44,{fill:C.grayLight,bold:true,size:16});
label('查询条件包含匝道自车的可见接近动作',56,401,637,25,{size:17,color:C.muted});

label('候选间隙与进入时刻',739,145,375,25,{size:18,bold:true,align:'left'});
road('候选间隙示意',739,180,378);
car('C',753,218);car('B',874,218);car('A',1002,218);car('E',782,275,'#C88071');
label('匝道',742,277,38,17,{size:14,color:C.muted});
label('B–C',807,190,60,21,{size:16,bold:true,color:C.sage});
label('A–B',932,190,60,21,{size:16,bold:true,color:C.sage});
path('备选汇入轨迹',831,230,151,53,[M(0,52),B(62,49,71,0,150,1)],{stroke:C.red,width:2});
arrow(975,225,15,11,C.red,'right','备选汇入方向');
box('时空可达性粗筛',1139,149,244,36,{fill:C.greenLight,bold:true});
arrow(1249,187,23,15,C.sage,'down');
box('预测目标后车多种响应',1139,204,244,36,{fill:C.greenLight});
arrow(1249,242,23,15,C.sage,'down');
box('沿实际跟驰关系传播',1139,259,244,36,{fill:C.greenLight});
label('例如 B 减速会依次影响 C、D',1137,299,248,20,{size:15,color:C.muted});
rule('交互决策内分隔线',737,326,647,1,'#BAC4CB');
box('筛除不安全或损害主路的候选',739,343,266,44,{fill:C.greenLight,bold:true,size:17});
arrow(1012,355,32,20,C.sage);
box('按预计下游总通过量排序',1051,343,332,44,{fill:C.greenLight,bold:true,size:18});
label('输出目标间隙、汇入时间窗和纵向速度参考',739,401,644,25,{size:17,color:C.muted});
arrow(701,351,30,25,'#425262','right','多模态预测送入交互决策');

arrow(1020,448,31,28,C.terra,'down','交互决策送入自车规划');
shape('下半区外框',34,477,1372,348,C.white,C.border,1.5);
header('模块三  自车轨迹规划与滚动控制',34,477,1372,47,C.terra);
rule('规划与断面示意分隔',720,524,1,301,'#BAC4CB');
box('纵向 MPC',56,549,164,43,{fill:C.roseLight,bold:true,size:19});
box('车速匹配与平顺加减速',227,549,219,43,{fill:C.white,size:17});
box('横向 Frenet 五次多项式',56,606,204,43,{fill:C.roseLight,bold:true,size:16});
box('横移时机与车道边界',267,606,179,43,{fill:C.white,size:16});
path('纵向控制汇入联合检查',447,568,28,40,[M(0,2),L(12,2),L(12,39),L(28,39)],{stroke:C.terra,width:1.8});
path('横向控制汇入联合检查',447,605,28,25,[M(0,22),L(12,22),L(12,2),L(28,2)],{stroke:C.terra,width:1.8});
arrow(470,599,21,17,C.terra);
box('纵横向联合检查',492,578,202,59,{fill:C.roseLight,bold:true,size:18});
label('车辆占用、净距与执行器约束',472,650,238,23,{size:15,color:C.muted});
arrow(580,683,25,25,C.terra,'down');
box('执行首步控制并更新观测',147,717,547,47,{fill:C.roseLight,bold:true,size:19});
label('当前方案不可行时，返回上层重新选隙',56,777,638,23,{size:16,color:C.muted});
arrow(707,721,30,24,C.terra,'right','轨迹执行与断面评价');

label('汇入轨迹与下游固定断面',748,537,615,27,{size:18,bold:true,align:'left'});
road('轨迹执行示意',748,576,630,{detector:true});
car('B',846,614);car('A',1131,614);car('E',875,671,'#C88071');
path('自车合成轨迹',928,621,170,59,[M(0,58),B(70,54,70,4,168,1)],{stroke:C.red,width:2.7});
arrow(1090,615,22,14,C.red,'right','自车合成轨迹方向');
arrow(1349,612,25,18,C.border,'right','主路行驶方向');
box('主路来源车通过量不降',748,727,201,49,{fill:C.greenLight,stroke:C.sage,bold:true,size:17});
box('同批主路车延误不增',956,727,201,49,{fill:C.greenLight,stroke:C.sage,bold:true,size:17});
box('合流下游总通过量提高',1164,727,214,49,{fill:C.goldLight,stroke:C.gold,bold:true,size:17});
label('同一断面、同一计数窗口，与基线方案对照',748,787,630,23,{size:16,color:C.muted});

path('滚动反馈连线',14,412,1216,448,[M(1214,414),L(1214,446),L(2,446),L(2,2),L(19,2)],{stroke:C.gray,width:1.7});
shape('滚动反馈文字背景',510,846,420,22,C.white);
label('新一轮观测 → 更新 SVO 概率与候选间隙',510,843,420,30,{size:17,bold:true,color:C.blue});
arrow(26,407,19,14,C.gray,'right','新观测反馈至对象模型');

slide.speakerNotes.text='内容来源：高速公路汇入控制完整方案_GMM版.docx，模块一至三与断面评价部分。图式参考用户提供的两张合流研究示意图。车辆、车道、预测轨迹、模块框和箭头均为 PowerPoint 原生图形。示意中的候选车辆与路径仅用于说明算法。主路来源与匝道来源按车辆入口编号区分，评价在同一固定断面完成。';
await fs.mkdir(build,{recursive:true});
await (await PresentationFile.exportPptx(deck)).save(output);
const png=await deck.export({slide,format:'png',scale:1});
await fs.writeFile(build+'/preview.png',new Uint8Array(await png.arrayBuffer()));
