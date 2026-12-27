import json
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
base, output = map(Path,sys.argv[1:])
dois=json.loads(Path('gmm-framework-build/module-dois.json').read_text(encoding='utf-8'))
main='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
rel='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
pkg='http://schemas.openxmlformats.org/package/2006/relationships'
part='xl/worksheets/sheet1.xml'
rel_part='xl/worksheets/_rels/sheet1.xml.rels'
ET.register_namespace('',main)
ET.register_namespace('r',rel)
with zipfile.ZipFile(base) as src:
    sheet=ET.fromstring(src.read(part))
    relations=ET.fromstring(src.read(rel_part)) if rel_part in src.namelist() else ET.Element(f'{{{pkg}}}Relationships')
    links=ET.Element(f'{{{main}}}hyperlinks')
    following={'printOptions','pageMargins','pageSetup','headerFooter','rowBreaks','colBreaks','customProperties','cellWatches','ignoredErrors','smartTags','drawing','legacyDrawing','legacyDrawingHF','picture','oleObjects','controls','webPublishItems','tableParts','extLst'}
    index=next((i for i,e in enumerate(sheet) if e.tag.split('}')[-1] in following),len(sheet))
    sheet.insert(index,links)
    for row,doi in enumerate(dois,7):
        key=f'rIdPaper{row}'
        ET.SubElement(links,f'{{{main}}}hyperlink',{'ref':f'K{row}',f'{{{rel}}}id':key})
        ET.SubElement(relations,f'{{{pkg}}}Relationship',{'Id':key,'Type':rel+'/hyperlink','Target':'https://doi.org/'+doi,'TargetMode':'External'})
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            if name not in {part,rel_part}:
                dst.writestr(name,src.read(name))
        dst.writestr(part,ET.tostring(sheet,encoding='utf-8',xml_declaration=True))
        dst.writestr(rel_part,ET.tostring(relations,encoding='utf-8',xml_declaration=True))
with zipfile.ZipFile(output) as result:
    assert result.testzip() is None
    s=ET.fromstring(result.read(part))
    targets={el.get('Id'):el.get('Target') for el in ET.fromstring(result.read(rel_part))}
    assert [targets[el.get(f'{{{rel}}}id')] for el in s.find(f'{{{main}}}hyperlinks')]==['https://doi.org/'+doi for doi in dois]
    assert len(s.findall(f'.//{{{main}}}sheetData/{{{main}}}row'))>=14
    print(f'Verified {len(dois)} DOI hyperlinks')

