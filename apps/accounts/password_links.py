"""
One-time links to choose a password, for new admins and for people who forgot theirs.

Nobody ever types a password for someone else. A link is signed, not stored. It
stops working once the password or email changes, after the next sign-in, and
after PASSWORD_RESET_TIMEOUT.
"""
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .branding import app_name, sender
from .models import Account


def create(request, account) -> str:
    uid  = urlsafe_base64_encode(str(account.pk).encode())
    path = reverse('accounts:password_link', args=[uid, default_token_generator.make_token(account)])
    return f'{settings.PUBLIC_URL}{path}' if settings.PUBLIC_URL else request.build_absolute_uri(path)


def account_for(uid: str, token: str):
    """The account a link belongs to, or None when the link does not work (any more)."""
    try:
        account = Account.objects.get(pk=int(force_str(urlsafe_base64_decode(uid))), is_active=True)
    except (ValueError, OverflowError, Account.DoesNotExist):
        return None
    return account if default_token_generator.check_token(account, token) else None


def send(account, link: str, invited_by: str = '') -> None:
    subject = f'You are invited to {app_name()}' if invited_by else f'Choose a new password for {app_name()}'
    context = {'account': account, 'link': link, 'invited_by': invited_by, 'app_name': app_name()}
    message = EmailMultiAlternatives(
        subject, f'Choose your password here: {link}\n\nThe link works once and expires after 48 hours.',
        sender(), [account.email],
    )
    message.attach_alternative(render_to_string('emails/password_link.html', context), 'text/html')
    message.send()
