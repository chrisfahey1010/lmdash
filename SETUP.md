# Set up LMDash

## Use an existing llama.cpp installation

Choose **Use existing llama.cpp** on the welcome screen or in **Help → Setup → Run a model on this computer**. On Linux, **Find llama.cpp** beside the launch warning opens the same dialog. You don't need a model to do this. The search checks common installation and build folders and the dashboard's `PATH`, not your whole disk. It doesn't run a candidate, download files or start a server.

- **Linux:** Choose the `llama-server` you trust and select **Verify & use**. If it isn't listed, paste a full file or folder path (for example `~/llama.cpp` or `/opt/llama.cpp/build/bin`) and choose **Find here**. The check runs `--version` and `--help` in place. A successful check saves that path for all llama.cpp models. Keep its libraries alongside it. Reverify after restarting LMDash or rebuilding the engine. If a location is rejected, check that the file is executable and that other users cannot modify the build or its parent folders.
- **Windows x64:** Paste the extracted folder or `llama-server.exe` path if needed. Choose **Review CPU** or **Review Vulkan**, then **Import & verify**. Managed launch requires matching upstream b13504 files on local NTFS. LMDash checks the executable and required DLLs, copies only reviewed files to a private cache, then verifies the cached engine. No installer or new download is required. Set **GPU layers** to 0 for CPU or choose Vulkan in the workspace. After restarting, verify the cached engine again.
- **Already serving, or using a different Windows build?** Start your own server if needed. Choose **Connect a running server**, enter its local port, test it and connect. This shows the last checked model list; LMDash cannot launch, switch or stop an external server.

For managed launch, choose **Add GGUF** or select a model already in your library. Review the launch settings before starting it. The guided CPU starter is separate and optional.

## Run your first model from the dashboard

