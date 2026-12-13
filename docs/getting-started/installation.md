---
title: Installation
sidebar_label: Installation
description: Build the Wattch daemons and CLI from source, install the Python client, and deploy wattch-powerd on a Linux host.
---

Wattch is built from source. There are no published binaries or PyPI release
yet.

## Requirements

| What | Needed for | Version |
| --- | --- | --- |
| Rust toolchain (stable) | daemons, CLI, MCP adapter | 1.78 or newer |
| Python | `pywattch`, profiler, energy tests, impact estimator | 3.10 or newer |
| Node.js | VSCode extension only | 20 or newer |
| Linux with RAPL (Intel or AMD powercap) | real energy counters | Linux 5.8+ for perf RAPL |
| macOS with `powermetrics` | Apple CPU/GPU/ANE estimates | root required |

You do **not** need hardware counters to try Wattch: the `synthetic` backend
of `wattch-powerd` and the deterministic `wattch-testd` run anywhere, macOS
included, without privileges.

## Build the Rust workspace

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

## Install the Python client

`pywattch` lives in `clients/python`. Install it into a virtual environment:

```bash
cd clients/python
python3 -m venv .venv
.venv/bin/pip install -e '.[profiler]'
```

| Extra | Adds |
| --- | --- |
| *(none)* | client, `EnergyMeter`, handlers, energy tests, impact estimator |
| `profiler` | `pyinstrument`, for the [energy profiler](../guides/profiler.md) |
| `dev` | `pytest` and `pyinstrument`, for running the test suite |

The package also installs two console scripts: `wattch-energytest` and
`wattch-impact`. See the [Python client guide](../guides/python-client.md).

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
(path, mode, group) and starts the daemon on demand:

```bash
sudo install -m 755 target/release/wattch-powerd /usr/local/bin/
sudo install -m 644 packaging/wattch-powerd.socket /etc/systemd/system/
sudo install -m 644 packaging/wattch-powerd.service /etc/systemd/system/
sudo systemctl enable --now wattch-powerd.socket
```

The socket is `/run/wattch/wattch-powerd.sock`, mode `0660`, in a `0750`
directory. By default only root and the daemon's own uid may connect. To let
a normal user measure, you need **both** a file-permission grant
(`SocketGroup=` in the `.socket` unit) **and** a peer-policy grant
(`--allow-uid <uid>` on the service's `ExecStart`).

:::warning RAPL counters are a side channel
Fine-grained RAPL readings can leak information about other processes
(PLATYPUS, CVE-2020-8694). That is why the kernel restricts them and why
Wattch keeps the socket closed by default. Grant access only to users you
trust to measure on that host.
:::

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
counters; their descriptors say so through their evidence class. macOS has no
`SO_PEERCRED`, so restrict access through the socket's directory and file
permissions.

## Optional: the VSCode extension

The Energy Tests extension is built from `editors/vscode-energy-tests`. See
[VSCode extension](../guides/vscode-extension.md).

## Next

Run your first capture in the [Quick start](./quick-start.md).
