"""Parse report tables without ever retaining student names or report headers."""
import re
from html.parser import HTMLParser
from collections import Counter
from datetime import datetime
from .client import IncompleteReport


class Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []; self.row = []; self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr': self.row = []
        if tag in ('td', 'th'): self.cell = ''
        if tag == 'br' and self.cell is not None: self.cell += ' '

    def handle_data(self, data):
        if self.cell is not None: self.cell += data

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(' '.join(self.cell.split())); self.cell = None
        if tag == 'tr' and self.row: self.rows.append(self.row)


def rows(html):
    p = Tables(); p.feed(html)
    return p.rows


def finals(html):
    result = {}
    for r in rows(html):
        if len(r) >= 3 and r[0].isdigit() and r[1]:
            result[r[1]] = r[2:]
    if not result:
        raise IncompleteReport()
    return result


def period_averages(html, subjects):
    result = {}
    data = rows(html)
    if not any(r and r[0] == 'Предмет' and any('Средн.' in c for c in r) for r in data):
        raise IncompleteReport()
    for r in data:
        name = r[0].split('/', 1)[0] if r else ''
        if len(r) >= 3 and name in subjects:
            value = r[-2]
            if value and not re.fullmatch(r'[1-5](?:[.,]\d+)?', value):
                raise IncompleteReport()
            result[name] = None if name in result else (value.replace(',', '.') if value else None)
    if set(result) != set(subjects):
        raise IncompleteReport()
    return result


def period_counts(html, subjects):
    result = {name: Counter() for name in subjects}
    for r in rows(html):
        name = r[0].split('/', 1)[0] if r else ''
        if len(r) >= 3 and name in result:
            for cell in r[1:-2]:
                result[name].update(re.findall(r'(?<!\d)[1-5](?!\d)', cell))
    return result


ALIASES = {'алг': 'алгебра и начала математического анализа', 'вис': 'вероятность и статистика', 'игм': 'избранные главы математики',
    'ип': 'индивидуальный проект', 'обзр': 'основы безопасности и защиты родины',
    'фк3': 'физическая культура (звс, ивс, плавание, ритмика)', 'англ.яз.': 'иностранный язык (английский)', 'инф.': 'информатика',
    'лит-ра': 'литература', 'об щ.': 'обществознание', 'общ.': 'обществознание',
    'рус.яз.': 'русский язык', 'физ.': 'физика', 'физ-ра': 'физкультура'}


def subject_match(abbr, subjects):
    full = ALIASES.get(abbr.casefold())
    if full:
        matches = [s for s in subjects if s.casefold() == full]
    else:
        key = re.sub(r'[^а-яa-z0-9ё]', '', abbr.casefold())
        matches = [s for s in subjects if re.sub(r'[^а-яa-z0-9ё]', '', s.casefold()).startswith(key)] if key else []
    return matches[0] if len(matches) == 1 else None


def averages(html, subjects):
    data = rows(html); result = {}
    # StudentAverageMark, MarksType=B: headers, simple average row, weighted row.
    index = next((i for i, r in enumerate(data) if r and 'ср.' in r[0].casefold() and 'балл' in r[0].casefold()), None)
    if index is None or index < 1:
        raise IncompleteReport()
    header, weighted = data[index-1], data[index]
    if len(header) != len(weighted):
        raise IncompleteReport()
    for abbr, value in zip(header[1:], weighted[1:]):
        name = subject_match(abbr, subjects)
        if not value:
            continue
        if not name or not re.fullmatch(r'[2-5](?:[.,]\d+)?', value):
            raise IncompleteReport()
        result[name] = value.replace(',', '.')
    return result


def assigned(html):
    data = rows(html)
    if not any(r and r[0].casefold() == 'тип задания' for r in data):
        if any(s in html.casefold() for s in ('нет отметок за этот период', 'нет сведений за этот период')):
            return []
        raise IncompleteReport()
    result = []
    for r in data:
        if len(r) < 5:
            continue
        try:
            dates = [next(datetime.strptime(v, fmt).date().isoformat() for fmt in ['%d.%m.%y', '%d.%m.%Y'] if _valid_date(v, fmt)) for v in r[2:4]]
        except (ValueError, StopIteration):
            continue
        if re.fullmatch('[1-5]', r[4]):
            result.append({'type': r[0], 'lesson_date': dates[0], 'set_date': dates[1], 'value': r[4]})
    return result


def _valid_date(value, fmt):
    try: datetime.strptime(value, fmt); return True
    except ValueError: return False


def reconcile(marks, report):
    # Independent official report protects against truncated/empty diary responses.
    a = Counter((m['lesson_date'], m['value']) for m in marks)
    b = Counter((m['lesson_date'], m['value']) for m in report)
    if a != b:
        raise IncompleteReport()
    for m in marks:
        candidates = [r for r in report if (r['lesson_date'], r['value']) == (m['lesson_date'], m['value'])]
        # A non-unique match must never invent a mark's publication date.
        dates = {r['set_date'] for r in candidates}
        m['set_date'] = next(iter(dates)) if len(dates) == 1 else None
