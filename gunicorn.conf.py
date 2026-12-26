import os

bind         = f'0.0.0.0:{os.environ.get("PORT", "8000")}'
workers      = int(os.environ.get('WEB_CONCURRENCY', 2))
worker_class = 'gthread'
threads      = 8
# Updates over SSH run inside a request and may take a while on a slow link
timeout      = 120
