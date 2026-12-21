# Roadmap and delivery plan

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0 Foundation | Format research, ADRs, requirements, Flask skeleton, tests, CI, backlog | Foundation PR ready for review; quality gates pass; compatibility unknowns tracked. |
| 1 Package engine | Domain path/metadata policies, validated ZIP export/import | Synthetic fixtures, malicious ZIP tests, byte-preserving round trip, real OvGME verification on disposable target roots. |
| 2 Project management | SQLite migrations, isolated storage, CRUD and duplicate | Persistence across restart; transactional failure and isolation tests. |
| 3 Advanced web editor | Bootstrap dashboard, file tree/workspace/properties, drag/drop, live preview/validation and download | End-to-end create/upload/edit/build/download smoke; keyboard, accessibility and large-file UX. |
| 4 Deployment | Waitress local, container/Gunicorn hosted, auth, quota and isolation | Windows install/run smoke; hosted security and deployment tests; release assets. |
| 5 Advanced | Templates, version history, package repair/comparison/conflicts, batch | Feature-specific acceptance tests; no regression of core package rules. |

## Phase 1 test-first strategy

1. Domain tests for valid/invalid Windows-compatible stems, ASCII version parsing and relative paths, both target profiles, repeated/case collisions, file-directory conflicts.
2. ZIP writer tests using tiny generated fixture files; archive names, roots, compression, metadata placement, bytes, deterministic ordering and failure cleanup. No DCS assets committed.
3. ZIP reader tests for valid legacy metadata, implicit directories, wrong stem, missing/invalid version, traversal/links/device names/collisions, corruption and streaming quotas. Validate before commit to storage.
4. Integration tests for import/export round-trip; actual OvGME client smoke in a disposable Windows directory with enable/disable. Record evidence and known incompatibilities.

## Engineering workflow

Implement one focused backlog issue per PR, keep acceptance criteria explicit, add tests before new behavior, update the compatibility contract when evidence changes. Run all local checks listed in README. CI artifacts provide coverage evidence; no release until client smoke and deployment controls pass. Use GitHub-hosted runners initially; self-hosted release infrastructure can be considered when release packaging exists. No project secrets or user mod data in the repository.
