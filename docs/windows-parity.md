# Windows parity: workspace, library, runtime, connections and engines

**Source regression evidence only. Native acceptance is open.** These results describe the development tree, not the installed beta, a downloadable installer or a qualification of Windows 11. For setup, trust boundaries, recovery and the native opt-ins see the [Windows source preview](windows-source-preview.md).

## E · Qualification

### 0.1.3 preflight

The review fixes cover exact Restore after library removal without re-adding the file, identical model-bound Custom validation for create/update/preview, and waiting for the MTP startup boundary (including rejection, pipe failure and premature EOF). These are injected worker/pipe tests, not proof of actual drafting. In an isolated Ubuntu checkout with private profiles, Python 3.12.3, browser smokes and Node 22.23.4: **985 pytest passed, 58 skipped; production build and 187 Playwright tests passed**. The four original review probes passed separately. Reproduce the preflight source digest `77c1b88596ee462db2e74409a16b1e970023bf46c2c853812e293976c4c7e39a` with `git diff --binary 4cd573c4b00cf59e1b0ecbbfbdc5a41c241afaab HEAD -- pyproject.toml uv.lock lmdash packaging .github tests web | sha256sum` at the preflight commit. This version selects the current public beta for the upgrade rehearsal.

### Original implementation baseline (before review fixes)

**Local regression checks only. No installed desktop, inference or publication sign-off.** The integrated A–E source is based on `4cd573c4b00cf59e1b0ecbbfbdc5a41c241afaab`. The binary Git diff of code, packaging, workflows and tests has SHA-256 `e9f2ec9cf4e65cfa64da7b18d06af7863bf85130018c3a3858af7a8ebee8f12d`. Reproduce in a disposable copy against that base with all reviewed additions tracked or marked intent-to-add, including `tests/windows_submission.py`: `git diff --binary HEAD -- lmdash packaging .github tests web | sha256sum`. Documentation is excluded. This is not an installer digest.

**Linux run:** Python 3.12.3 with browser smokes enabled, Node 22.23.4, private XDG roots: **979 pytest passed, 58 skipped** (native Windows, exact archives/installers, reviewed wheel and model opt-ins); TypeScript, Vite and **187 Playwright passed**. Both Windows workflows parsed and all required JUnit names collected once in their selected jobs; no Windows job executed. The pre-E baseline on Node 22.23.0 was 185 Playwright passed, 919 pytest passed, 63 skipped and one setup confirmation failure (`test_failed_check_only_discards_confirmation_for_the_attempted_engine`). That test passed in isolation and in the final suite; cause not established. The two runs differ in toolchain and enabled checks.

| Evidence | Outcome on this snapshot | What remains |
|---|---|---|
| Mocked Chromium UI | Ordered accessible groups, controls, choices and states compared on equivalent CPU and Custom fixtures. Both platforms submit all 17 options and reset defaults. Retained paired 850 px wide expanded editor screenshots with synthetic paths and launch bar. | Repeat with identical GGUF hashes on clean Ubuntu 24.04 and standard-user Windows 11 x64. Do not use fixture commands or screenshots as desktop proof. |
| Linux host, real API | Basic and legacy regressions, SQLite readback, semantic argv comparison, rejection and recovery cases. Two Chromium sessions against FastAPI with an injected Windows worker: Save As with zero temperature, explicit f16 caches, Top P 0.85 and Top K 21; reopen by ID, change only Top K to 22, Save, compare review, submission, cwd and snapshot. Saving Top P 0.7 leaves the run alone. | These sessions share a server. They do not prove process restart, Win32 calls, native logs or a real reply. |
| Windows native source | **Not run.** Named JUnit selections checked by collection only. | On a disposable x64 NTFS runner use the [source smoke](windows-source-preview.md). Check b12359 help and DLLs, dashboard restart and reverify, actual CreateProcessW arguments/cwd and listener PID, models, completion, Switch, settled Restore, exact Stop and port release. |
| Installed CPU and upgrade | **Not run.** Packaging inventories and promotion validator tested locally. | Use the [installer rehearsal](windows-installer-pilot.md) on an approved higher build, checking served UI bytes, signing policy, starter and imported replies, fresh profile, upgrade from `v0.1.2-beta.1`, retained presets and tray Quit. A lower-version pilot cannot prove this upgrade. |
| Physical GPU and special features | **Not run.** No driver, device or inference result claimed. | Keep full placement and exact strictly partial Custom independent. Require selected device, nonzero model buffer, actual counts, runtime label, process activity, response and cleanup. Repeat selection on multiple GPUs where available. Run the specialized controls below on CPU and GPU. |
| B / C / D | Portable tests include direct API denials. See separate rows below. | B: actual split inference, NTFS and memory counters. C: native peer checks and owned Job cleanup without touching unrelated services. D: Strata and Maya serving remain blocked. No full-app parity claim. |

