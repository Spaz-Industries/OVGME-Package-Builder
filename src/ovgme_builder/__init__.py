"""Flask application composition root."""

from flask import Flask

from ovgme_builder.web import bp


def create_app() -> Flask:
    """Create an independent application instance."""
    app = Flask(__name__)
    app.register_blueprint(bp)
    return app
