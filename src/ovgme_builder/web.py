"""HTTP adapter; package business rules belong outside this module."""

from flask import Blueprint, Response, jsonify, render_template

bp = Blueprint("web", __name__)


@bp.get("/")
def home() -> str:
    return render_template("index.html")


@bp.get("/health")
def health() -> Response:
    return jsonify(status="ok")
