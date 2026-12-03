# Reading RAPL through the perf `power` PMU instead of powercap sysfs

> Research note, 2026-11-01. `docs/research/` is new: `research/system-energy-impact/`
> holds a study and `docs/decisions/` holds ADRs, so primary-source feasibility notes
> live here. This note changes no code. Every kernel citation is against
> `torvalds/linux` master as of 2026-11-01 unless a tag is given.

## 1. Verdict

Yes, `wattch-powerd` can read RAPL energy through `perf_event_open(2)` on the
`power` PMU (and, on AMD Zen with Linux >= 6.14, the per-core `power_core` PMU), with
only the `libc` crate or a thin perf binding, no libpfm4, and no change to the
daemon/client boundary. The perf path needs CAP_PERFMON (not root) and gives a
64-bit, wrap-free-in-practice count that one `read(2)` per package group fetches
without sysfs text parsing. The caveats that must shape the plan: (a) the perf value
is in 2^-32 J fixed-point units, which Wattch's `Unit` enum cannot express today,
so a protocol-visible `Unit` variant is required to avoid a silent conversion;
(b) neither perf nor powercap exposes the raw MSR count, both are kernel-rescaled,
so neither is "more raw"; (c) the perf count is relative to event open (starts at 0),
not the hardware's absolute counter; (d) coverage is identical to or narrower than
powercap on some platforms (MMIO-only RAPL has no PMU; TPMI Xeons get their PMU
from the powercap driver, not `arch/x86/events/rapl.c`, and that PMU had a
counter-wrap bug until 7.3-rc). Direct `/dev/cpu/N/msr` access is feasible but
requires CAP_SYS_RAWIO and reads the unmasked raw count; it is the only path that
delivers the hardware unit unchanged, at a higher privilege cost.

## 2. How the perf `power` PMU exposes RAPL

Two kernel drivers register a perf PMU named `power`:

1. `arch/x86/events/rapl.c` (Intel MSR platforms, AMD, Hygon). Registers
   `perf_pmu_register(&rapl_pmus_pkg->pmu, "power", -1)` and, when
   `rapl_model->core_events` is set, `perf_pmu_register(&rapl_pmus_core->pmu,
   "power_core", -1)` [rapl.c].
2. `drivers/powercap/intel_rapl_common.c` (CONFIG_PERF_EVENTS section). Registers
   `perf_pmu_register(&rapl_pmu.pmu, "power", -1)` with the same event names,
   ids, unit and scale, "fully compatible with current MSR RAPL PMU" [575024a8].
   It is used by `intel_rapl_tpmi` (v6.10+, commit 963a9ad3) and, since v6.19
   (commit 748d6ba4), by `intel_rapl_msr` for a model allow-list currently
   `INTEL_PANTHERLAKE_L`, `INTEL_PANTHERLAKE_R`, `INTEL_WILDCATLAKE_L`
   (`rapl_defaults_core_pl4_pmu`, `.msr_pmu_support = 1`) [intel_rapl_msr.c].
   `set_pmu_cpumask()`/`is_rp_pmu_cpu()` allow only `RAPL_IF_TPMI` and
   `RAPL_IF_MSR`: "Only TPMI & MSR RAPL are supported for now"; `RAPL_IF_MMIO`
   gets no PMU [intel_rapl_common.c].

Events (both drivers), each with `.unit = "Joules"` and
`.scale = "2.3283064365386962890625e-10"` (= 2^-32 J) [rapl.c; intel_rapl_common.c]:

| sysfs event name | `config` | domain / MSR (Intel) | AMD/Hygon |
|---|---|---|---|
| `power/energy-cores` | `event=0x01` | PP0, `MSR_PP0_ENERGY_STATUS` | no |
| `power/energy-pkg` | `event=0x02` | package, `MSR_PKG_ENERGY_STATUS` | yes, `MSR_AMD_PKG_ENERGY_STATUS` |
| `power/energy-ram` | `event=0x03` | DRAM, `MSR_DRAM_ENERGY_STATUS` | no |
| `power/energy-gpu` | `event=0x04` | PP1, `MSR_PP1_ENERGY_STATUS` | no |
| `power/energy-psys` | `event=0x05` | platform, `MSR_PLATFORM_ENERGY_STATUS` | no |
| `power_core/energy-core` | `event=0x01` | n/a | yes, `MSR_AMD_CORE_ENERGY_STATUS` (v6.14+) |

