# Windows dashboard source preview

This is a maintainer-only source preview, not an installer or a supported Windows release. It targets native x64 on Windows 11. Try it from a standard local account. Record **System type** and **Installed RAM** under Settings → System → About and the version/build from `winver`. A Windows Server CI pass checks the native source path, not Windows 11 desktop support or a minimum build.

With Git, Node 22 and `uv` available, run these commands from the reviewed source checkout in PowerShell:

```powershell
npm.cmd --prefix web ci
npm.cmd --prefix web run build
uv sync --locked --python 3.12
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
uv run --locked python -m pytest -q -ra tests/test_windows_runtime.py tests/test_windows_profile.py tests/test_windows_process.py tests/test_windows_starter_assets.py tests/test_windows_cpu_starter.py
```

The fixture tests use isolated profiles and ephemeral IPv4 loopback ports, request the real HTML/JS/CSS and JSON API, and save a basic GGUF preset across a process restart. Native tests exercise NTFS locks, attempted DLL substitution, exact TCP peer ownership and process-tree cleanup. They do not establish inference. Run the separate acceptance test to download the pinned archives and exercise a real completion, Stop, orderly dashboard shutdown and force-termination:

```powershell
$env:LMDASH_WINDOWS_REAL_STARTER = '1'
uv run --locked python -m pytest -q -ra -s tests/test_windows_real_starter.py
Remove-Item Env:LMDASH_WINDOWS_REAL_STARTER
```

`Windows source smoke` runs both layers on `windows-2025` after an approved push. Read both results and note skips. The job does not create an installer or publish anything.

For a manual smoke with a fresh profile (the parent directory must exist on local NTFS; use a directory name not in use):

```powershell
$profile = Join-Path $env:LOCALAPPDATA 'LMDash Review Profile'
uv run --locked python -m lmdash serve --profile "$profile" --port 17878
```

Open <http://127.0.0.1:17878/> in a browser. Choose **Get started → Download CPU starter → Verify / Use starter engine → Add starter model → Review starter arguments → Start CPU starter**. Verify that the launch preview shows an argument array, not a command to paste into a terminal. Wait for Ready, then choose **Test starter** and **Stop starter**. Confirm a nonempty model response and release of the owned IPv4 port. Closing the tab does not stop the dashboard; on this source build, exit with Ctrl+C in the console.

The pinned `llama-b12359-bin-win-cpu-x64.zip` and `qwen2.5-0.5b-instruct-q4_k_m.gguf` are separate explicit downloads. Verify checks the engine files and runs that Windows binary's `--version` and `--help`. The exact upstream binaries import `MSVCP140.dll`, `VCRUNTIME140.dll` and `VCRUNTIME140_1.dll`; those files are not in the ZIP. A hosted runner can have those runtimes already. On clean Windows, record missing runtime DLLs or any security policy blocks before changing the machine. LMDash does not install the runtime or bypass Windows protections. For the separately qualified frozen entry point, see the [Windows installer rehearsal](windows-installer-pilot.md); the source gate does not qualify the installer or its child DLL search.

Add another GGUF by its absolute path to check basic preset storage. Restart with the same options and confirm the library and preset survive. The default profile is `%LOCALAPPDATA%\LMDash\Profile`, separate from the app files. Dashboard lifecycle logs rotate in `logs\dashboard.log`. Keep the test profile separate from the normal one.

Only the pinned starter is launchable. Existing GGUFs can be cataloged and have presets saved, but are not eligible to launch. Switch/Restore, folder scan, other server connections, integrations, and hardware telemetry are outside this slice. The dashboard binds only to `127.0.0.1` and keeps Host/Origin and mutation checks. Listener metadata is a snapshot, not authentication or an atomic ownership guarantee. The profile and loopback do not isolate mutually untrusted software running as the same Windows user. This preview is for personal PCs, not shared or managed deployments.