Only after separate approval, use the same reviewed revision and locked frontend inputs for both installers. Keep redacted evidence by installer hash, run/attempt, OS, engine hash, model, device and driver. Include stale device, replaced file, invalid edit, occupied port and failed Switch, proving exact recovery and survival of foreign listeners. Follow [the paired evidence contract](../RELEASING.md); full offload cannot stand in for Custom or vice versa.

### Opt-in fixtures, not inference results

Use the two Apache-2.0 SmolLM2 imports pinned in `tests/workspace_fixture_models.py` for ordinary CPU, Switch and the no-MTP-tensors negative. The Windows and Linux guided starter now uses the Qwen3.5 file below (549,698,976 bytes), without a projector. The fixed CPU test keeps thinking and MTP off and rejects overrides. Test MTP separately in the Launch workspace using the same GGUF and a verified engine. The following Apache-2.0 repository metadata and LFS digests identify candidates only. Verify every local file with `Get-FileHash -Algorithm SHA256` or `sha256sum` before use. Never commit weights, fetch them on application startup or substitute a different quantization.

| Case | Repository at exact revision · filename | Published SHA-256 |
|---|---|---|
| MTP and thinking | [unsloth/Qwen3.5-0.8B-MTP-GGUF · cf8a611f6ed2c2060046219a19f12cd3d5ecd67c](https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/tree/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c) · `Qwen3.5-0.8B-Q4_K_M.gguf` | `ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86` |
| Vision | Same repository and revision · `mmproj-F16.gguf` | `ea8519d0c6240e465a0265d6912f73d750a17ca7d42150281b778b8b59f05798` |
| Effort, capable lab only | [unsloth/Qwen3.8-27B-GGUF · 4af51b3542f775b0a8e4b310bfb3f17e01c306c9](https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/tree/4af51b3542f775b0a8e4b310bfb3f17e01c306c9) · `Qwen3.8-27B-UD-Q4_K_M.gguf` | `1bce504dfecd84153666928a41d8a66706f0158d3a317bc5196b72819d7dc529` |

The small template supports thinking, not explicit effort levels. Require positive drafting against Off, no-tensor and unverified negatives; distinguish two inline images, detach and repeat the negative, then demonstrate drafting and vision together. Compare the separate effort template's default (xhigh) with an explicit client override (low or medium) and check effective context, caches and limits. Keep reproducible failures and blockers, not a pass based on flags or health. A different fixture requires reviewed metadata and a matching release pin.

## What to expect

| Area | Linux outcome | Windows implementation | Evidence and limits |
|---|---|---|---|
| B1 | Review and persist supported settings | Platform capabilities select the handler. Windows validates the profile and allowed keys, compares the original snapshot before publishing and checks the saved result. Unsupported operations stay unavailable even by direct POST. | `test_windows_runtime.py`, `test_windows_profile.py`, `test_setup_api.py`: stale writes, interruption, reapply, reopen and denials. Native ACLs and installed upgrade still need Windows. |
| B2 | Choose a library, scan and use split GGUFs | Review and save a local folder without scanning. A separate, bounded scan reports partial results and respects removals. Add any numbered part to index the first shard. Review and hold every shard and the selected projector through Stop. | Runtime, catalog and `test_windows_workspace_runs.py`: scan deadline, rescan, restoration, incomplete or changed sets, sharing failures and refusal before stopping a working run. Synthetic GGUFs do not prove split inference. |
| B3 | Register, verify, diagnose and recover an engine | Keep the guided download. Alternatively import reviewed, hash-pinned **b12359 x64 CPU or Vulkan** files into the appropriate cache. Verify separately. Recovery requires a stopped model and confirmed rejection. Source `doctor` and `setup` share the backend checks. | `test_windows_starter_assets.py`, `test_windows_runtime.py`, `windows-workspace.spec.ts`: changed inputs, reapply, explicit execution boundary and recovery. No arbitrary builds, packaged CLI or manual foreground command. Exact offline packages and starter Test/Stop need native validation. |
| B4 | Monitor memory, placement and startup | Physical RAM is independent of GPU availability. Match DXGI adapters to PDH dedicated-memory counters by LUID; clear stale or ambiguous data. Report bounded, sanitized diagnostics separately from actual placement. | `test_windows_telemetry.py`, `test_windows_process.py`, `ram.spec.ts`: injected counters, missing data, rollover and UI. Dedicated capacity minus usage is not a process budget. Compare with native counters on integrated and discrete hardware. |
| C1 | Connect without taking ownership | Test, Connect, Recheck or Disconnect a recognized local llama.cpp or Ollama listener. Check user, image, process creation and connected peer before the bounded model-list request. Reserve the saved port across Start, Switch and Restore. No passive HTTP or Stop. | `test_windows_observation.py` and onboarding tests: empty lists, unknown and replaced listeners, owned ports, restart and stale results. A saved port is not a live check. Native TCP and user identity still need Windows. |
| C2 | Observe existing image and speech services | Recognize a specific executable or a guarded absolute Python entry script. Validate ComfyUI system and devices, Kokoro status and voice, or Parakeet listener PID and model directory. Only checked ComfyUI gets a loopback link. | `test_windows_integrations.py`, `test_windows_observation.py`, `dashboard.spec.ts`: disposable HTTP workers, stale replies, collisions, readback and forged controls. No generic Python fallback or managed actions on observed rows. Real service compatibility is open. |
| C3 | Start and stop an explicitly authorized service | Source CLI authorization only for portable ComfyUI. A fixed launch in a separate owned Job binds confirmation to the current definition and invocation. A failed or late start requires cleanup; Stop targets that Job and Quit closes it. No adoption after restart. | Integration fixtures exercise token drift, timeout, retry and unrelated listeners. The interpreter and two entry scripts are pinned, **not** every dependency: trust the whole installation. No qualified native speech wrapper; Kokoro and Parakeet remain observe-only. |

