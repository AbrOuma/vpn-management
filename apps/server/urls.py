from django.urls import path

from . import views

app_name = 'server'

urlpatterns = [
    path('',                              views.server_list,              name='list'),
    path('add/',                          views.server_add,               name='add'),
    path('create/',                       views.create_choice,            name='create_choice'),
    path('create/existing-vm/',           views.provision_existing,       name='provision_existing'),
    path('create/gcp-vm/',                views.provision_gcp,            name='provision_gcp'),
    path('create/aws-vm/',                views.provision_aws,            name='provision_aws'),
    path('<int:pk>/',                     views.server_overview,          name='overview'),
    path('<int:pk>/setup/',               views.server_setup,             name='setup'),
    path('<int:pk>/repopulate/',          views.repopulate_ip_pool,       name='repopulate_pool'),
    path('<int:pk>/import/',              views.import_preview,           name='import'),
    path('<int:pk>/import/commit/',       views.import_commit,            name='import_commit'),
    path('<int:pk>/sync/',                views.sync_server,              name='sync'),
    path('<int:pk>/start/',               views.server_health,            name='health'),
    path('<int:pk>/apply/',               views.apply_interface,          name='apply_interface'),
    path('<int:pk>/trust-host-key/',      views.trust_host_key,           name='trust_host_key'),
    path('<int:pk>/refresh/',             views.ajax_refresh,             name='refresh'),
    path('<int:pk>/delete/',              views.server_delete,            name='delete'),
    path('<int:pk>/delete/wipe-peers/',   views.server_wipe_peers,        name='wipe_peers'),
    path('<int:pk>/delete/destroy-vm/',   views.server_destroy_vm,        name='destroy_vm'),
    path('<int:pk>/provisioning/',        views.provisioning_progress,    name='provisioning_progress'),
    path('<int:pk>/provisioning/status/', views.ajax_provisioning_status, name='provisioning_status'),
    path('<int:pk>/provisioning/retry/',  views.retry_setup,              name='retry_setup'),
    path('<int:pk>/backups/<int:backup_pk>/',          views.backup_detail,   name='backup'),
    path('<int:pk>/backups/<int:backup_pk>/restore/',  views.backup_restore,  name='backup_restore'),
    path('<int:pk>/backups/<int:backup_pk>/download/', views.backup_download, name='backup_download'),
    path('<int:pk>/ssh-key/download/',    views.download_ssh_key,         name='download_ssh_key'),
]
