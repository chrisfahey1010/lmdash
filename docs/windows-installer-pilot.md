# Windows installer rehearsal

This rehearsal is not release approval. A hosted Windows Server x64 pass is evidence about the exact frozen app and setup EXE on that runner. It does not qualify Windows 11 Desktop, a standard-user GUI login, a clean machine without preinstalled VC runtime DLLs, or any physical GPU. Don't enable a website CTA, tag, sign, or publish from this workflow.

## Build and retain a candidate

`Windows release candidate` (`.github/workflows/release-windows.yml`) stages the production UI from the exact Git commit on Ubuntu and freezes/installs it on a native Windows x64 runner. It uses CPython 3.12.10, the Windows-only `windows-build` dependency group, PyInstaller 6.18.0 in one-directory mode and Inno Setup 6.5.4. The setup EXE installs only app files and per-user registration. It doesn't start LMDash, write the runtime profile, install a VC runtime, or fetch the engine or model. The generated build manifest and checksum describe the unsigned rehearsal bytes, not a signed release. The installer keeps a minimum accepted version in the current user's registry even after uninstall; uninstalling doesn't enable a downgrade.

Dispatch the approved branch from the **Windows release candidate** workflow's **Run workflow** control. If GitHub refuses dispatch before the workflow exists on the default branch, record the blocker. Do not merge to `main` just to bootstrap the rehearsal.

Leave the previous-build fields blank for the pinned public baseline. Tag builds and pilots newer than 0.1.2 test `v0.1.2-beta.1` (run 48245344689, attempt 1). Same-version 0.1.2 branch pilots sort below that release’s installer version `0.1.2.32781`; they still use `v0.1.1-beta.1` and **cannot** qualify upgrade from the workspace beta. Do not change the version floor to force a pass. For a separate rehearsal against an earlier CI installer from the same branch, set both `previous_run_id` and `previous_attempt`. The test rejects hot replacement/removal, then quits, upgrades and verifies retained assets and presets. An exact reinstall is not upgrade evidence. The automated smoke also checks shipped HTML/JS/CSS, native wheel and engine DLL loading, unknown-port refusal, the startup/update interlock, real starter and imported CPU completions, Vulkan's unavailable state, and exact Stop, Quit and uninstall/reinstall. The workstation walkthrough below is separate.

When upgrading from a Qwen2.5 starter, verify that the previous file and presets survive and that the new starter is not already downloaded or registered. Approve the separate Qwen3.5 download and Add, confirm the model ID changes, then check both files and the old preset IDs and values again after uninstall/reinstall. Do not move the previous GGUF as part of cache recovery.

After the upgrade test uninstalls the application, the fresh-install test uses the candidate directly with a different empty install path and profile. It compares served UI bytes, verifies no models or engine appeared, saves a Custom preset without launching and checks it after tray Quit and reopen. This does not reset the account or version floor. Both named tests must run, in this order. A clean-account desktop test is still required.

The workflow doesn't upload the installer by default. Use `-f upload_installer=true` only if approved for the repository's audience. **An Actions artifact in a public repository is not access-controlled to invited testers.** Use a separately approved private build and artifact location if confidentiality is required. The earlier run needs a retained artifact for a two-source upgrade rehearsal.

After an approved upload, sign in and select the exact successful run/attempt. Retain the three files from `lmdash-windows11-x64-ci.RUN.ATTEMPT` together: the setup EXE, its `.exe.sha256` and its `.exe.manifest.json`. Verify the complete inventory, all three hashes against the job summary, and the manifest's full revision and CI label; distribute only the retained bytes and their recorded SHA-256 to the tester. A GitHub Actions artifact can expire and is not a durable download link. Keep the setup out of GitHub Releases and off LMDash.org.

## Source changes are not installer results

The [Windows source preview](windows-source-preview.md) and [test record](windows-parity.md) do not qualify a packaged build. For a candidate containing these changes, also test upgrade and reopen on a disposable private NTFS profile, explicit scan and split-model Stop, offline engine import and recovery, RAM and dedicated memory, and external listener replacement without adoption. Exercise managed portable ComfyUI only with a separately approved test definition. Confirm tray Quit closes only owned Jobs and releases their ports. Back up the entire closed test profile first; retain a separate pre-upgrade copy. Do not infer a packaged CLI from the source commands or waive any installer gates.

