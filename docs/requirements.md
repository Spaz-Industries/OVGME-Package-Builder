# Product requirements

## Scope

A browser-based package authoring utility for any software or game managed by OvGME. Local and hosted deployments share domain/application logic. The package format is independent of the target profile; ZIP generation is independent of local installation. A separate explicitly confirmed local deployment operation can install or restore the validated payload.

| ID | Requirement | Acceptance criteria |
|---|---|---|
| R1 | Project management | Create, list, edit, persist, duplicate and delete projects; metadata includes name, version, author, description and one target profile and optional destination name/root reference. A duplicate has independent files and identity. Confirm destructive operations. |
| R2 | File management | Upload individual files and folder trees, preserve relative paths, drag and drop, create/rename/delete folders and files, navigate a live tree and preview package paths. No silent overwrites. |
| R3 | Build | Validate, display errors/warnings, generate standard ZIP with matching archive/container names and optional root metadata; download without changing the source project. |
| R4 | Import | Validate an existing OvGME ZIP before extraction, load metadata and payload, let users edit and rebuild. Unsupported archives fail with actionable errors; repair is a separate feature. |
| R5 | Profiles | Default to generic/custom application; include DCS Saved Games, DCS installation directory and MSFS Community presets. Optional custom destination name and base-directory reference persist with the project, including imports and duplicates. OvGME independently configures its root for ZIPs; direct local deployment validates the selected root on confirmation. Never embed it in ZIP. Preserve legacy profiles on migration. |
| R6 | Advanced UI | Dashboard; three-panel editor (tree, workspace, properties); resizable panes; accessible keyboard navigation; drag/drop alternative picker; progress, validation and preview; light/dark themes. |
| R7 | Persistence | SQLite stores project IDs/metadata and revisions; file payloads remain in isolated storage. Atomic operations, restart persistence, safe cleanup. |
| R8 | Local mode | Windows-first loopback server, no account required; local data stays local and uploads are bounded. Linux/macOS development supported. |
| R9 | Hosted mode | Authentication, authorization, workspace isolation, CSRF protection, quotas, HTTPS, audit/cleanup, concurrent edit handling and production WSGI deployment required before exposure to users. |
| R10 | Large mods | Stream uploads and builds to disk; bounded memory; configurable caps on upload/archive bytes, entry count, expanded size, compression ratio and storage usage; progress and cancellation. |
| R11 | Security | Treat archives, paths, files, metadata as untrusted. Reject traversal, malicious links, unsafe Windows names, duplicates/collisions, unsupported encryption, corrupt archives and excessive expansion. Never execute user files. Enforce checks at service boundary, not just in UI. |
| R12 | Local mod lifecycle | Deploy/remove from dashboard, retain original backups and durable revision/root/manifest state, reject overlap and external changes, recover interrupted operations safely. Local-only. |
| R13 | Legacy library and menu | Persist a local ZIP directory, select and import existing archives without modifying originals; File and Help → About menu. |

## Non-goals for initial release

Hosted direct installation and remote host directory browsing; repository XML distribution; game integrity-check workarounds; scanning arbitrary host directories; client-side execution of mod scripts; package signing. Package comparison, templates and batch generation are future work.

## Phase 0 acceptance

- Document format with source, target profile semantics and unresolved client-compatibility checks.
- Establish Python 3.12 Flask factory, minimal bootable app, project config and test layout.
- Establish TDD and independent 80% line/80% branch/50 CRAP gates; CI on Windows and Linux; browser smoke on Windows.
- Document dependency direction, threat model, acceptance tests and implementation backlog.
- No production exporter or hosted service until Phase 1+ controls and client testing are complete.
