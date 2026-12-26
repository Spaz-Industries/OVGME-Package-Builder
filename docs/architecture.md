# Architecture and engineering decisions

## ADR-001 — Modular monolith, dependency inversion

**Accepted:** Python 3.12, Flask app factory, SQLite persistence, Bootstrap 5 and lightweight JavaScript planned for the editor. A single deployable application is appropriate until there is demonstrated need for separate services. The core uses the Python standard library where practical.

```mermaid
flowchart LR
  Web[Flask / templates / REST adapter] --> App[Application use cases]
  App --> Domain[Domain policies and ports]
  Infra[SQLite / storage / ZIP adapters] --> Domain
  Root[Composition root] --> Web
  Root --> Infra
```

| Layer | Responsibility | Must not depend on |
|---|---|---|
| Domain | Project metadata, relative paths, target profile, format policies and invariants | Flask, SQLite, filesystem, web UI |
| Application | Create/duplicate/edit/import/export/validate use cases; orchestrate transactions using ports | Flask, concrete storage adapters |
| Infrastructure | SQLite repositories, staged filesystem storage, ZIP readers/writers, adapters implementing ports | HTTP routes, templates |
| Web | Request/response translation, authorization, input validation, upload/download streaming, templates | Direct SQLite or ZIP manipulation |

The app factory composes concrete adapters and registers blueprints. Start simple; introduce interfaces at actual I/O/use-case boundaries rather than abstracting every class. Put package rules in one module/service shared by import, export, validation and preview. No web-only implementation of format policies.

## Proposed package layout

```text
src/ovgme_builder/
  __init__.py          # composition root / app factory
  web.py               # initial HTTP adapter; split into web/ as routes grow
  domain/              # entities, path/format rules, ports
  application/         # project and package use cases
  infrastructure/      # SQLite, filesystem, ZIP adapters
  templates/           # HTML
  static/              # Bootstrap, CSS, JS (later)
tests/                # unit, integration and browser tests
scripts/              # repository quality tooling
docs/                 # ADRs, requirements, format and roadmap
instance/             # gitignored local application state
```

Phase 1 adds domain path/metadata/limit policies, typed application operation ports, and a ZIP infrastructure adapter. The Flask app factory loads Flask lazily, so importing the package engine has no Flask dependency at runtime. Phase 2 adds project persistence; Phase 3 adds the local browser dashboard and editor. Do not create empty abstractions merely to match the proposed layout.

## ADR-002 — Destination profiles and storage

Store a generated UUID project ID, display name, canonical archive stem, version, author, description, target profile, created/updated timestamps and revision. Profile is one of the centralized `TargetProfile` presets (`generic`, `saved_games`, `installation`, `msfs_community`); optional user-defined destination name and base-directory reference belong to the project-only `DestinationDetails` value object. Neither is ZIP metadata. The base-directory reference is bounded, single-line text; it becomes a destination only after explicit local confirmation and independent filesystem validation. The package engine remains independent of application, profile labels, and actual destination paths. The generic preset plus a custom name/reference supports arbitrary applications without code changes. SQLite holds metadata, not large BLOBs. Store payload under an application-controlled data root keyed by server-generated IDs; use staging and atomic promotion for import/build. Transactions, cleanup of orphaned staging data and optimistic revision checks must be tested. Do not persist absolute user paths in the archive. SQLite schema v8 is initialized transactionally; v1–v7 upgrades add mapping provenance; v1–v6 upgrades add schema lifecycle and revision-reference storage; v1–v5 upgrades add the layout schema catalog; v1–v4 upgrades add the independent package template catalog; v1/v2 upgrades create deployment and settings tables; v1/v2/v3 upgrades seed immutable revision history from the current row; v1 is rebuilt in the existing locked transaction to widen the target constraint and add the two optional reference fields. Existing project/payload IDs, metadata, revisions and timestamps are preserved; no payload files are rewritten. The archive stem is derived from the single validated metadata name, not stored twice.

## ADR-003 — Deployment and security boundary