## Standard-account Windows 11 walkthrough

Use a fresh standard local account/profile on Windows 11, on native Intel/AMD x64, with no staged starter engine/model and no additional tools installed for LMDash. Download the retained candidate in the browser under normal Windows protections. Record the exact `winver` build, System type and installed RAM from **Settings → System → About**, browser, and whether the account is standard. The current installer build check (10.0.26100 or higher) is a technical floor, not a claim that every later desktop build is supported.

This PowerShell check is for the maintainer, not a prerequisite for using LMDash. Put only the intended installer and sidecars in the current directory and compare against the retained hash before opening it:

```powershell
$files = @(Get-ChildItem -File -Filter 'lmdash-*-windows11-x64-setup.exe')
if ($files.Count -ne 1) { throw 'Use a clean folder with exactly one candidate EXE.' }
$installer = $files[0]
$sidecar = (Get-Content -LiteralPath ($installer.FullName + '.sha256') -Raw).Trim()
$actual = (Get-FileHash -LiteralPath $installer.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
if ($sidecar -cne "$actual  $($installer.Name)") { throw 'Candidate checksum or filename mismatch.' }
Get-AuthenticodeSignature -LiteralPath $installer.FullName | Select-Object Status, SignerCertificate
```

Follow the [pilot steps](../SETUP.md#windows-11-installer-pilot): install → Start → Get started → Run a model on this computer (if offered) → approve the two downloads → verify/add → Start → real response → Stop → tray Quit → reopen and read back a saved preset. Check the app-only install did not open LMDash, request elevation, or create the profile. Record the Windows protection prompt and publisher, installed state, whether the default browser opened, and the result of every step. If Windows blocks the installer or downstream engine, stop and record where. Don't disable Defender, SmartScreen or Smart App Control. If the engine can't load `MSVCP140.dll`, `VCRUNTIME140.dll`, or `VCRUNTIME140_1.dll`, record the missing-runtime failure separately. Those libraries aren't shipped in the pinned upstream engine ZIP; a runner that has them does not prove clean Windows compatibility. Do not treat downloading and launching the standalone engine on a configured machine as this test.

## Required paired-workspace desktop evidence

After the guided starter, follow [the workspace instructions](../SETUP.md#launch-your-own-text-gguf-on-windows) using both pinned imported text models in `tests/workspace_fixture_models.py`. Use the exact retained installer and normal protection settings. Require a real bounded response from both on CPU. Confirm Switch from CPU to Vulkan `all`, get a response, then switch again to the other GGUF in `all` mode and get a second response. Record Windows build, GPU, graphics driver, installer and engine archive hashes, model digest, context, and redacted results. These steps must also pass on the exact Ubuntu 24.04 `.deb` with its registered GPU-capable engine and the graphical user's real `systemd --user` manager.

For each Windows Vulkan run, correlate the listener's root PID and creation time with the selected physical device. Retain startup evidence of that device, a nonzero Vulkan model buffer, and `N/N` layers offloaded. During actual inference, capture GPU memory or compute activity attributable to that PID. Audit loaded modules on the actual process: the pinned engine and Vulkan backend must come from its cache; record the system Vulkan loader, vendor driver and Microsoft runtime paths. Check Stop releases the process, listener and GPU allocations. Start again, use the tray's **Quit LMDash**, and confirm the same cleanup. Reopen, read back the saved Vulkan preset, reverify the cached engine, and start it again.

Keep this full-offload proof. On the same GPU, driver, build and imported GGUF also choose **Custom** with a count strictly below the observed total. Verify the literal count, startup placement, nonzero buffer, owned activity, displayed fraction, completion and cleanup. Do not count an exact-total custom run as partial. Collect the [advanced cases](../RELEASING.md#advanced-workspace-evidence) separately on CPU and GPU, including restart, failure recovery and the [pinned special inputs](windows-parity.md#e--qualification). Keep captures private and redact paths and prompts.

A hosted no-device result, parser fixture, CPU completion, or Task Manager utilization alone does not qualify Vulkan. Do not fill in a GPU/driver combination without this evidence. If either platform is blocked by a driver, runtime, protection policy, or missing physical test hardware, record the blocker and leave both current download links in place.
