# Windows dashboard source preview

This is a maintainer-only boot check, not an installer or a supported Windows release. It targets native x64 on Windows 11. Try it from a standard local account. Record **System type** under Settings → System → About and the version/build from `winver`. A Windows Server CI pass checks the native source path, not Windows 11 desktop support or a minimum build.

With Git, Node 22 and `uv` available, run these commands from the reviewed source checkout in PowerShell:

```powershell
npm.cmd --prefix web ci
npm.cmd --prefix web run build
uv sync --locked --python 3.12
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
uv run --locked python -m pytest -q -ra tests/test_windows_runtime.py tests/test_windows_profile.py
```

The tests use isolated profiles and ephemeral IPv4 loopback test ports, request the real HTML/JS/CSS and JSON API, and add synthetic GGUF metadata and save presets across a process restart. No model or engine is downloaded or run. The `Windows source smoke` Actions workflow runs the same native tests on `windows-2025` after an approved push of the review branch; it doesn't create an installer or publish anything. Note any skipped tests in the gate evidence.

For a manual smoke with a fresh profile (the parent directory must exist on local NTFS; use a directory name not in use):

```powershell
$profile = Join-Path $env:LOCALAPPDATA 'LMDash Review Profile'
uv run --locked python -m lmdash serve --profile "$profile" --port 17878
```

Open <http://127.0.0.1:17878/> in a browser. In **Get started**, add a local `.gguf` by its absolute path and save a basic preset with alias, context and port. Stop the source dashboard with Ctrl+C, restart it with the same options, and confirm the library and preset survive. The default profile, when no `--profile` is given, is `%LOCALAPPDATA%\LMDash\Profile`, separate from the app files. Dashboard lifecycle logs rotate in `logs\dashboard.log` in the profile. Keep the test profile separate from the normal one.

Engine registration/downloads, command preview, inference and managed run controls, folder scan, other server connections, integrations, and hardware telemetry are not available in this slice. The dashboard binds only to `127.0.0.1` and keeps Host/Origin and mutation checks. Loopback is not authentication between mutually untrusted users on the same PC. This preview is for personal PCs, not shared or managed deployments.
