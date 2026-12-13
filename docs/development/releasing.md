---
title: Releasing
sidebar_label: Releasing
description: How a tag becomes a GitHub Release, crates on crates.io, a wheel on PyPI and a VS Code extension, and the one-time registry setup.
---

A release is one git tag, `vX.Y.Z`. Pushing it runs
[`.github/workflows/release.yml`](https://github.com/chakib-belgaid/wattch/blob/main/.github/workflows/release.yml),
which ships every deliverable at the same version.

## What the pipeline does

```text
version check ──┬── binaries (linux x86_64, linux aarch64, macOS arm64)
                ├── Python sdist + wheel (twine check --strict)
                ├── VS Code .vsix (npm test, vsce package)
                └── crates dry run (cargo publish --workspace --dry-run)
                         │
                 GitHub Release (all files + SHA256SUMS)
                         │
        ┌────────────────┼──────────────────┐
   crates.io           PyPI        VS Code Marketplace + Open VSX
```

- The **version check** fails the run unless the tag and every version string
  agree (list below).
- Nothing is published until **all** builds pass.
- The three registry jobs are independent. If one fails or has no
  credentials, the others still publish.
- A tag with a `-` (`v0.6.0-rc.1`) is marked as a pre-release on GitHub and
  is not sent to the VS Code registries, which reject semver pre-releases.
- **Run workflow** on the Actions page (manual dispatch) builds everything
  and keeps the files on the run page. It publishes nothing. Use it to test
  the pipeline.

## Cutting a release

1. Bump the version in these five places (they must be identical):

   ```text
   Cargo.toml                                [workspace.package] version
   clients/python/pyproject.toml             [project] version
   clients/python/pywattch/__init__.py       __version__
   clients/python/pywattch/client.py         __version__
   editors/vscode-energy-tests/package.json  "version"
   ```

   If the minor version changes (0.5 → 0.6), also update the `version = "0.5.0"`
   requirements on the `wattch-*` path dependencies in `Cargo.toml` and
   `crates/wattch-mcp/Cargo.toml`, then run `cargo build` so `Cargo.lock`
   follows.

2. Merge that change to `main`.

3. Tag the merge commit and push the tag:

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
warning and skips. The two trusted-publishing registries, PyPI and the
VS Code Marketplace, fail instead, without affecting the others.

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
