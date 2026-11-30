"""Bundled hosting instructions, available without a browser or Markdown app."""
import sys
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QDialog, QVBoxLayout, QTextBrowser, QDialogButtonBox


def hosting_help(parent):
    root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent.parent
    dialog = QDialog(parent)
    dialog.setWindowTitle('Cloudflare — установка облачного резерва')
    dialog.resize(850, 700)
    layout = QVBoxLayout(dialog)
    text = QTextBrowser()
    text.setOpenExternalLinks(True)
    text.document().setBaseUrl(QUrl.fromLocalFile(str(root / 'docs') + '/'))
    path = root / 'docs' / 'HOSTING.md'
    text.setMarkdown(path.read_text(encoding='utf-8') if path.exists() else
                     'Инструкция: https://github.com/Noki1945/ChatGPT-Telegram-Bridge/blob/main/docs/HOSTING.md')
    layout.addWidget(text)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()
