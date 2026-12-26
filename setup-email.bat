@echo off
rem Connects the app to Resend. The key is saved in .env on this computer only.
cd /d "%~dp0"
set DATABASE_URL=sqlite:///db.sqlite3
venv\Scripts\python manage.py setup_email
