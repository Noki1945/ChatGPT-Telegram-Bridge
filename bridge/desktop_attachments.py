"""Bounded local reads; attachments are never uploaded to an external model."""
import base64,io
from pathlib import Path
from PIL import Image,ImageOps
from .media import document_parts,MAX_BYTES

EXTENSIONS={'.jpg','.jpeg','.png','.webp','.pdf','.docx','.txt'}

def text_chunks(text,budget):
    chunk=[];size=0
    for char in text:
        n=len(char.encode('utf-8'))
        if size+n>budget:
            yield ''.join(chunk);chunk=[];size=0
        chunk.append(char);size+=n
    if chunk:yield ''.join(chunk)

def read_attachment(path):
    path=Path(path)
    if path.suffix.lower() not in EXTENSIONS:raise ValueError('Поддерживаются JPG, PNG, WEBP, PDF, DOCX и TXT.')
    with path.open('rb') as stream:raw=stream.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:raise ValueError('Файл превышает 18 МБ: '+path.name)
    if path.suffix.lower() in {'.jpg','.jpeg','.png','.webp'}:
        with Image.open(io.BytesIO(raw)) as source:
            if source.width*source.height>24_000_000:raise ValueError('Фото больше 24 Мп: '+path.name)
            image=ImageOps.exif_transpose(source).convert('RGB');image.thumbnail((2048,2048))
            output=io.BytesIO();image.save(output,format='JPEG',quality=90)
        return {'image_url':'data:image/jpeg;base64,'+base64.b64encode(output.getvalue()).decode('ascii')}
    parts=document_parts(raw,path.name)
    if any(part.get('type')!='input_text' for part in parts):
        raise ValueError('В PDF нет извлекаемого текста. Отправьте страницы как фотографии: '+path.name)
    return {'text':'\n'.join(part['text'] for part in parts)}
