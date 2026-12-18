"""
WSGI config for config project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

from config.chunked_requests import ChunkedRequestMiddleware, install_dev_server_support  # noqa: E402

# Android app photo uploads arrive as chunked bodies (no Content-Length); see config/chunked_requests.py
install_dev_server_support()
application = ChunkedRequestMiddleware(get_wsgi_application())
