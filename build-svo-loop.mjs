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



label('高速公路混合交通中的匝道汇入决策与控制',55,10,1330,55,{size:36,bold:true});
label('匝道车 E 先根据主路后车 B 的可能响应选择接近方式，再根据真实响应决定何时、从哪个间隙汇入。',30,65,1380,39,{size:21});
function panel(y,h,title,tint){shape(title+'边框',105,y,1220,h,C.white,tint,1.6);shape(title+'标题栏',105,y,1220,43,tint);label(title,126,y,1170,43,{size:23,bold:true,color:C.white,align:'left'});}
function line(t,x,y,w,opt={}){label(t,x,y,w,29,{size:19,align:'left',...opt});}
function hand(y,t,color){arrow(356,y+2,25,28,color,'down');label(t,397,y,850,32,{size:19,bold:true,color,align:'left'});}
panel(119,195,'模块一　交互对象建模：对自车的不同接近动作，主路后车会怎样响应？',C.gray);
road('交互场景',127,174,275);car('C',133,211);car('B',208,211);car('A',333,211);car('E',155,267);
line('A、B 围成目标间隙',422,174,330,{bold:true});line('E 从匝道接近，C 跟随 B。',422,211,345);line('依据实际前车 A 校准 B 的正常跟驰。',422,250,367,{size:18});
rule('对象方法分栏',784,177,1,116,'#CBD1D5');
line('Jᵢ = cos(θᵢ) × 自身成本 + sin(θᵢ) × 匝道车成本',804,174,507,{size:19,bold:true,color:C.blue});
line('θᵢ 决定 B 对正常跟驰、舒适让行两种响应的偏好。',804,211,503,{size:18});
line('GMM 描述各响应内的轨迹波动；新观测更新 θᵢ 分布。',804,250,509,{size:17});
hand(319,'传给模块二：对每种候选接近动作，返回 B 的响应概率和预测轨迹。',C.blue);
panel(357,168,'模块二　不完全信息博弈：先决定怎样接近，再根据观测决定是否汇入',C.sage);
line('① 生成候选并查询模块一',126,410,367,{bold:true,color:C.sage});line('按剩余车道和调速能力筛选间隙，',126,448,355);line('比较匹配车速接近、暂缓接近等动作。',126,480,372,{size:18});
arrow(494,448,31,20,C.sage);
line('② 推演主路车辆的响应',547,410,340,{bold:true,color:C.sage});line('按响应概率推演 B 及后车 C 的运动，',547,448,364,{size:18});line('排除不安全或损害主路通行的候选。',547,480,364,{size:18});
arrow(912,448,31,20,C.sage);
line('③ 选择当前动作',963,410,347,{bold:true,color:C.sage});line('先执行安全的接近动作；获得新观测后，',963,448,351,{size:17});line('再选择汇入、换隙或等待。',963,480,350);
hand(532,'传给模块三：当前动作、目标间隙、可用时间窗和参考速度。',C.sage);
panel(570,148,'模块三　自车轨迹规划与控制：把博弈决策转为当前可执行的动作',C.terra);
line('纵向 MPC 匹配间隙位置和速度',126,625,390,{bold:true});line('横向五次多项式生成换道轨迹。',126,664,380);
arrow(508,649,35,20,C.terra);
line('联合检验整条轨迹',567,625,323,{bold:true});line('检查净距、所需制动及加速度变化。',567,664,355,{size:18});
arrow(919,649,30,20,C.terra);
line('可行时仅执行首步控制',973,625,335,{bold:true});line('随后读取实际车速、车距与加速度。',973,664,338,{size:17});
path('执行后实测反馈',58,222,467,524,[M(466,497),L(466,522),L(1,522),L(1,1),L(43,1)],{stroke:C.blue,width:2.4});arrow(88,216,17,13,C.blue);
shape('观测反馈说明底色',104,729,364,30,C.white);label('执行反馈：新观测返回模块一，更新偏好',105,727,364,32,{size:17,bold:true,color:C.blue});
path('规划不可行返回决策',1132,442,240,303,[M(1,277),L(1,301),L(238,301),L(238,1),L(195,1)],{stroke:C.terra,width:2.4});arrow(1325,436,18,14,C.terra,'left');
shape('重选反馈底色',732,730,391,30,C.white);label('不可行时返回模块二：调整时间窗、换隙或等待',719,728,421,31,{size:17,bold:true,color:C.terra});
shape('评价区',105,782,1220,97,'#F3F5F4','#BCC8BF',1);line('下游断面评价',123,793,187,{size:22,bold:true,color:C.sage});line('同一到车条件和计数窗口，与基线成对比较。',306,793,960,{size:19});
line('约束　主路来源车通过数不降，同批主路车延误不增',125,837,654,{bold:true});line('目标　提高下游断面主路与匝道车辆的总通过量',778,837,540,{bold:true,color:C.sage});
slide.speakerNotes.text='模块二提出候选，模块一按候选预测响应。偏好角的后验只用已执行的可见动作和新到达的观测更新。第一次决策输出接近动作，由模块三生成轨迹并执行首步；新观测经模块一返回模块二后，第二次决策才确定是否汇入。若控制层无法安全实现候选，返回模块二重选。断面指标需在相同需求和下游供给下验证。';
await (await PresentationFile.exportPptx(deck)).save(output);const png=await deck.export({slide,format:'png',scale:1});await fs.writeFile(build+'/loop.png',new Uint8Array(await png.arrayBuffer()));