## D · Engine selection

**Only llama.cpp is enabled for managed Windows inference.** The selector follows the assembled catalog. Local setup → **Other inference engines** explains why the other two are absent. Neither a browser request nor a path on `PATH` can register a runner. Use an existing prepared Linux installation for these profiles; a standalone GGUF check is not a serving profile.

| Area | Linux baseline | Windows source and evidence | Still required |
|---|---|---|---|
| D1 | One card per identical checkpoint and required file roles; independent profile presets | `test_windows_workspace_runs.py`, `test_model_catalog.py`, `engine-selection.spec.ts`: a second fixture adapter, separate drafts and preset stores, moved profile rejection, literal argv/cwd, stale review, engine-only Switch, failed replacement and exact Restore under one run reservation. The trusted adapter instance is required; the llama.cpp executable/cwd rule is unchanged. | Native Job shutdown and actual cross-engine Switch/Restore on approved builds. |
| D2 | Prepared Strata list, typed overrides, plan, doctor, foreground serve | `test_windows_strata.py`, `test_strata.py`, `strata.spec.ts`: injected CLI and file guards, revision and content checks, private derived config, offline loopback plan, pre-Stop denial, disposable HTTP worker with peer checks, loaded state, model ID, context and KV, parent exit and unrelated listener. The NTFS snapshot check is native-only. | **Blocked.** No production install authority, CLI isolation, verified serving process or real completion. |
| D3 | Prepared Inkling 2 Mini plain and DSpark profiles | `test_windows_maya.py`, `test_maya.py`, `maya.spec.ts`: read-only file-role and profile checks, typed controls and literal review with fixtures. Maya and Tintero requests cannot replace a working run. | **Blocked.** No compatible prepared Windows installation or verified launch recipe. File inspection is not execution authority. |

### What was inspected

