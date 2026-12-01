"""Plain-text notice emails over SMTP. Without SMTP settings, nothing is sent.

Settings: SMTP_HOST, SMTP_PORT (default 587, STARTTLS), SMTP_USERNAME,
SMTP_PASSWORD, SMTP_FROM, and DOCLENS_PUBLIC_URL for the link in the email.
"""
from email.message import EmailMessage
import logging
import os
import smtplib

logger = logging.getLogger('doclens')


def send(to, subject, body):
    host = os.getenv('SMTP_HOST')
    if not host:
        logger.info('Email not sent: SMTP is not configured')
        return False
    message = EmailMessage()
    message['From'] = os.getenv('SMTP_FROM', 'DocLens <no-reply@localhost>')
    message['To'] = to
    message['Subject'] = subject
    message.set_content(body)
    try:
        with smtplib.SMTP(host, int(os.getenv('SMTP_PORT', '587')), timeout=20) as smtp:
            smtp.starttls()
            if os.getenv('SMTP_USERNAME'):
                smtp.login(os.getenv('SMTP_USERNAME'), os.getenv('SMTP_PASSWORD', ''))
            smtp.send_message(message)
        return True
    except Exception as error:
        logger.warning('Email failed | exception=%s', type(error).__name__)
        return False


def send_retention_warning(to, names, days):
    url = os.getenv('DOCLENS_PUBLIC_URL', '').rstrip('/')
    listed = '\n'.join('  - ' + name for name in names)
    body = (
        f'Hello,\n\nThese DocLens documents have not been used for a while and will be '
        f'deleted automatically in {days} days:\n\n{listed}\n\n'
        'To keep a document, open DocLens and ask a question about it. That resets its timer.\n'
        'If you no longer need them, you do not have to do anything.\n'
        + (f'\nOpen DocLens: {url}\n' if url else '')
        + '\nThis keeps storage tidy and is described in the DocLens privacy policy.\n'
    )
    return send(to, f'{len(names)} DocLens document(s) will be deleted in {days} days', body)