`model_amd_hygon = { .pkg_events = BIT(PERF_RAPL_PKG), .core_events =
BIT(PERF_RAPL_CORE), .msr_power_unit = MSR_AMD_RAPL_POWER_UNIT, ... }`; AMD/Hygon
match on `X86_MATCH_FEATURE(X86_FEATURE_RAPL, &model_amd_hygon)`, not a model id
[rapl.c]. The `format/event` file is `config:0-7` (`RAPL_EVENT_MASK` 0xFF) [rapl.c;
intel_rapl_common.c].

sysfs discovery paths (per `perf_event_open(2)` and the events ABI doc):
`/sys/bus/event_source/devices/power/type` (integer for `attr.type`),
`.../power/events/energy-pkg` (text `event=0x02`),
`.../power/events/energy-pkg.scale`, `.../energy-pkg.unit`,
`.../power/format/event`, `.../power/cpumask`. Event file grammar is
`<term>[=<value>][,<term>[=<value>]]...` with lowercase `0x` hex [ABI events doc].

Scope/cpumask: since v6.13 (commit 9e9af8bb "Clean up cpumask and hotplug",
contained in v6.13, not v6.12) `arch/x86/events/rapl.c` sets
`pmu.scope = PERF_PMU_SCOPE_PKG` for AMD/Hygon (`rapl_pkg_pmu_is_pkg_scope()`,
AMD fix 8d72eba1 is in v6.12) and `PERF_PMU_SCOPE_DIE` otherwise; `power_core`
is `PERF_PMU_SCOPE_CORE` [rapl.c]. Before that the driver exposed its own
`cpumask` attribute with one collector CPU per die
(`DEVICE_ATTR(cpumask, S_IRUGO, rapl_get_attr_cpumask, NULL)`,
`rapl_cpu_online()` "Check if there is an online cpu in the package which
collects rapl events already") [rapl.c v6.6]. The powercap PMU's cpumask listed
one CPU per package until v7.0 (commit 525e0064 "Expose all package CPUs in PMU
cpumask"). Practical rule for the daemon: open one event per `(pmu, event,
representative cpu)` where the representative CPU comes from `cpumask`; one
event per die/package instance, not per CPU.

Event-init constraints [rapl.c `rapl_pmu_event_init`]: `attr.type` must equal the
PMU type (`-ENOENT`); `sample_period != 0` -> `-EINVAL` ("no sampling");
`event->cpu < 0` -> `-EINVAL` (must be CPU-bound, i.e. `pid = -1, cpu = N`);
`PERF_PMU_CAP_NO_EXCLUDE` (exclude_* bits are ignored). The v6.6 header says
"There is no sampling support because it does not make sense and is not
supported by the RAPL hardware." mmap/rdpmc user-space reads do not apply: the
PMU never sets a user-readable capability and the `cap_user_rdpmc` mechanism in
`perf_event_open(2)` is the x86 core-PMU `rdpmc` path; RAPL is MSR-only.

Kernel history (verified by `git` ancestry via the GitHub compare API):

| change | commit | first release |
|---|---|---|
| Intel RAPL PMU | 4788e5b4 "perf/x86: Add Intel RAPL PMU support" | v3.14 (not in v3.13) |
| AMD Fam17h pkg energy | 5cde2653 | v5.8 |
| powercap `energy_uj` root-only (PLATYPUS, CVE-2020-8694) | 949dd010 | v5.10 (not in v5.9) |
| powercap PMU APIs + TPMI PMU | 575024a8, 963a9ad3 | v6.10 (not in v6.9) |
| AMD pkg-scope fix | 8d72eba1 | v6.12 |
| rapl.c scope-based, cpumask attr dropped | 9e9af8bb | v6.13 |
| `power_core` / `energy-core` (AMD) | b4943b8b | v6.14 (not in v6.13) |
| powercap MSR PMU (PTL/WCL) | 748d6ba4 | v6.19 (not in v6.18) |
| powercap PMU cpumask = all pkg CPUs | 525e0064 | v7.0 |
| powercap PMU wrap sign-extension fix | a8b84236 | after v7.2 (7.3-rc) |

## 3. Privilege model

| path | open/read requirement | source |
|---|---|---|
| perf `power` (`pid=-1, cpu=N`) | `CAP_PERFMON` (Linux >= 5.8) or `CAP_SYS_ADMIN`, or `perf_event_paranoid < 1` | man perf_event_open: "This requires CAP_PERFMON (since Linux 5.8) or CAP_SYS_ADMIN capability" / "perf_event_paranoid value of less than 1"; sysctl/kernel.rst: `>=1` "Disallow CPU event access by users without CAP_PERFMON", default 2 |
| powercap `energy_uj` | file mode `S_IRUSR` (root only) since v5.10 | powercap_sys.c `dev_attr_energy_uj.attr.mode = S_IRUSR` (or `S_IWUSR \| S_IRUSR` with reset); commit 949dd010 changed `S_IRUGO` -> `S_IRUSR` |
| `/dev/cpu/N/msr` | `CAP_SYS_RAWIO` at open (`if (!capable(CAP_SYS_RAWIO)) return -EPERM`); lockdown blocks writes only (`security_locked_down(LOCKDOWN_MSR)` in `msr_write`, not `msr_read`) | arch/x86/kernel/msr.c |

perf-security.rst recommends CAP_PERFMON over CAP_SYS_ADMIN: "CAP_SYS_ADMIN usage
for secure monitoring and observability use cases is discouraged"; it documents
`setcap cap_perfmon=ep` on a binary restricted to a `perf_users` group.

Fit with Wattch: all three paths keep the privilege inside `wattch-powerd` and the
socket as the boundary (docs/powerd.md "clients never read RAPL files directly").
perf is the least-privilege option: the daemon can run as an unprivileged user with
a single file capability (`cap_perfmon`) instead of uid 0. The MSR path is the most
privileged (`CAP_SYS_RAWIO` is effectively root-equivalent) and must never be
required of clients; behind the daemon it does not violate AGENTS.md section 5, but
it buys only the unmasked raw unit (section 4). Note that the PLATYPUS side-channel
rationale applies equally to perf energy counters; CAP_PERFMON gating is the
kernel's chosen mitigation for that path.

## 4. Precision, units, and wrap

| | raw MSR (`/dev/cpu/N/msr`) | perf `power` | powercap `energy_uj` |
|---|---|---|---|
| unit | 2^-ESU J, ESU = `(MSR_RAPL_POWER_UNIT >> 8) & 0x1F`; "On SandyBridge, this unit is 1/(2^16) Joules but it can vary" [rapl.c v6.6]; AMD reads the same field from `MSR_AMD_RAPL_POWER_UNIT` [rapl.c] | 2^-32 J fixed point: `rapl_scale()` returns `v << (32 - rapl_hw_unit[cfg - 1])`, "scale delta to smallest unit (1/2^32)" [rapl.c] | microjoule: `rd->energy_unit = (ENERGY_UNIT_SCALE * MICROJOULE_PER_JOULE) >> value` (nJ), then `value *= units; return div64_u64(value, scale)` with `ENERGY_UNIT_SCALE = 1000` [intel_rapl_common.c] |
| width | 32 bits (`RAPL_MSR_MASK 0xFFFFFFFF`, "Only lower 32bits of the MSR represents the energy counter") | 64-bit `event->count` | 64-bit text, but value range bounded by `max_energy_range_uj` |
| wrap point | 2^32 units (e.g. 65536 J at ESU 16) | none in practice: hrtimer re-reads before wrap, `rapl_timer_ms = 2` if unit is 32 else `(1000/(2*100)) * (1 << (32 - hw_unit - 1))` ms, "reference of 200W ... to avoid counter overflows", "Divide interval by 2 to avoid lockstep" [rapl.c]; at ESU 16 that is 163,840 ms | `max_energy_range_uj = rapl_unit_xlate(rd, ENERGY_UNIT, ENERGY_STATUS_MASK, 0)` with `ENERGY_STATUS_MASK GENMASK(31, 0)` [intel_rapl_common.c]; the driver does not accumulate, `get_energy_counter()` just translates the current masked read |
| who accumulates | nobody (consumer) | kernel: `delta = (new << 32) - (prev << 32); delta >>= 32; local64_add(rapl_scale(delta), &event->count)` [rapl.c `rapl_event_update`] | nobody (consumer, using `max_value`) |
| zero point | hardware absolute (resets at power-on, reset-able on some zones) | 0 at `perf_event_open` (delta accumulation) | hardware absolute |
| rounding | none | none: shift by `32 - hw_unit` is exact for hw_unit <= 32 | truncating integer division to µJ |

Quirks that change the unit per domain (both drivers): HSW/BDW-X/SKX/ICX/KNL DRAM
fixed at 2^-16 J (`rapl_pkg_hw_unit[PERF_RAPL_RAM] = 16`; powercap
`.dram_domain_energy_unit = 15300` nJ) and SPR/EMR PSYS fixed at 2^0 J
(`rapl_pkg_hw_unit[PERF_RAPL_PSYS] = 0`; powercap `.psys_domain_energy_unit =
NANOJOULE_PER_JOULE`) [rapl.c; intel_rapl_msr.c]. TPMI decodes its unit from
`GENMASK_ULL(10, 6)` of a different register [intel_rapl_tpmi.c].

Which is "more raw"? Neither perf nor powercap returns the hardware count. perf
rescales each delta to 2^-32 J by a left shift (exact, no information lost, but a
different number than the MSR); powercap rescales to µJ by multiply and truncating
divide (lossy below ~15 µJ granularity, exact above). The hardware granularity
(2^-ESU J) is unchanged by either; perf's extra fractional bits are zeros. Only
the MSR path returns the raw count. For AGENTS.md "preserve raw values": store the
perf u64 count unchanged, declare the 2^-32 J unit, and label the hardware unit
exponent from `MSR_RAPL_POWER_UNIT` if the daemon can learn it (it cannot through
perf alone; see section 9).

Wrap caveat for the powercap PMU specifically: until commit a8b84236 (post-v7.2),
`intel_rapl_common.c` computed `delta = new_raw_count - prev_raw_count` without
sign extension, so a 32-bit hardware wrap made "the event count jump backwards"
(commit message, observed on Panther Lake with turbostat). Kernels 6.10 through
7.2 with TPMI RAPL or PTL/WCL MSR RAPL are affected. Validation must detect a
backwards-moving perf count and flag the sample rather than assume monotonicity.

## 5. Platform and kernel coverage

| platform | perf `power` | powercap `energy_uj` | notes |
|---|---|---|---|
| Intel client/server, MSR RAPL (SNB .. Lunar Lake, SPR, EMR) | yes via `arch/x86/events/rapl.c` model table (`rapl_model_match[]`, ends at `INTEL_LUNARLAKE_M` on master) | yes (`intel_rapl_msr` `rapl_ids`, longer list incl. Rocket Lake, Bartlett Lake, Nova Lake, Atom Silvermont/Airmont) | powercap list is a superset; a model missing from `rapl_model_match[]` has no perf PMU unless it is on the powercap MSR-PMU allow-list (PTL/WCL, v6.19+) |
| Intel TPMI RAPL (Granite Rapids-class Xeons) | yes, from `intel_rapl_tpmi` -> powercap PMU, v6.10+ | yes (`intel_rapl_tpmi`) | not in `arch/x86/events/rapl.c`; wrap bug until 7.3-rc |
| Intel MMIO-only RAPL (`intel-rapl-mmio`) | no (`RAPL_IF_MMIO` excluded from PMU) | yes | current Wattch backend already handles the MMIO namespace |
| Intel PSYS | `energy-psys` where `model_skl`/`model_spr` (SKL+, SPR/EMR); absent on `model_hsx` servers | `psys` zone when platform exposes it | both are model+firmware dependent |
| AMD Zen (fam 17h/19h/1ah), Hygon 18h | `energy-pkg` (v5.8+), `power_core/energy-core` (v6.14+); matched by `X86_FEATURE_RAPL` | `package` and `core` via `X86_MATCH_VENDOR_FAM(AMD, 0x17/0x19/0x1A)`, `HYGON 0x18` | no DRAM, GPU, or PSYS on AMD in either path |
| virtual machines | `rapl_check_hw_unit()`: `rdmsrq_safe` "protect rdmsrq() to handle virtualization": driver fails to load when MSR is absent | zones absent | QEMU can emulate `MSR_PKG_ENERGY_STATUS` for guests from host thread accounting ("Only the Package Power-Plane ... is reported", "Works only on Intel host CPUs") [qemu rapl-msr.rst]; such values are estimates and must not be labelled `RAW_HARDWARE_COUNTER` |
| ARM, RISC-V, non-x86 | none | none | both drivers are `arch/x86` / x86-only |

## 6. libpfm4 specifically

- `lib/pfmlib_intel_rapl.c`: MIT-style license ("Permission is hereby granted,
  free of charge..."), `.name = "rapl"`, `.perf_name = "power"`, events
  `RAPL_ENERGY_CORES 0x1`, `RAPL_ENERGY_PKG 0x2`, `RAPL_ENERGY_DRAM 0x3`,
  `RAPL_ENERGY_GPU 0x4`, `RAPL_ENERGY_PSYS 0x5` across four tables (client, SKL,
  server, HSW-EP). Detection is a hard-coded family-6 model switch; unknown model
  -> `PFM_ERR_NOTSUPP`. Models present include SPR (143); Meteor Lake, Arrow
  Lake, Lunar Lake, Emerald Rapids and all TPMI Xeons are absent.
- `lib/pfmlib_amd64_rapl.c`: "AMD RAPL PMU (AMD Zen2)", `.name = "amd64_rapl"`,
  `.perf_name = "power"`, a single `RAPL_ENERGY_PKG 0x2`; detects only
  `PFM_PMU_AMD64_FAM17H_ZEN2`, `FAM19H_ZEN3`, `FAM19H_ZEN4`; no `energy-core`.
- Encoding (`pfmlib_intel_x86_perf_event.c`): `find_pmu_type_by_name()` opens
  `"/sys/bus/event_source/devices/%s/type"`, `fscanf("%d")`, sets `attr->type`;
  `attr->config = e->codes[0]`. That is exactly the direct sysfs procedure.

Conclusion: for RAPL, libpfm4 adds nothing over reading `type` and
`events/energy-*` from sysfs, and it subtracts coverage (its model tables lag the
kernel; the kernel's sysfs is authoritative for the running machine). It would add
a C dependency (`libpfm-sys` 0.1.1, bindgen-generated, "0% of the crate is
documented", last release 2023) for no benefit. Not recommended.

## 7. Rust binding options

| crate | latest / date | deps | dynamic PMU support | notes |
|---|---|---|---|---|
| `perf-event2` (Phantomical) | 0.7.4, 2024-05-30; repo commits 2026-10-30 | bitflags, c-enum, libc, memmap2, perf-event-data, perf-event-open-sys2 | yes: `events::Dynamic::builder("power")?.event("energy-pkg")?.build()?` reads `type`, `format/*`, `events/*`; `scale()`/`unit()` read `.scale`/`.unit` | `Builder::any_pid()` + `one_cpu(n)`; docs cite CAP_PERFMON; default read_format is TIME_ENABLED+TIME_RUNNING; `build_group()` for `PERF_FORMAT_GROUP`. MSRV not declared. Latest repo commit warns "about some uncore dynamic pmu's". |
| `perf-event` (jimblandy) | 0.4.9, 2026-02-12 | bitflags, libc, perf-event-open-sys | no: `Event` enum is `Hardware/Software/Cache/Breakpoint` only | README: "This is a nascent project. Tests are lacking." Would need raw attr access. |
| `perf-event-open-sys` (jimblandy) | 7.1.0, 2026-10-09 | none beyond libc | raw `perf_event_attr` + `perf_event_open()` wrapper | thin, unsafe, maintained |
| `perfcnt` | 0.8.0, 2022-03-03 | x86 event tables | n/a | stale |
| `libpfm-sys` | 0.1.1, 2023-02-23 | bindgen, system libpfm | via libpfm | not recommended (section 6) |
| `libc` only | workspace already has it transitively | none | hand-rolled | `libc::SYS_perf_event_open` exists (= 298 on x86_64-linux-gnu, docs.rs). Presence of `libc::perf_event_attr` was not confirmed (docs.rs page 404 during this research): **unverified**; if absent, define the ~120-byte UAPI struct locally. |

Recommendation: either `perf-event-open-sys` (+ ~150 lines: parse `type`,
`events/*`, `format/event`, build attr, `read(2)`) or a pure-`libc` module with a
local `perf_event_attr` definition. `perf-event2` is attractive for its `Dynamic`
builder but brings `memmap2`/sampling machinery the daemon does not need; AGENTS.md
dependency policy favours the thinner option. Whatever is chosen, the hot path is:
`read(fd, buf, 8*(1+n))` on one group leader per package with
`PERF_FORMAT_GROUP`, returning `nr` plus `n` u64 values in one syscall
(`perf_event_open(2)` read_format layout).

Hot-path comparison (no benchmark numbers claimed): the perf read on a CPU inside
the event's scope is a local `rdmsrq` in `rapl_event_update()` with no IPI (events
on scoped PMUs get `PERF_EV_CAP_READ_SCOPE`, "can be read from any CPU of the PMU
scope where it is active" [perf_event.h; patch "perf: Add PERF_EV_CAP_READ_SCOPE"];
older kernels used `PERF_EV_CAP_READ_ACTIVE_PKG` [rapl.c v6.6]). A read from a CPU
outside the scope costs a cross-CPU call. Powercap's non-PMU path is
`rdmsrq_safe_on_cpu(cpu, ...)`, which the driver itself describes as the
"IPI overhead" path versus the PMU-context direct `rdmsrq()` [intel_rapl_msr.c],
plus one `open/read/close` and decimal parse per zone per tick in the daemon
(current `rapl.rs` `read_u64(path)`). Pin the daemon's sampling thread to a CPU
in `power/cpumask` to get the IPI-free case.

## 8. Mapping onto Wattch invariants

Descriptor sketch for `power/energy-pkg` on die/package instance `i`, opened on
representative CPU `c` (verbatim strings are proposals, not decisions):

```text
backend            "linux-perf-rapl"
kind               CpuPackageEnergy / CpuCoreEnergy (energy-cores, energy-core) /
                   DramEnergy / PlatformEnergy (psys) / Other (energy-gpu, PP1)
unit               NEW VARIANT REQUIRED (see below)
temporality        Cumulative          (kernel-accumulated since open; starts at 0)
evidence_class     RawHardwareCounter  (same class the powercap backend uses today;
                                        both are kernel-rescaled MSR counts)
sampling_mode      Polled
clock_domain       "monotonic"         (daemon stamps at read; see section 9)
source_path        "perf/power/<i>/energy-pkg"  (mirrors "powercap/<ns>/<ids>/energy")
parent_source_uid  energy-cores / energy-ram / energy-gpu -> same-instance energy-pkg;
                   energy-psys top-level; power_core/energy-core -> owning package
max_value          None (64-bit accumulator; hardware wrap hidden by kernel hrtimer)
resolution         Some(2^(32-ESU)) in count units only if ESU is known; else None
labels             pmu="power", pmu_type="<type int>", event="energy-pkg",
                   perf_config="0x02", perf_cpu="<c>", perf_scale="2.3283064365386962890625e-10",
                   perf_unit="Joules", kernel_rescaled="2^-32 J fixed point",
                   pmu_provider="arch-rapl" | "powercap-rapl" (if distinguishable)
```

`Unit` today is `Joule, Watt, Milliwatt, Microjoule, Nanosecond, Percent, Counter,
Hertz, Celsius, Byte, Unknown` (crates/wattch-core/src/model.rs). None expresses
2^-32 J. Options: (a) add a closed variant, e.g. `Unit::JouleTwoPowMinus32`
(serde `JOULE_2_NEG_32`), the honest choice and consistent with "enums for closed
protocol concepts"; this is a protocol-visible change and per AGENTS.md must update
`proto/wattch/v0/wattch.proto`, `docs/protocol-v0.md`, `examples/scenarios/*`,
and validation tests. (b) `Unit::Joule` with `RawValue::F64(count * 2^-32)`: exact
in binary floating point only while `count < 2^53` (about 2.1 MJ, roughly 6 h at
100 W), lossy afterwards, and it changes the stored number: a silent conversion,
rejected. (c) `Unit::Counter` plus a scale label: hides the physical meaning from
`validate_measurement_boundary` and unit-compatibility checks, rejected.
`RawValue::I64` holds the u64 count without loss up to 2^63 (2^31 J).

Nothing in the perf path violates the "dumb daemon" rule: the kernel's delta
accumulation happens inside the PMU driver, the daemon still reads one value per
source and never subtracts, sums, or converts. The `max_energy_range_uj` concept
disappears (no `max_value`), which simplifies offline wrap handling but removes a
cross-check; keep the powercap backend as the reference until a dual-capture
comparison is done.

## 9. Open questions and risks

1. Unit expression: a new `Unit` variant is a protocol change with four mandatory
   touch-points (section 8). Decide before coding.
2. Hardware unit (ESU) is invisible through perf. The daemon can learn it via
   powercap `max_energy_range_uj` (world-readable: `DEVICE_ATTR_RO`, no mode
   override in powercap_sys.c; only `energy_uj` was restricted to `S_IRUSR`),
   via `MSR_RAPL_POWER_UNIT` (CAP_SYS_RAWIO), or by inference from the perf
   counts themselves: every perf delta is `count << (32 - ESU)`, so the minimum
   trailing-zero count over a handful of non-zero deltas recovers `32 - ESU`
   (each extra delta halves the chance of over-estimating). The powercap probe
   is exact, needs no privilege, and is the recommended source; the inference
   is a cross-check. Without any of these `resolution` is unknown and offline
   quantisation analysis is weaker.
3. Backwards-moving counts on kernels 6.10 .. 7.2 with the powercap PMU (TPMI
   Xeons; PTL/WCL since 6.19) after a 32-bit wrap (commit a8b84236). Validation
   must flag non-monotonic cumulative samples instead of assuming them impossible.
4. Two providers, one name: `power` may come from `arch/x86/events/rapl.c` or
   `intel_rapl_common.c`; sysfs does not label which. Behaviour differs (scope,
   cpumask content pre-7.0, wrap bug). Record kernel version and `cpumask` in
   labels/manifest.
5. Coverage regression versus powercap: no PMU for `intel-rapl-mmio`, and Intel
   models absent from `rapl_model_match[]` (e.g. Rocket Lake, Bartlett Lake, Nova
   Lake on master) have powercap zones but no perf events. Keep both backends
   and prefer perf only when discovered.
6. Zero point and session semantics: the perf count starts at 0 at open and is
   per-fd; a daemon restart resets it. Fine for Wattch's delta-based offline model,
   but `begin_capture` must not reopen fds mid-run.
7. Timestamping: neither path gives a hardware acquisition time. `read_format`
   `time_enabled`/`time_running` are scheduling times ("Total time the event was
   enabled and running"), not energy acquisition times; the daemon continues to
   stamp with `Instant::now()` per `SampleBackend::sample_acquired`. Read latency
   is lower (one syscall, no parse) but still unmeasured here.
8. Privilege deployment: CAP_PERFMON via `setcap` on the binary or
   `AmbientCapabilities=CAP_PERFMON` in the systemd unit; verify `perf_event_paranoid`
   interaction (needs `< 1` only when uncapabilitied). Hardened kernels or LSMs may
   deny `perf_event_open` entirely (not researched).
9. VM honesty: QEMU-emulated `MSR_PKG_ENERGY_STATUS` is an estimate; a guest
   `power` PMU reading it must not be classified `RAW_HARDWARE_COUNTER`. Detect
   hypervisor presence (`/sys/hypervisor`, CPUID) and downgrade or refuse.
10. MSR path: feasible (raw ESU units, 32-bit, unmasked) but needs CAP_SYS_RAWIO
    and the `msr` module; the counter wraps every 2^32 units so the daemon must
    sample faster than the wrap period and record `max_value = 2^32`. Only worth
    it if "raw hardware count" becomes a stated requirement.

## 10. Sources

Kernel (torvalds/linux master unless tagged):
- https://raw.githubusercontent.com/torvalds/linux/master/arch/x86/events/rapl.c (PMU names, events, scale, `rapl_event_update`, `rapl_scale`, `rapl_check_hw_unit`, `rapl_model_match[]`, `model_amd_hygon`, `rapl_pmu_event_init`, `rapl_pmu_event_read`, scope)
- https://raw.githubusercontent.com/torvalds/linux/v6.6/arch/x86/events/rapl.c (header "32.32", "1/(2^16) Joules", `cpumask` attribute, `rapl_timer_ms` formula and 200 W comment, `PERF_EV_CAP_READ_ACTIVE_PKG`)
- https://raw.githubusercontent.com/torvalds/linux/master/drivers/powercap/intel_rapl_common.c (`rapl_unit_xlate`, `ENERGY_UNIT_SCALE`, `get_max_energy_counter`, `ENERGY_STATUS_MASK`, powercap PMU "power", "Only TPMI & MSR RAPL are supported for now")
- https://raw.githubusercontent.com/torvalds/linux/master/drivers/powercap/intel_rapl_msr.c (`rapl_ids`, `rapl_defaults_hsw_server.dram_domain_energy_unit = 15300`, SPR psys, `msr_pmu_support`, "IPI overhead" comment)
- https://raw.githubusercontent.com/torvalds/linux/master/drivers/powercap/intel_rapl_tpmi.c (`TPMI_ENERGY_UNIT_MASK`, `TPMI_ENERGY_STATUS_MASK`, `rapl_package_add_pmu`)
- https://raw.githubusercontent.com/torvalds/linux/master/drivers/powercap/powercap_sys.c (`energy_uj` mode `S_IRUSR`)
- https://raw.githubusercontent.com/torvalds/linux/master/arch/x86/kernel/msr.c (`CAP_SYS_RAWIO`, `LOCKDOWN_MSR` on write only)
- https://raw.githubusercontent.com/torvalds/linux/master/include/linux/perf_event.h (`PERF_EV_CAP_READ_ACTIVE_PKG`, `PERF_EV_CAP_READ_SCOPE`, `perf_pmu_scope`)
- https://raw.githubusercontent.com/torvalds/linux/master/Documentation/admin-guide/perf-security.rst
- https://raw.githubusercontent.com/torvalds/linux/master/Documentation/admin-guide/sysctl/kernel.rst (perf_event_paranoid)
- https://raw.githubusercontent.com/torvalds/linux/master/Documentation/ABI/testing/sysfs-bus-event_source-devices-events
- https://raw.githubusercontent.com/torvalds/linux/master/Documentation/power/powercap/powercap.rst
- Commits: https://github.com/torvalds/linux/commit/949dd0104c496fa7c14991a23c03c62e44637e71 (PLATYPUS), 575024a8aa7cf1dff49b94092f774ed1c90586be, 963a9ad3c589, 748d6ba43afde7e9ac27443233203995cc15d235, 525e0064f3d8, a8b842366f8ff469fe0fc700ba53770ded847ea9, 9e9af8bbb5f9b565b9faf691f96f661791e199b0, 8d72eba1cf8cecd76a2b4c1dd7673c2dc775f514, b4943b8bfc41ddd3796f3b87e1efa71a0c689f22, 5cde265384cad739b162cf08afba6da8857778bd, 4788e5b4b2338f85fa42a712a182d8afd65d7c58; release containment checked with https://api.github.com/repos/torvalds/linux/compare/<tag>...<sha>
- https://lkml.iu.edu/hypermail/linux/kernel/2408.0/02090.html ("perf: Add PERF_EV_CAP_READ_SCOPE")

Man pages and other primary docs:
- https://man7.org/linux/man-pages/man2/perf_event_open.2.html (type from sysfs, pid/cpu rules, CAP_PERFMON, read_format, ERRORS, paranoid values)
- https://qemu.readthedocs.io/en/master/specs/rapl-msr.html

libpfm4:
- https://raw.githubusercontent.com/wcohen/libpfm4/master/lib/pfmlib_intel_rapl.c
- https://raw.githubusercontent.com/wcohen/libpfm4/master/lib/pfmlib_amd64_rapl.c
- https://raw.githubusercontent.com/wcohen/libpfm4/master/lib/pfmlib_intel_x86_perf_event.c (`find_pmu_type_by_name`)

Rust crates:
- https://crates.io/api/v1/crates/perf-event2 , https://raw.githubusercontent.com/Phantomical/perf-event/master/perf-event/src/events/dynamic.rs , .../builder.rs , .../Cargo.toml , https://api.github.com/repos/Phantomical/perf-event/commits
- https://crates.io/api/v1/crates/perf-event , https://raw.githubusercontent.com/jimblandy/perf-event/master/perf-event/src/events.rs , .../README.md
- https://crates.io/api/v1/crates/perf-event-open-sys , https://crates.io/api/v1/crates/perfcnt , https://crates.io/api/v1/crates?q=libpfm , https://docs.rs/libpfm-sys/latest/libpfm_sys/
- https://docs.rs/libc/latest/libc/constant.SYS_perf_event_open.html

Repo files read: crates/wattch-powerd/src/rapl.rs, crates/wattch-daemon/src/backend.rs,
crates/wattch-powerd/src/main.rs, crates/wattch-core/src/model.rs, docs/powerd.md, AGENTS.md.
