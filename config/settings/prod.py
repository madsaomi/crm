"""Production settings for the on-premises server.

The CRM is reached only through the internal network / VPN, but transport
security is still enforced in case it is ever exposed by mistake.
"""

from .base import *  # noqa: F403
from .base import env

DEBUG = False

SESSION_COOKIE_SECURE = env.bool("DJANGO_SECURE_COOKIES", default=True)
CSRF_COOKIE_SECURE = env.bool("DJANGO_SECURE_COOKIES", default=True)
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
