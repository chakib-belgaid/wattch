# wattch-powerd

`wattch-powerd` is the Wattch powermeter daemon. It is the privileged side of
the acquisition boundary: it reads protected energy and power sources and
exposes Wattch protocol v0.4 on a local Unix socket. Clients (the `wattch` CLI,
`pywattch`, the VSCode Energy Tests extension) stay unprivileged.

The daemon is intentionally dumb: it lists sources, reads raw counter or tool
values, timestamps and batches them, and stamps requested benchmark events.
All interpretation (deltas, power integration, aggregation, attribution,
baselines, models, and claims) happens in offline layers.

## Backends

```text
linux-perf-rapl
             Linux perf power PMU (plus optional power_core) through
             perf_event_open. Cumulative per-package/event sources; AMD
             per-core sources are separate children of the owning package.
             JOULE_2_NEG_32 means the unchanged kernel count × 2^-32 J.
             Counts start at event open and descriptors have no max_value:
             the kernel accumulates across hardware wraps. Opened counters
             are shared across client connections and never reset at capture.
             Hardware ESU is inferred from matching powercap metadata when
             available; resolution remains unknown because providers can use
             different integer count multipliers. Needs CAP_PERFMON or a
             permissive perf_event_paranoid policy; refuses virtualized hosts
             and ambiguous multi-die package topologies.
             MMIO-only RAPL has no perf PMU. Explicit selection is available;
             perf-first auto selection awaits physical-host acceptance.

linux-rapl   Linux powercap sysfs (/sys/class/powercap/intel-rapl*).
             Cumulative microjoule counters per RAPL zone, package/core/
             uncore/dram hierarchy preserved through parent_source_uid,
             max_energy_range_uj recorded as max_value for wrap handling.
             A single daemon-wide background wrap guard wakes at
             T_guard = clamp(max_energy_range_uj / (3 * P_max), 5 s, 3600 s)
             (advertised via label `wattch.wrap_guard_interval_ms`) to track
             hardware counter rollovers silently in memory and report
             `wrap_count` (and `wrap_discontinuous` on suspend/overrun) beside
             the untouched raw `energy_uj` counter (ADR 0003).
             Coexisting intel-rapl (MSR) and intel-rapl-mmio trees remain
             separate namespaces in source uids, source paths, labels, and
             parent lookup even when their numeric zone ids overlap.

apple-powermetrics
             One daemon-wide /usr/bin/powermetrics process on macOS. Exposes
             the available CPU, GPU, and ANE native interval-average power
             fields separately in milliwatts, plus every plist frame's raw
             elapsed_ns. Values retain TOOL_DERIVED_ESTIMATE; the backend
             intentionally ignores combined_power and never integrates or
             aggregates the domains. Running powermetrics requires root.

nvidia-nvml  Linux NVIDIA Management Library (libnvidia-ml.so.1, dynamically
             loaded at runtime via libloading). Exposes per-GPU cumulative
             energy in raw millijoules (GPU_ENERGY / MILLIJOULE, Volta+),
             board power in raw milliwatts (GPU_POWER / MILLIWATT), and GPU
             context gauges (SM/memory clocks in Hz from native MHz, die
             temperature in Celsius, GPU/memory utilization in percent, VRAM
             used/total in bytes). All channels carry RAW_SENSOR_READING.
             Composable alongside CPU RAPL via `--nvidia auto|on|off` or
             selectable standalone via `--backend nvidia-nvml` (ADR 0005).

synthetic    Deterministic laptop-like topology (package/core/dram counters
             plus a GPU instant-power source). No privilege needed; used for
             local development, CI, and client testing.
```

```mermaid
flowchart TD
  A["--backend auto"] --> M{macOS?}
  M -- yes --> PM["apple-powermetrics"]
  M -- no --> R{"powercap RAPL<br/>readable?"}
  R -- yes --> LR["linux-rapl"]
  R -- no --> P{"perf power PMU<br/>usable?"}
  P -- yes --> LP["linux-perf-rapl"]
  P -- no --> N{"NVIDIA GPU, and<br/>not --nvidia off?"}
  N -- yes --> NV["nvidia-nvml"]
  N -- no --> S["synthetic"]
  LR --> C{"--nvidia auto|on and<br/>a readable NVIDIA GPU?"}
  LP --> C
  C -- yes --> CN["also compose nvidia-nvml<br/>on the same daemon clock"]
```

