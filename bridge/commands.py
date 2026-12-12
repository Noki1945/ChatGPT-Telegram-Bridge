import re
import unicodedata

RESERVED = {'h', 'start', 'l', 's', 'm', 't', 'w', 'n', 'g', 'ga', 'gc', 'gu', 'gh', 'gn', 'gs'}
RESERVED.update({'gm', *(f'g{i}' for i in range(1,8))})
from .bot_menu import PAGE_COMMANDS
RESERVED.update(PAGE_COMMANDS)
RESERVED.add('q')
RESERVED.update(('r','rc','warm'))


def normalize_title(title):
    return ' '.join(unicodedata.normalize('NFKC', title).casefold().split())


def parse_command(text):
    if not text.startswith('/'):
        return None
    match = re.fullmatch(r'/(g[1-7]|[a-z]+|\d+)(?:@\w+)?(?:\s+(.*))?', text, re.S)
    if match and (match[1] in RESERVED or match[1].isdigit()):
        return match[1], match[2] or ''
    title, sep, prompt = text[1:].partition('|')
    return 'title', (title.strip(), prompt.strip() if sep else '')


def reasoning_levels(model):
    values = []
    for item in model.get('supported_reasoning_levels', []):
        value = item.get('effort') or item.get('reasoning_effort') if isinstance(item, dict) else item
        if isinstance(value, str) and value and value not in values:
            values.append(value)
    return values


def resolve_effort(model, preferred='low'):
    levels = reasoning_levels(model)
    if preferred in levels:
        return preferred
    default = model.get('default_reasoning_level', '')
    return default if default in levels else ''