Local mode defaults to loopback; production Windows uses Waitress; Linux hosted mode uses Gunicorn behind HTTPS/reverse proxy, container-compatible persistent volumes. Use explicit deployment configuration; never enable debug in deployment. Hosted mode is blocked until R9 controls are implemented and tested. No unauthenticated network mode for uploads. Use secure defaults even locally (CSRF, safe names, bounded sizes). Do not serve uploaded files as executable content or trust client MIME types. Avoid logging archive contents, secrets, or personal paths.

Threats: path traversal (including drive/UNC and mixed separators), symlinks/hardlinks/reparse points, alternate data streams, reserved device names, case-insensitive collisions, file/directory conflicts, malformed/oversized archives, decompression bombs, CSRF, XSS in metadata, unauthorized project access, cross-user overwrite, disk exhaustion, race conditions. Use strict path policy before any filesystem write; resolve against controlled storage, prevent link traversal, reject malformed entries and stream with cumulative limits. Entire import fails atomically on invalid contents. Test malicious synthetic fixtures. Users must choose whether to overwrite their own files; never overwrite server or destination application files.

## ADR-004 — Engineering gates

Tests first (red-green-refactor). Use pytest including integration tests; coverage.py records executable lines and branches. Independent thresholds of 80% each (not a combined coverage metric). Per-function CRAP = CC² × (1 − line-coverage fraction)³ + CC, where CC is Radon cyclomatic complexity. `scripts/check_quality.py` fails on an over-50 score and missing per-function coverage; it uses coverage.py function regions and start lines to associate each definition with its line coverage. Duplicate function definitions with ambiguous/missing regions fail closed; refine the region mapping if unusual constructs are needed. Module-level control flow remains covered by line/branch gates. Exclusions require explicit review, not a shortcut to passing coverage. Gate tooling itself has focused tests; app coverage measures production package code only. Every PR must pass Ruff, strict mypy, coverage, CRAP, wheel build and browser smoke. No real release or deployment in Phase 0.

## ADR-005 — Phase 1 archive boundaries

Use a single typed manifest for preview and archive writing; the importer validates the ZIP
stem and the sole internal container independently. A safe renamed download uses the container
name for rebuilding; ambiguous roots remain rejected. ZIP metadata is ASCII, author is rendered
as human-readable README text, and missing or descriptive version labels are supported.
ASCII version labels in BOM-marked Windows text files are normalized for export.
No native author or target-profile field is assumed.

Default to stored compression (deflate is explicitly available). For classic ZIP interoperability,
enforce configurable positive limits, bound central-directory size and record count before parsing,
enforce actual staged archive write sizes, stream payloads in 1 MiB chunks, verify CRC during
readback/extraction, and reject ZIP64 (unsupported by the legacy miniz implementation).
Use a dedicated stream-zip ZIP32 writer for unsigned 32-bit offsets above Python zipfile's
2 GiB write threshold; keep the independent zipfile reader and strict manifest validation.
The default project payload ceiling is 3.9 billion bytes and archive ceiling is 4 billion bytes.
Use temporary siblings and
atomic publication; export uses a same-filesystem hard link to publish without clobbering.

**Caller contract:** all input and destination paths are application-controlled, exclusive storage.
Do not pass arbitrary HTTP filenames as host paths. No concurrent mutation during engine calls;
Phase 2 enforces local project storage isolation, locking, safe ancestor resolution and storage lifecycle. Hosted per-user authorization remains Phase 4.
Incoming archives are untrusted even inside controlled storage. A same-volume filesystem with
hard-link support (e.g. NTFS or ext4) is needed for export; unsupported volumes fail safely.
The import destination must not exist; promotion is a same-parent rename after validation and
extraction. Do not expose these storage APIs directly to hosted users.


## ADR-006 — Phase 2 project transactions

**Accepted:** Local SQLite is the source of truth for project identity, metadata,
timestamps, optimistic revision and a generated payload snapshot ID. The schema is
at `PRAGMA user_version = 7`; creation and v1–v6 migrations are transactional, and unknown
schema versions fail closed. Do not use absolute filesystem or client paths as primary keys.

```text
<PROJECT_DATA_ROOT>/
  projects.sqlite3
  payloads/
    snapshot-<generated UUID>/
      payload/
        Mods/...
```

