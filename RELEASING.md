# Release the Ubuntu desktop beta

This is a maintainer checklist, not an install guide. Merging, pushing the
release tag, creating a draft, publishing the draft, changing release settings,
and deploying the site are separate decisions. GitHub Actions has read-only
repository permissions; it never creates a tag or release. Do not change DNS or
rebuild or restart the installed workstation checkout.

## 1. Identify and save the exact candidate

1. Review the release diff and commit against public `main`, including any
   previously local-only feature whose inclusion was approved. Review
   [the project license](LICENSE) and [redistribution notices](THIRD_PARTY_NOTICES.md)
   against the locked wheels and bundled JavaScript. Update notices with dependency
   changes; starter downloads have separate upstream terms.
2. After approval for the reviewed commit and tag, push the exact prerelease tag.
   Its `vMAJOR.MINOR.PATCH` portion must match `pyproject.toml`; use a dotted Debian-compatible
   suffix, e.g. `v0.1.0-rc.1`. Verify the exact tag resolves to the reviewed commit
   (peel an annotated tag). Do not promote a pull-request merge build or a
   `workflow_dispatch` build: those use `-ci.RUN.ATTEMPT` names.
3. Check the tag-push **Linux release candidate** run itself, not another successful
   run. Record its URL, run ID, attempt, `headSha`, and success. Download its exact
   `lmdash-TAG-linux-amd64-run-RUN-attempt-ATTEMPT` artifact by name with
   `gh run download RUN --name EXACT_NAME --dir QUALIFIED_DIR` into a fresh private
   directory. Save it before the Actions retention period expires. CI stages one
   locked Vite build from clean Git HEAD, runs browser checks on an exact copy,
   and builds both formats twice from that stage. It compares archives and
   checksum sidecars byte-for-byte, checks both manifest UI inventories against
   the stage, and exercises the files from the first build. Save those files,
   not a later rebuild.
4. Check both `.sha256` files before install/extraction. Compare the SHA-256 of
   all six files with that run attempt's job summary and save that evidence off
   the candidate directory. Compare the two exported manifests to the embedded
   manifests and bind both to the reviewed full commit and exact tag.

