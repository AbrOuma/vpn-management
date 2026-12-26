@echo off
rem Copies the live database into data\live-copy.sqlite3 on this computer. The live one is only read.
cd /d "%~dp0"
if not exist data mkdir data
if exist data\live-copy.sqlite3 del data\live-copy.sqlite3*
if exist data\live-copy.sqlite3 (
  echo Another copy is still running. Close its window, then try again.
  exit /b 1
)
set DATABASE_URL=sqlite:///data/live-copy.sqlite3
venv\Scripts\python manage.py copy_database --from-env-file .env
