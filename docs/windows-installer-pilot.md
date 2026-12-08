# Windows installer rehearsal

Part 3 is an unsigned installer pilot, not a public Windows release. A hosted Windows Server x64 pass is evidence about the exact frozen app and setup EXE on that runner. It does not qualify Windows 11 Desktop, a standard-user GUI login, or a clean machine without preinstalled VC runtime DLLs. Don't enable a website CTA, tag, sign, or publish from this workflow.

## Build and retain a candidate

`Windows installer rehearsal` (`.github/workflows/release-windows.yml`) stages the production UI from the exact Git commit on Ubuntu and freezes/installs it on a native Windows x64 runner. It uses CPython 3.12.10, the Windows-only `windows-build` dependency group, PyInstaller 6.18.0 in one-directory mode and Inno Setup 6.5.4. The setup EXE installs only app files and per-user registration. It doesn't start LMDash, write the runtime profile, install a VC runtime, or fetch the engine or model. The generated build manifest and checksum describe the unsigned rehearsal bytes, not a signed release. The installer keeps a minimum accepted version in the current user's registry even after uninstall; uninstalling doesn't enable a downgrade.

Dispatch the approved branch from the workflow's **Run workflow** control (or `gh workflow run release-windows.yml --ref feat/windows-installer`). The scoped review-branch push only registers the workflow; it never builds or uploads a candidate. If GitHub still refuses dispatch before the workflow exists on the default branch, record the blocker. Do not merge to `main` just to bootstrap the rehearsal.

Run once with no previous installer to establish the first frozen build. On a newer reviewed commit of the same branch, dispatch with `previous_run_id` and `previous_attempt` from the first successful rehearsal. That runs the earlier installed app, attempts and rejects hot replacement/removal, quits, then upgrades using the newer installer and checks retained state. The second run must use different source commits and bytes. An exact reinstall alone is not upgrade evidence. The automated smoke also checks shipped HTML/JS/CSS, native wheel loading, unknown-port refusal, the startup/update interlock, one concurrent Start, model completion, exact Stop, Quit during a download and during a run, and uninstall/reinstall. The workstation walkthrough below is separate.

The workflow doesn't upload the installer by default. Use `-f upload_installer=true` only if approved for the repository's audience. **An Actions artifact in a public repository is not access-controlled to invited testers.** Use a separately approved private build and artifact location if confidentiality is required. The earlier run needs a retained artifact for a two-source upgrade rehearsal.

After an approved upload, sign in and select the exact successful run/attempt. Retain the three files from `lmdash-windows11-x64-ci.RUN.ATTEMPT` together: the setup EXE, its `.exe.sha256` and its `.exe.manifest.json`. Verify the complete inventory, all three hashes against the job summary, and the manifest's full revision and CI label; distribute only the retained bytes and their recorded SHA-256 to the tester. A GitHub Actions artifact can expire and is not a durable download link. Keep the setup out of GitHub Releases and off LMDash.org.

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

Follow the [pilot steps](../SETUP.md#windows-11-installer-pilot): install → Start → Get started → approve the two downloads → verify/add → Start → real response → Stop → tray Quit → reopen and read back a saved preset. Check the app-only install did not open LMDash, request elevation, or create the profile. Record the Windows protection prompt and publisher, installed state, whether the default browser opened, and the result of every step. If Windows blocks the installer or downstream engine, stop and record where. Don't disable Defender, SmartScreen or Smart App Control. If the engine can't load `MSVCP140.dll`, `VCRUNTIME140.dll`, or `VCRUNTIME140_1.dll`, record the missing-runtime failure separately. Those libraries aren't shipped in the pinned upstream engine ZIP; a runner that has them does not prove clean Windows compatibility. Do not treat downloading and launching the standalone engine on a configured machine as this test.
