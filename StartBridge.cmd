@echo off
cd /d "%~dp0"
if exist "dist\ChatGPTTelegramBridge\ChatGPTTelegramBridge.exe" (
 start "" "dist\ChatGPTTelegramBridge\ChatGPTTelegramBridge.exe"
) else (
 echo Build the Windows application first. See README.md.
 pause
)
