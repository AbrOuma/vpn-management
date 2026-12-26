from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0002_department_alter_vpnuser_department'),
    ]

    operations = [
        migrations.RenameModel(old_name='Department', new_name='Group'),
        migrations.RenameField(model_name='vpnuser', old_name='department', new_name='group'),
    ]
