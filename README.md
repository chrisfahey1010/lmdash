# LMDash

A local-first inference launcher for llama.cpp, Strata, and Maya on Linux, with controls for speech services and ComfyUI. Choose an installed model or prepared profile, inspect the exact command, and start a supervised model. Selecting a model does not change what is serving.

## Open it

Choose **LMDash** in the application menu. The shortcut starts the dashboard on demand and opens **http://127.0.0.1:7878**. Closing the tab does not stop the model. LMDash never launches a model or enables a speech service just because you opened the app.

### Install from source

Requirements: Linux with a working `systemd --user` session and journal, Python 3.12, `uv`, Node 22+ and npm. Prepare at least one inference engine and model (see below). No engine or speech integration requires the others.

```sh
./install.sh
# Optional terminal equivalent of the menu shortcut:
.venv/bin/python -m lmdash open
```

The installer builds the web UI and writes **only** the LMDash menu entry and dashboard user unit. It needs no sudo, does not enable autostart at login, and does not change your inference engine or Hermes configuration. Keep the checkout where it was installed, or rerun the installer after moving it. After upgrading a running dashboard, use `systemctl --user restart lmdash.service` to load backend changes.

## Choose a model and engine

Pick a checkpoint in **Model library**, then choose **Inference engine** below **Launch preset**. llama.cpp is the default when a matching indexed GGUF is available. One checkpoint can have multiple launch targets; different weights and quants remain separate. If two Strata profiles use the same weights, choose between them under **Strata profile** instead of in the library. Launch presets and unsaved edits stay separate for each target.

An unverified engine is still selectable. For an available standalone GGUF, use **Use this GGUF with llama.cpp** to index the same file for a trial, or **Check with Strata** to run the installed CLI's read-only plan. Plan acceptance is not proof that a model loads or fits. Strata serving still needs a prepared profile for the exact weights; Maya needs its prepared Inkling install. LMDash explains a known build-specific incompatibility instead of attempting that launch. Changing a choice does not start, stop, download, or replace a model.

## llama.cpp workflow

1. **Choose a model.** On first use the dashboard indexes `~/LLM`. Use Scan to refresh it or add a local GGUF by path. Projectors are attachments, not launchable language models.
2. **Choose or save a preset.** Context, thinking mode, default reasoning effort, and multi-token prediction (MTP) are per-launch choices. **Auto** follows the model’s template; **On** and **Off** set the server’s default thinking mode. When supported by both the template and llama.cpp, the effort is a fallback for requests that omit it, not a token limit. For Qwen3.8-27B-UD-Q4_K_M, the template default is `xhigh`, with `low` and `medium` also available. Keep **Auto + Model default** to avoid imposing a particular effort from the launcher, or choose a fallback such as **Medium** for clients that send none. Set a reasoning budget separately if you need a token cap. **Save** updates the selected preset only when it has edits, and those edits survive rescans. **Save As** creates a separate preset without overwriting an existing name. Neither changes the running model.
3. **Inspect and launch.** Advanced settings sit below MTP in the launch workspace, including a copyable shell-quoted preview. For vision, put a matching projector GGUF beside the model and choose **Refresh projectors** (or **Scan folder** for the whole library). Select the projector explicitly; **None** runs text-only. The backend passes an argument list, not a shell string. MTP needs compatible tensors in the file **and** an engine that accepts draft-MTP options.
4. **Monitor or switch.** A managed model has health and journal output. **Switch model** requires a change to the model, preset selection, or launch options, plus explicit confirmation. If the selected model is already running, the workspace opens with its launch options. External services can be observed but LMDash does not assume ownership of the process occupying the inference port.
5. **Manage integrations.** A listening Higgs socket with an idle worker is ready on demand, not offline. Below the speech services, ComfyUI controls the existing `comfyui.service` user unit and links to `http://127.0.0.1:8188/` once the service is ready. LMDash does not install ComfyUI or start it on page load.

## Strata workflow

1. **Prepare the model in Strata.** Use Strata to install its engine, model pack and any draft files, then save and launch the preset once. `strata profile list` should show the prepared serving profile. A saved launch preset that has not been prepared yet is not enough. A Strata pack may include GGUF shards, but **Add GGUF** is for llama.cpp, not Strata.
2. **Pick the model and choose Strata in LMDash.** If multiple prepared profiles use those weights, select one in the workspace. Override context, KV format, parallel slots, drafting, VRAM reserve, conversation cache, or port. Leave fields at their defaults to inherit the profile, except the port defaults to the shared `8080`. Launch a draft directly or save named LMDash presets. LMDash validates overrides against the installed engine and uses a private generated run config for engine changes; the original Strata profile stays unchanged.
3. **Launch or switch.** The engines default to `http://127.0.0.1:8080/v1`; select the newly served model ID in your client after a switch. Strata runs in its own memory-bounded user unit with offline serving (no remote image fetches or MCP/tool subprocesses). LMDash does not retune, download components, expose a tunnel, or kill an external listener. Only prepared profiles without API key authentication are supported. Tested with Strata Terminal 0.2.18 / engine 0.1.64 on HIP.

If Strata already owns the endpoint, stop it from its original launcher before starting it from LMDash. LMDash observes external endpoints on the usual ports (`8080`, `8090`) when idle and never adopts them. If a switch fails, LMDash restores a prior Strata run only if the saved native profile and run config still match. The Strata unit has a host-memory cap of 80% and no swap; disk availability or a valid launch plan does not guarantee the model will fit in RAM or VRAM.

