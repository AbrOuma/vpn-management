from django.http import HttpResponse


def health_check(get_response):
    """Answer /healthz before anything looks at the host name, because hosting services ask with their own."""
    def middleware(request):
        return HttpResponse('ok') if request.path == '/healthz' else get_response(request)
    return middleware
