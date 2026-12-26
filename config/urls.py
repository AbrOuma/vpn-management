from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.generic import RedirectView

from apps.accounts.views import logo

urlpatterns = [
    path('healthz', lambda request: HttpResponse('ok')),
    path('logo', logo, name='logo'),
    path('', RedirectView.as_view(pattern_name='accounts:dashboard'), name='home'),
    # The built-in admin only asks for a password, so everyone signs in through our own page
    path('admin/login/', RedirectView.as_view(pattern_name='accounts:login', query_string=True)),
    path('admin/', admin.site.urls),
    path('accounts/', include('apps.accounts.urls')),
    path('devices/', include('apps.devices.urls')),
    path('users/', include('apps.users.urls')),
    path('server/', include('apps.server.urls')),
    path('connect/', include('apps.invites.urls')),
    path('portal/', include('apps.portal.urls')),
    path('api/v1/', include('apps.api.urls', namespace='api')),

    # Devices used to live under /dashboard/, so old bookmarks keep working
    re_path(r'^dashboard/(?P<rest>.*)$', RedirectView.as_view(url='/devices/%(rest)s', query_string=True)),
]
