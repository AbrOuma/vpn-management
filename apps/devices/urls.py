from django.urls import path

from . import views

app_name = 'devices'

urlpatterns = [
    path('',                     views.device_list,        name='list'),
    path('add/',                 views.device_add,         name='add'),
    path('bulk-action/',         views.device_bulk_action, name='bulk_action'),
    path('status-poll/',         views.device_status_poll, name='status_poll'),
    path('requests/',            views.request_list,       name='requests'),
    path('requests/<int:pk>/approve/', views.request_approve, name='request_approve'),
    path('requests/<int:pk>/review/',  views.request_review,  name='request_review'),
    path('requests/<int:pk>/decline/', views.request_decline, name='request_decline'),
    path('<uuid:pk>/',           views.device_detail,      name='detail'),
    path('<uuid:pk>/edit/',      views.device_edit,        name='edit'),
    path('<uuid:pk>/delete/',    views.device_delete,      name='delete'),
    path('<uuid:pk>/enable/',    views.device_enable,      name='enable'),
    path('<uuid:pk>/disable/',   views.device_disable,     name='disable'),
    path('<uuid:pk>/revoke/',    views.device_revoke,      name='revoke'),
    path('<uuid:pk>/config/',    views.device_config,      name='config'),
    path('<uuid:pk>/link/',      views.device_link,        name='link'),
    path('<uuid:pk>/send-link/', views.device_send_link,   name='send_link'),
    path('<uuid:pk>/traffic/',   views.device_traffic,     name='traffic'),
]
