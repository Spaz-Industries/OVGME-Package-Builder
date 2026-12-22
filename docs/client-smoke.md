# Real OvGME client smoke — Phase 1 release gate

Status: **not yet run on an installed OvGME client.** The automated tests verify ZIP structure,
round-trips, validation, safety, and the fixture/checker itself, not OvGME's enable/disable behavior.

## Generate disposable fixtures

In PowerShell from the repository root, with the Python development environment activated:

```powershell
python scripts/client_smoke.py prepare .\ovgme-client-smoke
python scripts/client_smoke.py check-disabled .\ovgme-client-smoke
```

The directory must not exist beforehand. This creates four independent profiles,
`generic`, `saved_games`, `installation`, and `msfs_community`, each with `target`,
`mods`, `backup`, and `source` directories. Generate a fresh directory after updating
from the two-profile fixture version.
The archives are synthetic; do **not** set OvGME's root to a live application directory.

## Use the real Windows client

1. Record the installed OvGME version. Create a disposable OvGME configuration for each preset with root,
   mods and backup paths pointing to the respective profile's generated folders.
2. Refresh each configuration; verify the package name, version 1.2.3 and description with
   author annotation are displayed. Record screenshots or observations.
3. Enable all fixture mods. Run `python scripts/client_smoke.py check-enabled .\ovgme-client-smoke`.
   Confirm replacement and added file bytes match, and README/VERSION are not installed.
4. Disable all fixture mods. Run `python scripts/client_smoke.py check-disabled .\ovgme-client-smoke`.
   Confirm original bytes restored and added file removed.
5. Use OvGME's own Make Mod-Archive function with the fixture source and compare its ZIP structure
   and metadata encoding to the generated archives. Try absent metadata, versions 1/1.2/1.2.3/1.0.0.0,
   spaces in names, non-ASCII descriptions and ZIP64 separately in disposable directories.
   Verify four-component version display separately from repository update detection (legacy comparisons use only three components).
   Document observed support; the current engine intentionally rejects non-ASCII description
   metadata and ZIP64.

Record actual results in issue #3. Until this step has evidence, do not claim the package engine
has been verified against OvGME itself.
