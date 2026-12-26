from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin, BaseUserManager
from django.db import models


class AccountManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Email address is required')
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('role', Account.Role.SUPER_ADMIN)
        return self.create_user(email, password, **extra_fields)


class Account(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        SUPER_ADMIN   = 'super_admin',   'Super Admin'
        NETWORK_ADMIN = 'network_admin', 'Network Admin'
        READ_ONLY     = 'read_only',     'Read Only'

    email      = models.EmailField(unique=True)
    full_name  = models.CharField(max_length=150)
    role       = models.CharField(
                    max_length=20,
                    choices=Role.choices,
                    default=Role.NETWORK_ADMIN
                )
    is_active  = models.BooleanField(default=True)
    is_staff   = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    # Two-step sign-in. The secret is encrypted and the recovery codes are hashed.
    totp_secret    = models.TextField(blank=True)
    totp_enabled   = models.BooleanField(default=False)
    totp_last_step = models.BigIntegerField(default=0)
    recovery_codes = models.JSONField(default=list, blank=True)

    objects = AccountManager()

    USERNAME_FIELD  = 'email'
    REQUIRED_FIELDS = ['full_name']

    class Meta:
        verbose_name = 'Admin Account'
        ordering = ['full_name']

    def __str__(self):
        return f'{self.full_name} ({self.get_role_display()})'

    @property
    def is_invited(self):
        """Added by a Super Admin, but no password chosen yet."""
        return self.is_active and not self.has_usable_password()

    @property
    def can_write(self):
        return self.role in (self.Role.SUPER_ADMIN, self.Role.NETWORK_ADMIN)


class AuditLog(models.Model):
    actor     = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True)
    action    = models.CharField(max_length=100)
    target    = models.CharField(max_length=255)
    detail    = models.TextField(blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f'{self.actor} - {self.action} - {self.timestamp}'


class Branding(models.Model):
    """One row with the name and logo people see. Without it, the app uses its own."""
    name       = models.CharField(max_length=30, default='VPN Manager')
    # In the database, because many hosts lose uploaded files at the next deploy
    logo       = models.BinaryField(null=True)
    logo_type  = models.CharField(max_length=20, blank=True)
    changed_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name
