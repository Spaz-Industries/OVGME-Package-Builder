# BIFROST VECTOR — Windows desktop (Phase 4A)

## Install or run

Download the `ovgme-windows-x64` artifact from the successful Windows CI job.
It contains:

- `BIFROST-VECTOR-<version>-win-x64-Setup.exe` â€” optional per-user
  installer, including a Start menu shortcut and optional desktop shortcut.
- `BIFROST-VECTOR-<version>-win-x64.zip` â€” portable application; extract
  the entire folder and run `BIFROST-VECTOR.exe`. Keep its companion
  `_internal` folder next to the executable.
- `SHA256SUMS.txt` â€” integrity hashes for both distributables.

The application and installer are unsigned development builds until a signed
release process is introduced. Verify the artifact source and checksums.
Windows 11 x64 is the initial target. Edge WebView2 Evergreen Runtime is used
when present; the default system browser is the fallback if startup fails.
No administrator privileges or separately installed Python are required. Deployment
can only write locations permitted by the current Windows user.

## Existing Flask workspace: read this before first launch

1. Close the Flask server and any other desktop/mod-manager processes using this
   workspace. Do not run the desktop launcher and Flask developer server at the
   same time against the same project storage.
2. Locate the old data root. From the original activated Python environment, this
   command prints the default path without opening the database:

   ```powershell
   python -c "from flask import Flask; from pathlib import Path; print(Path(Flask('ovgme_builder').instance_path) / 'projects')"
   ```

   If you configured another `PROJECT_DATA_ROOT`, use that location instead.
   Confirm it contains `projects.sqlite3`, `payloads`, and (for deployments)
   `deployments`. Back up the **entire** directory while all software is stopped.
3. Install the EXE or extract the portable ZIP, but do not launch from a shortcut yet.
   From PowerShell, use the full executable path and the actual workspace location:

   ```powershell
   & "$env:LOCALAPPDATA\Programs\Spaz Industries\OVGME Package Builder\BIFROST-VECTOR.exe" --adopt-workspace "C:\path\to\instance\projects"
   ```

   For a portable build, substitute its extracted executable path. From source,
   use `python -m ovgme_builder.desktop --adopt-workspace "C:\path\to\instance\projects"`.
4. Check the project list, legacy library settings, base directories and deployed
   state before deploying or removing anything. Adoption reuses the old directory
   in place. It does not convert old ZIPs, relocate files or copy backups.
5. Subsequent launches remember the same workspace. The launcher rejects attempts
   to change an already configured workspace rather than risk orphaning backups.
   If you have already created a desktop workspace or encounter a missing database
   or backup directory, stop and reconcile the full workspace; do not delete the
   settings/database to force a fresh start.

## Data, exit and upgrades

BIFROST VECTOR is a rebrand of OVGME Package Builder. The Inno Setup application
ID and established install/data directory names remain unchanged. Close the
previous launcher before updating. In-place upgrades install the new
`BIFROST-VECTOR.exe` and create branded shortcuts, removing the old executable
and default legacy shortcuts from the installation. The installer does not
rename or relocate a workspace. Portable users should launch the new executable
from its extracted folder and avoid running the old version concurrently.
The source distribution and old `ovgme-builder` command remain compatible; the
new `bifrost-vector` command invokes the same launcher.


New desktop installations use `%LOCALAPPDATA%\OVGME Package Builder\projects`.
That contains SQLite metadata, private payload snapshots, original-file backups
and deployment journals. `workspace.json` points to the selected workspace,
which may be elsewhere after adoption. `desktop.log` records launcher diagnostics.
The installed application folder is separate from the data. Uninstalling or updating
application binaries does **not** remove projects, settings or backups and does not
automatically uninstall deployed mods.

Close the application before installing an update. The File > Exit application
menu asks for confirmation and refuses shutdown while another request or a
deployment/removal operation is active. Closing the native window also refuses
while busy. Wait for the operation or use its existing safe Cancel control first.
Force-quitting Windows or terminating the process is not a safe cancellation.

If WebView2 fails to start, the same local application opens in the default browser.
To force browser mode, pass `--browser`. Use **File > Exit application** when done;
closing just the browser tab does not terminate the local server. A second desktop
instance is rejected while the first is running. The launcher binds only 127.0.0.1;
it tries the last-used port then obtains an available port from the OS. If the port
changes, browser-origin preferences such as theme/panel widths may reset; projects
and deployment state do not reset.

## Build from source on Windows

From an activated Python 3.12 x64 virtual environment:

```powershell
python -m pip install -e '.[desktop,build,dev]'
python -m ovgme_builder.desktop
# Close the interactive launcher before building.
.\scripts\build_windows.ps1
```

Install Inno Setup 6 with a compiler accessible to the build account. The script
checks PATH and standard program directories, or set
`$env:INNO_SETUP_ISCC = 'C:\path\to\ISCC.exe'`. For the trusted self-hosted
Windows runner, configure the repository Actions variable `INNO_SETUP_ISCC`
if necessary; the service account must have access to that executable. The
portable application is built in `dist/desktop/`, and the final distributables
and checksums in `dist/release/`. Help > About shows the version embedded from
`pyproject.toml` when the executable is built; source checkouts read the same
manifest, while installed Python wheels use distribution metadata. CI checks the
displayed version against the Windows package version.

PR quality builds and browser smoke tests remain on GitHub-hosted runners. Trusted
main builds use the existing configured self-hosted labels. Only disposable hosted
Windows quality jobs perform the installer/uninstaller smoke, never the shared
Windows build VM. YAML-only edits still do not trigger CI. No release is published
automatically by this phase.

## Acceptance checklist (Windows 11)

Automated CI verifies the executable launches its isolated Waitress server and
serves health, dashboard, About, CSS, JS and Bootstrap assets. Hosted Windows CI
also silently installs, smoke-tests the installed executable and uninstalls it.
These headless checks do not prove WebView2 interactive behavior. Complete and
record the following manually before publishing:

- [ ] Install as a normal user; launch from shortcut with a native window and no
  console, Python requirement or separate browser. Open Help > About.
- [ ] Verify fallback with `--browser` and exit via the File menu; port conflict
  does not prevent startup; a second desktop launch is rejected.
- [ ] Create/edit a disposable project; upload files/folders via picker and drag
  and drop; browse a base directory and legacy library; import and download ZIP
  through WebView2. Include a representative multi-gigabyte mod within the configured
  limits and enough free disk space for temporary/staged copies.
- [ ] In the legacy library, select one or more sizable ZIPs and click **Import
  selected packages**. Verify the button becomes gray and disabled immediately,
  a progress dialog is visible, duplicate submissions are ignored, and the dialog
  dismisses when the operation finishes. Refresh the results and confirm that only
  the selected projects were created. The window must be safe to exit afterward.
  If navigation fails, use **View results** rather than submit again. A failed or
  interrupted submission requires a fresh form after checking Projects.
- [ ] Deploy and remove to a disposable directory containing an existing file;
  verify disabled button, progress, safe cancel, restored originals and DB state.
  Attempt to close while the operation is active; it should refuse.
- [ ] Adopt a backed-up existing Flask workspace with projects, a legacy library
  and an active deployment; verify preservation across exit/restart and update,
  then remove a disposable deployment and compare original file bytes.
- [ ] Uninstall/reinstall using disposable data and verify retained workspace and
  deployment backups. Confirm no user data is installed beneath program binaries.
- [ ] Verify exported archives using the real OvGME client using
  [the client smoke checklist](client-smoke.md).

Hosted/multi-user support, auto-update, code signing, and automatic release
publishing are outside Phase 4A.
