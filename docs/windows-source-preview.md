# Windows dashboard source preview

This is a maintainer-only source preview, not an installer or a supported Windows release. It targets native x64 on Windows 11. Try it from a standard local account. Record **System type** and **Installed RAM** under Settings → System → About and the version/build from `winver`. A Windows Server CI pass checks the native source path, not Windows 11 desktop support or a minimum build.

With Git, Node 22 and `uv` available, run these commands from the reviewed source checkout in PowerShell:

```powershell
npm.cmd --prefix web ci
npm.cmd --prefix web run build
Push-Location web
npm.cmd exec -- playwright install chromium
# Choose a spare loopback port. The browser comparison uses synthetic models, not the GPU.
$env:LMDASH_PLAYWRIGHT_PORT = '47483'
npm.cmd exec -- playwright test windows-workspace.spec.ts -g "inventory|submits all [0-9]+ settings"
Remove-Item Env:LMDASH_PLAYWRIGHT_PORT
Pop-Location
uv sync --locked --python 3.12
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
$env:LMDASH_BROWSER_SMOKE = '1'
uv run --locked python -m pytest -q -ra tests/test_windows_runtime.py tests/test_windows_profile.py tests/test_windows_process.py tests/test_windows_starter_assets.py tests/test_windows_cpu_starter.py tests/test_windows_workspace_assets.py tests/test_windows_workspace_gpu.py tests/test_windows_workspace_runs.py tests/test_windows_telemetry.py tests/test_windows_observation.py tests/test_windows_integrations.py tests/test_windows_strata.py tests/test_windows_maya.py
Remove-Item Env:LMDASH_BROWSER_SMOKE
```

The fixture tests use isolated profiles and ephemeral IPv4 loopback ports, request the real HTML/JS/CSS and JSON API, and save a basic GGUF preset across a process restart. Native tests exercise NTFS locks, attempted DLL substitution, exact TCP peer ownership and process-tree cleanup. They do not establish inference. Only in an approved disposable lab, run the separate acceptance test to download the pinned archives and exercise a real completion, Stop, orderly dashboard shutdown and force-termination:

```powershell
$env:LMDASH_WINDOWS_REAL_STARTER = '1'
$env:LMDASH_WINDOWS_REAL_WORKSPACE = '1'
try {
  uv run --locked python -m pytest -q -ra -s tests/test_windows_real_starter.py tests/test_windows_real_workspace.py
} finally {
  Remove-Item Env:LMDASH_WINDOWS_REAL_STARTER, Env:LMDASH_WINDOWS_REAL_WORKSPACE
}
```

`Windows source smoke` runs on pull requests to `main` using `windows-2025`. It checks both the guided starter and `LMDASH_WINDOWS_REAL_WORKSPACE=1` with Chromium and the production build. The workspace test imports two revision- and SHA-256-pinned Apache-2.0 SmolLM2 Instruct GGUFs (135M and 360M Q4_K_M), gets real bounded CPU completions, and exercises Switch, a deterministic failed replacement, Restore, and Stop. Required native cases must pass rather than skip. The job does not create an installer, publish anything, or establish physical GPU support.

