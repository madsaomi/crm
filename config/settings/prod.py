"""Production settings for the on-premises server.

The CRM is reached only through the internal network / VPN, behind the Caddy
reverse proxy of ``docker-compose.prod.yml`` (HTTPS with the proxy's own
internal certificate authority). Transport security is still enforced in case
it is ever exposed by mistake. See ``docs/DEPLOY.md``.
"""

from .base import *  # noqa: F403
from .base import env

DEBUG = False

SESSION_COOKIE_SECURE = env.bool("DJANGO_SECURE_COOKIES", default=True)
CSRF_COOKIE_SECURE = env.bool("DJANGO_SECURE_COOKIES", default=True)
SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# HTTPS only (Caddy redirects HTTP too). HSTS is on by default for this
# deployment; set DJANGO_HSTS_SECONDS=0 to turn it off while testing a new server.
SECURE_HSTS_SECONDS = env.int("DJANGO_HSTS_SECONDS", default=31536000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

# The proxy terminates HTTPS and says so in X-Forwarded-Proto; forms posted
# from the CRM's own address (https://crm.local, https://192.168.1.10) pass CSRF.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])
# Caddy already redirects HTTP to HTTPS; this also covers a request that
# reaches Django over plain HTTP by mistake.
SECURE_SSL_REDIRECT = env.bool("DJANGO_SSL_REDIRECT", default=True)

# Daphne does not serve static files; WhiteNoise does, right after the
# security middleware. (Development uses runserver's own static handling.)
MIDDLEWARE = [
    MIDDLEWARE[0],  # noqa: F405 — django.middleware.security.SecurityMiddleware
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[1:],  # noqa: F405
]

# Static files: `manage.py collectstatic` (run when the image is built) writes
# them to STATIC_ROOT with a content hash in each name, so a browser never
# keeps an old stylesheet after an update; WhiteNoise (above)
# serves them, compressed.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Errors go to the container log (`docker compose logs web`).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}
