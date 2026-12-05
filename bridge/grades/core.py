"""Deterministic calculations. No model, personal identity or network here."""
import hashlib
import json
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

TARGET = Decimal('4.5')
PROMPT = ('Ты формируешь максимально краткую сводку школьной успеваемости. '
    'Сначала перечисли новые, исправленные и удалённые оценки. Затем перечисли исключительно '
    'предметы со средним баллом ниже 4,5: только средний балл и число пятёрок веса 10 до 4,5. '
    'Полные списки оценок не повторяй. Коэффициент изменённой оценки пиши нижним индексом. Используй только предоставленные '
    'расчёты. Не добавляй приветствия, советы, пояснения и лишний текст. '
    'Ответ должен быть удобен для чтения на Apple Watch. '
    'Верни предоставленный текст отчёта, сохранив все факты и числа без изменений.')


def decimal(value):
    d = Decimal(str(value).replace(',', '.'))
    if not d.is_finite():
        raise ValueError('Non-finite grade value')
    return d


def fmt(value):
    return 'н/д' if value is None else str(decimal(value).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)).replace('.', ',')


def stats(subject, five_weight='10'):
    marks = [m for m in subject['marks'] if str(m['value']) in ('1', '2', '3', '4', '5')]
    total = sum((decimal(m['value']) for m in marks), Decimal(0))
    mean = total / len(marks) if marks else None
    known = bool(marks) and all(m.get('weight') is not None for m in marks)
    weighted = None; needed = None
    if known:
        w = sum((decimal(m['weight']) for m in marks), Decimal(0))
        points = sum((decimal(m['weight'])*decimal(m['value']) for m in marks), Decimal(0))
        if w <= 0 or any(decimal(m['weight']) <= 0 for m in marks):
            raise ValueError('Invalid grade weight')
        weighted = points / w
        future = decimal(five_weight)
        if future <= 0:
            raise ValueError('Invalid future weight')
        needed = max(0, int(((TARGET*w-points)/((5-TARGET)*future)).to_integral_value(rounding=ROUND_CEILING)))
    official = subject.get('official_weighted')
    discrepancy = known and official is not None and abs(weighted-decimal(official)) > Decimal('.005')
    # Never substitute an unweighted mean for an unknown weighted mean.
    return {'mean': str(mean) if mean is not None else None,
        'weighted': str(weighted) if weighted is not None else None,
        'needed': needed, 'known_weights': known, 'discrepancy': bool(discrepancy)}


def changes(previous, current):
    if previous is None or previous['period'] != current['period']:
        return [{'kind': 'baseline', 'subject': '', 'before': None, 'after': None}]
    result = []
    old = {m['key']: (s['name'], m) for s in previous['subjects'] for m in s['marks']}
    new = {m['key']: (s['name'], m) for s in current['subjects'] for m in s['marks']}
    for key in sorted(old.keys() | new.keys()):
        a = old.get(key); b = new.get(key)
        if a and b and a[0] == b[0] and {k: v for k, v in a[1].items() if k not in ('set_date', 'id')} == {k: v for k, v in b[1].items() if k not in ('set_date', 'id')}:
            continue
        result.append({'kind': 'new' if a is None else 'deleted' if b is None else 'corrected',
            'subject': (b or a)[0], 'before': a[1] if a else None, 'after': b[1] if b else None})
    before_subjects = {s['name']: s for s in previous['subjects']}
    for s in current['subjects']:
        old_s = before_subjects.get(s['name'])
        if old_s and (s.get('official_weighted') != old_s.get('official_weighted') or s.get('finals') != old_s.get('finals')):
            result.append({'kind': 'summary', 'subject': s['name'], 'before': None, 'after': None})
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def mark_text(mark):
    weight = '?' if mark.get('weight') is None else str(mark['weight']).replace('.', ',')
    return str(mark['value'])+weight.translate(str.maketrans('0123456789,.-?', '₀₁₂₃₄₅₆₇₈₉‚․₋?'))


def report(snapshot, delta=(), all_subjects=False, five_weight='10', previous=None):
    lines = []
    if any(d['kind'] == 'baseline' for d in delta):
        lines.append('Стартовый отчёт')
    meaningful = [d for d in delta if d['kind'] != 'baseline']
    running = {s['name']: dict(s, marks=list(s['marks'])) for s in (previous or {}).get('subjects', [])}
    if meaningful:
        lines.append('Изменения:')
        for d in meaningful:
            a, b = d['before'], d['after']
            if d['kind'] == 'summary':
                text = 'изменён средний балл или итог'
            elif a is None:
                text = '+'+mark_text(b)
            elif b is None:
                text = 'удалена '+mark_text(a)
            else:
                text = mark_text(a)+' → '+mark_text(b)
            if previous and d['kind'] == 'new':
                old_s = running.get(d['subject'])
                new_s = next((s for s in snapshot['subjects'] if s['name'] == d['subject']), None)
                if old_s and new_s:
                    # Incremental average for THIS mark, not the combined batch.
                    partial = dict(old_s, marks=old_s['marks']+[b])
                    text += ' | ср. '+fmt(stats(old_s, five_weight)['weighted'])+' → '+fmt(stats(partial, five_weight)['weighted'])
                    running[d['subject']] = partial
            lines.append(d['subject']+': '+text)
    lines.append('Все оценки:' if all_subjects else 'Ниже 4,5:')
    selected = 0
    for s in snapshot['subjects']:
        st = stats(s, five_weight)
        value = st['weighted'] or s.get('official_weighted')
        if not all_subjects and (value is None or decimal(value) >= TARGET):
            continue
        selected += 1
        marks = ' '.join(mark_text(m) for m in s['marks']) or 'нет оценок'
        needed = '?' if st['needed'] is None else str(st['needed'])
        future = mark_text({'value': '5', 'weight': five_weight})
        text = f"{s['name']}: {fmt(value)} | до 4,5: {needed} × {future}"
        if all_subjects:
            text = f"{s['name']}: {marks}\nср. {fmt(value)} | до 4,5: {needed} × {future}"
            text += ' | обычный ср. '+fmt(st['mean'])
            finals = [str(x) for x in s.get('finals', []) if x]
            if finals:
                text += ' | итоги: '+', '.join(finals)
        if not st['known_weights'] and s['marks']:
            text += ' | веса не подтверждены'
        if st['discrepancy']:
            text += ' | в дневнике '+fmt(s['official_weighted'])+' — расхождение'
        lines.append(text)
    if not selected:
        lines.append('Нет.' if all(s.get('official_weighted') is not None or stats(s)['weighted'] is not None or not s['marks'] for s in snapshot['subjects']) else 'Есть предметы с неизвестными весами; расчёт неполон.')
    if all_subjects and snapshot.get('warnings'):
        lines.append('; '.join(snapshot['warnings']))
    return '\n'.join(lines)


def model_payload(snapshot, delta, text, five_weight='10'):
    # Explicit projection: no IDs, dates of birth, account, school or session.
    return {'changes': [{'kind': d['kind'], 'subject': d['subject'],
        'before': d['before']['value'] if d['before'] else None,
        'after': d['after']['value'] if d['after'] else None} for d in delta],
        'subjects': [{'name': s['name'],
            **stats(s, five_weight)} for s in snapshot['subjects']], 'report': text}


def verified_summary(candidate, authoritative):
    # Formatting is optional; a model may never change/omit a number or subject.
    return candidate if ' '.join(candidate.split()) == ' '.join(authoritative.split()) else authoritative
