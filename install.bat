@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install --user requests beautifulsoup4
echo.
echo Dependencies installed. Next: copy config.example.json to config.json and fill in your Telegram token and chat_id.
pause