All project service operations acquire a SQLite `BEGIN IMMEDIATE` transaction, including
preview, export and cleanup. This deliberately serializes access across application
processes using the same database; it prevents recovery from deleting another operation's
in-progress snapshot. Revision checks reject stale edits and deletes. An empty project
is a draft; package validation still requires at least one file.

For a payload mutation, create a new private snapshot, validate paths with the existing
Windows-compatible policy, and stream exact file bytes with the existing archive limits.
A duplicate gets an independent ID and a byte-for-byte copy, not hard links. The database
row is the sole publication pointer; update it only after all writes succeed, in the same
transaction as the metadata and revision. Metadata-only edits reuse the current snapshot.
Schema v4 retains each committed record in project_revisions, keyed by project ID and
revision; historical payload IDs need not be unique. Project creation and updates insert
the revision in the same transaction, so failed history inserts also roll back publication.
Recovery considers the union of all current and retained payload IDs; deleting an
undeployed project cascades history deletion and frees unreferenced generated snapshots.
Restoration publishes a new increasing revision referencing the selected payload,
retaining current destination settings and all deployment state. Older pre-migration
snapshots are not recoverable. No automatic history pruning is implemented.
Failure before commit leaves the preceding row and files untouched. The service recovers
unreferenced generated snapshots under another database transaction after mutations and
on startup. Recovery verifies all live directories, ignores unrecognized names, rejects
symlink/reparse-point ancestors, and never follows nested links when removing orphan trees.
A cleanup failure is logged and can be retried, not reported as a failed committed edit.

This protocol provides atomic **application-visible** edits and recovery after a process
interruption; it is not a distributed transaction or a guarantee against abrupt power loss.
The data root must be dedicated, exclusively application-controlled, on local storage.
Back up metadata and payloads together while the application is stopped.

The local service has no user identity or tenancy model. All file reads/writes remain
inside private UUID snapshots or in caller-controlled temporary directories for package
import/export. Phase 3 exposes a loopback-only Flask adapter and atomic batch/folder editing.
A batch stages a single independent copy, so very large or repeated edits still
have temporary disk/copy overhead. Multiuser quotas, access control and improved
concurrent-request handling belong to Phase 4.


## ADR-007 — Phase 3 local browser editor

The Flask adapter renders an accessible Bootstrap 5 dashboard and three-panel editor
using local static assets and vanilla JavaScript. It translates form fields and
multipart streams into typed application calls; archive inspection, validation and
ZIP writing remain in the package engine. A consistent project view reads metadata,
entries and validation in one repository transaction. The workspace only reveals
relative paths and metadata, never a raw uploaded file URL.

All state changes and exports use POST, a session-bound CSRF token and an optimistic
project revision (when applicable). Project/item deletion requires explicit confirmation.
The editor is loopback-only, restricts trusted Host headers, uses autoescaped Jinja
templates/JSON plus DOM textContent for file names, and supplies a restrictive CSP,
no-store and nosniff response headers. Session cookies use HTTP-only and SameSite=Strict;
the local session signing key is regenerated on restart (reload an existing tab).
No TLS or authentication is implied by these controls; hosted users remain blocked.

The HTTP layer bounds multipart request bytes and parts, uses Werkzeug's file spooling,
and applies the same ArchiveLimits to metadata and ZIP uploads. For batch edits, a single
new snapshot is cloned and the entire batch's paths, entry counts and sizes are checked
before content is written. Rename validates all resulting descendant paths; case-only
renames use an intermediate name inside the unpublished snapshot. File bytes stream
through copy_exact. ZIP imports/exports use private request-scoped temporary directories;
a download streams its file and removes temporary output when the WSGI response closes.
Abrupt process shutdown may leave request-temporary directories; deployment cleanup,
total workspace quotas and long-running build cancellation are Phase 4 work.

The preview is recomputed from the committed revision after every save or operation.
The UI displays the first 200 archive entries to avoid unbounded preview markup, and
uses the complete manifest for validation and export. Browser transfer progress is
determinate when length is known; server validation/build is indeterminate. Directory
selection cannot recover empty directories omitted by browsers; directory drag/drop
preserves them when browser directory-entry APIs are available.

