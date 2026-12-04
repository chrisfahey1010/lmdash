# Release the Ubuntu desktop beta

This is a maintainer checklist, not an install guide. Merging, pushing the
release tag, creating a draft, publishing the draft, changing release settings,
and deploying the site are separate decisions. GitHub Actions has read-only
repository permissions; it never creates a tag or release. Do not change DNS or
rebuild or restart the installed workstation checkout.

## 1. Identify and retain the exact candidate

1. Review the release diff against public `main` and confirm any local-only work
   was approved. Review the [MIT license](LICENSE) and [redistribution
   notices](THIRD_PARTY_NOTICES.md) against the locked wheels and bundled JS.
   Downloaded starter assets have separate upstream terms.
2. After approval, push the exact prerelease tag for the reviewed commit. Its
   `vMAJOR.MINOR.PATCH` must match `pyproject.toml`; use a dotted Debian-compatible
   suffix, e.g. `v0.1.0-rc.1`. Do not promote a PR or manual `workflow_dispatch`
   build: those are labeled `-ci.RUN.ATTEMPT`.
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

## 3. Prepare a draft; publish only after separate approval

Write release notes with the tag and full commit, changes, Ubuntu 24.04 amd64
and administrator requirements, verified App Center/CPU scope, and asset hashes.
Include separate tarball requirements only if qualified. Explain limitations
(no supported hot upgrades, other distros, ARM or macOS) and the update or
rollback path: stop the managed model, **Quit LMDash**, use the package manager
with the verified target package, and reopen. Removal retains profile data.
Do not claim unverified rollback or platform support.

The default **publication** inventory contains just the `.deb`, its checksum,
and its manifest. It is not the six-file CI inventory:

```bash
publish_names=$("${guard[@]}" assets "${identity[@]}")
mapfile -t publish_assets <<< "$publish_names"
```

Only after the separate no-admin guest pass, replace that list with the output
below. `TARBALL_RECORD` is the absolute path to the reviewed guest JSON record:
`tag`, `source_revision`, numeric `run_id` and `run_attempt`, `guest` identifying
the Ubuntu guest, `evidence` describing the tested steps and results, and `sha256`
mapping the three exact tarball filenames to their SHA-256 values. The record
must describe an actual executed qualification.

```bash
publish_names=$("${guard[@]}" assets "${identity[@]}" --tarball-record "$TARBALL_RECORD" \
  --qualified-dir "$QUALIFIED_DIR" --run-id "$RUN_ID" --run-attempt "$RUN_ATTEMPT")
mapfile -t publish_assets <<< "$publish_names"
```

**Only with draft-creation approval**, stop if any release or draft already uses
this tag. Read the exact tag and any peeled ref immediately before the write;
`--verify-tag` alone checks existence, not commit identity.

```bash
cd "$QUALIFIED_DIR"
sha256sum --check --strict -- "$EVIDENCE_DIR/retained.sha256"
gh api --hostname github.com --paginate --slurp "repos/$repo/releases?per_page=100" \
  | jq -e --arg tag "$TAG" 'all(.[][]; .tag_name != $tag)' >/dev/null
tag_readback > "$EVIDENCE_DIR/pre-draft-tag.txt"
gh release create "$TAG" "${publish_assets[@]}" --repo "github.com/$repo" --verify-tag \
  --draft --prerelease --title "LMDash $TAG – Ubuntu desktop beta" --notes-file "$NOTES"
```

Read back the exact draft ID, tag, prerelease status, notes and inventory. Save
the ID and the selected list with the candidate evidence. Compare exact draft
bytes, with no clobber or wildcard attachment:

```bash
release_check() {
  "${guard[@]}" release "${identity[@]}" --repo "$repo" --state "$1" \
    --json "$2" "${@:3}" --assets "${publish_assets[@]}"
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
sha256sum --check --strict -- "$EVIDENCE_DIR/retained.sha256"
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

Only after the signed-out release checks pass, populate the single release
record from the public release just verified. Include the no-admin path only
after its separate pass.
Run `npm test` at desktop and mobile sizes and check the preview links against
signed-out downloads. Publish only with approval through existing Cloudflare
Git integration. Verify the exact production commit and live CTA, download and
hash the `.deb`, then repeat the public URL through a real model response and
Stop in a fresh Ubuntu guest without a terminal or preinstalled starter assets.
If verification fails, restore the last verified site record or the explicit
source-only state through the approved site workflow.
