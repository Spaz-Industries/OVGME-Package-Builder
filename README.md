# BIFROST VECTOR

<img src="src/ovgme_builder/static/brand/bifrost-vector.png" alt="BIFROST VECTOR logo" width="144">

**Universal Package & Deployment Manager** · Transform. Route. Deploy.

A Spaz Industries application, formerly OVGME Package Builder. Import, inspect,
build, version, manage and deploy compatible mod packages for any application.
One package engine serves generic software and games, with convenient DCS World
and Microsoft Flight Simulator presets. OvGME-compatible ZIPs remain supported.
This independent tool is not affiliated with OvGME or any game developer.

**Status:** Phase 4A — Standalone Windows desktop application, preserving the local dashboard, package editor, legacy archive library and journaled deployment. Windows interactive acceptance and real OvGME-client interoperability remain open; hosted deployment is Phase 4B.

## Windows desktop application

The Windows build produces a portable application ZIP and a per-user Setup EXE.
The executable is `BIFROST-VECTOR.exe`. Existing installed users can upgrade
in place: the installer identity, installation directory and desktop workspace
remain unchanged, including the original data directory name. Close the old
application before upgrading; no package data will be moved.
No separate Python installation or manually started Flask server is needed. The
desktop window uses Microsoft Edge WebView2; if it is unavailable the app opens
the default browser instead. The local server chooses an available loopback port.

**Existing Flask users:** before launching the desktop app for the first time,
stop the Flask server, back up the entire existing project data root (including
deployment journals and original-file backups), then launch with
`--adopt-workspace "C:\path\to\instance\projects"`. Do not create a fresh desktop
workspace first. Adoption reuses the existing workspace in place; it does not
copy or move payloads or backups.

See [Windows desktop setup, builds and acceptance checklist](docs/windows-desktop.md)
for full instructions, artifact locations, fallback mode and data retention.

## Development setup

