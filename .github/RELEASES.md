# Publishing Hathor releases

Built binaries are published as **GitHub Releases**, not committed to git.
The workflows attach checksum files and keep the repository history free of
large APK/ZIP blobs.

**Releases are published only from `main`, and merging to `main` releases
automatically.** Both workflows start with a guard that fetches `origin/main`
and rejects any tag or manual dispatch whose commit is not reachable from
`main`. `develop` stays the integration branch and never publishes directly.

After the guard, a version job reads the platform version and checks GitHub
Releases. A merge that did not bump the version is a no-op; a new version is
built and published with its tag created automatically at the merge commit.
The **Run workflow** button only appears after the workflow files reach
`main`.

Current clients read these releases directly:

- Android `0.4.26+` polls `android-v*` releases.
- Desktop `1.0.3+` polls `desktop-v*` releases.
- Both use the GitHub asset `digest` (or `SHA256SUMS.txt`) and pick the
  highest `versionCode`, independent of Web API login.
- The channel is currently **dev** (prereleases included). Move to stable by
  filtering prereleases in the two updater clients once releases come from
  `main`.

## Release flow (main only, automatic)

1. Finish and test the version bump on `develop`.
2. Open and **merge** the PR from `develop` to `main`. Approval alone does not
   release; the push produced by the merge is the trigger.
3. Each platform workflow reads its version and checks GitHub Releases:
   - release already exists for that version -> skip (no duplicate release for
     a docs/test merge or a repeated main push);
   - new version -> build, create the tag and publish the release at the merge
     commit.
4. The Android and desktop workflows decide independently, so a mobile-only
   merge does not rebuild desktop when `apps/desktop/version.json` is
   unchanged, and vice versa.
5. Keep `develop` aligned and continue development there:

   ```bash
   git switch develop
   git merge --ff-only main
   git push origin develop
   ```

Manual tags still work as a fallback, but the tag must point at a commit
reachable from `main`. A tag pushed from `develop` fails the guard. A manual
**Run workflow** dispatch must be started from `main`; if a tag is supplied,
that tag's commit must also be reachable from `main`.

## Desktop release (Windows + Linux)

The desktop release workflow builds both artifacts and publishes them to one
GitHub Release. The normal path is the automatic main-merge flow above.

```bash
git tag desktop-v1.0.8
git push origin desktop-v1.0.8
```

Or run **Actions → Release desktop → Run workflow** from `main` and provide a tag such as
`desktop-v1.0.8`.

Artifacts:

- `hathor-desktop-<versionCode>-<versionName>.zip` — Windows sideload/updater
  package.
- `hathor-linux-<versionCode>-<versionName>.zip` — portable Linux runtime
  bundle using the system Python/GTK/WebKitGTK stack; contains `install-linux.sh`,
  `run.sh`, a README and the Arch `packaging-arch/` directory.
- `install-linux.sh` — standalone per-user installer/updater.
- `SHA256SUMS.txt`.

Recommended Linux install (per-user, no sudo for the app):

```bash
curl -fsSL https://raw.githubusercontent.com/gabrieljdsena/Hathor/main/apps/desktop/scripts/install-linux.sh | bash
```

The one-liner resolves the newest `desktop-v*` release (including prereleases),
verifies `SHA256SUMS.txt`, and installs to `~/.local/opt/hathor`. It prefers
the system Python/GTK/WebKitGTK stack and creates a `--system-site-packages`
venv only when pure-Python modules are missing. Add `--install-deps` to let it
install distro packages.

Updates for script installs:

```bash
~/.local/opt/hathor/install-linux.sh --update
```

The Linux zip is not a self-contained WebKit distribution. Arch remains the
native package path (`packaging/arch/PKGBUILD`); the zip is for machines that
already have the dependencies or use `install-linux.sh --install-deps`.

## Android release

```bash
git tag android-v0.4.33
git push origin android-v0.4.33
```

Or run **Actions → Release Android → Run workflow** from `main`.

Artifacts:

- `hathor-android-<versionCode>-<versionName>.apk`
- `SHA256SUMS.txt`

The Android job signs with the existing release key. Configure these repository
secrets before the first run:

| Secret | Value |
| --- | --- |
| `ANDROID_KEYSTORE_BASE64` | Base64 of `hathor-release.jks` |
| `ANDROID_STORE_PASSWORD` | Keystore password |
| `ANDROID_KEY_ALIAS` | Release key alias |
| `ANDROID_KEY_PASSWORD` | Key password |
| `HATHOR_API_URL` | Build-time server URL |
| `HATHOR_API_TOKEN` | Build-time API key (legacy/fallback; login can be used in-app) |

Never commit the keystore, `keystore.properties`, `local.properties`, or the
base64 secret.

## Version bumping

- Desktop: bump `apps/desktop/version.json` (`versionCode` + `versionName`);
  keep `apps/desktop/packaging/arch/PKGBUILD` `pkgver` in sync.
- Android: bump `versionCode` / `versionName` in
  `apps/mobile/app/build.gradle.kts`.
- Merge the bump into `main`. The workflow creates the matching
  `desktop-v*` / `android-v*` tag and publishes the release automatically.
  Only use a manual tag if you need the fallback path.
