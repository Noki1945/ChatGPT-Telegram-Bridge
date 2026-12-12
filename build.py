"""Run with .venv/Scripts/python build.py on Windows x64."""
import shutil
import subprocess
import sys
import argparse
import re
from pathlib import Path

root = Path(__file__).resolve().parent
parser=argparse.ArgumentParser()
parser.add_argument('--local-ai',action='store_true')
parser.add_argument('--output-name')
args=parser.parse_args()
name=args.output_name or ('ChatGPTTelegramBridge-LocalAI' if args.local_ai else 'ChatGPTTelegramBridge')
if not re.fullmatch(r'[A-Za-z0-9_-]+',name):raise ValueError('Invalid build output name')
node=shutil.which('node') or next((str(p) for p in (root/'.tools').glob('node-*-win-x64/node.exe')),None)
if not node:raise RuntimeError('Node is required on the build machine to bundle the public cloud runtime')
subprocess.run([sys.executable,str(root/'tools/sync_prompt_policy.py')],cwd=root,check=True)
subprocess.run([sys.executable,str(root/'tools/sync_bot_menu.py')],cwd=root,check=True)
subprocess.run([node,str(root/'tools/build_cloud_bundle.mjs')],cwd=root,check=True)
subprocess.run([sys.executable, '-m', 'PyInstaller', '--clean', '--noconfirm', '--windowed',
    '--name', name, '--hidden-import', 'win32timezone',
    '--add-data', str(root/'build/cloud-payload')+';setup_cloud',
    '--collect-all', 'faster_whisper', '--collect-all', 'ctranslate2',
    '--collect-all', 'tokenizers', '--collect-all', 'onnxruntime',
    '--exclude-module', 'PySide6.QtWebEngineCore', '--exclude-module', 'PySide6.QtWebEngineWidgets',
    '--exclude-module', 'PySide6.QtQml', '--exclude-module', 'PySide6.QtQuick',
    '--exclude-module', 'pytest', str(root / 'main.py')], cwd=root, check=True)
target = root / 'dist' / name
for document_name in ('README.md', 'LIMITATIONS.md', 'TESTING.md', 'PRIVACY.md', 'LICENSE'):
    shutil.copy2(root / document_name, target / document_name)
shutil.copytree(root / 'docs', target / 'docs', dirs_exist_ok=True)
shutil.make_archive(str(root / 'dist' / (name+'-win-x64')), 'zip', root / 'dist', target.name)
