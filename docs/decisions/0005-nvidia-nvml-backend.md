# 0005 — NVIDIA NVML power, cumulative energy, and GPU context telemetry

## Status

Accepted for Linux hosts with NVIDIA GPUs. Physical RTX 4070 validation is pending.

## Context

Inference energy measurement and optimization studies require synchronized CPU,
GPU, and OS telemetry under one daemon clock (`clock_instance_id`), without
embedding interpretation or unit fabrication inside `wattch-powerd`.

NVIDIA's Management Library (NVML, `libnvidia-ml.so.1`) exposes two distinct
power/energy APIs plus GPU context telemetry:

- `nvmlDeviceGetTotalEnergyConsumption` (Volta and newer, including Ada Lovelace
  RTX 4070): 64-bit cumulative energy counter in **millijoules** (`mJ`) since
  driver load.
- `nvmlDeviceGetPowerUsage`: board power draw in **milliwatts** (`mW`). On
  NVIDIA GPUs this reading is driver- or board-windowed rather than a true
  instantaneous ADC point sample; polling it on bursty prefill/decode workloads
  aliases short kernels (Yang et al., 2024).
- GPU context telemetry: SM and memory clocks (`MHz`), GPU die temperature
  (`°C`), GPU and memory controller utilization (`%`), and VRAM used/total
  (`bytes`).

`wattch-powerd` must continue running on CPU-only Linux hosts, CI runners, and
macOS development machines without requiring CUDA or `libnvidia-ml.so` at
compile or link time.

## Decision

- **Dynamic loading via `nvml-wrapper = "=0.10.0"` on Linux only**
  (`[target.'cfg(target_os = "linux")'.dependencies]`). `nvml-wrapper` uses
  `libloading` at runtime to load `libnvidia-ml.so.1`; hosts without NVIDIA
  drivers fail discovery cleanly without affecting binary startup. Project code
  remains zero-`unsafe`.
- **Add `Unit::Millijoule` (`MILLIJOULE`, proto enum `12`) and
  `SourceKind::GpuEnergy` (`GPU_ENERGY`, proto enum `18`)** to `wattch-core` and
  `proto/wattch/v0/wattch.proto`. The daemon stores `total_energy_consumption`
  raw in millijoules (`RawValue::I64`) without silently multiplying into
  microjoules. Leave `resolution` unknown (`None`) because internal board sensor
  integration quanta vary by GPU SKU and are not exposed by NVML.
- **Keep evidence class honest (`RAW_SENSOR_READING`)** for all NVML channels:
  NVML reads onboard power/thermal/clock sensor telemetry through the driver
  rather than an architectural CPU MSR counter or a post-processed CLI estimate.
- **Expose per-GPU power, cumulative energy, and inference context channels**
  under `gpu/<idx>/...`:
  - `gpu/<idx>/energy` (`GPU_ENERGY`, `MILLIJOULE`, `CUMULATIVE`, omitted if `NotSupported`)
  - `gpu/<idx>/power` (`GPU_POWER`, `MILLIWATT`, `INSTANT`)
  - `gpu/<idx>/clock/sm` and `gpu/<idx>/clock/memory` (`P_STATE_FREQUENCY`, `HERTZ`, `GAUGE`, native `MHz × 1_000_000` recorded in `native_unit`/`conversion` labels)
  - `gpu/<idx>/temperature` (`OTHER`, `CELSIUS`, `GAUGE`)
  - `gpu/<idx>/utilization/gpu` and `gpu/<idx>/utilization/memory` (`OTHER`, `PERCENT`, `GAUGE`; queried once per tick when both are subscribed)
  - `gpu/<idx>/memory/used` and `gpu/<idx>/memory/total` (`OTHER`, `BYTE`, `GAUGE`; queried once per tick when both are subscribed)
  - Discovery fails (`NoSupportedSources`) if no GPU exposes at least one
    readable power or energy source.
  - `sample_selected_acquired` queries only subscribed channels, so captures
    that subscribe solely to energy/power pay zero NVML IPC cost for context
    telemetry.
- **Support both standalone and composed capture**:
  - `--backend nvidia-nvml` runs NVIDIA NVML as the sole powermeter (errors on
    conflict with `--nvidia off`).
  - `--nvidia auto|on|off` (default `auto`) composes `nvidia-nvml` alongside
    `linux-rapl` or `linux-perf-rapl` via `CompositeBackend` on one shared
    monotonic clock.
  - In Linux `--backend auto`, fallback order is `linux-rapl` -> `linux-perf-rapl`
    -> `nvidia-nvml` (when `--nvidia != off`) -> `synthetic`. Real NVIDIA GPUs
    are never mixed with `synthetic`: `--backend synthetic` keeps `--nvidia auto`
    disabled and rejects `--nvidia on` (preventing `gpu/0/power` path collision).
- **Preserve research measurement boundaries in `pywattch`**:
  - Add `MILLIJOULE` (`1e-3` J) to `pywattch.meter._ENERGY_UNIT_TO_JOULES`.
  - When `CPU_PACKAGE_ENERGY` (or `PLATFORM_ENERGY`) and `GPU_ENERGY` coexist in
    one capture, `EnergySample.energy` reports each domain separately and
    `total_joules` does not silently sum CPU + GPU unless all top-level domains
    declare a shared `wattch.disjoint_group` and unique `wattch.disjoint_member`.
  - Standalone `GPU_ENERGY` captures report GPU joules in `total_joules` without
    double-counting `GPU_POWER` (`estimated_energy`).
  - `wattch-impact`'s `SourceMap` binds `gpu_power` only for `INTERVAL_AVERAGE`
    CPU power hosts (macOS `powermetrics`), so Linux RAPL impact calibration
    incurs zero NVML polling overhead.

## Consequences

- Clients remain unprivileged; NVML reads typically require only `/dev/nvidia*`
  device access (unlike RAPL `energy_uj`), while keeping the daemon socket as
  the single synchronized acquisition boundary for CPU + GPU + OS + event
  markers.
- Pre-Volta GPUs that return `NotSupported` for `total_energy_consumption`
  still work via `gpu/<idx>/power`.
- `u64` readings exceeding `i64::MAX` are skipped with a warning rather than
  wrapping negative; transient NVML read errors are omitted to create a visible
  trace gap rather than fabricating values.
- Old clients that reject unknown `Unit` (`MILLIJOULE`) or `SourceKind`
  (`GPU_ENERGY`) variants need updating.

## Follow-up

- **Physical RTX 4070 validation: pending.** Deterministic trait-injected tests
  on macOS and Linux `x86_64` cross-compilation do not prove hardware cadence or
  sensor accuracy. Complete the
  [NVIDIA NVML live verification checklist](../powerd.md#live-verification-checklist-nvidia-nvml)
  before using RTX 4070 energy numbers in an inference study.
- Measure NVML's empirical `total_energy_consumption` update cadence and
  per-tick IPC overhead at 10 ms vs 50 ms vs 100 ms on RTX 4070 under idle,
  steady GEMM, and bursty LLM prefill/decode workloads.
- Consider optional NVML `nvmlDeviceGetFieldValues` (`NVML_FI_DEV_POWER_INSTANT`
  vs `NVML_FI_DEV_POWER_AVERAGE`) and power-limit / throttle-reason channels in
  a follow-up once the baseline energy/power channels pass live validation.
