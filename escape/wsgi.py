# SPDX-License-Identifier: AGPL-3.0-only
"""Entry point for production web servers such as Gunicorn. Settings come from the environment."""
import os

from .app import App

application = App(
    os.environ["ESCAPE_WORLD"],
    os.environ["ESCAPE_DATABASE"],
    source_url=os.environ.get("ESCAPE_SOURCE_URL", ""),
    https=os.environ.get("ESCAPE_HTTPS", "") == "true",
    proxies=int(os.environ.get("ESCAPE_PROXIES", "0")),
)
application.store.start_cleaning()
