from django.urls import path

from . import views

app_name = 'api'

urlpatterns = [
    path('auth/token/', views.EmailTokenView.as_view(), name='token'),

    path('servers/',                 views.ServerListView.as_view(),   name='server-list'),
    path('servers/<int:pk>/',        views.ServerDetailView.as_view(), name='server-detail'),
    path('servers/<int:pk>/sync/',   views.ServerSyncView.as_view(),   name='server-sync'),
    path('servers/<int:pk>/health/', views.ServerHealthView.as_view(), name='server-health'),

    path('devices/',                  views.DeviceListView.as_view(),   name='device-list'),
    path('devices/<uuid:pk>/',        views.DeviceDetailView.as_view(), name='device-detail'),
    path('devices/<uuid:pk>/config/', views.DeviceConfigView.as_view(), name='device-config'),
    path('devices/<uuid:pk>/enable/', views.DeviceActionView.as_view(), {'action': 'enable'}, name='device-enable'),
    path('devices/<uuid:pk>/disable/', views.DeviceActionView.as_view(), {'action': 'disable'}, name='device-disable'),
    path('devices/<uuid:pk>/revoke/', views.DeviceActionView.as_view(), {'action': 'revoke'}, name='device-revoke'),

    path('vpn-users/',                    views.VPNUserListView.as_view(),   name='vpn-user-list'),
    path('vpn-users/<uuid:pk>/',          views.VPNUserDetailView.as_view(), name='vpn-user-detail'),
    path('vpn-users/<uuid:pk>/suspend/',  views.VPNUserActionView.as_view(), {'action': 'suspend'}, name='vpn-user-suspend'),
    path('vpn-users/<uuid:pk>/activate/', views.VPNUserActionView.as_view(), {'action': 'activate'}, name='vpn-user-activate'),

    path('users/',                   views.AccountListView.as_view(),   name='user-list'),
    path('users/<int:pk>/',          views.AccountDetailView.as_view(), name='user-detail'),
    path('users/<int:pk>/suspend/',  views.AccountActionView.as_view(), {'action': 'suspend'}, name='user-suspend'),
    path('users/<int:pk>/activate/', views.AccountActionView.as_view(), {'action': 'activate'}, name='user-activate'),
]
