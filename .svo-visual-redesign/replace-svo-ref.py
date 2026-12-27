from copy import deepcopy
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from lxml import etree as E
from PIL import Image

base=Path.home()/'Desktop/科研/毕设/文献'
src=base/'2026.12.04/高速公路匝道汇入控制方案汇报_含讲稿.pptx'
dest=Path('output/高速公路匝道汇入控制方案汇报_含讲稿_SVO文献版.pptx')
draft=Path('.svo-visual-redesign/svo-swap-draft.pptx')
slidepart='ppt/slides/slide16.xml'
notespart='ppt/notesSlides/notesSlide16.xml'
relpart='ppt/slides/_rels/slide16.xml.rels'
figpart='ppt/media/crosato-figure10.png'
ns={'p':'http://schemas.openxmlformats.org/presentationml/2006/main','a':'http://schemas.openxmlformats.org/drawingml/2006/main'}
def q(prefix,name):return '{'+ns[prefix]+'}'+name
def serialize(x):return E.tostring(x,encoding='utf-8',xml_declaration=True,standalone=True)
def shape(tree,id):
    return tree.xpath(f'./*[.//p:cNvPr[@id="{id}"]]',namespaces=ns)[0]
def set_text(x,text):
    t=x.xpath('.//a:t',namespaces=ns)
    t[0].text=text
    for later in t[1:]:later.text=''
def position(x,left,top,width,height):
    xf=x.find('p:spPr/a:xfrm',ns)
    off,ext=xf.find('a:off',ns),xf.find('a:ext',ns)
    for xml,key,n in [(off,'x',left),(off,'y',top),(ext,'cx',width),(ext,'cy',height)]:
        xml.set(key,str(round(n*12700)))
def set_font(x,size,bold):
    for r in x.xpath('.//a:rPr|.//a:endParaRPr',namespaces=ns):
        r.set('sz',str(int(size*100)));r.set('b',str(int(bold)))
def clone_caption(tree,caption,id,name,text,x,y,w,h,size,bold):
    sh=deepcopy(caption)
    prop=sh.xpath('.//p:cNvPr',namespaces=ns)[0]
    prop.set('id',str(id));prop.set('name',name)
    set_text(sh,text);position(sh,x,y,w,h);set_font(sh,size,bold);tree.append(sh)

out_image=BytesIO()
with Image.open('.svo-visual-redesign/svo03-page9.png') as page:
    assert page.size==(1615,2090),page.size
    figure=page.crop((125,145,1490,570)).convert('RGB')
    figure.save(out_image,format='PNG',optimize=True)
width=436
height=width*425/1365
with ZipFile(src) as z:
    slide=E.fromstring(z.read(slidepart))
    tree=slide.find('./p:cSld/p:spTree',ns)
    set_text(shape(tree,3),'轨迹预测与驾驶偏好建模分别借鉴两篇文献，并应用于匝道汇入。')
    set_text(shape(tree,12),'SVO 驾驶偏好与交互决策')
    pic=shape(tree,20)
    position(pic,795-width/2,207,width,height)
    for el in pic.xpath('./p:blipFill/a:srcRect',namespaces=ns):el.getparent().remove(el)
    caption=shape(tree,21)
    set_text(caption,'Crosato 等，图 10，三种 SVO 角度下的车–行人交互轨迹。')
    position(caption,570,346,448,22)
    set_font(caption,12,False)
    clone_caption(tree,caption,3100,'论文题名（上）','Interaction-aware Decision-making for Automated',570,175,449,17,12,True)
    clone_caption(tree,caption,3101,'论文题名（下）','Vehicles using Social Value Orientation',570,190,449,17,12,True)
    set_text(shape(tree,24),'用 SVO 加权主路后车自身代价与匝道车汇入代价。')
    set_text(shape(tree,25),'用 Logit 将加权成本差转为跟驰或有限让行概率。')
    links=E.fromstring(z.read(relpart))
    edge=next(x for x in links if x.get('Id')=='rId2')
    edge.set('Target','../media/crosato-figure10.png')

    notes=E.fromstring(z.read(notespart))
    (body,)=notes.xpath('//p:sp[p:nvSpPr/p:nvPr/p:ph[@type="body"]]/p:txBody',namespaces=ns)
    for p in body.findall('a:p',ns):body.remove(p)
    for line in [
        '左侧是 Deng 等的 GMM 轨迹预测。我的方案按正常跟驰和有限让行分别拟合加速度残差，得到两类动作下的轨迹分布，用它计算新观测的似然。',
        '右侧是 Crosato 等的论文。原文在自动驾驶车与行人交互中，用 SVO 角度加权车辆与行人的收益。图 10 展示了三种角度下的轨迹，其中 80 度的车辆更早减速让行。我的方案借鉴双方收益的加权形式，把它用于主路后车和匝道车的成本，再用 Logit 把成本差转成正常跟驰或有限让行的概率。',
    ]:
        p=E.SubElement(body,q('a','p'));r=E.SubElement(p,q('a','r'));E.SubElement(r,q('a','t')).text=line
    replacements={slidepart:serialize(slide),relpart:serialize(links),notespart:serialize(notes)}
    with ZipFile(draft,'w') as out:
        for item in z.infolist():
            out.writestr(deepcopy(item),replacements.get(item.filename,z.read(item)))
        out.writestr(figpart,out_image.getvalue(),compress_type=8)
    with ZipFile(draft) as f:
        assert f.testzip() is None
        assert all(f.read(n)==z.read(n) for n in z.namelist() if n not in replacements)
        assert 'Crosato' in ''.join(E.fromstring(f.read(notespart)).xpath('.//a:t/text()',namespaces=ns))
draft.replace(dest)
print('Verified slide 16, notes and source figure')


