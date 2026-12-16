---
title: Releasing
sidebar_label: Releasing
description: How a tag becomes a GitHub Release with system packages, crates on crates.io, a wheel on PyPI, the Java, JavaScript and Go clients, and a VS Code extension, and the one-time registry setup.
---

A release is one git tag, `vX.Y.Z`. Pushing it runs
[`.github/workflows/release.yml`](https://github.com/chakib-belgaid/wattch/blob/main/.github/workflows/release.yml),
which ships every deliverable at the same version.

## What the pipeline does

```text
version check ──┬── binaries (linux x86_64 and aarch64, each for glibc and
                │     static musl; macOS arm64)
                │     └── system packages (.deb, .rpm, .apk for amd64 and
                │           arm64, each installed in a container)
                ├── Python sdist + wheel (twine check --strict)
                ├── VS Code .vsix (npm test, vsce package)
                ├── Java jar + sources + javadoc (mvn -P release verify)
                ├── JavaScript tarball (npm test, npm pack)
                ├── Go module (gofmt, go vet, go test)
                └── crates dry run (cargo publish --workspace --dry-run)
                         │
                 GitHub Release, as a draft ── testbed disk image (built from
                 (all files + SHA256SUMS)       the linux x86_64 binaries,
                         │                      attached when ready), then the
                         │                      draft is published
                         │
   ┌──────────┬──────────┼──────────┬──────────────┬─────────────────┐
crates.io    PyPI       npm    Maven Central   Go module tag   VS Code Marketplace
                                              clients/go/vX.Y.Z   + Open VSX
```

- The **version check** fails the run unless the tag and every version string
  agree (list below). It is `.github/scripts/check-versions.py`, and CI runs
  the same script on every pull request, so a partial bump fails there first.
- The **system packages** are built from the release's own binaries by
  `packaging/build-packages.sh` and installed, run and removed on Debian,
  Fedora and Alpine by `packaging/test-packages.sh` before the release is
  created. Both scripts run locally too; they need
  [nFPM](https://nfpm.goreleaser.com) and Docker.
- Nothing is published until **all** builds pass. The testbed image is the
  exception: it takes about 20 minutes and depends on the Ubuntu mirror, so
  it never blocks a release.
- The GitHub Release is created as a **draft** and published about 20 minutes
  later, once the testbed image is attached or its build has failed. This
  repository's releases are immutable: no file can be added to a published
  release. If the image failed, that version ships without it; the image is
  still on the run page as the `testbed-image` artifact.
- The registries publish as soon as the draft exists, so a package can be on
  crates.io a few minutes before the release page is public.
- The registry jobs are independent. If one fails or has no
  credentials, the others still publish.
- A tag with a `-` (`v0.6.0-rc.1`) is marked as a pre-release on GitHub and
  is not sent to the VS Code registries, which reject semver pre-releases.
- **Run workflow** on the Actions page (manual dispatch) builds everything
  and keeps the files on the run page. It publishes nothing. Use it to test
  the pipeline.

## Cutting a release

1. Bump the version in these places (they must be identical):

   ```text
   Cargo.toml                                [workspace.package] version
   clients/python/pyproject.toml             [project] version
   clients/python/pywattch/__init__.py       __version__
   clients/python/pywattch/client.py         __version__
   editors/vscode-energy-tests/package.json  "version" (and package-lock.json,
                                              as for the JavaScript client)
   clients/java/pom.xml                      <version>
   clients/java/.../WattchClient.java        CLIENT_VERSION
   clients/javascript/package.json           "version" (npm version X.Y.Z
                                              --no-git-tag-version also
                                              updates package-lock.json)
   clients/javascript/src/client.ts          CLIENT_VERSION
   clients/go/client.go                      Version
   ```

   If the minor version changes (0.6 → 0.7), also update the `version = "0.6.0"`
   requirements on the `wattch-*` path dependencies in `Cargo.toml` and
   `crates/wattch-mcp/Cargo.toml`, then run `cargo build` so `Cargo.lock`
   follows.

2. In [`docs/changelog.md`](../changelog.md), rename **Unreleased** to
   `X.Y.Z — YYYY-MM-DD`, add the protocol version and the Release and Diff
   links under it as the earlier entries do, and start a new empty
   **Unreleased** section above it.

3. Merge both changes to `main`.

4. Tag the merge commit and push the tag:

   ```bash
   git tag v0.5.0
   ```

   ```bash
   git push origin v0.5.0
   ```

crates.io and PyPI never accept the same version twice. If the crates.io step
stops part-way, run it again for the same tag (see [crates.io](#cratesio)). For
any other partial upload, fix forward with a new patch version.

## One-time setup

Each registry needs credentials once. Until they exist, its job logs a
warning and skips. The trusted-publishing registries (PyPI, the VS Code
Marketplace, and npm without an `NPM_TOKEN`) fail instead, without affecting
the others.

### crates.io

1. On crates.io, sign in with GitHub, then **Account Settings → API Tokens →
   New Token** with the `publish-new` and `publish-update` scopes.
2. In the GitHub repository, **Settings → Secrets and variables → Actions →
   New repository secret**: name `CARGO_REGISTRY_TOKEN`, value the token.

crates.io only publishes from an account with a verified email address
(**Account Settings → Profile**).

`publish-crates.yml` publishes `wattch-core`, `wattch-protocol`,
`wattch-daemon`, `wattch-testd`, `wattch-powerd`, `wattch-cli` and
`wattch-mcp` in dependency order. It can resume: a version already on
crates.io is skipped. crates.io accepts 5 brand-new crates at once, then one
every 10 minutes, so the first release waits about 20 minutes for the last
two crates. Later releases only update existing crates and are not held up.

To finish a release whose crates.io step stopped (no token yet, or a failure
part-way), run **Actions → Publish crates → Run workflow** with the tag, for
example `v0.5.0`. No new tag is needed.

### PyPI (trusted publishing, no token)

On pypi.org, **Your account → Publishing → Add a new pending publisher**:

```text
PyPI project name  pywattch
Owner              chakib-belgaid
Repository name    wattch
Workflow name      release.yml
Environment name   pypi
```

The first successful run creates the project.

### VS Code Marketplace (trusted publishing, no token)

1. At https://marketplace.visualstudio.com/manage, use the publisher whose ID
   matches `"publisher"` in `editors/vscode-energy-tests/package.json`
   (currently `chakibbelgaid`).
2. On that publisher's **Trusted Publishing** tab, **Create** a policy for
   GitHub Actions: owner `chakib-belgaid`, repository `wattch`, workflow
   `release.yml`.

The job runs `vsce publish --oidc`: it trades the job's GitHub OIDC token for
a Marketplace token valid for 15 minutes. Until the policy exists, this step
fails without affecting the other registries.

### Open VSX (VSCodium, Cursor, Gitpod)

1. Sign in at https://open-vsx.org with GitHub, sign the publisher agreement,
   and create an access token.
2. Create the namespace once, named after the publisher:
   `npx ovsx create-namespace chakibbelgaid -p <token>`.
3. Add the token as the repository secret `OVSX_PAT`.

### npm

The first publish needs a token, because npm only lets you set up trusted
publishing on a package that exists.

1. On npmjs.com, **Access Tokens → Generate New Token → Granular Access
   Token** with read and write access to packages, and add it as the
   repository secret `NPM_TOKEN`.
2. After the first release, open the `wattch-client` package's
   **Settings → Trusted Publisher**, choose GitHub Actions, and enter owner
   `chakib-belgaid`, repository `wattch`, workflow `release.yml`, environment
   `npm`. You can then delete the `NPM_TOKEN` secret: npm 11.5+ publishes
   through the job's OIDC token, with provenance.

A tag with a `-` is published under the `next` dist-tag, so `npm install
wattch-client` keeps resolving to the latest stable release.

### Maven Central

1. Sign in at https://central.sonatype.com with GitHub. The namespace
   `io.github.chakib-belgaid` is verified automatically for that account.
2. **View Account → Generate User Token**, and add its two halves as the
   repository secrets `MAVEN_CENTRAL_USERNAME` and `MAVEN_CENTRAL_PASSWORD`.
3. Create a signing key and publish its public half:

   ```bash
   gpg --quick-gen-key "Wattch release signing" ed25519 sign 2y
   ```

   ```bash
   gpg --keyserver keys.openpgp.org --send-keys <KEY_ID>
   ```

4. Add the private key (`gpg --armor --export-secret-keys <KEY_ID>`) as
   `MAVEN_GPG_PRIVATE_KEY` and its passphrase as `MAVEN_GPG_PASSPHRASE`.

The job rebuilds `clients/java` from the tag with the `release` profile,
signs it and uploads it through the Central Portal, which publishes it once
validation passes (search can take up to an hour to show it). Maven Central
never accepts the same version twice.

### Go module proxy

Nothing to set up. Go modules are served from git tags: the release pushes
`clients/go/vX.Y.Z` (the module lives in a subdirectory, so its tag carries
the directory as a prefix) and asks `proxy.golang.org` to fetch it, which
also lists it on pkg.go.dev.
