# OVGME Package Builder

A modular Python/Flask web application for building OvGME-compatible ZIP archives for DCS World. It will support Saved Games and installation-directory mods with the same package engine, using separate destination profiles. This is an independent tool, not affiliated with OvGME or Eagle Dynamics.

**Status:** Phase 0 — development foundation only. The landing page and health endpoint work; file uploads, project editing, import and export are not implemented yet.

## Development setup

Install Python 3.12 and Git. From the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e '.[dev]'
python -m flask --app ovgme_builder run --host 127.0.0.1
```

For Linux/macOS, use `python3.12 -m venv .venv` and `source .venv/bin/activate`, then the same pip and Flask commands. Visit http://127.0.0.1:5000/ and http://127.0.0.1:5000/health.

The Flask development server is loopback-only and is not a hosted deployment. Do not expose it to a network or upload untrusted mods until the planned security and storage controls exist.

## Quality gates

Run these commands from the repository root after installing the dev extra:

```sh
python -m ruff check .
python -m ruff format --check .
python -m mypy
python -m pytest -m 'not browser' --cov --cov-report=term-missing --cov-report=json:coverage.json --cov-report=xml:coverage.xml
python scripts/check_quality.py
python -m playwright install chromium
python -m pytest -m browser
```

GitHub Actions runs separate line coverage (80% minimum), branch coverage (80% minimum), maximum per-function CRAP (50), linting, formatting, strict typing and wheel builds on Ubuntu and Windows. A Chromium smoke job runs on Windows. Branch coverage of code with no branches is vacuously 100%; it is not evidence of exercising conditional paths. Coverage JSON/XML are retained as CI artifacts.

## Design and roadmap

- [Requirements and acceptance criteria](docs/requirements.md)
- [Architecture and engineering decisions](docs/architecture.md)
- [OvGME compatibility specification](docs/ovgme-format.md)
- [Delivery roadmap and testing strategy](docs/roadmap.md)
- [Contributing](CONTRIBUTING.md)

Licensed under the repository's existing MIT license. Compatibility is based on the legacy OvGME user manual; actual client interoperability testing is a Phase 1 release gate.