The runtime strip shows GPU memory and host RAM separately. Host RAM uses Linux `MemAvailable` to count reclaimable cache as available; it does not include swap.

## Maya / Inkling 2 Mini workflow

1. **Pick Inkling 2 Mini in the library and choose Maya in the workspace.** LMDash detects the prepared ROCm installation at `~/Applications/maya-inkling-mini` (or `maya_root` below). It uses the install's Python HTTP frontend, `local/inkling-2-mini.json`, and the downloaded weights, tokenizer and vision encoder/projector. There is no GGUF import, download, or rebuild step for a Maya launch. The optional `local/inkling-2-mini.dspark.json` and drafter weights enable the DSpark choice.
2. **Configure or launch as-is.** The tested plain profile uses a 131,072-token context, FP8 KV, minimal reasoning, a 32,768-token generation cap, and vision enabled. You can save named presets with overrides for context, KV, reasoning, generation cap, vision, idle unload, port, and plain vs. DSpark. Vision uses the prepared CPU encoder while text inference runs on the GPU. DSpark is opt-in, not assumed faster. The private generated config and shell preview both preserve the install-root working directory; LMDash doesn't modify the native profiles or standalone logs.
3. **Use the local API.** The default is `http://127.0.0.1:8080/v1`, model ID `inkling-2-mini`. The managed service uses a 12 GiB host-memory ceiling and no swap. VRAM is separate; if a larger KV format doesn't fit, choose FP8 or reduce the context. Idle unload frees the language engine until the next request; Stop also releases the resident vision encoder. Native diagnostics are in `$XDG_STATE_HOME/lmdash/maya-configs` alongside the generated run configs.

The standalone `maya-ik2.service` and `maya-ik2-dspark.service` on port `18085` stay observe-only. Stop any running standalone Maya in its original launcher before starting Maya from LMDash; a different port does not free the GPU allocation.

Tested with Maya 1.1.70 on a Radeon RX 7900 XTX and the Inkling `UD-Q4_K_XL` weights. After launch, `/health` reports the actual context, output cap and vision status; `/v1/models` reports `inkling-2-mini` and the supported input modalities. For DSpark diagnostics, use the native counters in `maya-configs/dspark.engine.log`; the HTTP `draft_n` field counts suffix drafting, not DSpark.

## Local configuration and data

Optional `~/.config/lmdash/config.toml` (XDG paths respected):

```toml
model_root = "~/LLM"
llama_binary = "~/llama.cpp/build/bin/llama-server"
strata_binary = "~/.local/bin/strata"  # optional; otherwise detect the installed CLI
maya_root = "~/Applications/maya-inkling-mini"  # optional; prepared ROCm Inkling installation
port = 7878  # dashboard, distinct from the model API (normally 8080)
```

Restart the dashboard after changing configuration. The library and presets are stored in `$XDG_DATA_HOME/lmdash` (default `~/.local/share/lmdash`); run ownership lives in `$XDG_STATE_HOME/lmdash` (default `~/.local/state/lmdash`). Weights, generated data, logs, and personal configuration do not belong in git.

**Local use only.** The backend binds IPv4 loopback and serves the built UI on the same origin. It checks Host, Origin, and a custom request header for mutations; it does not expose arbitrary shell execution. This is a single-user workstation tool, not an authenticated remote administration service. Do not put it behind a public reverse proxy or port forward it on a shared network.

## Troubleshooting

- **No models:** scan the configured GGUF root, use Add for llama.cpp files elsewhere, or prepare a Strata or Maya installation and refresh the library.
- **Launch failed:** inspect the run log. If a switch failed, **Restore previous configuration** offers to relaunch the prior run with its exact options after you confirm. LMDash rechecks the model, engine and port before starting it; saved presets stay unchanged. A model can fit on disk but not fit in VRAM alongside its context cache, a projector, or a speech model. Try a shorter context or select a smaller GGUF. No service is automatically evicted.
- **Port occupied:** a known model server is shown separately from an unidentified listener. Stop it in its original launcher or choose another inference port in the engine's settings; never kill an arbitrary PID to clear a port.
- **Dashboard itself won’t open:** run `systemctl --user status lmdash.service` and `journalctl --user -u lmdash.service -n 80 --no-pager`. Run `.venv/bin/python -m lmdash url` for the configured URL.

## Develop and test

```sh
uv sync --frozen
.venv/bin/pytest -q
npm --prefix web ci
npm --prefix web run build
(cd web && npm exec playwright test)  # fixture-backed; no model required
.venv/bin/python -m lmdash serve  # when the installed dashboard is not serving
```

`lmdash/api.py` exposes the local API. `adapters.py` defines the model-source and launch-spec boundary: `library.py` and `engine.py` handle llama.cpp, `strata.py` validates prepared Strata profiles, and `maya.py` adapts installed Inkling profiles. `runs.py` applies per-engine runtime policy and supervises owned runs. `services.py` adapts installed speech services and ComfyUI. `web/` contains the React/TypeScript dashboard. Tests use local fixtures and do not load real models.

## Remove desktop integration

Stop any model **you want to stop** using the app first. Disable the dashboard integration without deleting weights or presets:

```sh
systemctl --user stop lmdash.service
rm -- "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/lmdash.service" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/applications/lmdash.desktop"
systemctl --user daemon-reload
```

The checkout, catalog and speech services are left intact.
