"""Explicit transfer of diary credentials to your own Cloudflare Secrets via stdin."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge.storage import data_dir
from bridge.secrets import Vault


def main():
    parser = argparse.ArgumentParser(description='Grade Monitor: облачные Secrets и конфигурация')
    parser.add_argument('--cloud-secrets', action='store_true')
    parser.add_argument('--enable', action='store_true')
    parser.add_argument('--disable', action='store_true')
    parser.add_argument('--ai-brief', action='store_true', help='Разрешить краткую сводку без жёсткого server-side лимита 500')
    parser.add_argument('--mode', choices=['auto','desktop','cloud'])
    parser.add_argument('--node', default='node')
    args = parser.parse_args()
    if args.enable and args.disable: parser.error('Choose enable OR disable')
    v = Vault(data_dir()/'secrets.dpapi'); connection = v.get('cloud:connection')
    if not connection: raise SystemExit('Сначала настройте облачный резерв бота.')
    if args.cloud_secrets:
        credentials = v.get('grade:credentials', {})
        login = os.environ.get('GRADE_LOGIN') or credentials.get('login')
        password = os.environ.get('GRADE_PASSWORD') or credentials.get('password')
        if not login or not password: raise SystemExit('Сначала сохраните вход в разделе «Оценки».')
        process = subprocess.run([args.node, str(ROOT/'cloud/node_modules/wrangler/bin/wrangler.js'),
            'secret','bulk','--config',str(ROOT/'cloud/wrangler.toml')], cwd=ROOT,
            input=json.dumps({'GRADE_LOGIN':login,'GRADE_PASSWORD':password}), text=True,
            capture_output=True, timeout=120)
        if process.returncode: raise SystemExit('Не удалось записать Secrets. Проверьте вход Wrangler; значения не выводятся.')
        print('Diary credentials stored in Cloudflare Secrets; no plaintext file created')
    settings = v.get('grade:settings', {})
    if args.mode: settings['mode'] = args.mode
    if args.ai_brief: settings['ai_brief'] = True
    if args.enable: settings['enabled'] = True
    if args.disable: settings['enabled'] = False
    settings.setdefault('interval',900); settings.setdefault('five_weight','10')
    db = sqlite3.connect(f'{(data_dir()/"bridge.db").as_uri()}?mode=ro',uri=True)
    row = db.execute("SELECT value FROM settings WHERE key='user_id'").fetchone(); db.close()
    owner = json.loads(row[0]) if row else None
    if not owner: raise SystemExit('Настройте User ID владельца в приложении.')
    old_owner = v.get('grade:owner')
    if old_owner and old_owner != owner: raise SystemExit('Владелец изменён; требуется явный перенос Grade Monitor.')
    v.set('grade:owner',owner);v.set('grade:settings',settings)
    with httpx.Client(timeout=30,headers={'Authorization':'Bearer '+v.get('cloud:admin_secret')}) as client:
        current=client.post(connection['url']+'/grades/state',json={});current.raise_for_status()
        from bridge.grades.status import SHARED
        settings.update({key:current.json()[key] for key in SHARED if key in current.json()})
        if args.enable: settings['enabled']=True
        if args.disable: settings['enabled']=False
        if args.ai_brief: settings['ai_brief']=True
        if args.mode: settings['mode']=args.mode
        settings.setdefault('mode','auto')
        r=client.post(connection['url']+'/grades/configure',json=dict(settings,
            expected_revision=current.json().get('config_revision',0),reports_after=v.get('grade:reports_after',0),resume=args.cloud_secrets))
        if r.status_code!=200: raise SystemExit('Облачная конфигурация не подтверждена; значения не выводятся.')
        from bridge.grades.status import sync_settings
        settings=sync_settings(v,r.json()['settings'])
    print('Grade Monitor configured; interval',settings['interval'],'seconds; mode',settings['mode'],'; enabled',settings.get('enabled',False))


if __name__ == '__main__': main()