Install Python 3.12 and Git. From the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e '.[dev]'
python -m flask --app ovgme_builder run --host 127.0.0.1
```

For Linux/macOS, use `python3.12 -m venv .venv` and `source .venv/bin/activate`, then the same pip and Flask commands. Visit http://127.0.0.1:5000/ and http://127.0.0.1:5000/health.

If Windows denies access to port 5000, try another loopback port:
```powershell
python -m flask --app ovgme_builder run --host 127.0.0.1 --port 5001
```
Visit http://127.0.0.1:5001/ in that case.

The editor and Phase 4A desktop application are local-only. Do not expose the Flask
development server to a network; hosted authentication, per-user isolation, quotas
and deployment are Phase 4B.

## Using the editor

1. Create a project or import an existing OvGME ZIP. Generic / custom application is the
   default; select DCS Saved Games, DCS installation directory, or Microsoft Flight
   Simulator Community if appropriate. Optionally specify your own destination name
   and base directory.
2. Navigate the folder tree, then upload individual files, choose a folder, or drag
   files/folders into the workspace. Paths are relative to the root configured in OvGME.
3. Create, rename or delete entries; destructive operations require confirmation.
   Upload batches are atomic, and collisions never silently overwrite existing files.
4. Save package properties to refresh the validated archive preview. When validation
   succeeds, select **Download ZIP**. Export only streams the archive; it does not
   install anything into the destination application.
5. Projects persist in the application's private data root. Duplicate a project to
   make an independent editable copy. Switch between light/dark themes, and resize
   the desktop panels with their handles or keyboard arrow keys.

**Destination profiles:** a profile remains an organizational preset, not a
simulator-specific integration. The optional absolute base directory is stored in the
project and never included in the ZIP. It is used only when you explicitly confirm a
local Deploy action. The OvGME client independently configures the real destination
for exported ZIPs. Keep separate projects for separate roots.

## Local mod management

- In the project properties, set an existing absolute base directory. On the
  dashboard, select **Deploy**, review the actual root, close the destination application
  and other mod managers, then confirm. Only payload entries are installed, not the ZIP
  wrapper or root metadata. Existing regular files are backed up in the private workspace.
- The read-only **Deploy** review classifies added, replaced and byte-identical files,
  and new/existing folders. Search or filter the paged list. Files owned by another
  deployment block confirmation; unsafe paths fail the review. Large packages take time
  to hash. Refresh to recheck. Confirmation binds the reviewed file hashes, destination
  identity and project revision; if they differ during staging, deployment stops before
  changing destination files.
- On deployed cards, **Compare** shows added, changed, unchanged and removed project
  files relative to the recorded installed revision. Live files are marked matching,
  modified, missing or unverifiable separately. The comparison uses the recorded root
  even if project destination settings changed. No files are changed; removing or
  updating a deployment still requires the normal Remove/Deploy workflow.
- After confirmation, **Deploy** is disabled and a progress dialog displays the current
  phase, file, and copied bytes during staging/backups and installation. Verification
  and finalization use indeterminate progress. **Cancel** requests cancellation at a
  safe checkpoint and restores replaced originals and removes newly installed files.
  If restoration is blocked, the dashboard exposes the existing recovery journal.
  Cancellation is disabled during finalization and rollback; it is not an immediate
  browser upload abort. Reload Projects to reconnect while the same local Flask
  process is running. Both Deploy and Remove share a single interactive job slot. Progress is held in memory; the SQLite deployment journal and
  backups survive interruption, not the progress dialog.
- The dashboard tracks the deployed revision, version, root and state in SQLite.
  Editing or duplicating a project does not modify the installed snapshot. Remove the
  deployed revision before deploying a newer one or deleting the project.
- **Remove** restores backed-up originals and removes only files installed by this
  project, plus its empty created directories. Existing directories and foreign files
  are not recursively deleted. Other projects can share a root when their files do not
  overlap; nested roots are rejected. Shared empty directories may remain. After
  confirmation, Remove uses the same disabled control and background dialog as Deploy.
  It reports copied backup bytes and the number of new files/folders processed, including
  delete-only mods. Cancel undoes only changes made during this removal attempt using the
  immutable deployed snapshot or retained external-change copies, recreating removed folders
  and restoring the exact pre-removal file state. A cancelled recovery attempt returns to its previous recovery state rather
  than reinstalling files restored by earlier attempts. If the cancellation rollback is
  blocked, the journal and backups are retained for retry. As with Deploy, cancellation is
  disabled during rollback/finalization; the original backups are released only after
  successful removal and journal commit.
- Ordinary removal refuses externally modified files. Choose **Review conflicts** from
  the removal confirmation or failed removal dialog to inspect changed/missing files and
  explicitly approve recovery. The builder saves changed bytes and a manifest under
  the private data directory in `removal-recovery/` before touching live files, then
  restores original files and removes installed additions. Review is invalidated if
  installed contents change again. The recovery path is displayed at completion; retained
  copies are not deleted automatically. Damaged original backups, unsafe paths and
  replaced destination roots still block removal. Close other mod managers and the
  destination application before review/removal. For interruption, the journal and backups
  remain available for retry. Backup copies preserve file bytes and ordinary
  timestamps/mode, not full Windows ACLs, alternate data streams, or every filesystem
  attribute. Link/reparse-point and hard-linked files are rejected. Operations are
  serialized within this workspace, not against external processes. The journal is
  designed for process interruption; it is not a power-loss-safe filesystem transaction.
- **File → Legacy package library** saves an existing local archive directory in SQLite.
  Choose **Browse…**, navigate local drives and folders, select the folder, then **Save directory**
  (or type its absolute path). Only directory names are listed by the picker; it skips
  links and protected workspace/deployment folders. Select one or more top-level ZIPs,
  choose destination settings and import. The import button and selection are locked
  while the batch runs, and an indeterminate progress dialog closes when it finishes.
  Results are a read-only GET page, so refreshing cannot replay a batch. If navigation
  is interrupted, use **View results**; do not restart the import. Each archive
  is independently validated, original ZIPs remain unchanged, and failed imports are
  reported individually. For renamed downloads with exactly one internal mod folder, the
  importer uses that folder as the project name, reports the mismatch, and rebuilds a ZIP
  whose filename matches the folder. Descriptive ASCII version labels and extra numeric
  components are accepted; blank versions are optional, and BOM-marked ASCII version text
  is normalized. Other unsafe ZIP entries and ambiguous multiple roots remain rejected.
  Check the imported payload preview and destination before deploying.
  **Help → About** displays the installed application version.
- Direct filesystem deployment and library browsing are local-only features. Do not
  expose the development server or run it with elevated privileges.

**Upgrading existing projects:** SQLite schema v1, v2, v3 or v4 is automatically migrated to v5
on startup. Legacy DCS profile IDs, project IDs, revisions and payloads are preserved.
Back up the entire application data root while the app is stopped before upgrading.
Older builds cannot open the v5 database. Never delete the private workspace while mods
are deployed; it contains the original-file backups.

Bootstrap 5.3.8 CSS is bundled locally with its MIT license; the editor needs no
CDN or internet connection. The package preview lists the first 200 archive entries
for readability; validation and export still cover the entire package. Folder picking
uses the browser's directory input (which does not report empty folders); folder
drag-and-drop preserves empty directories when the browser exposes directory entries.
Uploads show transfer progress and an indeterminate validation phase. The ZIP build
uses the browser's ordinary download flow, not a percentage-complete server job.

**Large mods:** by default an expanded project can contain up to 3,900,000,000 bytes
(about 3.63 GiB) including metadata, and a generated or imported ZIP can be up to
4,000,000,000 bytes (about 3.73 GiB). The per-entry compression-ratio ceiling is
1,100:1 to support highly compressible valid DEFLATE files; compressed, per-file and
total expanded-size limits still apply. Import errors identify the affected entry and
its actual ratio when rejected. ZIP64 is not supported by the legacy OvGME
client implementation. The editor checks selected file sizes before upload; the
server independently validates every request and resulting package. Large uploads,
snapshot edits, imports and exports require temporary disk space in addition to the
saved payload (allow several times the mod size). Refresh dependencies with
`python -m pip install -e '.[dev]'` after updating the checkout.


## Package revision history (Phase 5B.1)

Select **History** on a project card or **Revision history** in the editor.
Every committed edit after upgrading retains its metadata and immutable payload
reference. Existing projects start with their current revision as the baseline;
older snapshots previously removed by the application cannot be reconstructed.
The history list is paginated. Compare a selected revision to the current one to
review package properties, added/removed/changed/identical relative paths and
file/folder type changes. File comparison hashes equal-sized files with SHA-256
using bounded streaming reads; metadata-only revisions reuse the same payload.
Case-only renames are shown as separate removed and added paths.

To restore, review the comparison, explicitly confirm, and select **Restore
revision**. Restoration publishes a new increasing revision with the selected
metadata and retained payload, preserving current destination settings. Both
the prior and new revisions remain available, including empty drafts. Stale
confirmations are rejected. This is project restoration only: installed files,
deployed revision records, ownership and original backups are unchanged. Use
the existing reviewed Remove/Deploy operations to change installed files.

**Storage:** each distinct payload edit retains its full snapshot, so frequent
changes to multi-gigabyte mods can require substantial disk space. Metadata-only
changes and restoration share existing snapshots without copying bytes. No
automatic retention/pruning of committed history is performed yet. Deleting
an undeployed project removes its entire history and unreferenced payloads.
Back up the private workspace with the application stopped before upgrading;
never manually delete generated snapshots.

## Merge external updates (Phase 5B.2)

Select **Merge update** on a project card or in its editor. Choose an ordinary
ZIP (it does not need OvGME metadata), individual files, a folder, or drag and
drop. After staging, inspect the incoming tree and choose the exact source
folder to strip a wrapper; select a relative destination folder or leave it
blank for the package root. Content outside the selected source is ignored.

Review the proposed paths: new files are added, identical files are kept,
and changed files default to keep. Select individual replacements or all
replacements, and explicitly select any existing-only files to remove.
Existing folders remain (including empty folders); use the editor to remove
a folder itself. Review the final tree and set the new package version;
other package metadata and destination settings are preserved.

**Publish merged revision** writes a new validated immutable snapshot.
Prior revisions, source ZIP/folder and installed files are unchanged.
Export the updated package or use revision history to restore. If already
deployed, the dashboard continues to track the installed revision separately;
use the existing Remove/Deploy workflow to update the installation.

Only one merge stage is retained per local server. A new upload replaces an
idle stage; abandoned stages expire after an hour on next access. Progress
and Cancel are available during staging, comparison and copying; cancellation
is disabled once database publication starts. Canceling during upload sends
no revision changes. Classic ZIP limits and Windows-compatible path checks
apply to the source and the final package. Allow disk space for the original
payload, incoming staging data and the new full revision.

## Inspect and repair archives (Phase 5C)

Use **Inspect / repair ZIP** on the Projects dashboard for archives that do not
import cleanly or need a corrected package root/metadata. The normal Import ZIP
workflow stays unchanged. Inspection stages the ZIP privately, checks the
complete manifest against the same archive/path limits as normal import, and
streams every entry to check its declared size and CRC, including files that
might later be excluded. A malformed, truncated, encrypted, unsafe or
unsupported ZIP is rejected rather than partially salvaged.

For safe archives, the diagnosis explains whether the normal importer accepts
the layout and metadata, or reports its first validation failure. Choose the
entire archive or an exact folder from the incoming tree. If using the entire
archive, optionally exclude root text documentation explicitly. Existing
import-compatible metadata is suggested; otherwise enter the correct metadata
yourself. The preview lists the regenerated ZIP structure, selected metadata,
destination and all excluded entries. A new project is created only after you
confirm. Its original source ZIP, existing projects, and installed files are
untouched. Download a canonical ZIP using the new project's usual Download ZIP
button. Folder hierarchy and empty directories are retained under the selected
root. No attempt is made to guess an installable root or repair damaged bytes.

Inspection and copying are bounded and cancellable before publication. The
repair workflow retains one private stage per local server, expiring idle
stages on subsequent access after an hour. Large archives need free disk space
for temporary ZIP/extracted data and the resulting project snapshot; all
existing classic ZIP size and entry limits remain in effect.

## Reusable package templates (Phase 5D)

Use **Templates** on the Projects dashboard to create a reusable template from
scratch. Enter package metadata defaults and optional relative folder paths
(one per line, with forward slashes); implicit parent folders are included
automatically. Alternatively, choose **Save as template** in the project editor
or beside a revision in Revision history, and choose whether to include its
folder skeleton. A template is an independent record, not a shared project or
payload snapshot. Version, author, description, package name and target profile
are saved as defaults, but mod file contents, destination names/base directories,
installed state and backups are never copied to a template.

Select **Use template** in the library, review the folder skeleton, edit the
defaults and optionally choose a destination for the new project. **Create project
from template** publishes a new empty draft with its own revision history and
private folders. Upload files before exporting or deploying. Every created
project is independent of the template and other projects. One-shot submission
tokens prevent duplicate creation from repeated clicks. A template remains
usable after the source project is renamed or deleted. To update a saved
template, create a new one from the desired settings or revision; delete
unneeded templates only after confirming. Deleting a template never deletes
projects created from it.

Templates live in the existing project SQLite database (introduced in schema v5); migration
preserves existing projects, deployments, and revision history. The library
is paginated; folder skeletons, metadata, and the resulting draft are checked
against existing package path and resource limits. Templates do not require
copies of large mod files.

## Batch generation and project operations (Phase 5E)

Choose **Batch operations** on the Projects dashboard or File menu. Select up
to ten projects and either generate independent OvGME ZIP packages or duplicate
projects. Review the pinned revisions, expected names and validation results
before explicitly starting. Blocked items are skipped; if a project changes
after review, that item fails without affecting the remaining projects.

ZIPs retain canonical filenames and are staged in separate private directories,
including when two projects share a name. Download each successful result
individually; choose separate local save locations when names match. Batch
duplication uses the ordinary duplicate operation: each copy has its own
identity, payload and new revision history, with no inherited deployment state.
No batch operation deploys, removes, deletes, or writes to a configured
destination. Cancel remaining stops before the next item, preserving completed
items and letting the current atomic operation finish.

Only one batch is retained per local server. Export staging reserves space for
one full archive during each build and is bounded by twice the configured
archive size limit (8 GB by default); items that cannot reserve capacity are
skipped. Ensure sufficient disk space for staging and duplicates. Discard
results explicitly after downloading; idle staging expires on subsequent batch
access after one hour and is cleaned on normal server exit. A forced process
termination can leave temporary files. Batch progress is session-scoped and
not persisted across application restarts; committed duplicate projects remain.

## Schema Manager (package layout schemas)

Open **Schema Manager** from the dashboard or File menu. A layout schema defines
a destination profile and a relative payload prefix, not an actual installation
directory. Built-in presets are read-only; use **Duplicate** to copy one into
an independent custom schema or choose **New schema**.

Custom IDs are permanent lowercase identifiers. Editing the latest available
version creates a new immutable version; the previous definition remains
available. Duplicate any version under a new ID. Delete an unreferenced custom
version only after confirming; deleted identities and version numbers remain
reserved and cannot be reused. Versions referenced by project revisions cannot
be deleted. Schema Manager does not assign layouts to projects, rewrite payloads,
change ZIPs or deploy files. Confirmed schema-aware mapping arrives in Phase 3.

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

GitHub Actions runs separate line coverage (80% minimum), branch coverage (80% minimum), maximum per-function CRAP (50), linting, formatting, strict typing and wheel builds on Ubuntu and Windows. A Chromium smoke job runs on GitHub-hosted Windows. Windows quality jobs also build the portable ZIP and Setup EXE, smoke-test the frozen app and publish the `ovgme-windows-x64` artifact; hosted jobs additionally test silent installation and uninstallation. Branch coverage of code with no branches is vacuously 100%; it is not evidence of exercising conditional paths. Coverage JSON/XML are retained as CI artifacts.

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
metadata = PackageMetadata("Example Theme", TargetProfile.GENERIC, "1.2.3")
plan = service.preview(Path("payload"), metadata)
print(plan.archive_names)
archive = service.export(Path("payload"), metadata, Path("output"))
imported = service.import_archive(archive, metadata.target, Path("imported"))
```

