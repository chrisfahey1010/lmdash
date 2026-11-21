# LMDash — handoff for the next implementation session

**Assignment:** Finish and verify the existing v1 on Chris Fahey’s Linux workstation. Start with the live acceptance checks below, not a new scaffold or mockup. The backend and frontend are both present and their automated suites pass. The rate limit interrupted integration and hardware acceptance, not the initial UI build.

- **Checkout:** `~/dev/localprojs/lmdash`. **Private remote:** `https://github.com/chrisfahey1010/lmdash`, branch `main`. Source checkpoint: `7f92586f6f9132a150d317bc4ea820e1f414d28d`; this handoff is a subsequent docs commit. Read `git status -sb` and `git log -2 --oneline` before editing. If using a different machine, clone with authorized GitHub access; hardware acceptance still requires Chris’s workstation.
- **Original design brief (local, optional):** `~/.hermes/plans/2026-11-21_000424-lmdash.md`. `README.md` documents setup, configuration, architecture and removal. This handoff is sufficient without prior chat history.

## Product decisions already made

Chris wants a personal, localhost-only alternative to copying llama.cpp and speech commands from notes. Deliver a **desktop application-menu shortcut that opens a browser**, a single-screen workspace at 1080p–4K, a searchable GGUF library, and multiple presets per model. Common overrides belong on the launch panel; advanced flags and the exact copyable command belong in a drawer. Selecting a library entry must never change the active model. Confirm a switch, naming both runs, before stopping an LMDash-managed server. External listeners are observe-only. Show real health, VRAM and bounded logs; missing telemetry is not zero. Higgs listening with an idle worker is **Ready on demand**. No mockup was requested; no Strata integration, downloads, remote access, or automatic service eviction in v1.

## What was actually verified at handoff

| Check | Result / limits |
|---|---|
| Python | `.venv/bin/pytest -q`: **56 passed**. Includes isolated transient-unit lifecycle tests, not real inference. |
| Web | `npm --prefix web test`: TypeScript and Vite production build passed; **10 Playwright tests passed**. These use a fixture API. Layout tested at 1920×1080, 3840×2160, 1280×720, 900×650, and 390×780. |
| Installed dashboard + live API | `.venv/bin/python -m lmdash open --no-browser` started `lmdash.service`. `/` returned HTTP 200, `/api/health` returned `ok`, `/api/status` reported idle, and `/api/library` found **12 models**, **6 with MTP evidence**, using llama.cpp build **10523 (`d59d455fd`)**. The real `/api/preview` returned the 9B command with `-c 65000`, `-ctk q4_0`, `-ctv q4_0`, and no MTP flags. No inference request was sent. |
| Desktop and speech | Installed user unit and `~/.local/share/applications/lmdash.desktop` exist; desktop entry passed `desktop-file-validate`. At wrap-up LMDash was returned to **inactive**, Higgs socket **listening** / worker **inactive**, Parakeet and Kokoro **stopped**. No real speech control was exercised. Port 7878 is expected to be closed until the shortcut is opened. |

## Start here

```sh
cd ~/dev/localprojs/lmdash
git status -sb
.venv/bin/pytest -q
npm --prefix web test
.venv/bin/python -m lmdash open --no-browser
curl -fsS http://127.0.0.1:7878/api/status
```

For a fresh checkout use `./install.sh` first (uv, Python 3.12, Node/npm, Linux user systemd; no sudo). Playwright uses system Chrome or `CHROME_BIN`; install a Playwright Chromium if neither is available. Open the **LMDash** application-menu entry for the remaining real-browser test. Vite preview in the browser suite uses fixtures; it is **not** the integrated product. Use `http://127.0.0.1:7878` for live tests.

## Remaining work, in order

