from pathlib import Path
import pypdfium2 as pdf
from PIL import Image
base=Path(__file__).parent
doc=pdf.PdfDocument(base/'review.pdf')
for num,page in enumerate(doc,1):
    layer=page.get_textpage()
    text=layer.get_text_range()
    lines=text.splitlines()
    bmp=page.render(scale=1.35)
    img=bmp.to_pil()
    img.save(base/f'p{num}.png')
    content=img.convert('L').crop((0,86,img.width,img.height-86)).point(lambda x:255 if x<180 else 0)
    print(num,len(text),content.getbbox(),lines[1][:33],lines[-2][-33:])

