"""The production settings serve static files themselves (Daphne does not)
and trust the HTTPS proxy (docs/DEPLOY.md)."""

import importlib
import sys

import pytest


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.setenv("DJANGO_SECRET_KEY", "test-only")
    monkeypatch.setenv("DATABASE_URL", "sqlite:////tmp/prod-settings-test.db")
    monkeypatch.setenv("DJANGO_CSRF_TRUSTED_ORIGINS", "https://crm.local,https://192.168.1.10")
    sys.modules.pop("config.settings.prod", None)
    module = importlib.import_module("config.settings.prod")
    yield module
    sys.modules.pop("config.settings.prod", None)


def test_whitenoise_serves_hashed_static_files(prod):
    assert prod.DEBUG is False
    assert prod.MIDDLEWARE[:2] == [
        "django.middleware.security.SecurityMiddleware",
        "whitenoise.middleware.WhiteNoiseMiddleware",
    ]
    assert prod.STORAGES["staticfiles"]["BACKEND"] == (
        "whitenoise.storage.CompressedManifestStaticFilesStorage"
    )


def test_https_proxy_and_trusted_origins(prod):
    assert prod.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert prod.CSRF_TRUSTED_ORIGINS == ["https://crm.local", "https://192.168.1.10"]
    assert prod.SESSION_COOKIE_SECURE and prod.CSRF_COOKIE_SECURE