1. **Exercise the real browser-to-API workflow.** Open the installed shortcut; inspect the actual library, select 9B, change a common override, inspect the exact command, and verify selection did not start or stop anything. Verify keyboard access, scrolling within panels, and that polling does not reset edits. Use a clearly named test preset or an isolated XDG catalog for persistence tests; do not overwrite a personal preset. Verify the real data, not just fixture screenshots.
2. **Run two live inference checks, sequentially.** Chris explicitly approved one 9B baseline and one 27B MTP check on a spare loopback port, and allowed temporarily stopping Higgs if VRAM is needed. Re-read current GPU headroom, port occupancy, active runs, and speech state first: the snapshot above is not permission to stop a new unrelated workload. Use `~/Documents/llamacpp_commands.txt` lines 3–23 as the literal 9B baseline; later notes describe different settings. Use `Qwen3.8-27B-UD-Q4_K_M.gguf` for MTP, with a modest context such as 4096 and `--spec-type draft-mtp --spec-draft-n-max 2`. Never infer support from the filename alone.
   - An **unexecuted host-specific helper** was preserved at `~/Documents/LMDash/accept-models.py`, outside git. Read it first. On this host, from the checkout: `.venv/bin/python ~/Documents/LMDash/accept-models.py 9b` and, only after cleanup, `.venv/bin/python ~/Documents/LMDash/accept-models.py mtp`. It expects dashboard port 7878, uses test inference port 19481, and intentionally restarts **only** the dashboard during the 9B run to check ownership recovery. If another run is present, skip rather than replacing it. If the helper is unavailable, use the dashboard and the checks below directly.
   - For each run: verify `/health`, `/v1/models` alias, a short nonempty `/v1/chat/completions` response, and journal output from the owned unit. For 27B, capture a runtime MTP initialization or draft statistic, not just the preview flags. Stop using the exact owned run ID and verify the test port is free. For 9B verify the model survives a dashboard restart. Keep settings used for tests distinct from daily presets. If a test fails, collect the reason and clean up only test-owned work.
3. **Exercise speech controls and restore state.** Chris approved brief start/stop tests and asked that prior state be restored. Record current state immediately before each test. Test Parakeet, Kokoro and the Higgs socket one at a time, using only actions the adapter advertises. Verify health or socket state independently after each transition. Do not synthesize speech just to poll status, change the Hermes provider or voice, or touch unrelated PIDs. If the initial Higgs state is still listening/idle, restore that, not a warm worker. Linux host commands are documented in `~/Documents/ai_commands.txt`; the installed llama user unit `llama-qwen-localhermes.service` is **not** LMDash-owned.
4. **Close the recovery UX gap.** `lmdash/runs.py` retains `previous` argv/name/port when a replacement fails, but `web/src/api.ts`’s `Run` type and `Dashboard.tsx` don’t surface a previous-configuration recovery action. The design calls for offering the previous preset. Implement or verify a user-confirmed, server-validated restore using structured state; do not allow a client to submit arbitrary argv or automatically relaunch a previous model. Add a regression test for replacement failure and recovery, including a stale confirmation.
5. **Finish delivery.** Fix issues found with regression tests, rerun both suites, verify menu launch and desktop layout with real data. Update README only where behavior differs. Commit and push to the existing private `main`; verify remote visibility and the exact pushed SHA. Report what ran, what remains unverified, and the post-test service states. Don’t call fixture or command-preview results proof of real inference.

## Where to change what

| Area | Files |
|---|---|
| GGUF metadata, shards/projectors, SQLite catalog, presets | `lmdash/library.py`, `tests/test_library.py` |
| Capability probe, option validation, exact llama.cpp argv | `lmdash/engine.py`, `tests/test_engine.py` |
| Run ownership, confirmation and port checks, transient units, journal | `lmdash/runs.py`, `tests/test_runs.py` |
| Higgs, Parakeet, Kokoro state/controls | `lmdash/services.py`, `tests/test_services.py` |
| API, XDG settings, telemetry, app startup/install | `lmdash/api.py`, `lmdash/settings.py`, `lmdash/__main__.py`, `packaging/install_user.py`, `install.sh` |
| Main screen, launch editor, advanced drawer, monitor | `web/src/Dashboard.tsx`, `Editor.tsx`, `LaunchDrawer.tsx`, `Monitor.tsx`, `Runtime.tsx`, `Library.tsx` (all under `web/src/`); API contract in `web/src/api.ts` |
| Browser regressions | `web/tests/dashboard.spec.ts`, `web/tests/layout.spec.ts`, `web/tests/fixture.ts` |

**Integration constraints:** Serve UI and API from the same origin. POST JSON with `Content-Type: application/json` and `X-LMDash-Request: 1`. Mutations use structured options and a confirmed run ID; never accept raw shell commands. Keep real weights, databases, service logs, prompts, credentials and machine-specific test outputs out of git.
