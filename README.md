# LMDash

A single-screen, local-first launcher for llama.cpp, speech services, and ComfyUI on Linux. Choose a GGUF, apply a saved preset, inspect the exact command, and start a supervised model without editing shell commands. The selected model is a draft; it does not change what is serving.

## Open it

Choose **LMDash** in the application menu. The shortcut starts the dashboard on demand and opens **http://127.0.0.1:7878**. Closing the tab does not stop the model. LMDash never launches a model or enables a speech service just because you opened the app.

### Install from source

Requirements: Linux with a working `systemd --user` session and journal, Python 3.12, `uv`, Node 22+ and npm. For inference, install a build of `llama-server` that supports the flags in your chosen preset, plus at least one local GGUF. Speech integrations are optional.

```sh
./install.sh
# Optional terminal equivalent of the menu shortcut:
.venv/bin/python -m lmdash open
```

The installer builds the web UI and writes **only** the LMDash menu entry and dashboard user unit. It needs no sudo, does not enable autostart at login, and does not change your inference engine or Hermes configuration. Keep the checkout where it was installed, or rerun the installer after moving it. After upgrading a running dashboard, use `systemctl --user restart lmdash.service` to load backend changes.

## A daily workflow

1. **Choose a model.** On first use the dashboard indexes `~/LLM`. Use Scan to refresh it or add a local GGUF by path. Projectors are attachments, not launchable language models.
2. **Choose or save a preset.** Context, thinking mode, default reasoning effort, and multi-token prediction (MTP) are per-launch choices. **Auto** follows the model’s template; **On** and **Off** set the server’s default thinking mode. When supported by both the template and llama.cpp, the effort is a fallback for requests that omit it, not a token limit. For Qwen3.8-27B-UD-Q4_K_M, the template default is `xhigh`, with `low` and `medium` also available. Keep **Auto + Model default** to avoid imposing a particular effort from the launcher, or choose a fallback such as **Medium** for clients that send none. Set a reasoning budget separately if you need a token cap. **Save** updates the selected preset only when it has edits, and those edits survive rescans. **Save As** creates a separate preset without overwriting an existing name. Neither changes the running model.
3. **Inspect and launch.** Advanced settings sit below MTP in the launch workspace, including a copyable shell-quoted preview. For vision, put a matching projector GGUF beside the model and choose **Refresh projectors** (or **Scan folder** for the whole library). Select the projector explicitly; **None** runs text-only. The backend passes an argument list, not a shell string. MTP needs compatible tensors in the file **and** an engine that accepts draft-MTP options.
4. **Monitor or switch.** A managed model has health and journal output. **Switch model** requires a change to the model, preset selection, or launch options, plus explicit confirmation. If the selected model is already running, the workspace opens with its launch options. External services can be observed but LMDash does not assume ownership of the process occupying the inference port.
5. **Manage integrations.** A listening Higgs socket with an idle worker is ready on demand, not offline. Below the speech services, ComfyUI controls the existing `comfyui.service` user unit and links to `http://127.0.0.1:8188/` once the service is ready. LMDash does not install ComfyUI or start it on page load.

## Local configuration and data

Optional `~/.config/lmdash/config.toml` (XDG paths respected):

```toml
model_root = "~/LLM"
llama_binary = "~/llama.cpp/build/bin/llama-server"
port = 7878  # dashboard, distinct from the model API (normally 8080)
```

Restart the dashboard after changing configuration. The library and presets are stored in `$XDG_DATA_HOME/lmdash` (default `~/.local/share/lmdash`); run ownership lives in `$XDG_STATE_HOME/lmdash` (default `~/.local/state/lmdash`). Weights, generated data, logs, and personal configuration do not belong in git.

**Local use only.** The backend binds IPv4 loopback and serves the built UI on the same origin. It checks Host, Origin, and a custom request header for mutations; it does not expose arbitrary shell execution. This is a single-user workstation tool, not an authenticated remote administration service. Do not put it behind a public reverse proxy or port forward it on a shared network.

## Troubleshooting

- **No models:** confirm the configured root contains local `.gguf` files, then scan. Use Add for models stored elsewhere.
- **Launch failed:** inspect the run log. If a switch failed, **Restore previous configuration** offers to relaunch the prior run with its exact options after you confirm. LMDash rechecks the model, engine and port before starting it; saved presets stay unchanged. A model can fit on disk but not fit in VRAM alongside its context cache, a projector, or a speech model. Try a shorter context or select a smaller GGUF. No service is automatically evicted.
- **Port occupied:** a known model server is shown separately from an unidentified listener. Stop it in its original launcher or choose another inference port; never kill an arbitrary PID to clear a port.
- **Dashboard itself won’t open:** run `systemctl --user status lmdash.service` and `journalctl --user -u lmdash.service -n 80 --no-pager`. Run `.venv/bin/python -m lmdash url` for the configured URL.

## Develop and test

```sh
uv sync --frozen
.venv/bin/pytest -q
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m lmdash serve  # when the installed dashboard is not serving
```

`lmdash/api.py` exposes the local API. `library.py` handles GGUFs and persistent presets, `engine.py` builds llama.cpp commands, `runs.py` supervises owned model runs, and `services.py` adapts installed speech services and ComfyUI. `web/` contains the React/TypeScript dashboard. Only the llama.cpp engine is implemented; no Strata dependency, cloud account, Hugging Face download or telemetry is required.

## Remove desktop integration

Stop any model **you want to stop** using the app first. Disable the dashboard integration without deleting weights or presets:

```sh
systemctl --user stop lmdash.service
rm -- "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/lmdash.service" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/applications/lmdash.desktop"
systemctl --user daemon-reload
```

The checkout, catalog and speech services are left intact.
