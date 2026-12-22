# OVGME Package Builder

A modular Python/Flask web application for building OvGME-compatible ZIP archives for DCS World. It will support Saved Games and installation-directory mods with the same package engine, using separate destination profiles. This is an independent tool, not affiliated with OvGME or Eagle Dynamics.

**Status:** Phase 1 — Flask-independent package engine, preview, export and secure import implemented. The browser still shows the foundation landing page; persistence and the advanced editor are planned in Phases 2–3. Real OvGME client interoperability verification remains open.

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

## Package engine (Python API)

The engine works without importing Flask. Pass **application-controlled, exclusively owned**
storage paths (not arbitrary user-supplied host paths). Create the source folder and output
directory first; the import destination must not exist.

```python
from pathlib import Path
from ovgme_builder.application.packages import PackageService
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.infrastructure.zip_engine import ZipPackageEngine

engine = ZipPackageEngine()
service = PackageService(engine.preview, engine.export, engine.import_archive)
metadata = PackageMetadata("Example Aircraft", TargetProfile.SAVED_GAMES, "1.2.3")
plan = service.preview(Path("payload"), metadata)
print(plan.archive_names)
archive = service.export(Path("payload"), metadata, Path("output"))
imported = service.import_archive(archive, metadata.target, Path("imported"))
```

No live DCS installation is accessed. See the [manual OvGME client smoke](docs/client-smoke.md)
for disposable Windows test fixtures and the [compatibility contract](docs/ovgme-format.md)
for current classic-ZIP limits and security boundaries.

## Design and roadmap

- [Requirements and acceptance criteria](docs/requirements.md)
- [Architecture and engineering decisions](docs/architecture.md)
- [OvGME compatibility specification](docs/ovgme-format.md)
- [Delivery roadmap and testing strategy](docs/roadmap.md)
- [Contributing](CONTRIBUTING.md)

Licensed under the repository's existing MIT license. Compatibility is based on the legacy OvGME user manual; actual client interoperability testing remains a Phase 1 release gate.
