# Roadmap and delivery plan

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0 Foundation | Format research, ADRs, requirements, Flask skeleton, tests, CI, backlog | Foundation PR ready for review; quality gates pass; compatibility unknowns tracked. |
| 1 Package engine | Domain path/metadata policies, validated ZIP export/import | Synthetic fixtures, malicious ZIP tests, byte-preserving round trip, real OvGME verification on disposable target roots. |
| 2 Project management | SQLite migrations, isolated storage, CRUD and duplicate | Persistence across restart; transactional failure and isolation tests. |
| 3 Advanced web editor | Bootstrap dashboard, file tree/workspace/properties, drag/drop, live preview/validation and download | End-to-end create/upload/edit/build/download smoke; keyboard, accessibility and large-file UX. |
| 3 follow-up — Universal packages | Generic/custom default, DCS and MSFS presets, project-only destination references, migration | Existing project data survives v1 migration; all presets share the same relative archive rules; custom references stay outside ZIP. |
| 3 follow-up — Local mod management | Journaled Deploy/Remove, legacy ZIP library and File/Help menu | Restore backups, refuse conflicts, retain state across restart, import without touching originals. |
| 4A Windows desktop | Single-instance launcher, WebView2, Waitress loopback, persistent workspace adoption, PyInstaller and per-user Inno Setup | Frozen HTTP smoke; hosted installer/uninstaller smoke; interactive Windows acceptance and existing-workspace recovery. |
| 4B Hosted deployment | Container/Gunicorn, auth, quota and per-user isolation | Hosted security and deployment tests; hosted release assets. |
| 5A Comparison and conflicts | Read-only destination review and installed revision comparison | Ownership/structural conflicts block deployment; stale review rejected before mutation; verify file-level differences. |
| 5B.1 Version history | Retained immutable project revisions, comparison and restoration | Baseline migration, transactional history, safe restore as a new revision; no change to deployed snapshot. |
| 5B.2 Merge Update | Merge ZIP, folder and individual files into a package | Explicit root mapping, SHA-256 preview, conflict decisions, progress, cancellation and a new retained revision. |
| 5C Repair | Explicit, journal-aware recovery and integrity checks | No destructive automatic repair; preserve original backups. |
| 5D Templates | Destination and package templates | Reusable generic presets without simulator-specific assumptions. |
| 5E Batch operations | Multi-project review and operations | Preserve ownership, progress, cancellation and recovery safeguards. |

## Phase 1 test-first strategy

1. Domain tests for valid/invalid Windows-compatible stems, ASCII version parsing and relative paths, all destination presets, repeated/case collisions, file-directory conflicts.
2. ZIP writer tests using tiny generated fixture files; archive names, roots, compression, metadata placement, bytes, deterministic ordering and failure cleanup. No proprietary application or game assets committed.
3. ZIP reader tests for valid legacy metadata, implicit directories, safe renamed containers, ambiguous roots, descriptive/missing/unsafe version text, traversal/links/device names/collisions, corruption and streaming quotas. Validate before commit to storage.
4. Integration tests for import/export round-trip; actual OvGME client smoke in a disposable Windows directory with enable/disable. Record evidence and known incompatibilities.

## Phase 2 test-first strategy

1. Create, list, update, duplicate and delete persisted projects; reopen the SQLite
   database and verify IDs, revisions, timestamps, metadata and payloads.
2. Exercise independent payload copies and import/export using the existing engine.
3. Inject a database commit-path failure, malformed imports, unsafe paths, Windows
   collisions, invalid streams and limits; verify the committed snapshot is preserved.
4. Race two edits to the same revision; reject the stale writer. Recover orphaned
   snapshots while preserving live and unrecognized directories.

## Phase 3 test-first strategy

- HTTP/integration tests exercise local Host and remote-address restrictions, CSRF,
  upload limits, stale edits and confirmed deletion, project CRUD and ZIP import/export.
- Project service tests verify atomic batch uploads, exact-case lookup, case-only
  rename, recursive folder deletion, separate payload bytes and failure rollback.
- Chromium tests run the dashboard/editor journey: create, add folder, file/folder
  upload, drag/drop, rename, delete, save metadata, theme/resize, download ZIP, duplicate,
  delete and re-import. Check mobile width and generated archive bytes.
- Hosted smoke continues on Windows, independently of the self-hosted main quality jobs.

## Phase 4A test-first strategy

- Validate first-launch workspace selection, atomic settings, adoption of a prior
  deployed project with original backups intact, refusal to switch workspaces,
  and single-instance locking.
- Verify loopback binding, occupied-port fallback, Host/CSRF protection, large
  request limit parity, safe exit while requests or deployment jobs are active,
  and actual local HTTP rendering from the executable.
- Build and test a portable Windows executable and per-user installer. Hosted
  Windows tests install, smoke and uninstall in a disposable directory.
- Complete the [Windows desktop acceptance checklist](windows-desktop.md) on
  Windows 11, including WebView2 uploads/downloads, safe cancellation,
  existing-workspace adoption and real OvGME client compatibility before release.

## Engineering workflow

Implement one focused backlog issue per PR, keep acceptance criteria explicit, add tests before new behavior, update the compatibility contract when evidence changes. Run all local checks listed in README. CI artifacts provide coverage evidence; no release until client smoke and deployment controls pass. PR quality runs and Chromium smoke stay GitHub-hosted; trusted main quality runs use configured organization self-hosted runners. YAML-only edits do not trigger automatic CI. No project secrets or user mod data in the repository.
