from django.urls import path, re_path
from django.views.generic import RedirectView
from . import views

app_name = 'users'

urlpatterns = [
    path('',                             views.user_list,         name='list'),
    path('add/',                         views.user_add,          name='add'),
    path('<uuid:pk>/',                   views.user_detail,       name='detail'),
    path('<uuid:pk>/edit/',              views.user_edit,         name='edit'),
    path('<uuid:pk>/suspend/',           views.user_suspend,      name='suspend'),
    path('<uuid:pk>/activate/',          views.user_activate,     name='activate'),
    path('<uuid:pk>/delete/',            views.user_delete,       name='delete'),
    path('groups/',                      views.group_list,        name='groups'),
    path('groups/add/',                  views.group_add,         name='group_add'),
    path('groups/<int:pk>/',             views.group_edit,        name='group_edit'),
    path('groups/<int:pk>/delete/',      views.group_delete,      name='group_delete'),

    # Groups used to be called departments
    re_path(r'^departments/', RedirectView.as_view(pattern_name='users:groups')),
]
