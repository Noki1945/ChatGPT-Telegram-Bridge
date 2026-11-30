"""Import only creators proven by original /0 updates in the local private DB."""
import json
from pathlib import Path
import re
import sqlite3
import sys
import httpx
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bridge.storage import data_dir
from bridge.secrets import Vault


def main():
    vault = Vault(data_dir() / 'secrets.dpapi')
    connection = vault.get('cloud:connection')
    if not connection:
        raise ValueError('Cloud connection required')
    db = sqlite3.connect((data_dir() / 'bridge.db').as_uri() + '?mode=ro', uri=True)
    events = []
    for event, raw in db.execute('SELECT id,payload FROM inbox ORDER BY id'):
        message = json.loads(raw)
        if not re.match(r'^/0(?:@\w+)?(?:\s|$)', message.get('text', '')):
            continue
        author = message.get('from', {})
        chat = message.get('chat', {}).get('id')
        link = db.execute('SELECT dialog FROM links WHERE chat=? AND message=?', (chat, message.get('message_id'))).fetchone()
        if not link or not author.get('id'):
            continue
        events.append(dict(chat=chat, dialog=link[0], user_id=author['id'], username=author.get('username'), seen=message.get('date', 0)*1000 or event))
    db.close()
    imported = 0
    with httpx.Client(timeout=45, headers={'Authorization': 'Bearer ' + vault.get('cloud:admin_secret')}) as client:
        for i in range(0, len(events), 100):
            response = client.post(connection['url']+'/admin/import-creators', json={'events': events[i:i+100]})
            response.raise_for_status(); imported += response.json()['count']
        client.post(connection['url']+'/admin/history-index', json={}).raise_for_status()
    print('Proven local creation events imported:', imported, '; cloud history indexing queued. No IDs printed.')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('History indexing failed; sensitive error details suppressed.')