## ADR-009 — Local mod lifecycle and legacy library

Keep direct installation separate from package import/export. Local deployment stages a
validated committed payload and original-file backups under a generated private ID,
then commits the journal before replacing any live files. A second locked SQLite
transaction serializes application writes and records completion or recovery required.
Removal validates file hashes and all backups before changing the destination. It
restores original bytes or deletes new files, and only removes empty created directories.
The recorded root/revision/manifest is immutable even when the project is edited.
Deleting a deployed project is prohibited. An interrupted deployment can be recovered
via Remove; external changes block restoration rather than silently overwrite data.
File-level replacement is atomic, not a multi-file filesystem or power-loss transaction.
No hosted/server-side deployment into an arbitrary user path is supported.

A local archive library setting stores a validated existing directory. The user explicitly
selects ZIP files by their safe single-component names. Each is copied to application
staging and sent through the same archive importer; no original ZIP is changed.
Neither deployment state nor settings are emitted in any package.


## ADR-010 — Windows desktop composition and distribution

Phase 4A adds a Python entry point, not a second UI or packaging engine. The same
Flask factory, templates, application services and SQLite repository serve the
pywebview WebView2 window and optional default-browser fallback. Waitress listens
only on an atomically reserved IPv4 loopback socket, first trying the last successful
port and then an OS-assigned port. Flask retains its local Host/remote-address and
CSRF controls. The WSGI request-body bound matches the original application limit;
no general network listener, debug/developer server or native JavaScript bridge is
enabled.

The launcher owns the process lifetime. A per-user file lock prevents a second
desktop instance. A WSGI lifecycle guard counts open responses and rejects shutdown
while a deployment/removal job or request is active, including downloads. Safe exit
stops accepting requests and drains workers before releasing the instance lock.
The File menu provides a confirmed CSRF-protected desktop-only exit command, also
available in browser fallback.

The installer manages binaries only. Desktop storage uses the user's local
application data directory; an atomic pointer identifies the selected workspace
and preferred port. An explicit first-launch option adopts an existing local Flask
workspace in place after checking the database, referenced snapshots and deployment
staging directories. Never copy or reset deployed state, silently switch to another
root, or run two independent Flask/desktop processes on one workspace. A backup of
the full data root and exclusive ownership remain prerequisites.

PyInstaller one-folder builds collect the existing Python package data and WebView2
support; Inno Setup installs per user without elevated privileges or automatic
first launch. Hosted CI verifies frozen resources and actual silent install/uninstall,
while trusted main builds use existing self-hosted labels. Windows interactive
acceptance remains a separate release gate. Hosted security is deferred to 4B.


### One-shot local project submissions

Create, duplicate, ZIP import and legacy batch import use server-issued,
session- and action-scoped form receipts. Claims are atomic under a lock; a
claimed form is never reused, even after an ambiguous failure. A second form
for the same operation cannot start while one is running. The legacy batch
stores per-archive results in its receipt and redirects to a read-only GET;
reloads never repeat writes. Receipts are bounded and in-memory for the
single local process; stale/evicted or previous-process forms fail closed.
They are not project IDs or name-based deduplication. Deliberate imports or
copies from fresh forms still work. Hosted multi-process support will require
shared receipt storage. UI controls are locked before any request and a
completed dialog is dismissed before navigation, with a view-results link
if navigation is interrupted.

## ADR — Phase 5D package templates

**Accepted:** A template stores an immutable independent UUID, label, metadata
defaults and validated relative directory skeleton in the SQLite catalog. It
does not reference a payload ID or source project after creation, and it stores
neither deployment state nor project-only destination details. The project
service reads a specific retained revision to save a template. New projects from
templates have separately allocated payload IDs and revision 1; folder creation
and row publication use the same transaction and recovery rules as project
creation. The template library reads paged summaries without loading every
folder list. All folder paths are revalidated using the same path index and
archive limits before project publication.


## Package layout schema catalog — Epic #44, Phase 1

