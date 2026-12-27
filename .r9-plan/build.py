from pathlib import Path
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.oxml import OxmlElement as X
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.enum.text import WD_ALIGN_PARAGRAPH as P
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT as V
import re
root=Path.cwd()
folder=Path(__file__).parent
output=root/'output'
src=next(output.glob('*SVO分支MPC.docx'))
urls=[r.target_ref for r in Document(src).part.rels.values() if r.is_external and r.target_ref.startswith('https')]
d=Document()
sec=d.sections[0]
sec.page_width=Inches(8.5)
sec.page_height=Inches(11)
sec.left_margin=sec.right_margin=sec.top_margin=sec.bottom_margin=Inches(1)
sec.header_distance=sec.footer_distance=Inches(.52)
def attr(tag,**keys):
    element=X(tag)
    for key,value in keys.items():
        element.set(qn(tag.split(':')[0]+':'+key),str(value))
    return element
def font(style,size,bold=False,cn='宋体',color='151F2B'):
    style.font.name='Times New Roman'
    style.font.size=Pt(size)
    style.font.bold=bold
    style.font.color.rgb=RGBColor.from_string(color)
    f=style.element.get_or_add_rPr().rFonts
    for key in list(f.attrib):
        if 'theme' in key.lower():del f.attrib[key]
    f.set(qn('w:eastAsia'),cn)
for name,size in [('Normal',12),('Heading 1',15),('Heading 2',13),('Title',18)]:
    sty=d.styles[name]
    heading=name!='Normal'
    font(sty,size,heading,'黑体' if heading else '宋体','000000' if heading else '152233')
    props=sty.element.get_or_add_pPr()
    for x in props.xpath('w:pBdr'):props.remove(x)
    fp=sty.paragraph_format
    fp.space_before=Pt(8 if name=='Heading 2' else 0)
    fp.space_after=Pt(6 if name!='Heading 1' else 10)
    fp.line_spacing=1.1
docgrid=sec._sectPr.find(qn('w:docGrid'))
if docgrid is not None:sec._sectPr.remove(docgrid)
def newp(txt='',style='Normal'):
    par=d.add_paragraph(style=style)
    par.paragraph_format.widow_control=True
    for n,part in enumerate(txt.split('**')):
        if not part:continue
        rr=par.add_run(part)
        if n%2:font(rr,12,True,'黑体','154A6C')
    return par
def h(t):newp(t,'Heading 2')
def page(t):newp(t,'Heading 1').paragraph_format.page_break_before=True
def note(t):
    par=d.add_paragraph()
    font(par.add_run(t),10.5,False,'宋体','415A6C')
    return par
def link(par,label,url):
    if isinstance(url,Path):
        assert url.exists(),url
        url=url.resolve().as_uri()
    hyp=X('w:hyperlink')
    hyp.set(qn('r:id'),par.part.relate_to(url,RT.HYPERLINK,is_external=True))
    run=par.add_run(label)
    font(run,10.5,False,'宋体','1D6087')
    run.underline=True
    hyp.append(run._r)
    par._p.append(hyp)
def refs(*args):
    par=d.add_paragraph()
    par.paragraph_format.space_before=Pt(4)
    for i,(label,url) in enumerate(args):
        if i:par.add_run('　')
        link(par,label,url)
