from django.urls import path
from . import views

app_name = 'portal'

urlpatterns = [
    path('',                         views.portal_login_view,     name='login'),
    path('verify/<str:token>/',      views.portal_verify,         name='verify'),
    path('dashboard/',               views.portal_dashboard_view, name='dashboard'),
    path('devices/<uuid:pk>/setup/', views.portal_config,         name='config'),
    path('request/',                 views.portal_request,        name='request'),
    path('request/<int:pk>/cancel/', views.portal_request_cancel, name='request_cancel'),
    path('logout/',                  views.portal_logout_view,    name='logout'),
]