A layout schema is separate from the destination root and from a package template
(which is a reusable draft folder skeleton). A schema has a stable ID, positive
immutable version, label, destination profile and Windows-safe relative payload
prefix. The empty prefix means no added hierarchy. IDs starting with
`builtin-` are reserved for static definitions, and older versions must be
retained when changing built-ins. Custom versions are insert-only in a separate
SQLite table; duplicate versions cannot overwrite an existing definition.

Initial built-ins include DCS Saved Games aircraft (`Mods/aircraft`), liveries,
missions and scripts, DCS installation terrain modules (`Mods/terrains`), and
generic unchanged layout. These are narrowly scoped presets, not blanket rules
for arbitrary or mixed mods. The catalog alone does not classify or move files.
The later mapping workflow must confirm ambiguous source/destination layouts,
preserve the archive wrapper and validate the complete canonical tree with
existing path and collision policies. Deployment and export will use the same
published revision. A schema change must never rewrite an installed manifest.

Phase 1 composes the catalog as `ovgme_schemas` in the app factory and migrates
existing databases transactionally to v6 without touching payloads, project
revisions, templates or deployment journals. User-facing schema management and
project/revision assignment, normalization and deployment integration are
subsequent phases; existing behavior remains unchanged until then.

### Schema Manager — Epic #44, Phase 2

Custom definitions can be created at version 1, cloned from any available
version, or edited by appending a new version. Editing only the latest available
version prevents stale edits; allocation includes retired versions so a version
number is never reused. Deletion is a logical retirement rather than physical
removal. Built-ins are protected at the application boundary, and custom
retirement checks `project_revision_schemas` in the same immediate SQLite
transaction. This table is introduced with schema v7 and references immutable
project revisions; it has no rows until a later phase explicitly publishes a
schema-mapped revision. Phase 3 must pin valid definitions and persist provenance
atomically with revision publication. Phase 2 does not assign a schema or
change any existing payload, deployment or project metadata.

### Schema normalization planner — Epic #44, Phase 3A

`domain.schema_mapping.plan_layout` is a pure domain operation over typed
`PayloadEntry` records, package metadata and an immutable `PackageSchema`
(or no schema). It does not open an archive, write a file, access a database,
change a destination profile or deploy a package. The caller identifies any
archive wrapper explicitly and strips actual archive-root metadata from known
OvGME manifests before calling the planner. Ordinary payload README/VERSION
files remain payload; the existing package model protects the archive-root
metadata namespace.

The returned immutable `LayoutPlan` contains the selected schema version,
original entries, proposed destinations and classification per entry (unchanged,
moved, structural directory marker, ambiguous, conflict). Unchanged/moved is
relative to the unwrapped payload. A canonical tree is retained, including
case spelling. A single unwrapped directory with a distinct top-level name
may receive a suggested root-prefix mapping, but the caller must explicitly
supply that mapping to resolve the preview. Multiple roots, partially matching
prefixes and flat files require explicit source/destination choices; no
application-specific heuristics guess an aircraft identifier or discard files.

`RootMapping(source, destination)` maps a source subtree to an exact path
relative to the deployment root. Empty strings refer to the corresponding
payload root. Sources must exist and cannot overlap, including Windows Unicode
and case equivalents. Unmatched canonical entries are preserved; an unmatched
noncanonical entry is ambiguous. Obsolete ancestor directory markers may be
structural, but unmatched files are never dropped. Explicit mappings cannot move
already-canonical entries under a second prefix. Input and output trees use
the shared `PathIndex`, with the final `PackagePlan` also validating wrapper
length and payload requirements. Unsafe input/invalid rule definitions raise
`PackageError`; unresolved or conflicting plans have no usable package.
`require_package()` exposes only a fully validated preview.

Phase 3B must require user confirmation, stage bytes safely, revalidate the
preview against the current source, and atomically publish the canonical
revision with the pinned schema and mapping provenance. Phase 3A does not
change existing import, editor, export or deployment behavior.


### Schema-aware ZIP import and repair — Epic #44, Phase 3B

