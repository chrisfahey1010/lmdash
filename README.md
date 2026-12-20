# LMDash

A local-first inference launcher for llama.cpp, Strata, and Maya on Linux, with controls for speech services and ComfyUI. Choose an installed model or prepared profile, inspect the exact command, and start a supervised model. Selecting a model does not change what is serving.

## Open it

See [Ubuntu download and installation instructions](https://lmdash.org/) for current availability, release notes, checksums, and the exact terminal fallback. If no installer is listed, use the source instructions below.

Open **LMDash** from the app menu and choose **Get started**. You don't need an AI agent, a model, or an inference engine to begin. Choose **Run a model on this computer** for the optional CPU starter, **Connect a running server**, or **Skip for now**. Return from **Help → Setup**. See [SETUP.md](SETUP.md) for the first-response walkthrough or terminal alternatives.

**Already have llama.cpp?** In this checkout, choose **Use existing llama.cpp** on the welcome screen. Linux can use your existing `llama-server` in place. Windows can import matching CPU or Vulkan files without downloading them. If you already run a server, connect to it without transferring control. See [Use an existing llama.cpp installation](SETUP.md#use-an-existing-llamacpp-installation).

### Windows 11 x64

Use the [download page](https://lmdash.org/) and the release notes for the exact installed version. The v0.1.2-beta.1 workspace and the earlier starter-only beta do not include the changes in this checkout. The per-user installer bundles the dashboard runtime, not an inference engine, graphics driver or model. Git, Node.js, Python and `uv` are not required to use the installer.

For the v0.1.2-beta.1 workspace, use **Add GGUF → Inference engine: llama.cpp → GPU Layers: 0 (CPU) or all (Vulkan)**. Download or verify the selected engine in the workspace, review the exact argument array, and choose **Launch model**. Named presets retain the model, mode, alias, context and port; choosing another preset is not a launch. **Switch model** requires confirmation, and a settled failed Switch can offer **Restore previous configuration**. Use **Stop** or tray **Quit LMDash** to end the managed model. See [Windows setup](SETUP.md#windows-11-installer-pilot) for limitations and [installer qualification](docs/windows-installer-pilot.md) for evidence requirements. No specific Vulkan GPU/driver combination is claimed until the exact installer passes on physical hardware.

Windows and Linux share llama.cpp settings for MTP, [DFlash and DFlash-2](SETUP.md#dflash-and-dflash-2), vision, caches, sampling and **llama.cpp WebUI**. The optional guided download now uses Qwen3.5-0.8B with embedded MTP. Stop the guided starter, select the model in **Launch workspace**, enable **Advanced settings → Server → llama.cpp WebUI** and launch. Choose **Open chat** under **Inference endpoint** when Ready. Windows adds a **Custom** layer count and uses a verified Vulkan device. The browser and API tests check the full preset through launch submission. They do not prove native inference or qualify an installer.

For testing, the [Windows guide](docs/windows-source-preview.md) covers model folders and split GGUFs, importing pinned engines, memory and diagnostics, connecting running servers and integrations, and locally authorized portable ComfyUI. The [parity record](docs/windows-parity.md) separates fixture results from outstanding native tests. Use a disposable profile, not your installed profile.

### Ubuntu desktop package lifecycle

On Ubuntu 24.04 (64-bit Intel/AMD), open the downloaded `.deb` from Files in App Center and authorize installation. Then find **LMDash** in the app menu. Installing and removing require administrator approval; opening and using LMDash do not. The package does not start a dashboard or model, install starter assets, or edit your profile at installation.

**Stop → Quit → package manager.** Before updating, rolling back, or removing the `.deb`, stop your managed model in LMDash. Then right-click the packaged **LMDash** icon in the app menu and choose **Quit LMDash** (`/usr/bin/lmdash quit` in a terminal). Wait for Quit to succeed before using the package manager. Quit refuses an active or unresolved managed run.

If you already installed a replacement while a dashboard that retains its own frontend was running, Open refuses the older instance. Return to its original tab (refresh if needed), stop the managed model, Quit, and reopen from the app menu. Older builds that didn't retain their own frontend aren't guaranteed to recover this way. This is recovery, not support for hot updates.

Use the package manager to install, update, or remove the `.deb`. For terminal installation of an already downloaded package, copy the version-specific APT command from the [download instructions](https://lmdash.org/). Use `/usr/bin/lmdash serve` only if you want to run the dashboard in the foreground. Closing its browser tab does not quit a menu-launched dashboard.

Removing the `.deb` removes only package files. It leaves your settings, catalog, presets, models, engines, and source or tarball desktop registrations alone. Use the same profile only sequentially, with the previous instance closed. For side-by-side testing, use separate absolute XDG config, data, and state directories and separate dashboard and inference ports. A menu-opened package uses the desktop session's profile, not overrides from an unrelated terminal.

If the package won't open, run `/usr/bin/lmdash open --no-browser` from your desktop session for the exact reason. `systemctl --user status lmdash-desktop.service` and `journalctl --user -u lmdash-desktop.service -b` show the package's unit and logs, not the source or tarball unit. If a local override is reported, review it before reloading the user manager; don't forcibly stop an unknown listener or substitute the source dashboard for the packaged one.

### Install a Linux release candidate

Use the no-admin tarball if it is listed in the [download instructions](https://lmdash.org/), or if a maintainer has given you a candidate and its verified checksum. It targets Ubuntu 24.04 on x86-64 with **Python 3.12** and [**uv**](https://docs.astral.sh/uv/getting-started/installation/). It includes the built dashboard. You don't need Node.js, npm, Git, Docker, or sudo. Installation fetches the locked Python runtime dependencies unless they're already in your uv cache. It doesn't install an inference engine or model, start services, or write runtime configuration.

Download the `.tar.gz` and its matching `.sha256` file into the same directory. In that directory, replace the value of `bundle` below with the filename you downloaded. The checksum command must succeed before extraction:

```sh
(
  set -e
  bundle='PUT-THE-EXACT-DOWNLOADED-FILENAME-HERE.tar.gz'
  sha256sum --check --strict -- "$bundle.sha256"
  tar -xzf "$bundle"
  cd "${bundle%.tar.gz}"
  python3.12 install.py install
)
```

The app is at `$XDG_DATA_HOME/lmdash-app` (default `~/.local/share/lmdash-app`) and the launcher is at `~/.local/bin/lmdash`. These are separate from your profile. Start in the foreground and open the printed loopback URL (by default `http://127.0.0.1:7878`):

```sh
~/.local/bin/lmdash url
~/.local/bin/lmdash serve
```

Use **Ctrl+C** to close the foreground dashboard. To check it, run `~/.local/bin/lmdash doctor --json`. For the optional application-menu shortcut, run `python3.12 install.py desktop` from the extracted bundle, then open **LMDash** from the menu. That step needs a working systemd user manager; the foreground dashboard does not. Managed model and integration controls also require a compatible user manager.

Re-running `python3.12 install.py install` checks the same candidate without replacing your profile. To remove the app, quit the foreground dashboard or stop your registered LMDash dashboard first, then run `python3.12 install.py uninstall` from the extracted bundle using the same XDG directories. It leaves your settings, catalog, presets, integrations, and models in place. If this bundle was installed without desktop registration, uninstall leaves any other LMDash shortcut and service intact. This candidate does not adopt a source checkout or overwrite a different release. Keep the extracted bundle or the verified archive for removal. Do not run the installer over an existing setup to migrate it; rehearse with a separate profile first.

### Install from source

Requirements for a source build: Linux, Git, Python 3.12, `uv`, Node.js 22.12+ and npm. Desktop registration needs a working `systemd --user` session. To launch, switch, or restore models from LMDash, `systemd-run` must also support literal arguments (`--expand-environment=no`). Without that flag, you can still stop an existing managed run and control supported integrations through the working user manager.

```sh
git clone https://github.com/chrisfahey1010/lmdash.git
cd lmdash
./install.sh
# Optional terminal equivalent of the menu shortcut:
.venv/bin/python -m lmdash open
```

The installer builds the web UI and optionally registers the LMDash menu entry and dashboard user unit. If you register it, find **LMDash** in the app menu to open it. The installer needs no sudo and does not enable autostart at login. Reinstalling keeps same-checkout registrations as written, including local unit environment settings. The installer and menu launcher refuse conflicting systemd units, drop-ins, or pending unit changes rather than replacing or starting an unverified service. Use foreground mode to try a second checkout or run without a working user manager.

### Run in the foreground

After building the assets, run:

```sh
.venv/bin/python -m lmdash url    # print the configured dashboard URL
.venv/bin/python -m lmdash serve  # then open that loopback URL in your browser
```

To build without desktop registration, use `uv sync --locked`, `npm --prefix web ci`, and `npm --prefix web run build` instead of `./install.sh`. Without a compatible user supervisor, use **Connect a running server** to observe an existing llama.cpp or Ollama server, or use the CPU starter's reviewed foreground command. Managed Start, Stop, and Restore require a compatible user manager. The dashboard's health check verifies only the dashboard, not inference.

## Choose a model and engine

Pick a checkpoint in **Model library**, then choose **Inference engine** below **Launch preset**. llama.cpp is the default when a matching indexed GGUF is available. One checkpoint can have multiple launch targets; different weights and quants remain separate. If two Strata profiles use the same weights, choose between them under **Strata profile** instead of in the library. Launch presets and unsaved edits stay separate for each target.

To declutter the library, hover over a GGUF card or reach it with the keyboard, then use the red trash button and confirm. This leaves your files and other engine profiles in place. Folder scans skip removed entries; use **Add GGUF** with the original file path to bring the entry and its saved presets back.

An unverified engine is still selectable. For an available standalone GGUF, use **Use this GGUF with llama.cpp** to index the same file for a trial, or **Check with Strata** to run the installed CLI's read-only plan. Plan acceptance is not proof that a model loads or fits. Strata serving still needs a prepared profile for the exact weights; Maya needs its prepared Inkling install. LMDash explains a known build-specific incompatibility instead of attempting that launch. Changing a choice does not start, stop, download, or replace a model.

## llama.cpp workflow

1. **Choose a model.** A fresh dashboard starts with an empty library. Add an existing GGUF by path, or use **Scan folder** after configuring a GGUF folder. Projectors are attachments, not launchable language models.
2. **Choose or save a preset.** Context, thinking mode, default reasoning effort, and speculative decoding (MTP or DFlash) are per-launch choices. **Auto** follows the model’s template; **On** and **Off** set the server’s default thinking mode. When supported by both the template and llama.cpp, the effort is a fallback for requests that omit it, not a token limit. For Qwen3.8-27B-UD-Q4_K_M, the template default is `xhigh`, with `low` and `medium` also available. Keep **Auto + Model default** to avoid imposing a particular effort from the launcher, or choose a fallback such as **Medium** for clients that send none. Set a reasoning budget separately if you need a token cap. **Save** updates the selected preset only when it has edits, and those edits survive rescans. **Save As** creates a separate preset without overwriting an existing name. Neither changes the running model.
3. **Inspect and launch.** Advanced settings sit below speculative decoding in the launch workspace, including a copyable shell-quoted preview. For vision, put a matching projector GGUF beside the model and refresh the selected model (or **Scan folder** for the whole library). Select the projector explicitly; **None** runs text-only. The backend passes an argument list, not a shell string. MTP needs compatible tensors in the file **and** an engine that accepts draft-MTP options.
4. **Monitor or switch.** A managed model has health and journal output. **Switch model** requires a change to the model, preset selection, or launch options, plus explicit confirmation. If the selected model is already running, the workspace opens with its launch options. External services can be observed but LMDash does not assume ownership of the process occupying the inference port.

## Strata workflow

1. **Prepare the model in Strata.** Use Strata to install its engine, model pack and any draft files, then save and launch the preset once. `strata profile list` should show the prepared serving profile. A saved launch preset that has not been prepared yet is not enough. A Strata pack may include GGUF shards, but **Add GGUF** is for llama.cpp, not Strata.
2. **Pick the model and choose Strata in LMDash.** If multiple prepared profiles use those weights, select one in the workspace. Override context, KV format, parallel slots, drafting, VRAM reserve, conversation cache, or port. Leave fields at their defaults to inherit the profile, except the port defaults to the shared `8080`. Launch a draft directly or save named LMDash presets. LMDash validates overrides against the installed engine and uses a private generated run config for engine changes; the original Strata profile stays unchanged.
3. **Launch or switch.** The engines default to `http://127.0.0.1:8080/v1`; select the newly served model ID in your client after a switch. Strata runs in its own memory-bounded user unit with offline serving (no remote image fetches or MCP/tool subprocesses). LMDash does not retune, download components, expose a tunnel, or kill an external listener. Only prepared profiles without API key authentication are supported. Tested with Strata Terminal 0.2.18 / engine 0.1.64 on HIP.

If Strata already owns the endpoint, stop it from its original launcher before starting it from LMDash. Only the legacy profile keeps the old idle observation of usual ports (`8080`, `8090`); neither profile adopts external processes. If a switch fails, LMDash restores a prior Strata run only if the saved native profile and run config still match. The Strata unit has a host-memory cap of 80% and no swap; disk availability or a valid launch plan does not guarantee the model will fit in RAM or VRAM.

The runtime strip shows GPU memory and host RAM separately. Host RAM uses Linux `MemAvailable` to count reclaimable cache as available; it does not include swap.

## Maya / Inkling 2 Mini workflow

1. **Pick Inkling 2 Mini in the library and choose Maya in the workspace.** Set `maya_root` to a prepared ROCm installation (legacy profiles default to `~/Applications/maya-inkling-mini`). LMDash uses the install's Python HTTP frontend, `local/inkling-2-mini.json`, and the downloaded weights, tokenizer and vision encoder/projector. There is no GGUF import, download, or rebuild step for a Maya launch. The optional `local/inkling-2-mini.dspark.json` and drafter weights enable the DSpark choice.
2. **Configure or launch as-is.** The tested plain profile uses a 131,072-token context, FP8 KV, minimal reasoning, a 32,768-token generation cap, and vision enabled. You can save named presets with overrides for context, KV, reasoning, generation cap, vision, idle unload, port, and plain vs. DSpark. Vision uses the prepared CPU encoder while text inference runs on the GPU. DSpark is opt-in, not assumed faster. The private generated config and shell preview both preserve the install-root working directory; LMDash doesn't modify the native profiles or standalone logs.
3. **Use the local API.** The default is `http://127.0.0.1:8080/v1`, model ID `inkling-2-mini`. The managed service uses a 12 GiB host-memory ceiling and no swap. VRAM is separate; if a larger KV format doesn't fit, choose FP8 or reduce the context. Idle unload frees the language engine until the next request; Stop also releases the resident vision encoder. Native diagnostics are in `$XDG_STATE_HOME/lmdash/maya-configs` alongside the generated run configs.

The standalone `maya-ik2.service` and `maya-ik2-dspark.service` on port `18085` stay observe-only. Stop any running standalone Maya in its original launcher before starting Maya from LMDash; a different port does not free the GPU allocation.

Tested with Maya 1.1.70 on a Radeon RX 7900 XTX and the Inkling `UD-Q4_K_XL` weights. After launch, `/health` reports the actual context, output cap and vision status; `/v1/models` reports `inkling-2-mini` and the supported input modalities. For DSpark diagnostics, use the native counters in `maya-configs/dspark.engine.log`; the HTTP `draft_n` field counts suffix drafting, not DSpark.

## Local configuration and data

A new profile creates `~/.config/lmdash/config.toml` (or `$XDG_CONFIG_HOME/lmdash/config.toml` when set to an absolute directory) with `version = 1`. Everything else is optional; see the [example configuration](examples/config.example.toml) and use [the terminal setup commands](SETUP.md) to review changes first.

Restart the dashboard after changing configuration. An unversioned file or an existing catalog, run record or same-checkout desktop registration without a TOML retains legacy behavior, including implicit engine/integration settings. Don't add `version = 1` to an existing installation just to update it: missing settings have different meanings. Rescans preserve saved model names and preset IDs and values, including older automatically seeded presets. The library and presets are stored in `$XDG_DATA_HOME/lmdash` (default `~/.local/share/lmdash`); run ownership lives in `$XDG_STATE_HOME/lmdash` (default `~/.local/state/lmdash`). Keep those directories outside the checkout, along with the configuration directory.

**Local use only.** The backend binds IPv4 loopback and serves the built UI on the same origin. It checks Host, Origin, and a custom request header for mutations; it does not expose arbitrary shell execution. This is a single-user workstation tool, not an authenticated remote administration service. Do not put it behind a public reverse proxy or port forward it on a shared network.

## Troubleshooting

- **No models:** scan the configured GGUF root, use Add for llama.cpp files elsewhere, or prepare a Strata or Maya installation and refresh the library.
- **A GGUF is still unavailable after restoring it:** choose **Recheck this file** on its Model library row. It updates the saved entry without replacing its presets. **Refresh library** does not re-inspect the file. See [Setup verification](SETUP.md#verify-in-the-dashboard).
- **Launch failed:** inspect the run log. If a switch failed, **Restore previous configuration** offers to relaunch the prior run with its exact options after you confirm. LMDash rechecks the model, engine and port before starting it; saved presets stay unchanged. A model can fit on disk but not fit in VRAM alongside its context cache, a projector, or a speech model. Try a shorter context or select a smaller GGUF. No service is automatically evicted.
- **Port occupied:** **Observe-only server** means the listener on the runtime port still matches the last explicit connection check. LMDash cannot stop it. If the listener has changed, use **Test connection** in Setup to check again. To launch separately, choose an unused inference port; never kill an arbitrary PID to clear a port.
- **Dashboard itself won’t open:** run `systemctl --user status lmdash.service` and `journalctl --user -u lmdash.service -n 80 --no-pager`. Run `.venv/bin/python -m lmdash url` for the configured URL.

## Develop and test

```sh
uv sync --frozen
npm --prefix web ci
npm --prefix web run build
.venv/bin/pytest -q
LMDASH_BROWSER_SMOKE=1 .venv/bin/pytest -qs tests/test_onboarding.py::test_blank_profile_starts_without_scanning_or_probing
(cd web && npm exec playwright test)  # fixture-backed; no model required
.venv/bin/python -m lmdash serve  # when the installed dashboard is not serving
```

`lmdash/api.py` exposes the local API. `adapters.py` defines the model-source and launch-spec boundary: `library.py` and `engine.py` handle llama.cpp, `strata.py` validates prepared Strata profiles, and `maya.py` adapts installed Inkling profiles. `runs.py` applies per-engine runtime policy and supervises owned runs. `services.py` adapts installed speech services and ComfyUI. `web/` contains the React/TypeScript dashboard. Tests use local fixtures and do not load real models.

### Build a release candidate

Use a clean, isolated Git checkout of the reviewed commit on Ubuntu 24.04 amd64, with system Python 3.12, npm, and `uv` (for the `.deb`). The release build does not use the development `web/dist`. Stage one fresh frontend with Node 22.23.4 and pass its absolute path to both builders. The label below does not create a Git tag.

```sh
stage_root=$(mktemp -d "${TMPDIR:-/tmp}/lmdash-candidate.XXXXXXXX")
tag=v0.1.0-ci.0.1
npm exec --yes --package=node@22.23.4 -- /usr/bin/python3.12 -I -B -S \
  packaging/build_web.py --output-dir "$stage_root/web"
/usr/bin/python3.12 -I -B -S packaging/build_release.py --tag "$tag" \
  --web-build "$stage_root/web" --output-dir "$stage_root/packages"
/usr/bin/python3.12 -I -B -S packaging/build_deb.py --tag "$tag" \
  --web-build "$stage_root/web" --output-dir "$stage_root/packages"
```

The private stage records SHA-256 hashes of committed inputs and the allowlisted Vite output, bound to Git HEAD. Both builders verify it; after changing commits, build a new stage. Source exports without a Git checkout are not supported. Both packages include their source commit, a file inventory with SHA-256 hashes, and the [MIT license](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md). Check the separate `.sha256` file before extracting or installing. CI exercises both artifacts and saves them with their checksums and manifests; it does not publish a GitHub Release. Follow the [maintainer release procedure](https://github.com/chrisfahey1010/lmdash/blob/main/RELEASING.md) for qualification and separate publication approval.

## Remove source-checkout desktop integration

For a release candidate use its `install.py uninstall` command above. For a source checkout, inspect `systemctl --user show lmdash.service -p FragmentPath -p WorkingDirectory` and the desktop entry. Continue only if both are from the checkout you intend to unregister. Stop any model **you want to stop** using the app first. Remove the source dashboard integration without deleting weights or presets:

```sh
systemctl --user stop lmdash.service
rm -- "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/lmdash.service" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/applications/lmdash.desktop"
systemctl --user daemon-reload
```

The checkout, catalog and speech services are left intact.
