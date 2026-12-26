import smtplib

from django.conf import settings


def explain(error, name=None, sender=None) -> str:
    """Say what to fix when an email could not be sent. Unknown errors are shown as they are."""
    name   = name or settings.EMAIL_THROUGH
    sender = sender or settings.DEFAULT_FROM_EMAIL
    code = getattr(getattr(error, 'response', None), 'status_code', None)
    if code == 401 or (code == 400 and 'API key is invalid' in str(error)):
        return f'{name} does not accept the API key. Create a new one in {name}, put it in {name.upper()}_API_KEY and restart the app.'
    if code == 403:
        return (
            f'{name} does not allow this. Check that the domain of the sender ({sender}) '
            f'is verified in {name}, and that the API key may send. Before that, you can only write to your own address.'
        )
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return 'The mail server does not accept EMAIL_HOST_USER and EMAIL_HOST_PASSWORD. Gmail needs an app password here, not the normal one.'
    if code:
        return f'{name} answered: {error}'
    if isinstance(error, (OSError, smtplib.SMTPServerDisconnected)) and not isinstance(error, smtplib.SMTPResponseException):
        if name != settings.EMAIL_HOST:
            return f'{name} cannot be reached. ({error})'
        return f'The mail server cannot be reached. Check EMAIL_HOST and EMAIL_PORT. Some hosts, such as Railway below the Pro plan, block mail servers, so use RESEND_API_KEY there. ({error})'
    return str(error)
