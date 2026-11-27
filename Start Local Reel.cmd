@echo off
cd /d "%~dp0"
echo Local Reel - http://127.0.0.1:8765
echo Keep this window open while browsing or processing. Ctrl+C stops the app.
".venv\Scripts\python.exe" launcher.py
pause
