"""Private provisioning through stdin + Windows DPAPI, never through git files."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge.storage import data_dir
from bridge.secrets import Vault


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['secrets', 'bootstrap', 'activate', 'status'])
    parser.add_argument('--url', required=True)
    parser.add_argument('--node', default='node')
    args = parser.parse_args()
    if not args.url.startswith('https://') or not args.url.endswith('.workers.dev'):
        raise ValueError('Use your HTTPS workers.dev URL without trailing slash')
    vault = Vault(data_dir() / 'secrets.dpapi')
    if args.action == 'secrets':
        values = {}
        for name in ['ADMIN_SECRET', 'DESKTOP_SECRET', 'WEBHOOK_SECRET', 'CREDENTIAL_KEY']:
            key = 'cloud:' + name.lower()
            value = vault.get(key)
            if not value:
                value = base64.b64encode(secrets.token_bytes(32)).decode() if name == 'CREDENTIAL_KEY' else secrets.token_urlsafe(32)
                vault.set(key, value)
            values[name] = value
        values['TELEGRAM_TOKEN'] = vault.get('telegram')
        if not values['TELEGRAM_TOKEN']:
            raise ValueError('Configure your own bot in the Windows application first')
        result = subprocess.run([args.node, str(ROOT / 'cloud/node_modules/wrangler/bin/wrangler.js'), 'secret', 'bulk', '--config', str(ROOT / 'cloud/wrangler.toml')],
                                input=json.dumps(values), text=True, capture_output=True, cwd=ROOT)
        if result.returncode:
            raise ValueError('Secret upload failed; native output suppressed to protect credentials')
        print('Secrets uploaded; values stored only in Windows DPAPI and Cloudflare secrets.')
        return
    with httpx.Client(timeout=90, headers={'Authorization': 'Bearer ' + vault.get('cloud:admin_secret')}) as client:
        if args.action == 'status':
            response = client.get(args.url + '/health'); response.raise_for_status(); print(response.json()); return
        if args.action == 'bootstrap':
            source = sqlite3.connect((data_dir() / 'bridge.db').as_uri() + '?mode=ro', uri=True)
            source.row_factory = sqlite3.Row
            if source.execute("SELECT COUNT(*) FROM inbox WHERE status IN ('pending','running')").fetchone()[0]:
                raise ValueError('Finish pending desktop messages first')
            # Consistent local snapshot, outside the repository. Credentials remain DPAPI protected.
            backup = sqlite3.connect(data_dir() / 'before-cloud.db')
            source.backup(backup); backup.close()
            settings = {r['key']: json.loads(r['value']) for r in source.execute('SELECT * FROM settings')}
            keys = ['account','user_id','group_id','group_all','model','effort','web','global_prompt','context_bytes','wait_caption']
            payload = {'config': {k: settings[k] for k in keys if k in settings}}
            account = settings['account']
            payload['credentials'] = vault.get('account:' + account)
            if not payload['credentials']:
                raise ValueError('Sign in to ChatGPT first')
            ids = [r[0] for r in source.execute('SELECT id FROM dialogs WHERE account=?', (account,))]
            for table in ['dialogs','messages','active','links']:
                rows = [dict(r) for r in source.execute('SELECT * FROM ' + table)]
                payload[table] = [r for r in rows if (r.get('account') == account if table in ('dialogs','active') else r['dialog'] in ids)]
            source.close()
            response = client.post(args.url + '/admin/bootstrap', json=payload)
            if response.status_code != 200:
                raise ValueError('Bootstrap failed; no credentials printed')
            print('Cloud initialized with selected account and dialogue snapshot.')
            return
        if args.action == 'activate':
            health = client.get(args.url + '/health'); health.raise_for_status()
            if not health.json().get('configured'):
                raise ValueError('Bootstrap first')
            vault.set('cloud:connection', {'url': args.url, 'desktop_secret': vault.get('cloud:desktop_secret')})
            # Never drop Telegram's pending updates during migration.
            response = client.post('https://api.telegram.org/bot' + vault.get('telegram') + '/setWebhook', json={
                'url': args.url + '/telegram', 'secret_token': vault.get('cloud:webhook_secret'),
                'allowed_updates': ['message','callback_query'], 'max_connections': 1, 'drop_pending_updates': False})
            if response.status_code != 200 or not response.json().get('ok'):
                raise ValueError('Webhook setup failed')
            print('Cloud webhook activated. Restart the updated desktop app for heartbeat.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(str(exc) if isinstance(exc, ValueError) else 'Cloud setup failed; sensitive error details suppressed.', file=sys.stderr)
        sys.exit(1)