No live application installation or configured destination is accessed. See the [manual OvGME client smoke](docs/client-smoke.md)
for disposable Windows test fixtures and the [compatibility contract](docs/ovgme-format.md)
for current classic-ZIP limits and security boundaries.

## Persistent project service (Python API)

The Flask factory initializes a private SQLite database and payload storage beneath
its instance directory (`instance/projects/` in a development checkout). Set the
trusted application configuration `PROJECT_DATA_ROOT` to select another dedicated
data directory. The project service is available as `app.extensions["ovgme_projects"]`.
It can also be used independently of Flask:

```python
from io import BytesIO
from pathlib import Path
from ovgme_builder import create_project_service
from ovgme_builder.domain.package import PackageMetadata, TargetProfile
from ovgme_builder.domain.project import DestinationDetails

projects = create_project_service(Path("instance/projects"))
project = projects.create(
    PackageMetadata("Example Theme", TargetProfile.GENERIC),
    destination=DestinationDetails("Example application", r"C:\Apps\Example"),
)
project = projects.add_file(project.id, project.revision, "config/theme.ini", BytesIO(b"demo"), 4)
duplicate = projects.duplicate(project.id, project.revision)
print(projects.preview(project.id).archive_names)
```

Metadata updates, file additions, duplication, export and deletion require the current
revision so stale callers cannot overwrite newer work. Imported projects use the same
validated package engine. The service publishes independent payload snapshots and
cleans abandoned snapshots on restart. The application directory is private storage,
not a folder to edit manually. Back up the entire data root while the app is stopped.

