from django.urls import path
from . import views

app_name = 'accounts'

urlpatterns = [
    path('dashboard/',                           views.dashboard_home,      name='dashboard'),
    path('activity/',                            views.activity,            name='activity'),
    path('login/',                               views.login_view,          name='login'),
    path('login/code/',                          views.login_code,          name='login_code'),
    path('first-admin/',                         views.first_admin_view,    name='first_admin'),
    path('password/forgotten/',                  views.password_forgotten,  name='password_forgotten'),
    path('password/<str:uid>/<str:token>/',      views.password_link,       name='password_link'),
    path('logout/',                              views.logout_view,         name='logout'),
    path('settings/',                            views.settings_view,       name='settings'),
    path('settings/password/',                   views.password_change,     name='password_change'),
    path('settings/two-step/',                   views.two_step_setup,      name='two_step_setup'),
    path('settings/two-step/off/',               views.two_step_off,        name='two_step_off'),
    path('settings/two-step/codes/',             views.recovery_codes_new,  name='recovery_codes'),
    path('settings/name/',                       views.branding_view,       name='branding'),
    path('settings/email-test/',                 views.email_test,          name='email_test'),
    path('settings/token/generate/',             views.token_generate,      name='token_generate'),
    path('settings/token/revoke/',               views.token_revoke,        name='token_revoke'),
    path('settings/token/revoke/<int:user_id>/', views.admin_token_revoke,  name='admin_token_revoke'),
    path('admins/',                              views.admin_list,          name='admin_list'),
    path('admins/add/',                          views.admin_add,           name='admin_add'),
    path('admins/<int:pk>/edit/',                views.admin_edit,          name='admin_edit'),
    path('admins/<int:pk>/link/',                views.admin_link,          name='admin_link'),
    path('admins/<int:pk>/deactivate/',          views.admin_deactivate,    name='admin_deactivate'),
    path('admins/<int:pk>/activate/',            views.admin_activate,      name='admin_activate'),
    path('admins/<int:pk>/reset-two-step/',      views.admin_reset_two_step, name='admin_reset_two_step'),
    path('admins/<int:pk>/delete/',              views.admin_delete,        name='admin_delete'),
]