The workspace gate saves zero temperature, Top K, Top P and both caches, exits the dashboard, reopens the same profile, verifies again, selects by ID and edits only Top K. It compares the displayed argv and working directory, the confirmation review, the submitted options and run snapshot with the native `CreateProcessW` input and listener PID. The source-only trace stays in the private test directory. The peer-checked model list and bounded completion, Stop and port release are separate checks. The split test is a separate opt-in below; a skip is not a pass. See the [qualification record](windows-parity.md#e--qualification) for specialized inputs and open hardware checks.

For a manual smoke with a fresh profile (the parent directory must exist on local NTFS; use a directory name not in use):

```powershell
$reviewProfile = Join-Path $env:LOCALAPPDATA 'LMDash Review Profile'
uv run --locked python -m lmdash serve --profile "$reviewProfile" --port 17878
```

Open <http://127.0.0.1:17878/> in a browser. Choose **Get started → Run a model on this computer → Download CPU starter → Verify / Use starter engine → Add starter model → Review starter arguments → Start CPU starter**. Verify that the launch preview shows an argument array, not a command to paste into a terminal. Wait for Ready, then choose **Test starter** and **Stop starter**. Confirm a nonempty model response and release of the owned IPv4 port. Closing the tab does not stop the dashboard; on this source build, exit with Ctrl+C in the console.

The pinned `llama-b13504-bin-win-cpu-x64.zip` and [Unsloth’s `Qwen3.5-0.8B-Q4_K_M.gguf`](windows-parity.md#opt-in-fixtures-not-inference-results) (549,698,976 bytes, Apache-2.0) are separate explicit downloads. The guide runs text-only with thinking and MTP off. The new starter preset uses the same defaults. To try MTP, stop the starter and choose this model in the Launch workspace with a verified compatible engine. The source smoke checks the MTP preview, not actual drafting.

If you already have the previous starter, **Download CPU starter** checks and reuses the cached engine and adds the new GGUF alongside the old one. Use **Add starter model** to register it. Older models and presets remain available in the library. For a rejected cache, move only the exact destination named by **Show recovery steps**; the previous GGUF is not a failed download.

**Verify / Use starter engine** checks the engine files and runs that Windows binary's `--version` and `--help`. The exact upstream binaries import `MSVCP140.dll`, `VCRUNTIME140.dll` and `VCRUNTIME140_1.dll`; those files are not in the ZIP. A hosted runner can have those runtimes already. On clean Windows, record missing runtime DLLs or any security policy blocks before changing the machine. LMDash does not install the runtime or bypass Windows protections. For the separately qualified frozen entry point, see the [Windows installer rehearsal](windows-installer-pilot.md); the source gate does not qualify the installer or its child DLL search.

Follow the [source workspace instructions](../SETUP.md#windows-source-preview-only) in the same dashboard. For Vulkan, use the separately pinned b13504 engine and verify/choose a usable hardware device before preview. With both modes, change a preset without disturbing the active run and review exact argv before confirming Switch. Restart and confirm the library and preset survive, verification resets, and no prior process is adopted. The default profile is `%LOCALAPPDATA%\LMDash\Profile`, separate from the app files. Dashboard lifecycle logs rotate in `logs\dashboard.log`; workspace diagnostics are held in memory. Keep the test profile separate from the normal one.

## Library and setup

Use a **separate local NTFS profile**. Before any upgrade test, quit the dashboard and back up the entire closed profile, including ACLs, config, SQLite and any sidecars, state and cached assets. Preserve the original. New keys can make an older build refuse the profile. For rollback, reopen an independent intact pre-change copy with the matching build in a compatible test environment. Do not delete data, strip unknown keys or bypass installer downgrade protections. Model and engine source folders are not part of this backup.

- **Model library → Set model folder** (or **Change model folder**): enter the exact absolute path, **Review folder**, then **Save folder**. Saving checks access but does not index files. Choose **Scan folder** separately. The scan includes subfolders, skips removed entries and reports partial results. It stops at work limits (8,192 entries, depth 16, 64 errors or a cooperative 20-second budget). Pick a smaller folder or use **Add GGUF**. Do not use network shares, junctions, links, streams, path aliases or drive roots.
- **Add GGUF** can also restore a removed entry with its saved presets. Adding any numbered part of a complete split set indexes the first shard, for example `Model-00001-of-00003.gguf`. Keep every shard in one folder. Resolve missing, inconsistent or changed files before launch. Refresh projectors explicitly; no attachment is selected automatically. While running, all parts and the selected projector are held until the Job settles.
- Under **Memory & offload**, select the desired backend with **GPU layers**. CPU and Vulkan have separate caches. Download is the default. When the engine is missing, **Use an existing llama.cpp installation → Review installation → Import reviewed files** accepts the extracted folder containing `llama-server.exe` and the reviewed files from `llama-b13504-bin-win-cpu-x64.zip` or `llama-b13504-bin-win-vulkan-x64.zip`. Only the pinned inventory is copied; extra files are not trusted. Import does not run the executable. Choose **Verify CPU engine** or **Verify GPU engine** separately. Verification is session-specific. No custom builds, generic command field or pasteable Windows foreground command.
- For confirmed cache rejection, stop the managed model and use **Show recovery steps**. Move only the named destination aside, keep the other assets, then recheck and retry. A timeout is not proof of bad bytes. For a driver or runtime failure, check the reported prerequisite before trying again. **Check again** refreshes setup; it does not authorize a download or verify an executable.
- **Active runtime** shows physical RAM available (not commit) and, when unambiguous, adapter-wide dedicated GPU usage against dedicated capacity. The difference is not a per-process allocation budget, shared RAM or proof of layer placement. Missing or ambiguous counters show unavailable. Review the selected device, actual layers, endpoint and bounded startup/timing messages separately. Do not share private diagnostics without review.

## Inference engines

This source build offers **llama.cpp** for managed Windows inference. In the local model setup view, expand **Other inference engines** for the reasons Strata and Maya are unavailable. There is no Windows CLI switch, path setting or browser override to enable them. Use a compatible GGUF with the reviewed llama.cpp backend, or use a prepared profile on Linux. Do not substitute another checkpoint or treat Tintero as Maya.

The engine-selection and prepared-profile tests use controlled adapters, not a bundled Strata or Maya runtime. See [engine selection evidence and blockers](windows-parity.md#d--engine-selection) before qualifying another build.

## Connections and control

1. **Get started → Connect a running server**: enter only the port of an already running `llama-server.exe` or `ollama.exe` bound to `127.0.0.1`. **Test connection** reads `/v1/models` without saving. **Connect (observe-only)** checks again before saving. An empty list is allowed but does not verify a model. **Recheck connection** updates the last explicit result. **Disconnect server** forgets the port, not the server.
2. **Help → Optional integrations** uses the same Test and Connect sequence. ComfyUI (`comfyui.exe`) needs `system` and `devices` at `/system_stats`. Kokoro (`kokoro_server.exe`) needs `status: ok` and `voice_default` at `/health`. Parakeet (`hermes_parakeet_server.exe`) needs `ok: true`, the actual listener `pid` and `model_dir` at `/health`. Recognized Python wrappers use absolute local script paths: `ComfyUI\main.py` beside `server.py` and `comfy\`, `kokoro_server.py` or `hermes_parakeet_server.py`. Generic Python, relative scripts and unrecognized launchers do not qualify. Use **Recheck connection** in Integrations, then **Test connection** or the service's Disconnect action. Only a checked ComfyUI row offers the loopback link.
3. Test and Connect require one recognized same-user listener and a matching connected peer. No scanning or passive HTTP checks of external servers. The saved port remains reserved after restart or listener replacement; check again to restore evidence. Observed services have no Start/Stop. A recognized image or script and a TCP snapshot are heuristics, **not authentication**, a prediction of what the next click will reach, or proof of inference. The dashboard binds only to `127.0.0.1` and retains Host/Origin and mutation checks. The profile does not isolate mutually untrusted programs under the same Windows account.

## Source CLI

Close the dashboard first. Use the same profile and dashboard port as `serve`. `doctor` reports configuration, available models, cached engine state and next steps. Opening a new profile initializes its private files. `setup` reviews one change at a time. Inspect the JSON, including all paths and the trust statement, before repeating the **same** command with `--apply` and the returned `review_id`. A changed definition needs a new review. Example for a disposable lab with existing folders:

```powershell
$reviewProfile = Join-Path $env:LOCALAPPDATA 'LMDash Review Profile'
$common = @('--profile', $reviewProfile, '--port', '17878')
uv run --locked python -m lmdash doctor @common
$change = @('--model-root', 'C:\Lab\Models')
# Alternatives, one per review:
# $change = @('--engine-folder', 'C:\Lab\Extracted CPU', '--backend', 'cpu')  # or vulkan with its matching folder
# $change = @('--comfyui-root', 'C:\Lab\ComfyUI_windows_portable', '--service-port', '18188')
uv run --locked python -m lmdash setup @common @change
# Only after review, replace the placeholder:
uv run --locked python -m lmdash setup @common @change --apply '<review_id>'
uv run --locked python -m lmdash doctor @common
```

**Managed portable ComfyUI is experimental.** Disconnect an observed ComfyUI row first. Authorize only an installation you trust in its entirety, including its embedded packages. The fixed recipe pins `python_embeded\python.exe`, `ComfyUI\main.py` and `ComfyUI\server.py`, not the whole environment. It disables custom and API nodes and browser auto-launch. Only a compatible portable distribution can run it. Review the exact arguments and working directory locally; a browser cannot choose a command. After restarting the dashboard, confirm **Start ComfyUI** or **Stop ComfyUI** in Integrations. A verified listener does not prove workflow readiness. A failed or timed-out start retains Stop for cleanup. Quit ends the separate owned Job; reopening does not restart or adopt it. No packaged CLI, administrator service, managed speech wrappers or Linux private socket adapters are provided.

## Offline split-model acceptance (opt-in)

For an approved native lab only, stage a reviewed split text model and the extracted pinned CPU package outside the app. Record model license, source revision, filenames and independent SHA-256 values. Set `LMDASH_WINDOWS_REAL_SPLIT=1`, `LMDASH_WINDOWS_CPU_FOLDER` to the extracted folder, `LMDASH_WINDOWS_SPLIT_LAST` to the absolute path of the last shard and `LMDASH_WINDOWS_SPLIT_SHA256` to the comma-separated lowercase hashes in shard order, without spaces. Run `uv run --locked python -m pytest -q -ra tests/test_windows_real_workspace.py -k offline_cpu_import_split` in that isolated session. The test requires the hashes, imports and verifies the engine, adds the last shard, checks first-shard launch, requires a bounded completion and checks exact Stop. No automatic download. Record the result separately from the ordinary CPU smoke. See the [parity record](windows-parity.md) for open native checks.
