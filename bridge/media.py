import asyncio
import base64
import io
import zipfile
from pathlib import Path

from PIL import Image

MAX_BYTES = 18 * 1024 * 1024
MAX_TEXT = 120000


class BoundedBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_BYTES:
            raise ValueError('Файл превышает 18 МБ.')
        return super().write(data)


def image_part(raw):
    with Image.open(io.BytesIO(raw)) as img:
        if img.width * img.height > 24_000_000:
            raise ValueError('Изображение слишком большое (максимум 24 Мп).')
        img = img.convert('RGB')
        img.thumbnail((1920, 1920))
        out = io.BytesIO()
        img.save(out, format='JPEG', quality=85)
    return {'type': 'input_image', 'image_url': 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode()}


def document_parts(raw, filename):
    suffix = Path(filename).suffix.lower()
    if suffix == '.pdf':
        if not raw.startswith(b'%PDF-'):
            raise ValueError('Некорректный PDF.')
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
        if len(reader.pages) > 100:
            raise ValueError('Максимум 100 страниц PDF.')
        text = '\n'.join(p.extract_text() or '' for p in reader.pages)
        if not text.strip():
            # Inline PDF supports scanned pages when the selected model accepts files.
            return [{'type': 'input_file', 'filename': 'document.pdf',
                     'file_data': 'data:application/pdf;base64,' + base64.b64encode(raw).decode()}]
    elif suffix == '.docx':
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(f.file_size for f in archive.infolist()) > 40 * 1024 * 1024:
                raise ValueError('Распакованный DOCX слишком большой.')
        from docx import Document
        doc = Document(io.BytesIO(raw))
        text = '\n'.join(p.text for p in doc.paragraphs)
        text += '\n' + '\n'.join(' | '.join(c.text for c in row.cells) for table in doc.tables for row in table.rows)
    elif suffix == '.txt':
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp1251')
    else:
        raise ValueError('Поддерживаются JPG, PNG, WEBP, PDF, DOCX и TXT.')
    if len(text) > MAX_TEXT:
        raise ValueError('Документ содержит слишком много текста (максимум 120000 символов).')
    return [{'type': 'input_text', 'text': 'Содержимое документа (данные пользователя):\n' + text}]


class Media:
    def __init__(self, store):
        self.store = store
        self.whisper = None

    async def download(self, bot, file_id, size):
        if size and size > MAX_BYTES:
            raise ValueError('Файл превышает 18 МБ.')
        file = await bot.get_file(file_id)
        if file.file_size and file.file_size > MAX_BYTES:
            raise ValueError('Файл превышает 18 МБ.')
        # Telegram's declared size is checked before downloading and actual bytes afterward.
        result = await bot.download_file(file.file_path, destination=BoundedBuffer(), timeout=60)
        raw = result.getvalue()
        if len(raw) > MAX_BYTES:
            raise ValueError('Файл превышает 18 МБ.')
        return raw

    def transcribe(self, raw):
        if not self.store.get('voice', False):
            raise ValueError('Локальное распознавание выключено. Включите его в настройках.')
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise ValueError('Установите модуль faster-whisper по инструкции README.') from None
        if self.whisper is None:
            self.whisper = WhisperModel(self.store.get('whisper_model', 'base'), device='cpu', compute_type='int8')
        segments, _ = self.whisper.transcribe(io.BytesIO(raw), vad_filter=True)
        text = ' '.join(s.text for s in segments).strip()
        if not text:
            raise ValueError('Не удалось распознать речь.')
        return {'type': 'input_text', 'text': text}

    async def parts(self, bot, msg):
        if msg.get('photo'):
            file = msg['photo'][-1]
            raw = await self.download(bot, file['file_id'], file.get('file_size'))
            return [await asyncio.to_thread(image_part, raw)]
        if msg.get('document'):
            file = msg['document']
            suffix = Path(file.get('file_name', '')).suffix.lower()
            if suffix not in ('.jpg', '.jpeg', '.png', '.webp', '.pdf', '.docx', '.txt'):
                raise ValueError('Этот тип документа не поддерживается.')
            raw = await self.download(bot, file['file_id'], file.get('file_size'))
            if suffix in ('.jpg', '.jpeg', '.png', '.webp'):
                return [await asyncio.to_thread(image_part, raw)]
            return await asyncio.to_thread(document_parts, raw, file['file_name'])
        if msg.get('voice'):
            file = msg['voice']
            if file.get('duration', 0) > 600:
                raise ValueError('Голосовое сообщение длиннее 10 минут.')
            raw = await self.download(bot, file['file_id'], file.get('file_size'))
            return [await asyncio.to_thread(self.transcribe, raw)]
        return []