Backend selection is `--backend auto|linux-perf-rapl|linux-rapl|nvidia-nvml|apple-powermetrics|synthetic`.
`auto` chooses `apple-powermetrics` on macOS. On Linux it currently tries
`linux-rapl`, then `linux-perf-rapl`, then `nvidia-nvml` (unless `--nvidia off`),
then `synthetic`. Powercap remains first until the physical-host dual-capture
gate below passes. When a real Linux CPU meter (`linux-rapl` or
`linux-perf-rapl`) is active, `--nvidia auto` (default) also composes
`nvidia-nvml` on the same daemon clock when NVIDIA drivers and a readable GPU
power/energy source are present; `--nvidia on` requires it and fails startup if
unavailable; `--nvidia off` disables NVIDIA probing entirely. Explicit `--backend synthetic` keeps `--nvidia auto` disabled so synthetic runs
stay deterministic even on GPU hosts, and rejects `--nvidia on` because
`synthetic` already exposes a fake `gpu/0/power` source.
`--backend nvidia-nvml --nvidia off` is also rejected as a conflicting flag pair.
Auto first verifies that every powercap counter is readable and representable;
world-readable metadata alone does not make it usable. Every perf counter
must open successfully; a partial permission failure rejects the whole perf
backend, and auto continues to its next candidate. The selected backend is
printed at startup. An explicitly selected unavailable backend fails clearly.

`--perf-event-source-root` overrides `/sys/bus/event_source/devices`,
`--cpu-sysfs-root` supplies physical package topology, and `--proc-cpuinfo`
overrides `/proc/cpuinfo` for the hypervisor check. Missing topology is an
error rather than a guessed source identity. Repeated package CPUs are
deduplicated only when their `topology/die_id` values establish the same die;
multiple or unknown die scopes are rejected rather than silently dropping a
die-scoped RAPL domain. Perf discovery checks the exact
kernel energy scale and unit; incompatible metadata fails startup.

`--powercap-root` overrides the Linux sysfs root. `--powermetrics-interval-ms`
sets the native Apple collection interval from 100 through 10,000 ms (default
1,000 ms). Client capture intervals may be faster, but only a fresh Apple
sample generation is emitted. Calibrate against native update cadence rather
than treating repeated polls as independent measurements.

Each accepted capture snapshots the collector generation and waits for a
newer one, so it cannot begin with a value cached before `StartCapture`.
The reader records a process-monotonic receipt instant as soon as each complete
plist frame arrives. The daemon translates that instant into its shared
`clock_instance_id` epoch, so a delayed client poll does not make an older
generation look newly acquired. This remains a daemon receipt timestamp, not a
native Apple hardware-acquisition timestamp. Each power descriptor is
`INTERVAL_AVERAGE` and links through
`wattch.interval_duration_source_uid` to the same-frame raw
`SAMPLE_INTERVAL_DURATION` source. Its raw sample timestamp is the receipt
anchor used as synchronization evidence, and its descriptor declares
`wattch.interval_timeline_reconstruction=AFFINE_NATIVE_ELAPSED_TO_DAEMON_RECEIPTS_V2` (V1 remains accepted for existing descriptors).
Offline analysis reconstructs a contiguous timeline from cumulative native
`elapsed_ns` values, then fits one affine synchronization against all daemon
receipt anchors. It rejects excessive clock-scale drift or receipt residuals
before multiplying each average by only the exact mapped overlap with
daemon-stamped event windows. It never treats the values as instantaneous
points, applies trapezoidal interpolation, silently fills a missing native
frame, or double counts receipt jitter. Interval calibration must still account
for pipe delivery and tool scheduling delay and jitter.

The plist parser and collector lifecycle are covered by deterministic tests.
Availability and semantics of live Apple domains still depend on the host and
must pass the study's per-meter calibration before empirical use. These tests
are not evidence that a privileged live `powermetrics` capture has been
validated on the reader's machine.

## Composed OS telemetry

`--os-telemetry auto|on|off` controls composition of Linux OS telemetry with
the selected meter backend. `auto` includes available sources, `on` requires
at least one supported source, and `off` exposes only the meter. Composition
preserves each child's nearest acquisition or receipt instant. Sequential
collectors therefore do not all inherit a timestamp taken before the first
child was read. Composition also assigns a collision-free set of local numeric
ids while preserving every source uid, descriptor, evidence class, and parent
relationship.

The Linux collector currently exposes:

