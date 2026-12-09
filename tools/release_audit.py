"""Local privacy audit. Reads local credentials only to search for accidental copies.

Never prints secret values. Run from the repository: python tools/release_audit.py.
The private profile is never copied into release artifacts.
"""
import json
import marshal
import re
import sqlite3
import subprocess
import sys
import types
import zipfile
import httpx
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge.storage import data_dir
from bridge.secrets import Vault
from bridge.network import internet_proxy
from PyInstaller.archive.readers import CArchiveReader

markers = set()
findings = []


def add(value):
    if isinstance(value, str) and len(value) >= 8:
        for encoding in ('utf-8', 'utf-16-le'):
            markers.add(value.encode(encoding))


private = data_dir()
add(str(Path.home()))
vault = Vault(private / 'secrets.dpapi')
data = vault.read()
def add_private(value):
    if isinstance(value, dict):
        for child in value.values():
            add_private(child)
    elif isinstance(value, list):
        for child in value:
            add_private(child)
    elif isinstance(value, str):
        add(value)

for key, value in data.items():
    if key.startswith('cloud:') or key in ('grade:credentials', 'grade:session'):
        add_private(value)
    if key in ('grade:owner', 'grade:student') and value is not None:
        add(str(value))
for key, value in data.items():
    if key == 'telegram' and value:
        add(value)
        add(value.split(':')[0])
        response = httpx.get('https://api.telegram.org/bot' + value + '/getMe', timeout=30,proxy=internet_proxy(),trust_env=False)
        if response.status_code != 200:
            raise SystemExit('Cannot load bot identity for audit; no credentials printed.')
        identity = response.json().get('result', {})
        for field in ('username', 'first_name'):
            add(identity.get(field))
    elif isinstance(value, dict):
        for field in ('access_token', 'refresh_token', 'id_token', 'client_id'):
            add(value.get(field))
db_path = private / 'bridge.db'
if db_path.exists():
    db = sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True)
    settings = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM settings')}
    db.close()
    for key in ('user_id', 'group_id', 'account', 'host_id'):
        if settings.get(key) is not None:
            add(str(settings[key]))
    for profile in settings.get('profiles', []):
        for key in ('email', 'subject', 'client_id', 'id', 'label'):
            add(profile.get(key))


def scan(name, raw, generic=False):
    if not raw:
        return
    if any(marker in raw for marker in markers):
        findings.append((name, 'local-private-value'))
    if generic and re.search(rb'\b\d{8,12}:[A-Za-z0-9_-]{30,50}\b', raw):
        findings.append((name, 'telegram-token-pattern'))
    if generic and re.search(rb'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|sk-[A-Za-z0-9_-]{24,})\b',raw):
        findings.append((name, 'api-token-pattern'))


source_files = subprocess.check_output(['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=ROOT).split(b'\0')
for encoded in sorted(set(source_files)):
    if encoded:
        path = ROOT / encoded.decode('utf-8')
        if path.is_file():
            scan(str(path.relative_to(ROOT)), path.read_bytes(), True)

for commit in subprocess.check_output(['git', 'rev-list', '--all'], cwd=ROOT, text=True).splitlines():
    for item in subprocess.check_output(['git', 'ls-tree', '-r', commit], cwd=ROOT, text=True).splitlines():
        metadata, name = item.split('\t', 1)
        scan('git-history:' + name, subprocess.check_output(['git', 'cat-file', 'blob', metadata.split()[2]], cwd=ROOT), True)

release_name = sys.argv[1] if len(sys.argv)>1 else 'ChatGPTTelegramBridge'
if Path(release_name).name != release_name or not release_name.startswith('ChatGPTTelegramBridge'):
    raise SystemExit('Use a release folder name, not a path.')
release = ROOT / 'dist' / release_name
for path in release.rglob('*'):
    if path.is_file():
        if path.suffix.lower() in ('.db', '.dpapi', '.log', '.sqlite', '.sqlite3') or path.name in ('auth.json', 'chatgpt-host.json', 'Cookies', 'Login Data', 'History', 'Local State'):
            findings.append((str(path.relative_to(release)), 'private-runtime-file'))
        scan('release:' + str(path.relative_to(release)), path.read_bytes())

exe = release / (release_name+'.exe')
if release.is_dir() and not exe.exists():
    choices=list(release.glob('ChatGPTTelegramBridge*.exe'))
    if len(choices)!=1:raise SystemExit('Release must contain exactly one application executable.')
    exe=choices[0]
if exe.exists():
    archive = CArchiveReader(str(exe))
    for name, entry in archive.toc.items():
        if entry[-1] == 'z':
            pyz = archive.open_embedded_archive(name)
            for module in pyz.toc:
                raw = pyz.extract(module, raw=True)
                scan('PYZ:' + module, raw)
                if module.startswith('bridge'):
                    scan('project-PYZ:' + module, raw, True)
        else:
            raw = archive.extract(name)
            if raw:
                scan('EXE:' + name, raw)

zip_path = ROOT / 'dist' / (release_name+'-win-x64.zip')
if zip_path.exists():
    with zipfile.ZipFile(zip_path) as archive:
        if archive.testzip() is not None:
            findings.append(('zip', 'CRC-error'))
        for name in archive.namelist():
            if not name.endswith('/'):
                scan('ZIP:' + name, archive.read(name))

print('Source files checked:', len([p for p in source_files if p]))
print('Private reference patterns loaded:', len(markers))
print('Release files checked:', sum(p.is_file() for p in release.rglob('*')))
print('Findings:', len(findings))
for name, category in findings:
    print(category + ': ' + name)
sys.exit(1 if findings else 0)
