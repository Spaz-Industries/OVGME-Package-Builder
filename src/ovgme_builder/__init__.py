"""Application package; importing the package engine does not load Flask."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from flask import Flask


def create_app() -> Flask:
    """Create an independent application instance."""
    from flask import Flask

    from ovgme_builder.web import bp

    app = Flask(__name__)
    app.register_blueprint(bp)
    return app
