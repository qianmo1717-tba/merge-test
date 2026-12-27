import fs from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
const [runtime]=process.argv.slice(2);
const {Workbook,SpreadsheetFile}=await import(pathToFileURL(runtime).href);
const workbook=Workbook.create();
const name='三模块文献对照';
const sheet=workbook.worksheets.add(name);
sheet.showGridLines=false;
const papers=[
  [
    "模块一\n交互对象建模",
    "方案直接引用",
    "Schwarting 等",
    2019,
    "PNAS",
    "Social behavior for autonomous vehicles",
    "连续 SVO、在线偏好估计、动态驾驶博弈。",
    "给主路后车建模，权衡自身速度与制动损失、匝道车等待与错失间隙代价。",
    "10.1073/pnas.1820676116"
  ],
  [
    "模块一\n交互对象建模",
    "补充方法依据",
    "Chengyuan Zhang 等",
    2024,
    "Transportation Research Part C",
    "Calibrating car-following models via Bayesian dynamic regression",
    "以 IDM 为基线，用动态回归描述加速度残差的时间相关性。",
    "以实际前车标定正常跟驰，分别对正常跟驰和有限让行的整段残差建模。",
    "10.1016/j.trc.2024.104719"
  ],
  [
    "模块一\n交互对象建模",
    "方案直接引用",
    "Deng 等",
    2025,
    "IEEE Transactions on Intelligent Transportation Systems",
    "Eliminating Uncertainty of Driver’s Social Preferences for Lane Change Decision-Making in Realistic Simulation Environment",
    "用 GMM 预测邻车速度与航向，结合时距和响应估计激进程度，求贝叶斯纳什均衡。",
    "按 K/Y 分别拟合加速度残差系数，用观测似然更新连续 SVO。亦关联模块二。",
    "10.1109/TITS.2024.3512784"
  ],
  [
    "模块二\n交互与汇入决策",
    "早期对照先例",
    "Okuda 等",
    2021,
    "IEEE Transactions on Intelligent Transportation Systems",
    "Quantitative Driver Acceptance Modeling for Merging Car at Highway Junction and Its Application to the Design of Merging Behavior Control",
    "用逻辑回归刻画主路驾驶人的接受倾向，再据此控制汇入车辆速度。",
    "对照以接近动作影响后车让行的思路。本方案进一步用两车成本与连续 SVO 计算响应概率。",
    "10.1109/TITS.2019.2957391"
  ],
  [
    "模块二\n交互与汇入决策",
    "补充方法依据",
    "Jing 等",
    2025,
    "IEEE Transactions on Intelligent Transportation Systems",
    "Decentralized Human-Like Ramp Merging Decision-Making and Control Based on a Stochastic Potential Game",
    "用随机势博弈描述人工驾驶车辆动作不确定性，并以 MPC 执行汇入。",
    "对照博弈与控制的衔接。本方案依据新观测更新后车偏好，再决定汇入、换隙或等待。",
    "10.1109/TITS.2025.3576347"
  ],
  [
    "模块二\n交互与汇入决策",
    "方案直接引用",
    "Li 等",
    2025,
    "Transportation Research Part C",
    "Mitigating cascading effects of vehicle lane changes: A hyperedge game approach",
    "用间隙排序、意图边界与超边博弈刻画并缓解邻车响应的级联效应。",
    "按实际跟驰关系从直接后车向后续车辆推演扰动，再用下游固定断面评价。",
    "10.1016/j.trc.2024.104971"
  ],
  [
    "模块三\n轨迹规划与控制",
    "补充方法依据",
    "Sun 等",
    2025,
    "IEEE Transactions on Intelligent Transportation Systems",
    "Cooperative Merging in Mixed Traffic: A Mobile-Edge Hybrid Control Framework",
    "将汇入排序与轨迹规划嵌入分层混合 MPC。",
    "由决策层传入目标间隙和时间窗，MPC 规划自车纵向运动并反馈可行性。",
    "10.1109/TITS.2025.3540136"
  ],
  [
    "模块三\n轨迹规划与控制",
    "补充方法依据",
    "Queiroz 等",
    2024,
    "IEEE Transactions on Intelligent Transportation Systems",
    "A Driver-Vehicle Model for ADS Scenario-Based Testing",
    "以五次多项式生成纵横向候选轨迹，检查碰撞和车道边界等约束。",
    "横向采用 Frenet 五次多项式，与纵向 MPC 轨迹合成后联合检验。",
    "10.1109/TITS.2024.3373531"
  ],
  [
    "模块三\n轨迹规划与控制",
    "补充评价对照",
    "Jing 等",
    2025,
    "Transportation Research Part C",
    "A hierarchical cooperative merging control strategy for the mixed traffic of CAVs and HDVs",
    "考虑人工驾驶行为随机性，分层求汇入顺序并用一致性控制缓解车队振荡。",
    "用于对照跟驰扰动与交通稳定性。本方案按车辆来源统计下游断面通过数。",
    "10.1016/j.trc.2025.105230"
  ],
  [
    "模块三\n轨迹规划与控制",
    "补充评价对照",
    "Lang Zhang 等",
    2025,
    "Transportation Research Part C",
    "A traffic control strategy for freeway merging zones cooperating safety and efficiency in the intelligent connected environment of mixed vehicles",
    "对混合车辆合流中的安全与效率进行协同控制，使用多目标决策与 MPC。",
    "对照安全与效率评价。本方案增加同批主路车延误约束并与基线成对比较。",
    "10.1016/j.trc.2025.105298"
  ]
];
const rows=papers.map(([module,role,author,year,journal,title,method,application,doi])=>[
  module,role,author,year,journal,journal==='PNAS'?'等同 A+':'A+',title,method,application,doi
]);
const headers=['所属模块','引用关系','作者','发表年','发表期刊','清单等级','论文题目','论文主要方法','本方案对应内容','DOI / 原文'];
const width=[110,105,128,64,220,78,315,270,285,195];
const columns='BCDEFGHIJK';
const font='Microsoft YaHei';
const all=sheet.getRange('B2:K16');
all.format.font={name:font,size:10,color:'#20313F'};
all.format.verticalAlignment='center';
sheet.getRange('A:A').format.columnWidth=2.83;
for(let i=0;i<columns.length;i++)sheet.getRange(columns[i]+':'+columns[i]).format.columnWidthPx=width[i];
sheet.getRange('B2').values=[['高速公路匝道汇入控制三模块参考文献']];
sheet.getRange('B2').format.font={name:font,size:14,bold:true,color:'#233B50'};
sheet.getRange('B2:K2').format.borders={bottom:{style:'thin',color:'#9DB8CD'}};
sheet.getRange('B2:K2').format.rowHeight=27;
sheet.getRange('B3').values=[[name]];
sheet.getRange('B5').values=[['依据北交大交通运输学院 2021 年暂行清单。发表年按正式刊期，PNAS 按编制说明等同 A+。']];
sheet.getRange('B5').format.font={name:font,size:10,italic:true,color:'#455F72'};
sheet.getRange('B6:K16').values=[headers,...rows];
const table=sheet.tables.add('B6:K16',true,'ModulePapers');
table.showBandedRows=false;
const header=sheet.getRange('B6:K6');
header.format.fill='#233B50';
header.format.font={name:font,size:10,color:'#FFFFFF',bold:true};
header.format.horizontalAlignment='center';
header.format.rowHeight=26;
const data=sheet.getRange('B7:K16');
data.format.wrapText=true;
data.format.rowHeight=67;
for(let i=0;i<rows.length;i++){
 const row=i+7;
 sheet.getRange('B'+row+':K'+row).format.fill=i%2?'#FFFFFF':'#F0F5F9';
}
for(const row of [10,13])sheet.getRange('B'+row+':K'+row).format.borders={top:{style:'thin',color:'#9DB8CD'}};
sheet.getRange('B7:B16').format.font={name:font,size:10,color:'#233B50',bold:true};
sheet.getRange('E7:E16').format.horizontalAlignment='center';
sheet.getRange('G7:G16').format.horizontalAlignment='center';
sheet.getRange('K7:K16').format.font={name:font,size:10,color:'#1B5D90',underline:'single'};
sheet.freezePanes.freezeRows(6);
workbook.recalculate();
const file=await SpreadsheetFile.exportXlsx(workbook);
await file.save('gmm-framework-build/module-papers-base.xlsx');
const preview=await workbook.render({sheetName:name,range:'A1:K16',scale:0.75,format:'png'});
await fs.writeFile('gmm-framework-build/module-papers.png',new Uint8Array(await preview.arrayBuffer()));
await fs.writeFile('gmm-framework-build/module-dois.json',JSON.stringify(papers.map(row=>row.at(-1))));

