@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe grade_monitor.py --setup