```text
/proc/stat aggregate CPU-time fields       cumulative USER_HZ counters
/proc/stat context switches, interrupts    cumulative counters
/proc/stat runnable/blocked tasks           gauges
cpufreq scaling_cur_freq                    hertz (native kHz x 1000)
cpuidle state time                          nanoseconds (native us x 1000)
sysfs class/wakeup event_count              cumulative signaled-wakeup counters
thermal-zone temp                           Celsius (native millidegrees / 1000)
CPU thermal throttle counts                 cumulative counters
```

Every such source remains `OS_TELEMETRY`. Conversion labels preserve the
native unit and operation. The daemon does not calculate utilization, rates,
deltas, idle-state percentages, or correlations with energy. Unreadable
optional files are absent from discovery; a file that disappears later creates
a visible sample gap.

Test/container paths can be overridden with `--proc-stat`,
`--cpu-sysfs-root`, `--thermal-sysfs-root`, and `--wakeup-sources-root`.

## Research measurement boundaries

The daemon can expose many sources in one capture, but a study still declares
one primary source or an explicitly disjoint source set. Capturing OS telemetry
beside RAPL does not make it part of the energy sum.

- RAPL package supports a CPU-package energy claim.
- RAPL PSys is described as `PLATFORM_ENERGY`; when the platform exposes it,
  that source supports a platform-domain claim.
- NVIDIA NVML `gpu/<idx>/energy` (`GPU_ENERGY`, `MILLIJOULE`, `CUMULATIVE`)
  supports a GPU board-energy claim (Volta+); `gpu/<idx>/power` (`GPU_POWER`,
  `MILLIWATT`, `INSTANT`) is a driver/board-windowed sensor reading and must
  not be summed with `gpu/<idx>/energy` or treated as an unsmoothed ADC sample.
- Apple CPU/GPU/ANE sources support measured compute-domain claims and remain
  tool-derived estimates.
- Package/core/DRAM parent and child counters are never summed.
- `intel-rapl` and `intel-rapl-mmio` may expose overlapping views of the same
  physical domain. They are separate measurement boundaries and are never
  summed or substituted for one another. Linux RAPL paths have the stable form
  `powercap/<driver-namespace>/<zone-id-segments>/energy`.
- CPU/GPU/ANE values (including composed `linux-rapl` + `nvidia-nvml`) are
  summed offline only when descriptor evidence and an explicit preregistered
  declaration establish disjoint domains. Top-level placement alone is
  insufficient. Specifically, all selected descriptors must share
  `wattch.disjoint_group` and carry unique `wattch.disjoint_member` values.
  Current `powermetrics` and `nvidia-nvml` descriptors do not assert those
  labels, so the default is separate per-domain outcomes.
- No current backend supports the phrase "whole-machine electrical energy."

## Socket path

`--socket` overrides everything below. When omitted, a daemon chooses a bind
path in this order:

```text
1. /run/wattch/<name>                      when running as root (or, for
                                            clients, whenever this path
                                            exists -- e.g. under systemd's
                                            RuntimeDirectory=wattch)
2. $XDG_RUNTIME_DIR/wattch/<name>          user-private runtime directory
3. /tmp/<stem>-<uid>.sock                  per-uid fallback, e.g.
                                            /tmp/wattch-powerd-501.sock
```

`<name>` is `wattch-powerd.sock` for the powermeter daemon and
`wattch-testd.sock` for the deterministic test daemon. Automatic client
discovery (`wattch`, `pywattch`) probes only `/run/wattch` and
`$XDG_RUNTIME_DIR`: it deliberately never probes `/tmp`. An existence check
cannot authenticate a Unix socket in an attacker-writable directory. A
development socket under `/tmp` remains supported only when its path is
explicitly supplied to both daemon and client.

```bash
# Development with a private XDG runtime directory: auto-discovery works.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic

# Linux with RAPL, running as root: binds /run/wattch/wattch-powerd.sock.
sudo wattch-powerd --backend linux-rapl

# Explicit path always wins, on either side:
wattch-powerd --backend synthetic --socket /tmp/wattch-powerd.sock
wattch sources --socket /tmp/wattch-powerd.sock
```

Check it from the unprivileged side:

```bash
wattch sources     # auto-detects the socket above
wattch capture --out runs --duration-ms 2000
```

## Bounded sessions

The daemon treats every local client as untrusted even after peer credential
authorization. Defaults are intentionally finite:

