"""Grade Monitor CLI. Credentials/session live in DPAPI, never in stdout."""
import argparse
import asyncio
import json
import sys
import sqlite3
from bridge.storage import data_dir
from bridge.secrets import Vault
from bridge.grades.client import SchoolClient, GradeError


async def probe():
    vault = Vault(data_dir() / 'secrets.dpapi')
    try:
        async with SchoolClient(vault, vault.get('grade:settings', {})) as school:
            result = await school.probe()
        vault.set('grade:api_verified', True)
        print(json.dumps(result, ensure_ascii=False))  # Schema/counts only; no grades, IDs or auth.
        return 0
    except GradeError as error:
        print(json.dumps({'ok': False, 'error': error.code}))
        return 2


def main():
    parser = argparse.ArgumentParser(description='Grade Monitor — проверка чтения API дневника')
    parser.add_argument('--probe', action='store_true')
    parser.add_argument('--once', action='store_true', help='Одна проверка без отдельного входа OpenAI; шаблон отчёта')
    parser.add_argument('--run', action='store_true', help='Запустить существующее приложение вместе с ботом')
    parser.add_argument('--setup', action='store_true', help='Открыть настройки оценок')
    parser.add_argument('--disable', action='store_true', help='Отключить мониторинг, сохранив работу бота')
    args = parser.parse_args()
    if args.probe:
        return asyncio.run(probe())
    if args.run or args.setup:
        sys.argv = ['main.py', '--start-bot'] + (['--grades-settings'] if args.setup else [])
        from bridge.gui import main as gui_main
        return gui_main()
    if args.disable or args.once:
        async def run():
            from bridge.grades.service import GradeMonitor
            v = Vault(data_dir() / 'secrets.dpapi')
            db = sqlite3.connect(f'{(data_dir()/"bridge.db").as_uri()}?mode=ro', uri=True)
            row = db.execute("SELECT value FROM settings WHERE key='user_id'").fetchone(); db.close()
            monitor = GradeMonitor(v, json.loads(row[0]) if row else None)
            try:
                if args.disable:
                    if v.get('cloud:connection'):
                        from bridge.grades.status import sync_settings
                        current = await monitor.remote('state'); settings = sync_settings(v,current)
                        result = await monitor.remote('configure',dict(settings,enabled=False,expected_revision=current.get('config_revision',0)))
                        sync_settings(v,result['settings'])
                    else:
                        settings = v.get('grade:settings', {}); settings['enabled'] = False; v.set('grade:settings', settings)
                    print('Grade monitoring disabled; bot unchanged')
                else:
                    result = await monitor.check(True)
                    if not result.get('error'): await monitor.deliver()
                    print(json.dumps({k:result[k] for k in ('error','changed','disabled','busy') if k in result}))
            finally: monitor.store.close()
        asyncio.run(run()); return 0
    parser.print_help()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
