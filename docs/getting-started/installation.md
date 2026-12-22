---
title: Installation
sidebar_label: Installation
description: Install the Wattch system package or build the daemons and CLI from source, install the Python, Java, JavaScript or Go client, and deploy wattch-powerd on a Linux host.
---

Every tagged release ships prebuilt binaries, the `pywattch` Python package,
the Java, JavaScript and Go clients, and the VS Code extension at the same
version. You can also build everything from
source.

## Install a release

| What | Command |
| --- | --- |
| Daemons + CLI on Linux | the `.deb`, `.rpm` or `.apk` system package: see [below](#linux-system-package) |
| Daemons + CLI, any platform | an archive from [GitHub Releases](https://github.com/chakib-belgaid/wattch/releases/latest), or `cargo install wattch-cli wattch-powerd wattch-testd wattch-mcp` |
| Python client | `pip install pywattch` (add `[profiler]` for the energy profiler) |
| Java client | Maven Central: `io.github.chakib-belgaid:wattch-client` |
| JavaScript client | `npm install wattch-client` |
| Go client | `go get github.com/chakib-belgaid/wattch/clients/go@latest` |
| VS Code extension | install "Wattch Energy & Impact" from the Marketplace or Open VSX, or the `.vsix` from the release page |
| Dedicated measurement machine | write `wattch-testbed-<version>-amd64.img.xz` from the release page to a USB stick: see [Testbed image](../guides/testbed-image.md) |

### Linux system package

One package holds `wattch`, `wattch-powerd`, `wattch-testd` and `wattch-mcp`,
installs the service definition and creates the `wattch` group. It exists for
`amd64` and `arm64`. The packages are not signed and are not in a repository
yet, so you download the file and check it against `SHA256SUMS` on the release
page.

Debian and Ubuntu:

```bash
VERSION=0.6.3
curl -LO "https://github.com/chakib-belgaid/wattch/releases/download/v$VERSION/wattch_$VERSION-1_amd64.deb"
sudo apt install "./wattch_$VERSION-1_amd64.deb"
```

Fedora:

```bash
VERSION=0.6.3
curl -LO "https://github.com/chakib-belgaid/wattch/releases/download/v$VERSION/wattch-$VERSION-1.x86_64.rpm"
sudo dnf install "./wattch-$VERSION-1.x86_64.rpm"
```

Alpine, as root:

```bash
VERSION=0.6.3
wget "https://github.com/chakib-belgaid/wattch/releases/download/v$VERSION/wattch_$VERSION-r1_x86_64.apk"
apk add --allow-untrusted "./wattch_$VERSION-r1_x86_64.apk"
```

On `arm64` the file names end in `_arm64.deb`, `.aarch64.rpm` and
`_aarch64.apk`.

| | `.deb`, `.rpm` | `.apk` |
| --- | --- | --- |
| Service | systemd socket, enabled and started by the install. The daemon itself starts on the first connection. | OpenRC service, installed but not started. |
| Start it | nothing to do | `rc-update add wattch-powerd default`, then `rc-service wattch-powerd start` |
| Who can measure after the install | root only | root only |
| NVIDIA GPU backend | yes | no: the static musl build cannot load NVML |
| Needs | glibc 2.35 or newer | nothing |

The install grants access to nobody. To let a normal user measure on a systemd
host, follow [Let a user measure](#let-a-user-measure). On Alpine there is no
packaged way to do that yet.

An upgrade restarts the daemon if it is running, and leaves the socket
disabled if you disabled it. Removing the package stops and disables the
service and leaves the `wattch` group in place.

### Release archives

Release archives exist for `x86_64-unknown-linux-gnu`,
`aarch64-unknown-linux-gnu` (glibc 2.35 or newer), `x86_64-unknown-linux-musl`,
`aarch64-unknown-linux-musl` (static, any Linux, no NVIDIA GPU backend) and
`aarch64-apple-darwin`. Each holds `bin/`, `LICENSE` and, on Linux, the systemd
units in `systemd/`. Verify downloads against `SHA256SUMS` on the same page.

```bash
VERSION=0.6.3
TARGET=x86_64-unknown-linux-gnu
curl -LO "https://github.com/chakib-belgaid/wattch/releases/download/v$VERSION/wattch-$VERSION-$TARGET.tar.gz"
tar -xzf "wattch-$VERSION-$TARGET.tar.gz"
sudo install -m 755 "wattch-$VERSION-$TARGET"/bin/* /usr/local/bin/
```

The systemd steps below work the same with these binaries: use
`wattch-$VERSION-$TARGET/systemd/` where they say `packaging/`, and skip the
`install` of `wattch-powerd` you already did.

## Requirements

| What | Needed for | Version |
| --- | --- | --- |
| Rust toolchain (stable) | building the daemons, CLI and MCP adapter from source | 1.78 or newer |
| Python | `pywattch`, profiler, energy tests, impact estimator | 3.10 or newer |
| Java | the Java client | 17 or newer |
| Go | the Go client | 1.22 or newer |
| Node.js | the JavaScript client; building the VSCode extension | 22 or newer (20 is enough for the extension) |
| Linux with RAPL (Intel or AMD powercap) | real energy counters | Linux 5.8+ for perf RAPL |
| macOS with `powermetrics` | Apple CPU/GPU/ANE estimates | root required |

You do **not** need hardware counters to try Wattch: the `synthetic` backend
of `wattch-powerd` and the deterministic `wattch-testd` run anywhere, macOS
included, without privileges.

## Build from source

### Build the Rust workspace

```bash
git clone https://github.com/chakib-belgaid/wattch.git
cd wattch
cargo build --workspace --release
```

This produces four binaries in `target/release/`:

| Binary | Crate | Runs as |
| --- | --- | --- |
| `wattch-powerd` | `crates/wattch-powerd` | privileged (root, or `CAP_PERFMON` for perf RAPL) |
| `wattch-testd` | `crates/wattch-testd` | unprivileged |
| `wattch` | `crates/wattch-cli` | unprivileged |
| `wattch-mcp` | `crates/wattch-mcp` | unprivileged |

To put the unprivileged tools on your `PATH`:

```bash
cargo install --path crates/wattch-cli
cargo install --path crates/wattch-mcp
```

Check the build:

```bash
wattch version
```

```text
wattch protocol 0.4.0
```

### Install the Python client

`pywattch` lives in `clients/python`. Install it into a virtual environment:

```bash
cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e '.[profiler]'
```

| Extra | Adds |
| --- | --- |
| *(none)* | client, `EnergyMeter`, handlers, energy tests, impact estimator, energy records, `wattch-convert` |
| `profiler` | `pyinstrument`, for the [energy profiler](../guides/profiler.md) |
| `dev` | `pytest` and `pyinstrument`, for running the test suite |

The package also installs three console scripts: `wattch-energytest`,
`wattch-impact` and `wattch-convert`. See the
[Python client guide](../guides/python-client.md).

The carbon converters are separate, optional packages in `plugins/python`:
`wattch-carbon-ember` and `wattch-carbon-electricitymaps`. Nothing else needs
them. See [Converting energy](../guides/converting-energy.md).

### Java, JavaScript and Go clients

They live in `clients/java`, `clients/javascript` and `clients/go`, have no
runtime dependencies, and build with each language's own tools
(`mvn install`, `npm ci && npm run build`, `go build ./...`). See
[Java, JavaScript and Go clients](../guides/other-clients.md).

## Run the daemon

How you run `wattch-powerd` depends on where you are.

### Development, any OS: synthetic backend

No privilege needed. Give the daemon a private runtime directory so clients
can find its socket automatically:

```bash
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
./target/release/wattch-powerd --backend synthetic &
wattch sources
```

### Linux host with RAPL: systemd socket activation

This is the supported production deployment. systemd owns the socket file
(path, mode, group) and starts the daemon on demand. The `.deb` and `.rpm`
[system packages](#linux-system-package) do this step for you, with the binary
in `/usr/bin` and the units in `/usr/lib/systemd/system`. By hand:

```bash
sudo install -m 755 target/release/wattch-powerd /usr/local/bin/
sudo install -m 644 packaging/wattch-powerd.socket /etc/systemd/system/
sudo install -m 644 packaging/wattch-powerd.service /etc/systemd/system/
sudo systemctl enable --now wattch-powerd.socket
```

The socket is `/run/wattch/wattch-powerd.sock`, mode `0660`, in a `0750`
directory, both owned by `root:root`. By default only root and the daemon's
own uid may connect.

:::warning RAPL counters are a side channel
Fine-grained RAPL readings can leak information about other processes
(PLATYPUS, CVE-2020-8694). That is why the kernel restricts them and why
Wattch keeps the socket closed by default. Grant access only to users you
trust to measure on that host.
:::

#### Let a user measure

A user needs group access to the socket **and** to its directory
`/run/wattch` (file permissions), **and** an `--allow-uid` grant on the
daemon (peer credentials). `SocketGroup=` alone is not enough: it sets the
socket file's group, not the directory's, and the user gets "no wattch
daemon socket found". [Privilege model](../powerd.md#privilege-model) says
why each piece is there.

Run these from the same directory as the install commands above. Set
`MEASURE_USER` to the account that will run `wattch`.

:::note Installed from the `.deb` or `.rpm`?
Three things differ. The `wattch` group already exists, so skip `groupadd`.
The tmpfiles file is
`/usr/share/doc/wattch/examples/wattch-powerd.tmpfiles`, not
`packaging/wattch-powerd.tmpfiles`. The daemon is `/usr/bin/wattch-powerd`,
so write that path in the `ExecStart=` line below.
:::

```bash
MEASURE_USER=alice
sudo groupadd --system wattch
sudo usermod -aG wattch "$MEASURE_USER"
```

Create `/run/wattch` as `root:wattch`, now and at every boot:

```bash
sudo install -m 644 packaging/wattch-powerd.tmpfiles /etc/tmpfiles.d/wattch-powerd.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/wattch-powerd.conf
```

Release archives of 0.5.1 and earlier do not contain that file. There, write
its one line instead:
`echo 'd /run/wattch 0750 root wattch -' | sudo tee /etc/tmpfiles.d/wattch-powerd.conf`.

Grant the group in the units. Drop-ins keep the grant when you reinstall the
unit files. `Group=wattch` stops the service from resetting `/run/wattch` to
`root:root` when the daemon starts. The second `ExecStart=` repeats the
unit's command with `--allow-uid` added: if you changed the command, repeat
your version.

```bash
sudo mkdir -p /etc/systemd/system/wattch-powerd.socket.d /etc/systemd/system/wattch-powerd.service.d
printf '[Socket]\nSocketGroup=wattch\n' | sudo tee /etc/systemd/system/wattch-powerd.socket.d/10-access.conf >/dev/null
sudo tee /etc/systemd/system/wattch-powerd.service.d/10-access.conf >/dev/null <<EOF
[Service]
Group=wattch
ExecStart=
ExecStart=/usr/local/bin/wattch-powerd --backend linux-rapl --node-id %H --allow-uid $(id -u "$MEASURE_USER")
EOF
sudo systemctl daemon-reload
sudo systemctl restart wattch-powerd.socket
```

The new group applies from the user's next login. Then, as that user:

```bash
wattch sources
```

To add another user later, add them to the group and add one more
`--allow-uid <uid>` to the `ExecStart=` line in the service drop-in.

Everything about backends, socket paths, peer authentication and systemd is in
[Running wattch-powerd](../powerd.md).

### Linux host, by hand

```bash
sudo ./target/release/wattch-powerd --backend linux-rapl
```

Running as root, the daemon binds `/run/wattch/wattch-powerd.sock`, which
clients probe first.

### macOS: Apple powermetrics

```bash
sudo ./target/release/wattch-powerd --backend apple-powermetrics
```

These are CPU/GPU/ANE values derived by Apple's tool, not hardware energy
counters; their descriptors say so through their evidence class
(`TOOL_DERIVED_ESTIMATE`). The same peer policy applies on macOS, checked with
`getpeereid`.

## Optional: the VSCode extension

The Energy Tests extension is built from `editors/vscode-energy-tests`. See
[VSCode extension](../guides/vscode-extension.md).

## Next

Run your first capture in the [Quick start](./quick-start.md).
