from copy import deepcopy
from pathlib import Path
import posixpath
import re
from uuid import uuid4
from zipfile import ZipFile

from lxml import etree as ET

root = Path.cwd()
source = Path.home() / 'Desktop/科研/毕设/文献/2026.12.04/高速公路匝道汇入控制方案汇报.pptx'
script = root / 'output/高速公路匝道汇入控制方案_逐页汇报讲稿_框架讲解版.docx'
output = root / 'output/高速公路匝道汇入控制方案汇报_含逐页讲稿.pptx'
draft = root / '.svo-visual-redesign/slide-notes-draft.pptx'

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PACKAGE_REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CONTENT_TYPES = 'http://schemas.openxmlformats.org/package/2006/content-types'
NS = {'a': A, 'p': P, 'w': W}

def q(uri, name):
    return f'{{{uri}}}{name}'

def serialize(element):
    return ET.tostring(element, encoding='utf-8', xml_declaration=True, standalone=True)

def note_body(note):
    (body,) = note.xpath(
        './p:cSld/p:spTree/p:sp[p:nvSpPr/p:nvPr/p:ph[@type="body"]]/p:txBody',
        namespaces=NS,
    )
    return body

def replace_note_text(note, paragraphs):
    body = note_body(note)
    for older in body.findall(q(A, 'p')):
        body.remove(older)
    for text in paragraphs:
        paragraph = ET.SubElement(body, q(A, 'p'))
        run = ET.SubElement(paragraph, q(A, 'r'))
        ET.SubElement(run, q(A, 't')).text = text

sections = {}
page = None
with ZipFile(script) as z:
    document = ET.fromstring(z.read('word/document.xml'))
    for paragraph in document.xpath('./w:body/w:p', namespaces=NS):
        text = ''.join(paragraph.xpath('.//w:t/text()', namespaces=NS)).strip()
        if not text:
            continue
        heading = re.match(r'^第\s*(\d+)\s*页', text)
        if heading and paragraph.find('./w:pPr/w:pStyle', NS) is not None and paragraph.find('./w:pPr/w:pStyle', NS).get(q(W, 'val')) == '4':
            page = int(heading.group(1))
            assert page not in sections
            sections[page] = []
            continue
        style = paragraph.find('./w:pPr/w:pStyle', NS)
        if style is not None and style.get(q(W, 'val')) in {'3', '4'}:
            page = None
        if page is not None:
            sections[page].append(text)
assert sorted(sections) == list(range(1, 17))
assert all(sections.values())
assert '右边三步' in ' '.join(sections[4])
assert all('答辩前核对' not in part for parts in sections.values() for part in parts)

replacements = {}
added = {}
notes_by_slide = []
with ZipFile(source) as z:
    pres = ET.fromstring(z.read('ppt/presentation.xml'))
    links = ET.fromstring(z.read('ppt/_rels/presentation.xml.rels'))
    targets = {link.get('Id'): link.get('Target') for link in links}
    slides = [
        posixpath.normpath('ppt/' + targets[ref.get(q(OFFICE_REL, 'id'))])
        for ref in pres.xpath('./p:sldIdLst/p:sldId', namespaces=NS)
    ]
    assert len(slides) == len(sections)
    for page, location in enumerate(slides, 1):
        directory, name = posixpath.split(location)
        relationship_file = f'{directory}/_rels/{name}.rels'
        page_rels = ET.fromstring(z.read(relationship_file))
        edge = next((rel for rel in page_rels if rel.get('Type') == OFFICE_REL + '/notesSlide'), None)

        if edge is None:
            assert page == 1
            note_location = 'ppt/notesSlides/notesSlide16.xml'
            assert note_location not in z.namelist()
            note = ET.fromstring(z.read('ppt/notesSlides/notesSlide1.xml'))
            for field in note.xpath('.//a:fld[@type="slidenum"]', namespaces=NS):
                field.set('id', '{' + str(uuid4()).upper() + '}')
                t = field.find(q(A, 't'))
                if t is not None:
                    t.text = '1'
            nr = ET.fromstring(z.read('ppt/notesSlides/_rels/notesSlide1.xml.rels'))
            for rel in nr:
                if rel.get('Type') == OFFICE_REL + '/slide':
                    rel.set('Target', posixpath.relpath(location, 'ppt/notesSlides'))
            added['ppt/notesSlides/_rels/notesSlide16.xml.rels'] = serialize(nr)
            used = {rel.get('Id') for rel in page_rels}
            id_number = next(i for i in range(1, 100) if f'rId{i}' not in used)
            ET.SubElement(page_rels, q(PACKAGE_REL, 'Relationship'), Id=f'rId{id_number}',
                          Type=OFFICE_REL + '/notesSlide', Target=posixpath.relpath(note_location, directory))
            replacements[relationship_file] = serialize(page_rels)
            types = ET.fromstring(z.read('[Content_Types].xml'))
            ET.SubElement(types, q(CONTENT_TYPES, 'Override'), PartName='/' + note_location,
                          ContentType='application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml')
            replacements['[Content_Types].xml'] = serialize(types)
            note_store = added
        else:
            note_location = posixpath.normpath(posixpath.join(directory, edge.get('Target')))
            note = ET.fromstring(z.read(note_location))
            note_store = replacements

        replace_note_text(note, sections[page])
        note_store[note_location] = serialize(note)
        notes_by_slide.append(note_location)

    with ZipFile(draft, 'w') as out:
        for entry in z.infolist():
            out.writestr(deepcopy(entry), replacements[entry.filename] if entry.filename in replacements else z.read(entry))
        for name, body in added.items():
            out.writestr(name, body, compress_type=8)

    with ZipFile(draft) as final:
        assert final.testzip() is None
        assert all(final.read(path) == z.read(path) for path in slides)
        assert len(notes_by_slide) == len(set(notes_by_slide))
        for page, note_location in enumerate(notes_by_slide, 1):
            body = note_body(ET.fromstring(final.read(note_location)))
            saved = [''.join(p.xpath('.//a:t/text()', namespaces=NS)) for p in body.findall(q(A, 'p'))]
            assert saved == sections[page], (page, saved)
        for path in set(z.namelist()) - replacements.keys():
            assert final.read(path) == z.read(path), path

draft.replace(output)
print(f'Verified {len(slides)} slides with {sum(map(len, sections.values()))} note paragraphs')




