from pathlib import Path
from zipfile import ZipFile
from copy import deepcopy
from lxml import etree as E
src=Path.home()/'Desktop/科研/毕设/文献/2026.12.04/高速公路匝道汇入控制方案汇报.pptx'
dst=Path('output/高速公路匝道汇入控制方案汇报_统一标题版.pptx')
ns={'p':'http://schemas.openxmlformats.org/presentationml/2006/main','a':'http://schemas.openxmlformats.org/drawingml/2006/main'}
titles=['毕业设计｜高速公路混合交通合流控制','研究问题｜主路通行约束下的匝道汇入','模块设计｜驾驶员响应建模与汇入决策控制','技术框架｜两模块的输入输出与反馈关系','决策流程｜观测更新与滚动选隙','响应建模｜K／Y 名义响应与动作内轨迹分布','偏好建模｜社会价值取向与跟驰让行概率','交互博弈｜不完全信息下的接近动作与后车响应','约束筛选｜候选可达性与主路通行保护','两阶段博弈｜观测分支与接近动作评价','偏好推断｜基于实测轨迹的逐车 SVO 后验更新','间隙重评｜新观测下的汇入、换隙与等待','轨迹控制｜纵横向联合规划与首步执行','评价指标｜下游断面通过量与主路延误','实验设计｜模型对照与消融验证','文献依据｜研究方法与方案公式的对应关系']
def tset(sh,v):
    runs=sh.findall('.//a:t',ns)
    runs[0].text=v
    for t in runs[1:]:t.text=''
def tag(n):a,b=n.split(':');return '{'+ns[a]+'}'+b
def add(p,n,**attr):return E.SubElement(p,tag(n),**{k:str(v) for k,v in attr.items()})
def panel(tree,id,name,x,y,w,h,fill,stroke,txt='',size=12,color='173F74',bold=False,align='l'):
    s=add(tree,'p:sp');nv=add(s,'p:nvSpPr');add(nv,'p:cNvPr',id=id,name=name);add(nv,'p:cNvSpPr');add(nv,'p:nvPr')
    props=add(s,'p:spPr');xf=add(props,'a:xfrm');add(xf,'a:off',x=int(x*12700),y=int(y*12700));add(xf,'a:ext',cx=int(w*12700),cy=int(h*12700));add(add(props,'a:prstGeom',prst='rect'),'a:avLst')
    if fill:add(add(props,'a:solidFill'),'a:srgbClr',val=fill)
    else:add(props,'a:noFill')
    line=add(props,'a:ln',w=8000)
    if stroke:add(add(line,'a:solidFill'),'a:srgbClr',val=stroke)
    else:add(line,'a:noFill')
    if txt:
        tb=add(s,'p:txBody');add(tb,'a:bodyPr',anchor='ctr',lIns=75000,rIns=65000,tIns=0,bIns=0,wrap='none');add(tb,'a:lstStyle')
        for l in txt.split('\n'):
            p=add(tb,'a:p');add(p,'a:pPr',algn=align);r=add(p,'a:r');pr=add(r,'a:rPr',sz=round(size*100),b=int(bold),lang='zh-CN');add(add(pr,'a:solidFill'),'a:srgbClr',val=color)
            for f in ['latin','ea']:add(pr,'a:'+f,typeface='Microsoft YaHei')
            add(r,'a:t').text=l
with ZipFile(src) as z,ZipFile(dst,'w') as out:
    ref=E.fromstring(z.read('ppt/slides/slide2.xml'));template=[deepcopy(s) for s in ref.find('.//p:spTree',ns) if (p:=s.find('.//p:cNvPr',ns)) is not None and p.get('id') in ['133','136','137']]
    for f in z.infolist():
        data=z.read(f)
        import re
        m=re.fullmatch(r'ppt/slides/slide(\d+)\.xml',f.filename)
        if m:
            i=int(m[1]);root=E.fromstring(data);tree=root.find('.//p:spTree',ns)
            for s in list(tree):
                prop=s.find('.//p:cNvPr',ns);off=s.find('.//a:xfrm/a:off',ns)
                if prop is None or off is None:continue
                if i==1 and prop.get('id') in ['17','18']:tree.remove(s)
                elif i>1 and int(off.get('y')) < 80*12700:tree.remove(s)
                elif i==1 and prop.get('id')=='6':tset(s,'混合交通条件下基于主路后车响应的汇入间隙与时机选择')
            for j,orig in enumerate(template):
                sh=deepcopy(orig);prop=sh.find('.//p:cNvPr',ns);prop.set('id',str(3000+j));prop.set('name',['页眉渐变蓝底','页标题','页眉白色竖线'][j])
                if sh.find('.//a:t',ns) is not None:tset(sh,titles[i-1])
                tree.append(sh)
            if i==4:
                panel(tree,3100,'两模块接口',871,83,172,483,'F4F8FC','ACC3D8')
                panel(tree,3101,'栏标题',871,83,172,37,'155296',None,'模块间数据传递',15,'FFFFFF',True,'ctr')
                sections=[('01　响应模型输出','给定情境 c 和角度 θ，\n估计跟驰或让行的概率。\nGMR 提供各动作下的\n轨迹分布与观测似然。'),
                ('02　候选推演与选隙','同一后车的各候选共用\n当前 SVO 后验。推演\n周车轨迹，检查前后净距\n及主路通行约束后选隙。'),
                ('03　执行与观测反馈','纵横向轨迹通过校验后\n执行首步。用新增实测\n轨迹更新该后车的后验，\n供下一周期重新选隙。')]
                for k,(title,body) in enumerate(sections):
                    yy=136+139*k
                    panel(tree,3110+2*k,title,878,yy,158,31,'E0EBF6',None,title,13.1,'17497D',True)
                    panel(tree,3111+2*k,'接口说明',878,yy+33,158,91,None,None,body,11.8,'253E53')
            for t in tree.findall('.//a:t',ns):
                if t.text=='主路优先如何进入研究设计':t.text='主路优先约束与评价准则'
                if t.text=='匝道还有多长？':t.text='剩余加速车道长度'
                if t.text=='候选有没有安全退路？':t.text='候选动作的安全退路'
            data=E.tostring(root,encoding='utf-8',xml_declaration=True,standalone=True)
        out.writestr(f,data)
print(dst.resolve())

