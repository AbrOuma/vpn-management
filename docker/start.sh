#!/bin/sh
set -e
case "$1" in
  web)
    # Only does something when COPY_DATABASE_FROM is set
    python manage.py copy_database
    python manage.py migrate --noinput
    python manage.py first_admin
    # For hosts with one container. Otherwise run "jobs" in a second one.
    if [ "$RUN_JOBS" = true ]; then
      (while :; do python manage.py monitor --every 60 || true; sleep 10; done) &
    fi
    exec gunicorn config.wsgi:application
    ;;
  jobs)
    exec python manage.py monitor --every 60
    ;;
  *)
    exec "$@"
    ;;
esac
