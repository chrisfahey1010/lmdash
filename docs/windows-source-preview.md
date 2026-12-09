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

`Windows source smoke` runs on pull requests to `main` using `windows-2025`. It checks both the guided starter and `LMDASH_WINDOWS_REAL_WORKSPACE=1` with Chromium and the production build. The workspace test imports two revision- and SHA-256-pinned Apache-2.0 SmolLM2 Instruct GGUFs (135M and 360M Q4_K_M), gets real bounded CPU completions, and exercises Switch, a deterministic failed replacement, Restore, and Stop. Required native cases must pass rather than skip. The job does not create an installer, publish anything, or establish physical GPU support.

For a manual smoke with a fresh profile (the parent directory must exist on local NTFS; use a directory name not in use):

```powershell
$profile = Join-Path $env:LOCALAPPDATA 'LMDash Review Profile'
uv run --locked python -m lmdash serve --profile "$profile" --port 17878
```

Open <http://127.0.0.1:17878/> in a browser. Choose **Get started → Download CPU starter → Verify / Use starter engine → Add starter model → Review starter arguments → Start CPU starter**. Verify that the launch preview shows an argument array, not a command to paste into a terminal. Wait for Ready, then choose **Test starter** and **Stop starter**. Confirm a nonempty model response and release of the owned IPv4 port. Closing the tab does not stop the dashboard; on this source build, exit with Ctrl+C in the console.

The pinned `llama-b12359-bin-win-cpu-x64.zip` and `qwen2.5-0.5b-instruct-q4_k_m.gguf` are separate explicit downloads. Verify checks the engine files and runs that Windows binary's `--version` and `--help`. The exact upstream binaries import `MSVCP140.dll`, `VCRUNTIME140.dll` and `VCRUNTIME140_1.dll`; those files are not in the ZIP. A hosted runner can have those runtimes already. On clean Windows, record missing runtime DLLs or any security policy blocks before changing the machine. LMDash does not install the runtime or bypass Windows protections. For the separately qualified frozen entry point, see the [Windows installer rehearsal](windows-installer-pilot.md); the source gate does not qualify the installer or its child DLL search.

Follow [Launch your own text GGUF on Windows](../SETUP.md#launch-your-own-text-gguf-on-windows) in the same dashboard. For Vulkan, use the separately pinned b12359 engine and verify/choose a usable hardware device before preview. With both modes, change a preset without disturbing the active run and review exact argv before confirming Switch. Restart and confirm the library and preset survive, verification resets, and no prior process is adopted. The default profile is `%LOCALAPPDATA%\LMDash\Profile`, separate from the app files. Dashboard lifecycle logs rotate in `logs\dashboard.log`; workspace diagnostics are held in memory. Keep the test profile separate from the normal one.

Folder scan, other server connections, integrations, and general hardware telemetry remain outside scope. The dashboard binds only to `127.0.0.1` and keeps Host/Origin and mutation checks. Listener metadata is a snapshot, not authentication or an atomic ownership guarantee. The profile and loopback do not isolate mutually untrusted software running as the same Windows user. This preview is for personal PCs, not shared or managed deployments.
