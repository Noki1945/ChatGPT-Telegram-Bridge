"""Run with .venv/Scripts/python build.py on Windows x64."""
import shutil
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
name = 'ChatGPTTelegramBridge-LocalAI' if '--local-ai' in sys.argv else 'ChatGPTTelegramBridge'
subprocess.run([sys.executable,str(root/'tools/sync_prompt_policy.py')],cwd=root,check=True)
subprocess.run([sys.executable, '-m', 'PyInstaller', '--clean', '--noconfirm', '--windowed',
    '--name', name, '--hidden-import', 'win32timezone',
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