The existing inspection/repair wizard is also the schema-aware import flow for
ordinary or OvGME ZIPs. Quick OvGME import stays unchanged. CRC-checked archive
staging, file safety checks, limits, cancellation and one-time review keys are
shared with the existing repair workflow. Users select an archive payload root,
optional metadata exclusions, a schema version and (when needed) explicit
subtree mappings. A single-root suggestion must be accepted explicitly; mixed
layouts require exact mappings and unresolved previews cannot be published.

The domain repair planner delegates to Phase 3A, materializes implicit parent
directories with shared path validation, and validates the completed archive
against size/count limits. The review shows every original-to-deployment path,
schema version, final archive entries and excluded entries. Selected profile
must match the schema; the configured base directory is never rewritten.

The staged archive is fingerprinted with SHA-256. For ready schema previews,
a deterministic staged-payload fingerprint binds the review to paths, entry
types, sizes and file bytes. Publication rescans the private stage and verifies
its fingerprint before writing the new payload; existing snapshot validation
checks the full copied canonical plan. Cancellation and stale or repeated
review keys cannot produce duplicate projects. Source ZIPs and existing
projects or deployed manifests are never modified.

SQLite v8 adds a nullable provenance JSON column to the existing
`project_revision_schemas` table. A successful schema import records immutable
schema ID/version, source filename/hash, selected root, rules, exclusions,
per-path decisions and payload fingerprint together with the new project's
revision 1 in the existing IMMEDIATE transaction. Schema availability and
definition equality are rechecked inside that transaction, so a retired or
invalid schema cannot leave a published project. Old revisions retain their
records; mapping propagation for subsequent editor/revision operations is
Phase 3C. Existing exports consume the new project's committed canonical tree
without a second mapping pass.

### Canonical revision lifecycle — Epic #44, Phase 3C

The revision schema reference is read in the same repository transaction as the
project snapshot. Metadata edits, file/folder mutations, explicit ZIP/folder
merges, duplication and restoration carry the pinned schema and original
mapping provenance forward from the source revision (restoration deliberately
inherits from the selected historical revision, not the current one).
Historical provenance records the original mapping decision, not a claim that
subsequent edits have identical paths. No database migration is needed.

All schema-bound publish operations validate relative paths using the same
schema predicate as the normalization planner. Drafts may be empty and contain
ancestor directories; an exportable package still requires a file. Existing
unassigned packages remain compatible. Explicit update mappings run through
the same planner as ZIP repair: a canonical update stays canonical, and
attempting to prepend a second schema prefix is rejected rather than repaired
silently. Mapped parents, archive bounds and path collisions are validated.
The project preview, ZIP exporter, new-deployment comparison and deployment
all consume the committed tree; only the ZIP exporter supplies the archive
wrapper. None reinterprets or relocates payloads. Installed comparison/removal
continue to use the original manifest; no journal is rewritten.

The editor's Review layout flow can assign a version to a draft, validate an
existing canonical layout or repair an undeployed package by publishing a new
revision. The review is timestamp-signed, bound to the source project/revision,
schema, exact mapping and staged content fingerprints, and rechecked inside
the publication transaction. Bytes are copied into a private snapshot only
when paths move; unchanged layouts retain the existing immutable payload.
Replaying a confirmation or changing the source or mapping fails closed.
Active deployments remain untouched during layout migration; removing a
deployment always uses the original committed journal.

### Existing-package migration and safe re-deployment — Epic #44, Phase 4

Existing projects (both undeployed and deployed) may be explicitly migrated
through the Review layout flow using the same schema selection, before/after
mapping preview, conflict checks and signed confirmation. Applying a migration
publishes a new retained revision (`revision + 1`) with pinned schema metadata
and mapping provenance (recording whether an active deployment existed at
migration time) without modifying installed files, backups, old manifests or
the committed deployment journal.

For deployed projects, the original deployment journal remains authoritative
for removal. Attempting to preview or deploy the newly migrated revision is
rejected until the active deployment is removed — either through standard
removal or through the reviewed external-change removal recovery workflow (or
recovery retry after an interruption). Only after removal succeeds may the user
separately preview and authorize deployment of the migrated revision, preserving
all existing backup, conflict, cancellation and rollback safeguards.
