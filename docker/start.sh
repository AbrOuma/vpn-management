#!/bin/sh
set -e
case "$1" in
  web)
    python manage.py migrate --noinput
    python manage.py first_admin
    exec gunicorn config.wsgi:application
    ;;
  jobs)
    exec python manage.py monitor --every 60
    ;;
  *)
    exec "$@"
    ;;
esac