The browser editor uses the same local service and atomic batch-edit operations.
Phase 4B must address hosted authorization, storage quotas and production deployment. See [ADR-006](docs/architecture.md#adr-006--phase-2-project-transactions).

## Design and roadmap

- [Requirements and acceptance criteria](docs/requirements.md)
- [Architecture and engineering decisions](docs/architecture.md)
- [OvGME compatibility specification](docs/ovgme-format.md)
- [Delivery roadmap and testing strategy](docs/roadmap.md)
- [Contributing](CONTRIBUTING.md)

Licensed under the repository's existing MIT license. Compatibility is based on the legacy OvGME user manual; actual client interoperability testing remains a Phase 1 release gate.


### Schema-aware ZIP import (BIFROST VECTOR)

Use **Inspect / repair ZIP** on the dashboard (also linked from Import ZIP)
for ordinary ZIPs or OvGME packages that need correction:

1. Inspect the archive and select the entire archive or a specific payload folder.
2. Set package metadata and choose a layout schema. The destination profile must
   match; the base directory remains unchanged.
3. Preview the layout. If the source contains a bare aircraft directory, a DCS
   aircraft schema can suggest `/ => Mods/aircraft`. Return to the mapping page
   and choose **Use suggested mapping**, then preview again. For loose files
   inside a chosen folder, use an explicit destination such as
   `/ => Mods/aircraft/MyAircraft`. Mixed layouts support one subtree mapping
   per line, using `source => destination` relative to the selected root.
4. Review before/after paths, exclusions and the complete ZIP structure.
   Only a valid mapping can be approved and used to create a new project.
5. Select **Download ZIP** in the new project editor.

The original archive is retained untouched by the application, and no files
are deployed during import. Normal OvGME quick import is still available.

### Editing schema-bound projects

From a project editor, select **Review layout**. Select a schema matching the
project's destination profile, preview its paths and confirm to create a new
revision. Drafts can be assigned a schema before uploading files. Files and
folders added or merged into a schema-bound package must use canonical
deployment-relative paths; an invalid edit is rejected without publishing,
and already-canonical ZIP updates are not prefixed again. The editor and
revision history show the pinned schema version. Export and deployment use
the same retained tree. Existing deployed projects can also be migrated via
**Review layout**: applying creates a new corrected revision without altering
installed files, backups or the active deployment journal. Remove the active
deployment (or complete reviewed external-change removal recovery) from the
dashboard before separately previewing and deploying the migrated revision.