- [Strata v0.2.30](https://github.com/Niko1221/Strata/releases/tag/v0.2.30), commit `68d642db54d4e41054f74ff09d9d173dbcaa446d`, `strata-control-0.1.79-windows-x86_64.zip`, SHA-256 `4030f65db047f78a5eb07c308122b5744243692dd8a9a1df17ef3735d90ea4a5` matched the published digest. Static inspection only. The bundled Python CLI implements `profile list --output json`, `serve --plan`, `doctor --profile` and foreground `serve --profile`. However, `strata.py` runs handoff and repair/migration code before dispatch. `strata_cli/cli.py` also calls `cfg_paths.repair` on the selected and other saved configurations during serving. Do not point even a listing probe at a personal installation. A qualified launcher must pin the executable, imports, engine, dependent DLLs and assets, isolate all writable roots, rule out handoff and prove original files are untouched. Do not use `launch` to work around this.
- [Maya Windows port](https://github.com/alesha-pro/maya-inkling-mini/tree/262540e42ddc3523ee8b0e1cb94fa3cd9d879210), revision `262540e42ddc3523ee8b0e1cb94fa3cd9d879210`: `tools/hip/build_ik2_windows.bat` builds HIP targets, not LMDash’s prepared installation. `docs/inkling2-mini/ik2-mini.json` includes `--draft` and context 262144, lacks the required resident HIP settings and does not supply the separate prepared `local/inkling-2-mini.json` and optional `local/inkling-2-mini.dspark.json`. [Tintero](https://github.com/GodGMN/tintero) is not an alternative Maya identity. A native recipe needs a trusted interpreter, install-root working directory, frontend, HIP runtime and supported GPU, matching weights/tokenizer/vision/drafter, private overrides and exclusion of conflicting standalone workloads.

Before enabling either engine, verify on an authorized disposable Windows 11 x64 host: the exact Job and serving listener (including any descendant), no unowned fallback on parent exit, loaded metadata and nonempty completion, Switch/Restore, exact Stop, released ports and unrelated process survival. Check Strata effective context and KV. Check Maya output cap, modalities, actual text and inline-image responses and DSpark-specific engine evidence; a generic draft counter does not count. Neither native engine was executed in this review.

## Tested snapshot and replay

Base `4cd573c4b00cf59e1b0ecbbfbdc5a41c241afaab`, branch `feat/windows-functional-parity`. The earlier combined A+B+C code, workflows, packaging and tests have SHA-256 `ceb7ccfa6004bed2565e368b5f1c128bf3ee9af5f7893d16f7f595192a1e8e14` from `git diff --binary -- lmdash packaging .github tests web` before staging. This identifies the reviewed patch, not a commit or a binary. Documentation is excluded.

**A+B+C+D** using the same command: SHA-256 `f24daca38028c4221f1b3c6811bcb8ee43923b1295a2ede36cef10786c3601cf`. Linux, Python 3.12.3, Node 22.23.0, private profiles, synthetic models and disposable loopback listeners:

- Full pytest with `uv` on `PATH`: **920 passed, 63 skipped**. Native Windows including the new NTFS snapshot test, real engine/installer opt-ins and the Node 22.23.4 locked build checks are not passes. With `uv` missing from the test process path the local baseline was 903 passed / 74 skipped and D was 908 passed / 75 skipped; the final run included the offline Debian fixtures.
- TypeScript, Vite and **185 Playwright tests passed**. The additional engine journeys are fixture-backed, including changing the checkpoint behind a selected profile during verification.
- Browser-enabled pytest rerun: **32 passed** (overlaps the full suite). Production Chromium + FastAPI/SQLite with Windows filesystem substitutes, not native Windows. `git diff --check` clean.

**Earlier A+B+C handoff** on the same Linux toolchain:

- Full pytest: **915 passed, 62 skipped**. Skips include native Windows, exact packages and archives, locked Node 22.23.4 checks and explicit workload/browser opt-ins.
- TypeScript, Vite and **179 Playwright tests passed**. Includes long folder paths on mobile, setup when local launch is unavailable, cache recovery and loss of last-checked evidence after listener replacement.
- Separate browser-enabled pytest rerun: **32 passed**, overlapping the full suite. Production Chromium used real FastAPI and SQLite. The Windows setup walkthrough rejected an unknown listener, saved and scanned a folder, reloaded and reopened after server restart. Filesystem substitutes on Linux do not exercise NTFS or Windows process ownership.

Use an isolated worktree with locked dependencies, `uv` on `PATH`, a fresh private XDG config/data/state root and an unused `LMDASH_PLAYWRIGHT_PORT`. From its root:

```bash
unset PYTHONPATH
npm --prefix web run build
LMDASH_BROWSER_SMOKE=1 CHROME_BIN=/usr/bin/google-chrome .venv/bin/python -m pytest -q -ra --tb=short
npm --prefix web test
# Optional focused repeat and synthetic screenshot pair:
LMDASH_BROWSER_SMOKE=1 CHROME_BIN=/usr/bin/google-chrome .venv/bin/python -m pytest -q -ra tests/test_onboarding.py tests/test_windows_runtime.py tests/test_windows_cpu_starter.py
(cd web && LMDASH_PARITY_SCREENSHOTS=1 npm exec -- playwright test windows-workspace.spec.ts -g inventory)
git diff --check
```

## Native acceptance still required

The Windows workflows include the new tests; the source smoke requires named native results rather than treating skips as passes. Neither hosted CI nor a frozen build ran for this snapshot. With separate authorization, use a disposable standard-user Windows 11 x64 desktop and a separate local NTFS profile. Record the exact source, asset hashes, Windows build, hardware, driver, skips and results.

1. Check ACLs, locking, aliases, interrupted writes, reopen, old profiles and installed upgrade. Exercise both offline packages, guided starter at a nondefault port, real split completion, loaded DLLs, device placement, native memory counters, Stop, port release and tray Quit.
2. Validate both socket ends and process identity against recognized services and replacements. Run the disposable portable Job test, then a trusted compatible portable installation. Check failed startup, retry, cleanup and survival of unrelated listeners. Listener identity is a heuristic, not authentication or proof of inference.
3. Keep the [installer rehearsal](windows-installer-pilot.md) and [release gates](../RELEASING.md) separate. Before testing new keys, quit and back up the entire closed private profile including ACLs and SQLite sidecars. Older builds may refuse it. For rollback use a separate intact pre-change copy with the matching build; never delete the updated profile or strip unknown keys.

## Historical A evidence: llama.cpp Launch workspace

The earlier A-only patch on the same base had SHA-256 `75e979b2af330850d47edfbea341e181f7ac0205e47626d7d6ab8ab3a4756a66` for `git diff --binary -- lmdash tests web`. At that point pytest reported 884 passed and 55 skipped; 167 Playwright tests and a separate 16-case onboarding run passed. The fixture comparison used one Linux host, production Chromium, FastAPI/SQLite, a synthetic model and projector, and instrumented launchers. It matched 19 labeled controls and all 17 normalized options and emitted flag values. That was not evidence of native Jobs, effective server settings or real inference.

| Area | Implemented vs Linux basic | Evidence / remaining gap |
|---|---|---|
| A1 | Shared normalized options, strict Windows policy, separate save vs engine validation, full snapshots | CPU zero-temp and GPU pytest cases; historical catalog reopened with IDs intact in private rehearsal. Effective server settings not proven. |
| A2 | Independent CPU/Vulkan capabilities and verification revisions; guarded review | `test_windows_workspace_gpu.py`, `test_windows_cpu_starter.py`. b12359 column-zero declarations vs indented prose tested against source formatting, not installed archive help. Capture both exact native help outputs and compare parser; do not loosen pins. |
| A3 | Shared Editor/AdvancedSettings, 17 fields, one preview, literal JSON/cwd on Windows, full save readback | `web/tests/windows-workspace.spec.ts`, production Chromium + FastAPI/SQLite fixture comparison. Matched all 17 at launch submission with same synthetic GGUF. Device-only Switch covered below. |
| A4 | GGUF/build MTP gates, effort, budget and startup rejection signals | Synthetic tensor/template and log cases; need actual drafting vs Off and template default vs override. |
| A5 | CPU/all/Custom, requested vs placed/total, rejects clamping, runtime label | Vulkan log fixtures and Switch/Restore tests. Physical partial and full GPU runs not proven. |
| A6 | Guarded sibling discovery and held model/projector identities, explicit device and detach | Synthetic projector, replacement and stale-review cases. Need native NTFS, loaded mtmd.dll, inline-image vs detach, joint MTP + vision. b12359 server-common.cpp:1267–1319 can fetch public media URLs despite --offline; do not enable private URLs or local media. |
| A7 | Review binds inactive settings too; rechecks port after hardware validation before Stop; immutable Restore snapshot | `test_windows_workspace_runs.py`, browser stale-poll tests. Enhanced opt-in `actual-windows-workspace.mjs`, `test_windows_real_workspace.py` and package assertions. Jobs, real inference, exact Stop/tray Quit and upgrade remain unverified. |

### Regressions covered during A

- **A2/A3/A5:** An unconfirmed GPU picker change removes the preview and prevents launch. Confirming another GPU now reviews its argv and enables Switch without changing the preset or auto-launching. Same-name adapters are distinguished by memory; the session comparison key survives re-verification, unlike the selection token. Neither is stored in options. Malformed, ambiguous and duplicate lists fail closed in the picker, review, and confirmation preflight. Restore compares device identity, not just the name.
- **A1/A3/A7:** `web/tests/windows-workspace.spec.ts` exercises editing all 17 settings, Save As, reload, launch, reset, Save and confirmed Switch on both platforms. `test_all_workspace_overrides_and_reset_match_basic_adapter` in `tests/test_windows_workspace_gpu.py` checks the two API paths, reopened SQLite values, exact preview, submitted arguments and defaults. An explicitly unsaved launch retains `preset_id: null` so it cannot be mistaken for a matching legacy preset. The lifecycle browser assertion now checks the full CPU label including actual context.
- **A4/A6:** Pinned b12359 help descriptions starting with a flag no longer confer support. The guarded model remains held from classification through sibling inspection and indexing. A last-reader-exit replacement fixture previously indexed a projector as a model; it now retains the original facts and flags the replacement unavailable on readback.
