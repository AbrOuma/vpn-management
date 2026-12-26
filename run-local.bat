@echo off
rem Starts the app with the local test database. It never touches the live one.
cd /d "%~dp0"
set DATABASE_URL=sqlite:///db.sqlite3
if not defined TIME_ZONE set TIME_ZONE=Africa/Nairobi
venv\Scripts\python manage.py migrate --verbosity 0
if errorlevel 1 exit /b 1
venv\Scripts\python manage.py shell -v 0 -c "import sys; from apps.accounts.models import Account; sys.exit(0 if Account.objects.exists() else 1)" 2>nul
if errorlevel 1 (
  echo Create your test login:
  venv\Scripts\python manage.py createsuperuser
)
venv\Scripts\python manage.py runserver
