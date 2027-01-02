"""
With these settings, tests run faster.
"""

import atexit
import shutil
from tempfile import mkdtemp

from .base import *  # noqa
from .base import env

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secret-key
SECRET_KEY = env(
    "DJANGO_SECRET_KEY",
    default="JCdu8AJoOrqwEDMSrlEzblnEsTCLLPtETlZOrRBMbZXWsjEh2rGmcMIQ5K4BA9wg",
)

# https://docs.djangoproject.com/en/dev/ref/settings/#test-runner
TEST_RUNNER = "django.test.runner.DiscoverRunner"

# PASSWORDS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#password-hashers
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#email-backend
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# MEDIA
# ------------------------------------------------------------------------------
# os testes não gravam na mídia do ambiente (MEDIA_ROOT de base.py)
MEDIA_ROOT = mkdtemp(prefix="scms-upload-test-media-")
atexit.register(shutil.rmtree, MEDIA_ROOT, ignore_errors=True)

# Your stuff...
# ------------------------------------------------------------------------------
