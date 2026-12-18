# Release the LMDash desktop beta from Ubuntu

This is a maintainer checklist, not an install guide. Merging, pushing the
release tag, creating a draft, publishing the draft, changing release settings,
and deploying the site are separate decisions. GitHub Actions has read-only
repository permissions; it never creates a tag or release. Do not change DNS or
rebuild or restart the installed workstation checkout. **Shared workspace
changes default to a paired Ubuntu/Windows release.** Both primary installers
must qualify from the same reviewed commit and tag. If either fails, retain
both existing download links. An independently approved, clearly labeled
platform-only hotfix does not establish workspace parity.

## 1. Identify and retain the exact candidate

1. Review the release diff against public `main` and confirm any local-only work
   was approved. Review the [MIT license](LICENSE) and [redistribution
   notices](THIRD_PARTY_NOTICES.md) against the locked wheels and bundled JS.
   Downloaded starter assets have separate upstream terms.
2. After approval, push the exact prerelease tag for the reviewed commit. Its
   `vMAJOR.MINOR.PATCH` must match `pyproject.toml`; use a dotted Debian-compatible
   suffix, e.g. `v0.1.0-rc.1`. Do not promote a PR or manual `workflow_dispatch`
   build: those are labeled `-ci.RUN.ATTEMPT`. The same tag triggers the
   independent Windows builder on the same commit. Before tagging, review both
   workflows on the integrated revision and decide whether to
   [sign and qualify Windows](#5-sign-and-qualify-windows-11-x64)
   or use the explicit [unsigned Windows beta](#6-optional-unsigned-windows-beta) procedure.
   Keep the two workflows' run IDs separate.
3. Identify the successful **Linux release candidate** tag-push run. Record its
   URL, run ID, attempt, full commit and exact tag. Retain that attempt's exact
   artifact before it expires, not a later run or rebuild. CI stages one locked
   Vite build from clean Git HEAD, runs the browser suite on an exact copy,
   builds both formats twice, compares archives and checksum sidecars, and
   exercises the first build's files.
4. Check both `.sha256` files before install or extraction. Compare **all six**
   SHA-256 values with the exact attempt's job summary. Save the checked hash
   inventory outside the candidate directory; do not regenerate it for promotion.
   Compare exported and embedded manifests and match the full commit and tag.

For local rehearsal, follow [Build a release candidate](README.md#build-a-release-candidate)
in a clean, isolated Git worktree. Use the same `--web-build` path and a second
package output directory; compare each archive and `.sha256` with `cmp`. To run
Playwright on the packaged UI, install locked browser-test dependencies with
`npm --prefix web ci` using Node 22.23.4, copy the stage's `dist/` to an absent
`web/dist`, and run `npm exec -- playwright test` from `web/` with a spare
`LMDASH_PLAYWRIGHT_PORT`. Do not run `npm test` for this check: it rebuilds the
UI. The sibling `provenance.json` stays private and prevents accidental
revision/input/output mismatch, not deliberate builder tampering. Unverified
source exports and `--revision` overrides are not accepted.

Set `TAG`, `COMMIT`, `RUN_ID`, and `RUN_ATTEMPT` to the reviewed values.
Use absolute paths for `REVIEWED_CHECKOUT` (the reviewed clean Git checkout),
`QUALIFIED_DIR` (the retained files), `EVIDENCE_DIR` (a private directory outside
it), and `NOTES`. Run these blocks in Bash with `set -euo pipefail`.

```bash
repo=chrisfahey1010/lmdash
root="https://github.com/$repo"
guard=(/usr/bin/python3.12 -I -B -S "$REVIEWED_CHECKOUT/packaging/check_release_tag.py")
identity=(--tag "$TAG" --commit "$COMMIT")
tag_readback() { "${guard[@]}" tag "${identity[@]}" --remote "$root.git"; }
tag_readback

gh api --hostname github.com "repos/$repo/actions/runs/$RUN_ID/attempts/$RUN_ATTEMPT" \
  > "$EVIDENCE_DIR/run-attempt.json"
jq -e --arg tag "$TAG" --arg commit "$COMMIT" --arg id "$RUN_ID" --arg attempt "$RUN_ATTEMPT" '
  (.id | tostring) == $id and (.run_attempt | tostring) == $attempt and
  .head_branch == $tag and .head_sha == $commit and .event == "push" and
  .name == "Linux release candidate" and .status == "completed" and .conclusion == "success"
' "$EVIDENCE_DIR/run-attempt.json" >/dev/null
artifact="lmdash-$TAG-linux-amd64-run-$RUN_ID-attempt-$RUN_ATTEMPT"
# For the initial download only, into the new empty QUALIFIED_DIR:
# gh run download "$RUN_ID" --repo "github.com/$repo" --name "$artifact" --dir "$QUALIFIED_DIR"
deb="lmdash-$TAG-ubuntu24.04-amd64.deb"
bundle="lmdash-$TAG-linux-x86_64.tar.gz"
ci_names=$("${guard[@]}" assets "${identity[@]}" --ci)
mapfile -t ci_assets <<< "$ci_names"
cd "$QUALIFIED_DIR"
sha256sum --check --strict -- "$deb.sha256" "$bundle.sha256"
( set -o noclobber; sha256sum -- "${ci_assets[@]}" > "$EVIDENCE_DIR/retained.sha256" )
dpkg-deb --fsys-tarfile "$deb" | tar -xOf - ./usr/lib/lmdash/desktop-build.json \
  | cmp - "$deb.manifest.json"
tar -xOzf "$bundle" "${bundle%.tar.gz}/release.json" | cmp - "$bundle.manifest.json"
for manifest in "$deb.manifest.json" "$bundle.manifest.json"; do
  jq -e --arg tag "$TAG" --arg commit "$COMMIT" \
    '.tag == $tag and .source_revision == $commit' "$manifest" >/dev/null
done
```

Compare `retained.sha256` with the attempt's job summary before proceeding.

## 2. Qualify the exact bytes

- **Clean desktop, automated evidence:** Use a fresh Ubuntu Desktop 24.04 amd64
  guest and login. Verify the exact `.deb`, App Center file association and
  install, `dpkg-query`, app-menu Open, loopback dashboard/owned unit, and the
  shipped UI. Document stock App Center vs. any guest refresh or repair. Verify
  the APT fallback separately; it is not a GUI pass. Exercise
  install/reinstall/rollback/remove, preserving profile data and unrelated
  registrations. Two labels on one commit prove version ordering, not
  cross-version compatibility.
- **Clean desktop, human gate:** Use a separate fresh desktop and a verified
  copy of the exact `.deb` in Downloads or an approved staging download. Start
  from the install instructions. No terminal, preinstalled model or engine, or
  scripted clicks. Open in App Center, authorize installation, open **LMDash**
  from the app menu, and choose **Get started**. Follow [the CPU starter
  path](SETUP.md#run-your-first-model-from-the-dashboard) to a nonempty **Model
  response**, then stop the owned run. Record the candidate SHA-256, image and
  App Center version, human steps/results and separate diagnostics. Automated
  guests, CLI inference, and previously qualified builds do not substitute.
- **No-admin fallback:** Independently qualify the exact tarball in an Ubuntu
  24.04 amd64 guest with Python 3.12 and `uv`, following the
  [README](README.md#install-a-linux-release-candidate). Check non-admin install,
  Open/serve from an unrelated directory, and uninstall with retained data.
  Without that pass, omit its three files from the release and the site record.

### Paired workspace qualification

Keep the two builders independent. Before selecting publication files, retain
the exact successful tag-push **run-attempt JSON**, **artifact metadata JSON**
and **original Actions artifact ZIP** for each platform. Use the exact
`/actions/runs/RUN_ID/attempts/RUN_ATTEMPT` endpoint, not the latest run view.
For each artifact use the procedure in section 5: from the authenticated run's
artifact listing select one unexpired entry by the exact attempt-specific
name, save that entry intact, then download its ZIP by numeric artifact ID and
verify the `sha256:` digest. For Linux use the `artifact` name from section 1;
that ZIP contains all six CI files even when the tarball is not promoted.
Keep the existing Windows Authenticode qualification or the separately
approved unsigned-beta qualification. Do not recreate a ZIP, rebuild an
installer, or use an artifact from another run or attempt.

Retain the canonical `provenance.json` from the locked frontend build for the
reviewed commit: take it from the tag run's Windows staging artifact
`lmdash-windows-web-ci.WINDOWS_RUN_ID.WINDOWS_RUN_ATTEMPT` (substitute the
numeric IDs, not a CI dispatch). For each exact installer, hash the installed
manifest and every `web/dist/` file (not the exported sidecar or the stage).
Compare these hashes with the exported manifest and the canonical build. The
guard compares the recorded installed-byte hashes against both; it does not
install the candidates or infer this evidence from matching manifest labels.

On each clean graphical desktop, use the exact hash-verified download and
production UI to run the separate CPU starter and both imported text GGUFs in
CPU mode. On physical GPU hardware, switch from CPU to **GPU Layers: all**,
then switch again to the second imported GGUF and obtain a real completion
from each. Record full-layer offload, model GPU buffer allocation and GPU
memory or compute activity attributable to the owned engine PID for each run.
Record Switch, failed Switch/Restore, Stop and port/process/GPU cleanup; on
Windows also record Vulkan/runtime DLL provenance, tray Quit, preset readback,
relaunch and upgrade from a different retained beta. Name the OS build, actual
tested hardware, backend and driver. Hosted CI, Wine, a parser fixture, a
successful health response, CPU fallback and skipped checks do not qualify.

Save the reviewed private JSON `PAIRED_RECORD` only from executed evidence:

- Top level: numeric `schema_version: 1`, `kind: "paired-workspace-release"`,
  exact `tag` and `source_revision`, `frontend_provenance_sha256` of the
  canonical JSON file, and `platforms` with `ubuntu24.04-amd64` and
  `windows11-x64` entries.
- Each platform: numeric `run_id`, `run_attempt`, `artifact_id`; the Actions
  `artifact_digest` including its `sha256:` prefix; `sha256` keyed by the
  three publication filenames (installer, checksum, manifest);
  `installed_manifest_sha256` and `installed_ui` (map raw installed byte
  hashes by `web/dist/...` path on both platforms); and `modes` containing
  exactly `starter`, `workspace_cpu` and `workspace_gpu`.
- Each mode: `kind` matching the mode key, `result: "passed"`, `source`
  (`"clean-desktop"` for starter and workspace CPU, `"physical-gpu-desktop"`
  for workspace GPU), `gpu_layers` (string `"0"` for the CPU modes, `"all"` for
  GPU), and the exact `tag`, `source_revision`, numeric `run_id`, `run_attempt`,
  `artifact_digest` and `installer_sha256` observed for that proof. Include
  `engine_build`, `engine_sha256` of the actual llama.cpp binary, `tester`,
  `os_build`, `evidence` identifying the retained walkthrough and logs, and
  `models`, an array of one starter model or both imported models as applicable.
- Each model: `sha256` of the GGUF, numeric `context`, `result: "passed"`,
  `completion: true`, and `evidence` identifying the real result. Use the
  same two distinct imports for each workspace mode and both platforms;
  neither can be the starter. GPU mode also requires `backend` (`vulkan` on
  Windows; `vulkan`, `cuda`, `hip`, `rocm` or `sycl` on Ubuntu), `device` and
  `driver`. Both GPU model entries require positive integer `offloaded_layers`
  equal to `total_layers`, positive integer `model_buffer_bytes`,
  `owned_process_activity: true` and `gpu_evidence` referencing redacted
  startup and PID-attributed activity. Except for `artifact_digest`, all
  SHA-256 fields use bare lowercase hex.

### Advanced workspace evidence

Each platform needs a separate `advanced` object alongside `modes`. Do not
add a fourth mode, replace a full run with Custom, or reuse source-smoke
results. Both inventory selection and release readback check this section.
A missing, skipped, failed or mismatched case blocks the pair.

Use exactly `workspace_cpu` and `workspace_gpu` as keys. For each, record
the matching mode’s `kind`, `source`, `result`, `tester`, `os_build`, `tag`,
`source_revision`, `run_id`, `run_attempt`, `artifact_digest`, `installer_sha256`,
`engine_build` and `engine_sha256`. For GPU also match `backend`, `device` and
`driver`. Add `screenshot` (a private reference to the expanded, redacted
workspace), `model_sha256` (one of the two imports, the same across all four
walkthroughs), and `mtp_sha256`, `projector_sha256`, `effort_sha256` from the
[reviewed fixture table](docs/windows-parity.md#e--qualification). Rehash
local bytes before testing. A substitute requires review and a pin change.

The final field is `cases`. Each entry requires `result: "passed"`,
`completion: true`, `cleanup: true`, a nonblank `evidence` reference to the
actual positive run and negative controls, and exactly the facts below.
Flags must be JSON `true`; counts are integers, not strings or booleans.
Cases inherit one identity; do not nest overrides. Retain the full logs
privately, not raw prompts or personal screenshots in Git.

| Case | Required additional fields and observations |
|---|---|
| `preset` | `restart`, `upgrade`, `save_without_switch`: read back the ID and all options; only confirmed Switch changes the run. |
| `settings` | `argv`, `effective_settings`: compare literal invocation, caches, actual context and observable sampling and limits. |
| `recovery` | `restore`, `foreign_untouched`: stale review, replaced file/device, occupied port, failed replacement and settled Restore. |
| `mtp` | Positive `draft_tokens`, `off_draft_tokens: 0`, `no_tensor_denied`, `unverified_denied`. Check the guided starter separately. |
| `effort` | `default_applied`, `client_override`: compare template behavior with omitted and explicit request effort. |
| `vision` | `distinct_images`, `detached_rejected`: interpret two different inline images; repeat without the projector and check text still works. |
| `mtp_vision` | Positive `draft_tokens` and `image_correct` in the same run. |
| `custom` (GPU only) | `requested_layers` (1–9999) equals `offloaded_layers`, strictly below `total_layers` from this import’s full proof. Positive `model_buffer_bytes`, `owned_process_activity`, `runtime_label` and nonblank `gpu_evidence` for the selected device, startup and PID. |

Review the raw records and authenticated Actions metadata before using the
guard. It checks coherence and exact retained bytes, not whether an authored
record is truthful or a device really executed inference. Retain this evidence
privately; it is not a release asset.

## 3. Prepare a draft; publish only after separate approval

Write release notes with the tag and full commit, changes, Ubuntu 24.04 amd64
and administrator requirements, verified App Center/CPU scope, and asset hashes.
Include separate tarball requirements only if qualified. Explain limitations
(no supported hot upgrades, other distros, ARM or macOS) and the update or
rollback path: stop the managed model, **Quit LMDash**, use the package manager
with the verified target package, and reopen. Removal retains profile data.
Do not claim unverified rollback or platform support.

For shared workspace changes, the **publication** inventory must contain both
primary installers, their checksums and manifests. The tarball remains
separately optional. Initialize selections before applying the gates below:

```bash
windows_optional=()
linux_optional=()
pair_args=()
```

Only after the separate no-admin guest pass, set `linux_optional` as shown
below. `TARBALL_RECORD` is the absolute path to the reviewed guest JSON record:
`tag`, `source_revision`, numeric `run_id` and `run_attempt`, `guest` identifying
the Ubuntu guest, `evidence` describing the tested steps and results, and `sha256`
mapping the three exact tarball filenames to their SHA-256 values. The record
must describe an actual executed qualification.

```bash
linux_optional=(--tarball-record "$TARBALL_RECORD")
```

Complete [Windows qualification](#5-sign-and-qualify-windows-11-x64) and set
`windows_optional` as shown there. The name of the array preserves the
independent release procedure; Windows is required when `--paired-release`
is set. Include its verified x64 requirements, limitations, signing status and
hashes in the notes. Describe only the tested workspace and GPU capabilities
of the versions being linked.

**Shared workspace release:** set `pair_args` with the reviewed record and the
exact evidence saved above (absolute paths). Pass the same array unchanged to
inventory selection and every draft and signed-out readback, which also
requires the approved numeric release ID via `--expect-id`. Leave the array
empty only for a separately approved, labeled platform-only release; never
drop the paired flag to work around missing evidence. The legacy inventory
starts with the Ubuntu primary package; this does not add a Windows-only
publication path.

```bash
pair_args=(--paired-release --paired-record "$PAIRED_RECORD"
  --frontend-provenance "$FRONTEND_PROVENANCE"
  --qualified-dir "$QUALIFIED_DIR" --run-id "$RUN_ID" --run-attempt "$RUN_ATTEMPT"
  --linux-run-json "$EVIDENCE_DIR/run-attempt.json"
  --linux-artifact-json "$EVIDENCE_DIR/linux-artifact.json" --linux-artifact-zip "$EVIDENCE_DIR/linux-artifact.zip"
  --windows-artifact-json "$EVIDENCE_DIR/windows-artifact.json" --windows-artifact-zip "$EVIDENCE_DIR/windows-artifact.zip")
```

Select the exact draft inventory from the approved options:

```bash
publication_inventory() {
  local tarball=("${linux_optional[@]}")
  if ((${#tarball[@]} && ${#pair_args[@]} == 0)); then
    tarball+=(--qualified-dir "$QUALIFIED_DIR" --run-id "$RUN_ID" --run-attempt "$RUN_ATTEMPT")
  fi
  "${guard[@]}" assets "${identity[@]}" "${pair_args[@]}" "${tarball[@]}" "${windows_optional[@]}"
}
verify_retained() {
  sha256sum --check --strict -- "$EVIDENCE_DIR/retained.sha256"
  if ((${#windows_optional[@]})); then sha256sum --check --strict -- "$EVIDENCE_DIR/windows-retained.sha256"; fi
}
publish_names=$(publication_inventory)
mapfile -t publish_assets <<< "$publish_names"
```

**Only with draft-creation approval**, stop if any release or draft already uses
this tag. Read the exact tag and any peeled ref immediately before the write;
`--verify-tag` alone checks existence, not commit identity.

```bash
cd "$QUALIFIED_DIR"
verify_retained
gh api --hostname github.com --paginate --slurp "repos/$repo/releases?per_page=100" \
  | jq -e --arg tag "$TAG" 'all(.[][]; .tag_name != $tag)' >/dev/null
tag_readback > "$EVIDENCE_DIR/pre-draft-tag.txt"
gh release create "$TAG" "${publish_assets[@]}" --repo "github.com/$repo" --verify-tag \
  --draft --prerelease --title "LMDash $TAG – desktop beta" --notes-file "$NOTES"
```

Read back the exact draft ID, tag, prerelease status, notes and inventory. Save
the ID and the selected list with the candidate evidence. Compare exact draft
bytes, with no clobber or wildcard attachment:

```bash
release_check() {
  local tarball=()
  if ((${#pair_args[@]})); then tarball=("${linux_optional[@]}"); fi
  "${guard[@]}" release "${identity[@]}" --repo "$repo" --state "$1" \
    --json "$2" "${@:3}" "${pair_args[@]}" "${tarball[@]}" "${windows_optional[@]}" --assets "${publish_assets[@]}"
}
fetch_draft() { gh api --hostname github.com "repos/$repo/releases/$draft_id"; }
compare_draft_bytes() {
  local dir file
  dir=$(mktemp -d)
  for file in "${publish_assets[@]}"; do
    gh release download "$TAG" --repo "github.com/$repo" --pattern "$file" --dir "$dir"
    cmp "$QUALIFIED_DIR/$file" "$dir/$file"
  done
}
draft_id=$(gh release view "$TAG" --repo "github.com/$repo" --json databaseId --jq .databaseId)
[[ "$draft_id" =~ ^[1-9][0-9]*$ ]]
fetch_draft > "$EVIDENCE_DIR/draft.json"
release_check draft "$EVIDENCE_DIR/draft.json" --expect-id "$draft_id"
jq -r '.body' "$EVIDENCE_DIR/draft.json" # Review the actual notes.
compare_draft_bytes
```

**Only with separate publication approval**, reuse the saved draft ID and list.
Recheck the retained files and exact draft bytes, state, and inventory, then read
back the exact remote tag immediately before publishing that numeric release ID:

```bash
[[ "$draft_id" =~ ^[1-9][0-9]*$ ]]
cd "$QUALIFIED_DIR"
verify_retained
test "$(publication_inventory)" = "$(printf '%s\n' "${publish_assets[@]}")"
compare_draft_bytes
fetch_draft > "$EVIDENCE_DIR/pre-publication-draft.json"
release_check draft "$EVIDENCE_DIR/pre-publication-draft.json" --expect-id "$draft_id"
projection='{id, tag_name, name, body, assets: ([.assets[] | {id, name, size, digest}] | sort_by(.name))}'
jq -Se "$projection" "$EVIDENCE_DIR/draft.json" > "$EVIDENCE_DIR/draft-review.json"
jq -Se "$projection" "$EVIDENCE_DIR/pre-publication-draft.json" > "$EVIDENCE_DIR/pre-publication-review.json"
cmp "$EVIDENCE_DIR/draft-review.json" "$EVIDENCE_DIR/pre-publication-review.json"
tag_readback > "$EVIDENCE_DIR/pre-publication-tag.txt"
gh api --hostname github.com --method PATCH "repos/$repo/releases/$draft_id" \
  -F draft=false -F prerelease=true -f make_latest=false > "$EVIDENCE_DIR/publication.json"
```

The readbacks do not lock the mutable remote tag or draft. Immutable releases
or tag settings need separate approval. Correct a published mistake with a new
reviewed tag and qualification, not an asset replacement.

Verify exact tag, asset list and bytes signed out. Authenticated views and
GitHub-generated source archives are not proof of public installer access.

```bash
tag_readback > "$EVIDENCE_DIR/signed-out-tag.txt"
public=$(mktemp -d)
curl -qfsS --proto '=https' --max-time 30 \
  "https://api.github.com/repos/$repo/releases/tags/$TAG" -o "$public/release.json"
release_check published "$public/release.json" --expect-id "$draft_id"
for file in "${publish_assets[@]}"; do
  url="$root/releases/download/$TAG/$file"
  curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 120 \
    "$url" -o "$public/$file"
  cmp "$QUALIFIED_DIR/$file" "$public/$file"
done
(cd "$public"; sha256sum -- "${publish_assets[@]}") > "$EVIDENCE_DIR/signed-out.sha256"
```

## 4. Sequence the site and documentation separately

The source-only site may ship first under separate approval with `linuxRelease`
left `null`. Verify the exact Cloudflare production commit and the public
`/#install` anchor before changing README or SETUP from the working homepage URL
to that fragment. Never populate the record just to make the anchor live.

For a paired release, advance both site records in **one reviewed site change**
only after both signed-out installer and sidecar sets match the qualified files.
Do not attach workspace or GPU claims to starter-only links. If either side
is blocked before deployment, do not advance either pointer. Include the
Ubuntu no-admin path only after its separate pass. An approved platform-only
hotfix advances only its matching record and is not a parity milestone.
Run `npm test` at desktop and mobile sizes and check the preview links against
signed-out downloads. Deploy only with approval through existing Cloudflare
Git integration. Verify the exact production commit; click both live download
buttons signed out, hash the downloads, then repeat the installed GPU workspace
smoke on the qualified desktops. If either public path fails, restore only
that platform's previous verified pointer (or disable it) and mark the paired
milestone incomplete. Fix via a new reviewed tag, never by replacing assets.

## 5. Sign and qualify Windows 11 x64

The [Windows parity record](docs/windows-parity.md) describes a source preview, not qualification of any installer. Require separate native evidence for each new claim against the exact installed bytes, including the [additional pilot checks](docs/windows-installer-pilot.md#source-changes-are-not-installer-results). Fixture or hosted results do not substitute for desktop tests. Keep the paired starter, imported CPU and full GPU requirements; a Custom layer result cannot replace full offload.

### Rehearse first; provision signing only after approval

Use a branch `workflow_dispatch` for the native **Windows release candidate**
rehearsal. Ubuntu stages the locked production UI with `build_web.py`; one
`windows-2025` x64 runner rechecks Git blob and UI bytes, freezes the app, and
exercises the installed EXE. The unsigned `-ci` installer upload is opt-in;
signed-in readers of this public repository can download it if uploaded.
Windows Server CI is not Windows 11 desktop qualification. Complete the
[standard-account pilot](docs/windows-installer-pilot.md#standard-account-windows-11-walkthrough)
before approving signing. If setup or the downloaded engine is blocked, record
which one failed. Do not disable Defender, SmartScreen or Smart App Control.

Evaluate Microsoft Artifact Signing **Public Trust** first: Microsoft's
[eligibility and identity validation](https://learn.microsoft.com/en-us/azure/trusted-signing/quickstart)
include US/Canada individuals. Review the publisher identity it will expose
and obtain the current [recurring Basic price](https://azure.microsoft.com/en-us/pricing/details/artifact-signing/)
before buying. Compare with a publicly trusted code-signing certificate backed
by a vendor signing service or hardware key on cost, key custody, and hosted
CI compatibility. An alternative signer needs its own review and integration;
a self-signed or Private Trust certificate is not a substitute.

For the implemented Microsoft path, configure and read back the GitHub
[`windows-release-signing` environment](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
**before** enabling signing. Allow deployment for only the exact approved tag,
no branches; require an authorized reviewer and disable bypass. Use a
short-lived Entra application secret with only the Artifact Signing Certificate
Profile Signer role on the approved Public Trust profile. Store
`AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` **only** as secrets
of that environment. Set its `ARTIFACT_SIGNING_ENDPOINT` (regional HTTPS URL,
no trailing slash), `ARTIFACT_SIGNING_ACCOUNT`, `ARTIFACT_SIGNING_PROFILE`, and
`ARTIFACT_SIGNING_PUBLISHER` (exact signer certificate Subject). The
`windows-build` environment needs no secrets. Set the repo variable
`LMDASH_WINDOWS_SIGN_TAG` to the one approved tag before pushing it. Verify
the workflow, event, tag and full commit at environment approval. Clear the
opt-in and revoke the signing credential after retention.

The tag must identify a reviewed commit already on public `main`. Without
the exact signing opt-in, its Windows candidate is unsigned and ineligible
for signed promotion. See the explicit [unsigned beta procedure](#6-optional-unsigned-windows-beta)
for the only exception. When opted in, signing or configuration failures fail the
Windows job, not silently fall back to unsigned. The
[Microsoft client](https://learn.microsoft.com/en-us/azure/trusted-signing/how-to-signing-integrations)
signs the launcher, and [Inno signs setup and its generated uninstaller](https://jrsoftware.org/ishelp/topic_setup_signtool.htm).
The remaining executable images retain their existing bytes and signatures;
the manifest records their hashes, signature status and publisher. The runner
checks setup, launcher and uninstaller using
[`signtool verify /pa /v /tw`](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
and reads back the expected subject and timestamp certificate. Hashes refer to
the **final** setup. The separately downloaded engine is not signed by this
workflow and must work under the default protections too.

### Retain and qualify the exact signed tag run

Use the tag and full commit checked in section 1, the separate
`WINDOWS_RUN_ID` and `WINDOWS_RUN_ATTEMPT`, and a new absolute `WINDOWS_DIR`.
Retain the artifact and compare signed status/publisher and all three hashes
with the authenticated job summary for that exact attempt; never rebuild.

```bash
win="lmdash-$TAG-windows11-x64-setup.exe"
win_files=("$win" "$win.sha256" "$win.manifest.json")
win_artifact="lmdash-$TAG-windows11-x64-run-$WINDOWS_RUN_ID-attempt-$WINDOWS_RUN_ATTEMPT"
win_run_json="$EVIDENCE_DIR/windows-run-attempt.json"
gh api --hostname github.com "repos/$repo/actions/runs/$WINDOWS_RUN_ID/attempts/$WINDOWS_RUN_ATTEMPT" > "$win_run_json"
jq -e --arg tag "$TAG" --arg sha "$COMMIT" --arg id "$WINDOWS_RUN_ID" --arg attempt "$WINDOWS_RUN_ATTEMPT" --arg repo "$repo" '
  (.id | tostring) == $id and (.run_attempt | tostring) == $attempt and
  .path == ".github/workflows/release-windows.yml" and .head_repository.full_name == $repo and
  .head_branch == $tag and .head_sha == $sha and .event == "push" and .status == "completed" and .conclusion == "success"
' "$win_run_json" >/dev/null
gh api --hostname github.com --paginate --slurp "repos/$repo/actions/runs/$WINDOWS_RUN_ID/artifacts?per_page=100" \
  | jq -e --arg name "$win_artifact" '[.[].artifacts[] | select(.name == $name and .expired == false)]
    | select(length == 1) | .[0]' > "$EVIDENCE_DIR/windows-artifact.json"
win_id=$(jq -er '.id | select(type == "number" and . > 0)' "$EVIDENCE_DIR/windows-artifact.json")
win_digest=$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$")) | ltrimstr("sha256:")' "$EVIDENCE_DIR/windows-artifact.json")
win_zip="$EVIDENCE_DIR/windows-artifact.zip"
gh api --hostname github.com "repos/$repo/actions/artifacts/$win_id/zip" > "$win_zip"
printf '%s  %s\n' "$win_digest" "$win_zip" | sha256sum --check --strict
cmp <(printf '%s\n' "${win_files[@]}" | LC_ALL=C sort) <(unzip -Z1 "$win_zip" | LC_ALL=C sort)
mkdir -- "$WINDOWS_DIR"
unzip -n "$win_zip" -d "$WINDOWS_DIR"
/usr/bin/python3.12 -I -B -S "$REVIEWED_CHECKOUT/packaging/build_windows.py" verify \
  --installer "$WINDOWS_DIR/$win" --expected-tag "$TAG" --expected-revision "$COMMIT" \
  --expected-run-id "$WINDOWS_RUN_ID" --expected-attempt "$WINDOWS_RUN_ATTEMPT" > "$EVIDENCE_DIR/windows-manifest.json"
jq -e '.signing.status == "authenticode"' "$EVIDENCE_DIR/windows-manifest.json" >/dev/null
(cd "$WINDOWS_DIR"; sha256sum -- "${win_files[@]}") > "$EVIDENCE_DIR/windows-retained.sha256"
```

Use an approved browser download of the same setup EXE, not a rebuilt binary
or copy that does not exercise normal Internet-download prompts. Match all
three hashes against the summary and on the test devices before install.
Verify setup's Authenticode subject and timestamp independently; the Ubuntu
guard checks records and bytes, not Windows trust. Signing does not guarantee
SmartScreen reputation. Use a clean Windows 11 x64 profile or VM **and** the
physical x64 laptop, as standard users with normal protections. Record System
type, installed RAM, `winver` build/revision, browser, publisher and actual
protection prompts. Open LMDash from Start, choose **Get started**, download
engine/model, then **Start → Test → Stop → Quit → reopen**. Require a real
response, cleanup and preset readback without staging developer prerequisites
or assets. Rehearse a true upgrade from a different retained setup, uninstall
with data retention, and unknown-listener refusal without probing. If any gate
is blocked, hold the paired release and leave both public pointers unchanged.

Save a reviewed JSON `WINDOWS_RECORD` outside the asset directory. Use numeric
`schema_version: 1`, `run_id`, `run_attempt`; exact `tag`, `source_revision`,
`platform: "windows11-x64"`, `arch: "x64"`; the manifest's `signing` object
(`status: "authenticode"`, `publisher`); and `sha256` keyed by the three exact
filenames. `tests` contains `clean` and `laptop`, each with `result: "passed"`,
`tester`, `device`, `windows_build` (e.g. `26200.9974`), `arch: "x64"`, `browser`,
`protection_prompt` (explicit absence if appropriate), and `evidence`
describing actual results and retained proof. Neither record nor run snapshot
is a release asset. Copy only the exact files and set the options **after**
initializing the arrays and **before** selecting `publication_inventory` in
section 3:

```bash
for file in "${win_files[@]}"; do
  (set -o noclobber; dd status=none if="$WINDOWS_DIR/$file" > "$QUALIFIED_DIR/$file")
  cmp "$WINDOWS_DIR/$file" "$QUALIFIED_DIR/$file"
done
windows_optional=(--windows-record "$WINDOWS_RECORD" --windows-dir "$QUALIFIED_DIR" \
  --windows-run-json "$win_run_json" --windows-run-id "$WINDOWS_RUN_ID" --windows-run-attempt "$WINDOWS_RUN_ATTEMPT")
```

## 6. Optional unsigned Windows beta

Use only with explicit approval and a new `vX.Y.Z-beta.N` tag (positive `N`
without leading zeros) on reviewed public `main`. Don't opt this tag into
signing. This path is for a labeled prerelease, not for an unsigned RC or
an Actions-only dispatch pilot. Linux qualification is unchanged. Retain the
exact successful tag-run installer and sidecars with the same run/attempt,
inventory, and digest checks as above. For this path, verify the manifest has
`signing: "unsigned"` and Windows reports `NotSigned` on that EXE.

Run the exact candidate from an approved HTTPS browser download of the setup
EXE on clean Windows 11 x64 as a standard user. Match the checksum before
install. Leave normal Windows protections on; if the download, setup or
downstream engine is blocked, record where and don't promote. Run the guided
starter from an empty profile through a real response, Stop, Quit and preset
readback. Check upgrade, uninstall, and refusal on an unknown listener. Capture
the clean environment's build, browser and actual protection prompt or its
absence, plus measured disk and RAM use for the site. A prior laptop pilot is
separate context, not evidence for the tag build and not a request for specs.

Use the same qualification record and inventory procedure above with these
differences: `signing` is the literal string `"unsigned"`; `tests` contains only
`clean`, with `browser_download: true` and `normal_protections: true` in addition
to the regular evidence fields. Keep the authored record and raw run evidence
outside the release asset directory. Put this warning on the first line of
both the draft and published prerelease notes:

> **Windows 11 x64: unsigned beta.** Windows may warn or block this installer. If Windows blocks it, stop. Do not turn off Windows protections.

Copy the warning itself without the Markdown blockquote marker. Append
`--allow-unsigned-windows-beta` to `windows_optional` for the `assets` check
and both `release` readbacks. This flag does not skip the three exact files,
manifest, tag-run, or qualification checks. For a paired release it changes
signing only; both platforms still need the starter and both workspace modes.
Publish only on approval. Download all three files signed out and compare them
to the retained bytes before activating the site's unsigned beta record.
Repeat the clean Windows flow with the real site button and roll back only the
Windows pointer if it fails.