For a local rehearsal, follow [Build a release candidate](README.md#build-a-release-candidate)
in an isolated, clean Git worktree. Use the same `--web-build` path with a second
package output directory and compare each archive and `.sha256` with `cmp`.
To test the same UI locally, install the locked browser test dependencies with
`npm --prefix web ci`, copy the stage's `dist/` to an absent `web/dist` in that
worktree, and run `npm exec -- playwright test` from `web/` (set
`LMDASH_PLAYWRIGHT_PORT` to a spare loopback port). Do not run `npm test` for this
check: it rebuilds the UI. `provenance.json` remains private alongside `dist/`;
it prevents accidental revision/input/output mismatch, not a malicious builder.
No `--revision` override or unverified source export is accepted.

In the examples below, set `TAG`, `COMMIT` and `QUALIFIED_DIR` to the values
verified above. Run in Bash (`set -euo pipefail`). File naming is exact:

```bash
repo=chrisfahey1010/lmdash
root="https://github.com/$repo"
deb="lmdash-$TAG-ubuntu24.04-amd64.deb"
bundle="lmdash-$TAG-linux-x86_64.tar.gz"
assets=("$deb" "$deb.sha256" "$deb.manifest.json"
        "$bundle" "$bundle.sha256" "$bundle.manifest.json")
cd "$QUALIFIED_DIR"
sha256sum --check --strict -- "$deb.sha256" "$bundle.sha256"
sha256sum -- "${assets[@]}"
for manifest in "$deb.manifest.json" "$bundle.manifest.json"; do
  jq -e --arg tag "$TAG" --arg commit "$COMMIT" \
    '.tag == $tag and .source_revision == $commit' "$manifest" >/dev/null
done
```

## 2. Qualify without substituting a health check for inference

- **Clean desktop, automated evidence:** Use a fresh Ubuntu Desktop 24.04 amd64
  guest and login. Verify the exact `.deb`, App Center file association and
  install, `dpkg-query`, app-menu Open, loopback dashboard/owned unit, and the
  shipped UI. Document stock App Center vs. any guest refresh or repair. Verify
  the APT fallback with the exact candidate name separately; it is not a GUI pass.
  Exercise install/reinstall/rollback/remove, retaining profile data and unrelated
  registrations. Record actual tested release transitions; two labels on one
  source revision test version ordering, not cross-version data compatibility.
- **Clean desktop, human gate:** Use a separate fresh desktop and a verified copy
  of the exact `.deb` in Downloads or an approved staging download. Start from
  the installation instructions. No terminal, preinstalled model or engine, or
  scripted clicks. Open the file in App Center and authorize installation, find
  **LMDash** in the app menu, and choose **Get started**. Follow [the CPU starter
  path](SETUP.md#run-your-first-model-from-the-dashboard) to a nonempty **Model
  response**, then stop the owned run. Record the candidate SHA-256, image and
  App Center version, human steps/results, and separately collected diagnostics.
  An automated guest, CLI inference, and a previously qualified Slice A/B asset
  are not substitutes for this pass on the actual release candidate.
- **No-admin fallback:** Independently qualify the exact tarball on Ubuntu 24.04
  amd64 with Python 3.12 and `uv`, using the [README](README.md#install-a-linux-release-candidate).
  Check non-admin install, Open/serve from an unrelated directory, and uninstall
  with retained data. If it does not qualify, omit its three files from the public
  release and omit the tarball from the site record; keep the CI evidence.

## 3. Prepare and verify a draft; publish only after approval

Prepare release notes with the tag and full commit, user-visible changes,
Ubuntu 24.04 amd64 and administrator requirements, verified App Center/CPU
scope, separate tarball requirements if offered, and exact asset SHA-256 hashes
from the qualified directory. Describe known limitations (no hot upgrades,
other distributions, ARM, or macOS), then give the update/rollback path: stop the
managed model, **Quit LMDash**, use the package manager with the verified target
package, and reopen. Profile data is retained on package removal. Don't claim a
rollback or tested scope you didn't verify.

Only when approved to create the draft, from the qualified directory with the
reviewed `assets` array and absolute `NOTES` path:

```bash
gh release create "$TAG" "${assets[@]}" --repo "$repo" --verify-tag \
  --draft --prerelease --title "LMDash $TAG – Ubuntu desktop beta" --notes-file "$NOTES"
```

Read back the draft, prerelease status, exact attached names, tag, and notes
with `gh release view`. Download each file from the draft by its exact name
into a separate directory and compare it with `cmp` against the retained bytes.
Never use `--clobber` or a glob to attach assets. Prefer immutable releases only
if the maintainer has separately authorized the repository setting. Immutability
locks the tag and attached assets on publication; correct a published mistake
with a new reviewed tag and qualify its assets, not a byte replacement.

After separate approval to **publish** the verified draft, read back the public
release and the tag using unauthenticated HTTPS. Neither an authenticated client
nor a GitHub-generated source archive establishes public asset access:

```bash
refs=$(GIT_TERMINAL_PROMPT=0 git -c credential.helper= ls-remote \
  "$root.git" "refs/tags/$TAG" "refs/tags/$TAG^{}")
actual=$(printf '%s\n' "$refs" | awk -v t="refs/tags/$TAG" '
  $2 == t { unpeeled = $1 } $2 == t "^{}" { peeled = $1 }
  END { print (peeled ? peeled : unpeeled) }')
test "$actual" = "$COMMIT"

public=$(mktemp -d)
curl -qfsS --proto '=https' --max-time 30 \
  "https://api.github.com/repos/$repo/releases/tags/$TAG" -o "$public/release.json"
jq -e --arg tag "$TAG" '.tag_name == $tag and .draft == false and .prerelease == true' \
  "$public/release.json" >/dev/null
diff -u <(printf '%s\n' "${assets[@]}" | sort) \
  <(jq -r '.assets[].name' "$public/release.json" | sort)
for file in "${assets[@]}"; do
  url="$root/releases/download/$TAG/$file"
  jq -e --arg file "$file" --arg url "$url" \
    'any(.assets[]; .name == $file and .state == "uploaded" and .browser_download_url == $url)' \
    "$public/release.json" >/dev/null
  curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 120 \
    "$url" -o "$public/$file"
  cmp "$QUALIFIED_DIR/$file" "$public/$file"
done
```

Keep tag/asset readback and signed-out checksum evidence separate from guest and
CI results.

## 4. Update the site only after the signed-out checks pass

In a separate site worktree, populate the single release record from the public
release just verified. Include the no-admin path only if the exact bundle passed.
Run `npm test` at desktop and mobile sizes; check the preview's actual links
against the signed-out downloads. Publish only with approval through the
existing Cloudflare Git integration. Confirm the Cloudflare build succeeded for
that exact site commit, then recheck the live CTA and downloaded `.deb` hash.
Repeat the complete public-URL-to-model-response walkthrough in a fresh guest
without a terminal, preinstalled engine or model. If verification fails, don't
advertise that download; restore the last verified site record (or the explicit
source-only state) through the approved site workflow.