See the [Ubuntu download and installation instructions](https://lmdash.org/) for current availability. On Ubuntu 24.04 (64-bit Intel or AMD), open the installed LMDash app and choose **Get started → Run a model on this computer**. These steps use the pinned, text-only CPU starter. They don't require a GPU driver or administrator access after the `.deb` is installed. The dashboard shows the source and size of each download before you approve it.

1. Review the download sources and sizes. Choose **Download CPU starter**. LMDash doesn't download anything on its own. It checks both files against their pinned SHA-256 hashes before saving them to your profile. The model can take a while on a slow connection. If a download times out, a retry starts the unfinished file again and reuses any good files already saved. To quit during a download, choose **Cancel download** and wait for cancellation to finish first.
2. Choose **Verify / Use starter engine**, then **Add starter model**. These are separate approvals. Nothing starts, and LMDash won't replace a different registered engine.
3. Choose **Review starter command**, then **Start CPU starter**. If the default inference port is occupied, choose **Use a different local port**, enter an unused port, and review the new command. This doesn't change the default port, your presets, or the server already using it. When the starter is **Ready**, choose **Test starter** to send one short prompt to that exact local run. The **Model response** is shown separately from readiness. Choose **Stop starter** and confirm when you're done.

### Try chat or MTP on Windows and Linux (this checkout)

The guided CPU download uses [Unsloth’s Qwen3.5-0.8B-MTP Q4_K_M](https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/tree/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c). It does not replace a previous Qwen2.5 file or saved presets. The guided test keeps thinking, MTP and WebUI off.

1. Stop the guided starter and select `Qwen3.5-0.8B-Q4_K_M.gguf` in the library. Verify the selected llama.cpp engine if prompted.
2. For chat, enable **Launch workspace → Advanced settings → Server → llama.cpp WebUI**. For speculative decoding, independently enable **MTP** in **Common overrides**. Save the preset if you want to reuse these settings.
3. Launch or confirm **Switch model**. Once **Ready**, choose **Open chat** under **Inference endpoint**. This opens the bundled llama.cpp UI in a new tab at `http://127.0.0.1:<inference-port>/`, not the dashboard port or the `/v1` API. Closing the tab does not stop the model. Editing a preset does not change the running server.

### DFlash and DFlash-2

Use a matching **drafter GGUF** from the target model's publisher. Unlike MTP, this is a separate file. LMDash does not download drafters or infer compatibility from a filename.

1. Put the drafter beside the target GGUF or in its `dflash/` subfolder. Put an optional vision projector beside the target. Add the **target**, or refresh it if it was already indexed. A folder scan also works. Moving or replacing a file requires another refresh.
2. Verify llama.cpp. The optional CPU and Windows Vulkan downloads now use **b13504**. Windows users upgrading from a previous pin must download or import the matching build and verify it. On Linux, verify your own GPU build for GPU offload. Existing binaries are not silently upgraded.
3. Enable **DFlash**, choose a matching file if needed, and set the draft limit. The model metadata and the selected engine determine the available modes. Use either MTP or DFlash, not both. For plain inference leave both off. Review the command and save a named preset before launch if you want to reuse it.

**Muse Glimmer 1.5 30B:** with one matching DFlash-2 drafter and one matching projector, **Glimmer 128K** fills in editable settings. It requests 131,072 tokens, full GPU offload, F16 caches, seven draft tokens with probabilistic sampling, high reasoning effort, vision and WebUI. It preserves your port. This is a high-memory recipe, not a hardware fit check. Stop any standalone server using the port or GPU first. If resources are tight, reduce context or use a smaller configuration instead.

### Starter recovery

If a starter file already exists but LMDash rejects it on download, verification, or add, choose **Show recovery steps**. Stop any server using the affected asset. Open the shown folder in Files and rename or move aside only the named item, leaving the other one in place. Return to LMDash and choose **Check again → Download CPU starter**. LMDash doesn't move or overwrite the existing file for you.

If you already have an engine, a model file, or a running server, use the corresponding setup option instead. If managed launch is unavailable, see **Advanced: manual CPU starter setup** in the guide.

## Windows 11 installer pilot

Use only the exact setup EXE and matching SHA-256 supplied by the maintainer. This is an unsigned, non-public-release candidate for native Intel/AMD x64 Windows 11 on a personal PC. Keep Defender, SmartScreen and Smart App Control enabled. If policy blocks the installer or engine, stop and report the prompt; do not change your security settings. Don't install the pilot over a profile you need, and don't use it on a shared or managed PC.

1. Install from a standard Windows account, then open **LMDash** from **Start**. It opens your default browser at `http://127.0.0.1:7878/`. If the app says that address is busy, close the other app using its own controls; LMDash won't contact it or take it over. If LMDash is already open, find its icon in the notification area (including hidden icons) and choose **Open LMDash**.
2. Choose **Get started**, then **Run a model on this computer** if offered, then **Download CPU starter**. Review the sources and sizes before downloading the separate llama.cpp CPU engine and Qwen model. Choose **Verify / Use starter engine**, **Add starter model**, **Review starter arguments**, and **Start CPU starter**. If verification reports a missing Microsoft runtime, report it; the installer does not install a system runtime or bypass protections.
3. Wait for **Ready**, choose **Test starter** and check for a nonempty **Model response**, then **Stop starter**. Closing a browser tab doesn't quit LMDash. Right-click the tray icon and choose **Quit LMDash**. Quit cancels outstanding download work and stops any app-owned model. Use Quit before reinstalling, updating, or removing LMDash from **Settings → Apps → Installed apps**. Downgrading is not supported.
4. Open LMDash again and check that a saved preset survived. The installer/uninstaller leaves `%LOCALAPPDATA%\LMDash\Profile` in place, including settings, catalog, presets and downloaded assets. The private dashboard log is `logs\dashboard.log` inside the profile. Don't send the raw profile or logs without reviewing them.

For the qualification record and checksum command, see the [maintainer pilot checklist](docs/windows-installer-pilot.md#standard-account-windows-11-walkthrough).

### Launch your own text GGUF on Windows

These steps describe the v0.1.2-beta.1 workspace, not the earlier starter-only beta or the unqualified source changes below.

1. In **Model library**, choose **Add GGUF** and enter the absolute path to a compatible single-file text GGUF on local NTFS. LMDash leaves the file in place. Choose **llama.cpp** and **GPU Layers: 0 (CPU)** or **all (Vulkan)**. Set a served alias, context and free loopback port. **Save As** records these settings without running or downloading an engine.
2. Use the workspace **Set up CPU engine** or **Set up GPU engine** action. CPU reuses the guided starter's engine but does not need the starter model. The Vulkan engine is a separate download. If several distinguishable hardware devices are verified, choose one for this session. After Quit, verify cached files again when prompted; a saved preset does not store a device token or start anything.
3. Review **Exact launch arguments**, then choose **Launch model**. If the guided starter is running, stop it first. For a running workspace model, confirm **Switch model**. A bad replacement is refused before stopping the current model; if startup fails after the switch and the Job settles, **Restore previous configuration** retries the previous model, mode and port. If cleanup is unconfirmed, use **Stop** or tray **Quit**, not Restore.
4. For Vulkan, Ready requires the selected device, a model buffer on that device, full-layer offload and an owned, healthy loopback listener. `all` means all model layers, not every operation or byte; VRAM must also fit the context and compute buffers. If launch fails, try a smaller GGUF or context, check the graphics driver, or choose CPU yourself. LMDash does not install drivers or silently fall back to CPU. No hardware/driver combination is qualified by a test fixture or a hosted CPU-only runner.

### Windows source preview only

In the source **Launch workspace**, choose **Common overrides** and **Advanced settings** just as on Linux. Leave optional values blank for engine defaults; zero is an explicit sampling value. Save As, reopen the saved preset, and check the selected engine again after restarting. Save does not switch a running model. For **GPU layers → Custom**, enter a positive whole count and verify the Vulkan device. Check the placed/total count in Runtime. If the engine clamps the request, lower it explicitly or choose another model. No automatic CPU fallback.

Enable MTP only with verified file and engine support. Select a matching vision projector explicitly, or choose **None** for text only. Review **Exact launch arguments** and the working directory; the copied JSON array is not a terminal command. These controls have fixture coverage, not an installed Windows compatibility guarantee.

The [maintainer preview](docs/windows-source-preview.md) adds the expanded workspace, **Set model folder → Review folder → Save folder → Scan folder**, numbered split GGUFs, **Use an existing llama.cpp installation** for the pinned CPU and Vulkan packages, and Windows memory and setup diagnostics. Saving a folder does not scan it. Use **Get started → Connect a running server** for an external llama.cpp or Ollama server, or **Help → Optional integrations** for existing ComfyUI, Kokoro or Parakeet. Test before connecting. Observation cannot start or stop a process. Portable ComfyUI control requires separate local authorization; there are no managed Windows speech wrappers.

These are source changes, not claims about an installed beta. Use a separate private local NTFS profile. Before testing an upgrade, close LMDash and back up the whole profile. Older builds may refuse new settings. Restore a separate intact backup for rollback; never delete user data or bypass installer downgrade protections. Arbitrary engine executables, multi-GPU splitting, Strata and Maya are not supported on Windows. See the [test record](docs/windows-parity.md) for what still needs a Windows desktop.

## Terminal setup and recovery

The following commands are for Linux. For Windows source `doctor` and `setup`, use the [Windows CLI guide](docs/windows-source-preview.md#source-cli).

Use this section if you prefer a terminal or want to review proposed changes before applying them. The examples use `~/.local/bin/lmdash` for the [tarball release candidate](README.md#install-a-linux-release-candidate). For the `.deb`, substitute `/usr/bin/lmdash` and run from any directory. If developing from source, substitute `.venv/bin/python -B -m lmdash` and run from the same checkout serving the dashboard. Use the same profile environment as the dashboard.

For the `.deb`, `/usr/bin/lmdash open --no-browser` verifies readiness through the packaged dashboard's private control socket, rechecks the owner of the local listener, and prints the URL. This verifies what is running at the time of the check, not what will serve a later browser connection. If Open reports pending unit changes, review the user unit and sign out and back in (or explicitly run `systemctl --user daemon-reload` after confirming the changes).

**Stop → Quit → package manager.** Stop any managed model in LMDash and wait for **Quit LMDash** (or `/usr/bin/lmdash quit`) to succeed before you update, roll back, or remove the `.deb`. Quit checks the packaged service's running profile, not a different profile selected by your shell. It does not control source, tarball, or foreground dashboards. If you already replaced the package, only a previous dashboard that retained its own frontend can reliably refresh its old tab for Stop; don't rely on that recovery for older builds.

On a legacy profile, the `.deb` can find a trusted `~/.local/bin/llama-server` when the existing defaults are missing. If your binary is elsewhere, set `llama_binary` to its absolute path in your profile or use the explicit registration steps below.

Recent source, tarball, and `.deb` builds hold a private `dashboard.lock` while serving a profile. Older builds do not participate in that lock. Close the previous dashboard and stop its managed model before sharing a profile across installations. To run side by side, use separate XDG config, data and state directories and separate dashboard and inference ports.

1. **Check prerequisites without writing anything.** No executable candidates are run; no services or HTTP endpoints are contacted.

   ```sh
   ~/.local/bin/lmdash setup preflight --json
   ```

   Before a source build, preflight also works with `python3 -B -m lmdash` from the checkout (Python 3.11 or newer, no virtual environment). Without `systemd --user`, run the dashboard in the foreground; observing a supported server does not require a user manager.

2. **Review exactly one chosen change or group of changes.** To observe an already-running llama.cpp or Ollama server, read its port from its own launcher and substitute it below (this example uses `18080`). To register a local llama.cpp binary and an optional directory containing existing models, substitute your own **absolute paths**. A root is not required to add a single GGUF in the dashboard.

   ```sh
   ~/.local/bin/lmdash setup plan --json --observe-llm-port 18080
   ```

   ```sh
   ~/.local/bin/lmdash setup plan --json --details \
     --llama-binary '/absolute/path/to/llama-server' \
     --model-root '/absolute/path/to/model folder'
   ```

   `--details` displays private paths; leave it off in transcripts sent to a hosted agent. If you approve the displayed changes, substitute the exact returned `plan_id`:

   ```sh
   ~/.local/bin/lmdash setup apply '<plan_id>'
   ~/.local/bin/lmdash doctor --json
   ```

   Decline by **not** running `apply`. The preview writes only a private receipt under the LMDash state directory. Apply updates configuration only; it doesn't install software, scan your library, start a model, or take over another process. Register a binary only if you trust its source: explicit approval runs that binary's help and version checks. Other llama.cpp builds may set different device and network defaults; only the pinned CPU recipe is tested here.

3. **Open the dashboard and verify.** Run `~/.local/bin/lmdash url`, then `~/.local/bin/lmdash serve` and visit that URL.

   - **llama.cpp:** In **Help → Setup → Run a model on this computer**, choose **Check again** to discover a CLI registration, then **Check engine compatibility** for the configured binary. **Check again** does not execute it. A versioned profile shows **Engine ready** only after an explicit check of the current binary in that dashboard process. Restarting the dashboard or replacing the binary requires a new check; it does not stop an existing inference run. Legacy profiles keep their existing launch path.
   - **Model folder:** Use **Set a model folder** in the Model library or plan `--model-root` on its own in the terminal. Choose a folder that contains models, not your home directory. After applying, restart only the dashboard instance for this profile, then explicitly choose **Scan folder** in the Model library. **Check again** does not reload the root or index files. For a single file, **Add GGUF** works without setting a folder.
   - **External server:** Use **Help → Setup → Connect a running server → Test connection** or request the individual configured check with `~/.local/bin/lmdash doctor --json --check-endpoint observe-llm`. A model list verifies observation only, not inference.

## Verify in the dashboard

If an indexed GGUF is missing or has changed, restore any missing parts at their original paths and use **Recheck this file** on its Model library row. This re-inspects that entry in place and keeps its presets. **Refresh library** reloads the list without re-inspecting files.

When an observe-only connection uses the runtime port, LMDash shows **Observe-only server** if the listening sockets still match the last explicit check. This is a local metadata match, not another model-list request, liveness check, or permission to control the server. If the listener changes or LMDash restarts, use **Test connection** again.

## CLI status and safety

| Status | Next action |
| --- | --- |
| `not_configured` | Choose a port or path, or leave the optional item unset. |
| `candidate` | Review the source or listener, then explicitly confirm or test it. |
| `available` / `reachable` | Proceed; reachability is not proof of a model response. |
| `needs_input` | Follow the reported `action`. Don't guess at a directory, port, or permission. |
| `conflict` | Make a new plan if stale. Choose another port or use the original owner's controls; never stop an unknown process to clear it. |
| `unsupported` | Leave the option unset or follow the reported local fix. |

JSON is one versioned object on stdout. Exit codes: `0` succeeded (optional items may be missing), `2` needs a choice or conflict resolution, `1` operation error. Stop before installing anything unless you've reviewed the source, version, cost, and destination. Never stop the model serving your setup agent to make room for a test. LMDash is loopback-only and intended for a single-user workstation; that does not make local commands or outputs private from other processes or from a hosted agent you share them with.

## Optional integrations

In **Help → Optional integrations**, enter the port of a service you already run on `127.0.0.1`. **Test connection** checks metadata without saving. **Connect (observe-only)** checks it again, then saves only the port. Runtime shows the latest explicit check for that saved port; after a dashboard restart, test it again. Setup never starts a service, and choosing a port does not authorize contact with an unidentified or socket-activated listener.

| Integration | Recognized process and read-only HTTP contract |
| --- | --- |
| ComfyUI | Direct Python `main.py` in a `ComfyUI` checkout with `server.py` and `comfy/`. `GET /system_stats`: a JSON object with a `system` object and `devices` array. A verified check offers an **Open ComfyUI** link. |
| Kokoro | Direct Python `kokoro_server.py` wrapper. `GET /health`: a JSON object with `status: "ok"` and a nonblank, printable `voice_default` string of at most 256 characters. |
| Parakeet | Direct Python `hermes_parakeet_server.py` wrapper. `GET /health`: a JSON object with `ok: true`, an integer `pid` matching the sole verified listener process, and a nonblank, printable `model_dir` string of at most 4096 characters. |

Checks require a listener owned by the dashboard user and a recognized process (or the locally authorized ComfyUI unit for managed status). They accept HTTP 200 and UTF-8 JSON, with a one-second HTTP deadline, a 64 KiB body limit and an 80 KiB wire limit; no proxy, redirects, or compression. Setup does not submit speech, audio, images, or workflows. These metadata contracts were exercised with synthetic services. They do not imply compatibility with other wrappers or prove synthesis, transcription, or image generation; there is no tested speech installation recipe here.

From the terminal, use `setup plan --json --comfyui-port <port>`, review and apply the receipt, then run `doctor --json --check-endpoint comfyui`. The plan and apply do not contact the listener. Regular `doctor` does not probe it either.

**Existing installs:** Browser Connect and CLI setup do not replace existing managed or implicit legacy controls. On an unversioned profile, an old `comfyui_port` by itself still leaves legacy ComfyUI Start/Stop intact. To replace those controls with observation, edit `${XDG_CONFIG_HOME:-$HOME/.config}/lmdash/config.toml` locally: set `comfyui_port` and `comfyui_observe_only = true`, without `comfyui_unit`. On a legacy profile, setting `kokoro_port` or `parakeet_port` locally opts that service out of its legacy wrapper controls. Do not add `version = 1` merely to enable an integration.

**Advanced local controls:** See [the example TOML](examples/config.example.toml). Set `comfyui_unit` and `comfyui_port` locally to opt in to controls for an existing `systemd --user` service. Start requires an inactive, loaded unit and a free, non-socket-activated port. Stop requires an identified listener owned by the current unit invocation. The optional `[private_socket]` mapping takes an exclusive `.socket`/`.service` pair. Runtime checks unit metadata only; **Ready on demand** does not contact the socket. Start targets the socket; Stop targets both units. Use a Unix socket or a TCP port distinct from the dashboard, inference, and integration ports: a unit-name mapping does not declare a numeric port reservation. Setup does not install or modify unit files.

Clients confirming either new managed action must send the original eligible row's `action_token` from `GET /api/status` as `expected_action_token` in the JSON POST to `/api/services/{id}/{action}`. The token binds the current dashboard, private config revision, requested action, and unit/invocation evidence; it is not a credential. If the action is stale or unconfirmed, refresh and check the original unit locally before retrying. Legacy controls still accept `{}`. Known or unverified socket activation blocks compatibility health probes too. Process, listener, and systemd metadata are heuristic evidence, not authentication or an atomic guarantee against port or unit handoff.

`GET /api/status` includes `services_status`. Only `ready` with no rows means there are no connected integrations. `busy` means a profile operation is in progress; `unavailable` means no fresh service snapshot could be read. Keep any last-known rows visible in those cases, but don't offer actions from them. Recheck always opens the saved service and port; it doesn't send a probe until you choose **Test connection**.

Within one profile, cooperating setup writers and workload controls share a nonblocking lock on the private state directory, acquired before the separate config or per-run/service lock. An in-flight run retains its port. When the manager verifies a clean exit, a status check can recognize that the port is no longer reserved without changing the run record. An exact, verified Stop can reconcile the retained record. Uncertain submission or ownership stays reserved; don't clear the record to make an operation succeed. This coordination does not bind the kernel port or serialize manual edits, external processes, independent profiles, or systemd actions outside LMDash.