```text
connections                                           64 global / 16 per uid on Linux
active captures                                        8 global /  2 per uid on Linux
Hello deadline                                         5 seconds
idle session deadline                                  5 minutes
maximum capture duration                              24 hours
socket write deadline                                  5 seconds
minimum sampling interval                             10 milliseconds
minimum spacing between any two reads of a capture    10 milliseconds (the sampling floor)
```

The minimum spacing holds between the starts of any two backend reads of one
capture, periodic or event. An event closer than that to the previous read of
the capture, periodic or event, is still stamped, batched and acknowledged,
without a read.

Invalid or amplifying capture requests are rejected before backend work. Run
ids are non-empty and at most 256 UTF-8 bytes; source selections are unique;
sampling below 10 ms is rejected. The systemd unit adds independent task and
file-descriptor ceilings as defense in depth.

## Privilege model

Since Linux 5.10, `energy_uj` under powercap is root-readable only
(side-channel mitigation): fine-grained RAPL energy counters are a
documented side channel (PLATYPUS, CVE-2020-8694). The supported deployment
is:

```text
wattch-powerd runs with the privilege required to read powercap
the socket is the boundary: make it readable by the users who may measure
clients never read RAPL files directly
```

Perf RAPL instead needs `CAP_PERFMON` (Linux 5.8+) or
`kernel.perf_event_paranoid < 1`; the powercap `energy_uj` file permission
requirement does not apply. Keep that privilege in `wattch-powerd`, for example
with systemd `User=wattch`, `AmbientCapabilities=CAP_PERFMON`, and
`CapabilityBoundingSet=CAP_PERFMON`. Socket permissions and peer-policy grants
still apply. Hardened kernels or LSM policies may deny counter opening.

Apple `powermetrics` also requires root. On macOS the daemon checks peer
credentials with `getpeereid` (uid and effective gid) and `LOCAL_PEERPID`
(pid), the macOS counterparts of Linux `SO_PEERCRED`; the same peer policy
applies. Still restrict the socket through its directory and file
permissions, and run replication on a controlled host.

The socket is not left to inherited/default permissions:

- The daemon creates its socket's parent directory itself (if missing) with
  mode **0750** -- only the immediate directory, not an arbitrary ancestor
  chain; it errors out if the grandparent is also missing rather than
  silently creating one.
- After binding, the daemon explicitly `chmod`s the socket file to **0660**
  (root-writable, group-readable/writable, no world access).

For a shared machine under systemd, grant a group of trusted local users
access rather than widening the socket's own permissions. File permissions
apply to two paths, and each gets its group from a different place:

```text
/run/wattch/wattch-powerd.sock  0660  SocketGroup= in wattch-powerd.socket
/run/wattch                     0750  wattch-powerd.tmpfiles, before the socket binds
                                      Group= in wattch-powerd.service, each daemon start
```

`SocketGroup=` does not reach the directory. When systemd creates
`/run/wattch` for the socket unit, it is `root:root`. The service's
`RuntimeDirectory=wattch` hands it to the service's `User=`/`Group=` every
time the daemon starts, and `User=root` without `Group=` means `root:root`
again. With `SocketGroup=` alone, group members cannot traverse
`/run/wattch`: they can neither connect nor trigger activation, and `wattch
sources` reports that no socket was found. `Group=wattch` does not widen the
peer policy: the daemon still runs as uid 0, and its own gid is not admitted.

All of these stay commented out or uninstalled by default. A group grant
also needs a peer-policy grant (next subsection). The commands, as systemd
drop-ins, are in
[Installation](getting-started/installation.md#let-a-user-measure).

### Peer authentication

File permissions are only one layer. The daemon also checks every
connecting process's kernel-verified credentials (`SO_PEERCRED`) at
accept() time, before any protocol traffic:

- **Default policy:** uid 0 and the daemon's own effective uid may
  connect; everyone else receives an `Error` frame (code 6,
  `ACCESS_DENIED`, message "access denied") and the connection is closed.
  Rejections are logged with the peer's uid, gid, and pid.
- **Broadening access:** repeatable `--allow-uid <UID>` and
  `--allow-gid <GID>` flags on `wattch-powerd` (and `wattch-testd`).
- **egid caveat:** `SO_PEERCRED` reports the peer's *effective* gid, not
  supplementary groups. `--allow-gid` therefore matches egid only: a user
  whose supplementary groups include `wattch` will NOT pass the gid
  check. The 0660 socket file permissions and the peer-credential policy
  are both required — file permissions alone no longer grant access;
  they are necessary but not sufficient. Granting a group means the
  file-permission grant above (layer 1: `SocketGroup=` plus the directory's
  group, honors supplementary groups) **and** adding a
  peer-policy grant on `ExecStart` (layer 2): `--allow-uid <uid>` per
  user is the reliable mechanism, since `--allow-gid <gid>` only matches
  when the peer's effective gid is that group (e.g. it is their primary
  group, or they ran `newgrp`).
