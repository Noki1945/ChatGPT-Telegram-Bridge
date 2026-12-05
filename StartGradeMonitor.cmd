@echo off
cd /d "%~dp0"
if exist dist\ChatGPTTelegramBridge\ChatGPTTelegramBridge.exe (
 start "" dist\ChatGPTTelegramBridge\ChatGPTTelegramBridge.exe --grades-settings
) else (
 start "" .venv\Scripts\pythonw.exe grade_monitor.py --run
)