def report(n):return root/f'merge_experiment/runs/round{n}-review/report.md'
def grid(widths,rows,nums=(),size=11,pad=68):
    tb=d.add_table(rows=0,cols=len(widths))
    tb.autofit=False
    for c,w in zip(tb.columns,widths):c.width=Inches(6.5*w/sum(widths))
    pr=tb._tbl.tblPr
    br=X('w:tblBorders')
    for side in ['top','bottom','left','right','insideH','insideV']:
        br.append(attr('w:'+side,val='single',sz='5',color='D4DFE7'))
    pr.append(br)
    mar=X('w:tblCellMar')
    for k in ['top','bottom','left','right']:mar.append(attr('w:'+k,w=pad if k in ['top','bottom'] else 95,type='dxa'))
    pr.append(mar)
    for i,row in enumerate(rows):
        tr=tb.add_row()
        trp=tr._tr.get_or_add_trPr()
        trp.append(X('w:cantSplit'))
        if i==0:trp.append(X('w:tblHeader'))
        for j,(cell,txt) in enumerate(zip(tr.cells,row)):
            cell.width=tb.columns[j].width
            cell.vertical_alignment=V.CENTER
            fill='1C4D70' if not i else ('F0F5F8' if i%2 else 'FFFFFF')
            cell._tc.get_or_add_tcPr().append(attr('w:shd',fill=fill))
            p=cell.paragraphs[0]
            p.paragraph_format.space_after=Pt(0)
            p.paragraph_format.keep_with_next=i==0
            p.paragraph_format.line_spacing=1.06
            if j in nums:p.alignment=P.RIGHT
            if isinstance(txt,tuple):link(p,*txt)
            else:font(p.add_run(txt),size,i==0,'黑体' if not i else '宋体','FFFFFF' if not i else '102C40')
    return tb
count=0
def mexpr(s):
    nodes=[]
    while s:
        if s[0]=='@':
            end=s.index('@',1)
            num,den=s[1:end].split('/')
            f=X('m:f')
            for key,expr in [('num',num),('den',den)]:
                ch=X('m:'+key)
                ch.extend(mexpr(expr))
                f.append(ch)
            nodes.append(f)
            s=s[end+1:]
        elif s[0] in '_^':
            tag='sub' if s[0]=='_' else 'sup'
            ix=s.index('}')
            assert s[1]=='{',s
            sub=X('m:s'+tag.capitalize())
            base=X('m:e')
            base.append(nodes.pop())
            sub.append(base)
            arg=X('m:'+tag)
            arg.extend(mexpr(s[2:ix]))
            sub.append(arg)
            nodes.append(sub)
            s=s[ix+1:]
        else:
            item=re.match(r'[^@_^]+',s)[0]
            s=s[len(item):]
            parts=[item[:-1],item[-1]] if s and s[0] in '_^' and len(item)>1 else [item]
            for part in parts:
                run=X('m:r')
                mp=X('m:rPr')
                mp.append(attr('m:sty',val='p'))
                run.append(mp)
                prop=X('w:rPr')
                prop.append(attr('w:rFonts',ascii='Cambria Math',hAnsi='Cambria Math'))
                prop.append(attr('w:sz',val='24'))
                run.append(prop)
                tx=X('m:t')
                tx.set(qn('xml:space'),'preserve')
                tx.text=part
                run.append(tx)
                nodes.append(run)
    return nodes
def eq(form):
    global count
    count+=1
    par=d.add_paragraph()
    fmt=par.paragraph_format
    fmt.space_after=Pt(6)
    fmt.space_before=Pt(1)
    fmt.line_spacing=1.05
    fmt.keep_together=True
    from docx.enum.text import WD_TAB_ALIGNMENT
    fmt.tab_stops.add_tab_stop(Inches(3.12),WD_TAB_ALIGNMENT.CENTER)
    fmt.tab_stops.add_tab_stop(Inches(6.46),WD_TAB_ALIGNMENT.RIGHT)
    par.add_run('\t')
    o=X('m:oMath')
    o.extend(mexpr(form))
    par._p.append(o)
    font(par.add_run(f'\t({count})'),10.5,color='496175')
p=newp
header=sec.header.paragraphs[0]
header.alignment=P.RIGHT
font(header.add_run('交通运输毕业设计　　高速公路合流区混合交通控制'),9.5,False,'宋体','506473')
footer=sec.footer.paragraphs[0]
footer.alignment=P.CENTER
footer._p.append(attr('w:fldSimple',instr='PAGE'))
for file in sorted(folder.glob('part*.py')):exec(compile(file.read_text(encoding='utf-8'),str(file),'exec'))
d.core_properties.title='考虑社会价值取向的高速公路匝道汇入决策与控制'
d.core_properties.author='交通运输毕业设计'
path=output/'高速公路匝道汇入控制技术方案_交互感知选隙与连续放行.docx'
d.save(path)
print(path,count,len(d.tables))