- **Other platforms** (neither Linux nor macOS; development only) have no
  credential facility: the daemon allows all peers and logs a warning at
  startup. Production deployments are Linux.

## Perf RAPL validation and limitations

The matching powercap range can establish a plausible hardware energy-unit
exponent (ESU), recorded with its provenance, but cannot establish the exact
perf count quantum. For example, an ESU-16 powercap-provider PMU can increment
by 65,535 count units, while the arch provider uses 65,536. Sysfs does not
identify that provider. `resolution` therefore remains absent; the inferred
ESU must not be used as an exact quantization bound. Package and PSYS metadata
are matched to their owning package, never borrowed from another one.

On kernels 6.10–7.2, the powercap-provided `power` PMU on TPMI Xeons and
Panther Lake could report a backwards count after a hardware wrap. The daemon
preserves those raw values. Offline energy processing rejects a backwards
window because the descriptor has no `max_value`; it must not invent a wrap
correction. The known fix is kernel commit
[a8b84236](https://github.com/torvalds/linux/commit/a8b842366f8ff469fe0fc700ba53770ded847ea9).

### Live verification checklist (perf vs powercap)

This manual gate requires a physical Intel/AMD Linux host, kernel ≥5.8,
`/sys/bus/event_source/devices/power`, and powercap coverage for comparison.
It has **not** been performed by the implementation's macOS fixture tests or
Rust 1.78 Linux cross-compilation. Keep powercap first in auto until it passes.

Build `wattch-powerd` and `wattch-cli`, then start these in separate terminals:

```bash
sudo setcap cap_perfmon+ep target/debug/wattch-powerd
target/debug/wattch-powerd --backend linux-perf-rapl --os-telemetry off --socket /tmp/perf.sock
sudo target/debug/wattch-powerd --backend linux-rapl --os-telemetry off --socket /tmp/pc.sock --allow-uid "$(id -u)"
```

After the powercap daemon is ready, grant the test user's group socket access
with `sudo chgrp "$(id -gn)" /tmp/pc.sock`. Run the captures concurrently in
separate terminals (choose new run ids/output paths for each repetition):

```bash
target/debug/wattch capture --socket /tmp/perf.sock --duration-ms 60000 --interval-ms 10 --out runs/perf-check --run-id perf
target/debug/wattch capture --socket /tmp/pc.sock --duration-ms 60000 --interval-ms 10 --out runs/pc-check --run-id powercap
```

Replay both artifacts and compare the same package/domain over matching time
windows: perf `(last - first) * 2^-32` J, powercap unwrapped delta × `1e-6` J.
The proposed count/rounding bound is two hardware counts plus 1 µJ per package.
Separate daemon captures have different acquisition endpoints and clock epochs:
starting them concurrently alone cannot establish that tight bound. Record
endpoint alignment and its energy uncertainty; an unaligned 60 s total is only
a smoke check and cannot pass this gate. Do not tighten the bound by silently
subtracting unrelated domains or relabelling estimates as hardware evidence.

Record kernel release, CPU model, topology, probed ESU/resolution, aligned
per-package deltas, alignment method/uncertainty and pass/fail in
[ADR 0002](decisions/0002-perf-rapl-and-fixed-point-unit.md). Check VM refusal,
permission failure, counter-open all-or-nothing behavior, capture continuity
across connections, and raw backwards-count handling. Remove the test binary's
capability afterwards with `sudo setcap -r target/debug/wattch-powerd` and stop
the test daemons. Group reads and sampler CPU affinity remain future work.

### Live verification checklist (NVIDIA NVML)

This manual gate requires a physical Linux host with an NVIDIA GPU (e.g.,
RTX 4070) and the proprietary or open-kernel NVIDIA driver providing
`libnvidia-ml.so.1`. It has **not** been executed from the macOS development
host.

1. **Standalone discovery and capture** (no root needed if `/dev/nvidia*` is
   readable by the test user):

   ```bash
   target/debug/wattch-powerd --backend nvidia-nvml --os-telemetry off --socket /tmp/nvml.sock
   target/debug/wattch sources --socket /tmp/nvml.sock --json
   target/debug/wattch capture --socket /tmp/nvml.sock --duration-ms 10000 --interval-ms 20 --out runs/nvml-idle --run-id nvml-idle
   ```

   Verify `gpu/0/energy` (`GPU_ENERGY` / `MILLIJOULE` / `CUMULATIVE`),
   `gpu/0/power` (`GPU_POWER` / `MILLIWATT` / `INSTANT`), SM/memory clocks,
   temperature, utilization, and VRAM used/total appear with valid `gpu_uuid`,
   `gpu_name`, `pci_bus_id`, and `driver_version` labels.

2. **Composed CPU + GPU capture on one clock**:

   ```bash
   sudo target/debug/wattch-powerd --backend linux-rapl --nvidia on --socket /tmp/cpu-gpu.sock --allow-uid "$(id -u)"
   sudo chgrp "$(id -gn)" /tmp/cpu-gpu.sock
   target/debug/wattch sources --socket /tmp/cpu-gpu.sock
   ```

   Verify both `linux-rapl` and `nvidia-nvml` sources appear with unique
   `local_source_id`s and a single `clock_instance_id`.

3. **Empirical cadence & energy-vs-power consistency** (required before
   inference studies):
   - Capture 30 s idle and 30 s steady GPU compute (e.g., matrix multiply or
     inference loop) at `--interval-ms 10`, `50`, and `100`.
   - Measure the empirical step spacing between non-zero increments of
     `gpu/0/energy` (effective update cadence in ms).
   - Compare cumulative `(last - first) * 1e-3` J from `gpu/0/energy` against
     trapezoidal integration of `gpu/0/power` (`mW -> W`) over the same window
     and record the relative divergence and daemon CPU overhead in
     [ADR 0005](decisions/0005-nvidia-nvml-backend.md).
   - Verify CPU-only host compatibility: confirm the same Linux binary starts
     cleanly with `--backend auto` when `libnvidia-ml.so.1` is absent.

## systemd

Two units are provided in `packaging/`. The recommended deployment is
socket activation: systemd owns the socket file (path, mode, group) and
starts the daemon on demand.

The `.deb` and `.rpm` [system packages](getting-started/installation.md#linux-system-package)
install both units in `/usr/lib/systemd/system` and enable the socket for
you; the `.apk` installs an OpenRC service instead. The commands below are
for a source build or a release archive.

```bash
sudo install -m 755 target/release/wattch-powerd /usr/local/bin/
sudo install -m 644 packaging/wattch-powerd.socket /etc/systemd/system/
sudo install -m 644 packaging/wattch-powerd.service /etc/systemd/system/
sudo systemctl enable --now wattch-powerd.socket
```

Under activation the daemon detects the passed fd (`LISTEN_FDS`) and
serves on it; it neither chmods nor unlinks the socket — the `.socket`
unit's `SocketMode=`/`SocketGroup=`/`RemoveOnStop=` govern its lifecycle.
Passing `--socket` while an activated fd is present is a startup error
(conflicting intent is never silently resolved). Without the socket unit,
the daemon self-binds exactly as before; peer authentication applies
identically on both paths.

On hosts without `/sys/class/powercap` (virtual machines, containers) the
service still starts the daemon, so the daemon's own error says what is
missing. Before 0.6.0 systemd stopped the unit first with
`status=226/NAMESPACE`.

To try activation without installing units:

```bash
systemd-socket-activate -l /tmp/test.sock ./target/debug/wattch-powerd --backend synthetic
wattch sources --socket /tmp/test.sock
```

## Failure behavior

```text
startup    refuses to start if another daemon listens on the socket;
           removes stale socket files from crashed runs;
           the selected meter and composed descriptors are probed once so
           privilege, configuration, and identity failures surface early
runtime    a zone that becomes unreadable is skipped for that tick and
           logged; an OS source that disappears is likewise omitted; the
           capture continues and the trace shows the gap; Apple samples are
           emitted only when powermetrics publishes a fresh generation
access     a peer that fails the credential check gets Error code 6
           (ACCESS_DENIED) and is disconnected; the event is logged at warn
shutdown   SIGINT/SIGTERM stop the accept loop and remove the socket file
           the daemon bound (an activated systemd socket is left to its
           unit); after a crash, the next start cleans the stale socket
```
