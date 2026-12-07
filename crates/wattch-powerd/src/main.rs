use anyhow::{Context, Result};
use clap::{Parser, ValueEnum};
use std::path::PathBuf;
use wattch_daemon::{DaemonIdentity, PeerPolicy, SampleBackend, ServerConfig, SocketSource};
use wattch_powerd::cgroup::{CgroupSwitchMode, CgroupTelemetryBackend, CgroupTelemetryConfig};
use wattch_powerd::composite::{CloneSampleBackend, CompositeBackend};
use wattch_powerd::linux_os::{LinuxOsBackend, LinuxOsPaths};
use wattch_powerd::nvidia_nvml::{NvidiaNvmlBackend, NvmlError};
use wattch_powerd::perf_rapl::{PerfRaplBackend, PerfRaplPaths};
use wattch_powerd::powermetrics::PowermetricsBackend;
use wattch_powerd::rapl::RaplBackend;
use wattch_powerd::synthetic::SyntheticBackend;

type BackendFactory = Box<dyn Fn() -> Box<dyn SampleBackend> + Send + Sync>;

#[derive(Clone, Copy, Debug, PartialEq, Eq, ValueEnum)]
enum BackendChoice {
    /// Pick apple-powermetrics on macOS; powercap RAPL, then perf RAPL,
    /// then nvidia-nvml, then synthetic on Linux (perf-first awaits live acceptance).
    Auto,
    /// Linux RAPL via the powercap sysfs interface (usually needs privilege).
    LinuxRapl,
    /// Linux perf RAPL, raw 2^-32 J counts (requires CAP_PERFMON).
    LinuxPerfRapl,
    /// NVIDIA GPU power, cumulative energy, and context telemetry via NVML (Linux).
    NvidiaNvml,
    /// Apple powermetrics CPU/GPU/ANE estimates (macOS, requires root).
    ApplePowermetrics,
    /// Deterministic synthetic laptop topology, no privilege required.
    Synthetic,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, ValueEnum)]
enum NvidiaChoice {
    /// Compose NVIDIA NVML sources alongside real Linux powermeters when available.
    Auto,
    /// Require NVIDIA NVML sources and fail startup when unavailable.
    On,
    /// Do not probe or compose NVIDIA NVML sources.
    Off,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, ValueEnum)]
enum OsTelemetryChoice {
    /// Include Linux OS telemetry when supported, otherwise continue without it.
    Auto,
    /// Require Linux OS telemetry and fail startup when no source is available.
    On,
    /// Expose only the selected power/energy backend.
    Off,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, ValueEnum)]
enum CgroupSwitchesChoice {
    /// Use perf filtered sched_switch with high-rate guard, falling back to zero-hook proc mode.
    Auto,
    /// Require perf filtered sched_switch (Linux CAP_PERFMON + tracefs).
    Perf,
    /// Zero-hook edge-only /proc/<tid>/status voluntary switches + /proc/stat ctxt.
    Proc,
    /// Disable per-capture cgroup telemetry.
    Off,
}

impl From<CgroupSwitchesChoice> for CgroupSwitchMode {
    fn from(choice: CgroupSwitchesChoice) -> Self {
        match choice {
            CgroupSwitchesChoice::Auto => CgroupSwitchMode::Auto,
            CgroupSwitchesChoice::Perf => CgroupSwitchMode::Perf,
            CgroupSwitchesChoice::Proc => CgroupSwitchMode::Proc,
            CgroupSwitchesChoice::Off => CgroupSwitchMode::Off,
        }
    }
}

#[derive(Debug, Parser)]
#[command(name = "wattch-powerd")]
#[command(about = "Wattch powermeter daemon: privileged acquisition behind a local socket")]
struct Args {
    /// Unix socket path to serve the Wattch protocol on.
    ///
    /// Defaults to the platform root runtime directory when running as root,
    /// then $XDG_RUNTIME_DIR/wattch, then a per-uid path under /tmp. Clients
    /// do not auto-discover /tmp. See docs/powerd.md.
    #[arg(long)]
    socket: Option<PathBuf>,

    #[arg(long, value_enum, default_value_t = BackendChoice::Auto)]
    backend: BackendChoice,

    /// Powercap sysfs root for the linux-rapl backend.
    #[arg(long, default_value = "/sys/class/powercap")]
    powercap_root: PathBuf,

    /// Linux PMU sysfs root for perf RAPL discovery.
    #[arg(long, default_value = "/sys/bus/event_source/devices")]
    perf_event_source_root: PathBuf,

    /// CPU information used to reject virtualized perf RAPL hosts.
    #[arg(long, default_value = "/proc/cpuinfo")]
    proc_cpuinfo: PathBuf,

    /// Native powermetrics collection interval in milliseconds. Client
    /// intervals may be faster, but only fresh Apple samples are emitted.
    #[arg(long, default_value_t = 1_000)]
    powermetrics_interval_ms: u64,

    /// Node identity recorded in source descriptors.
    #[arg(long, default_value = "local-node")]
    node_id: String,

    /// Seed for the synthetic backend.
    #[arg(long, default_value_t = 42)]
    seed: u64,

    /// Compose raw Linux scheduler/CPU-state/thermal/wakeup sources with the powermeter.
    #[arg(long, value_enum, default_value_t = OsTelemetryChoice::Auto)]
    os_telemetry: OsTelemetryChoice,

    /// Compose NVIDIA NVML GPU power/energy/context sources with the powermeter (Linux).
    #[arg(long, value_enum, default_value_t = NvidiaChoice::Auto)]
    nvidia: NvidiaChoice,

    /// Linux proc-stat path (overridable for containers and tests).
    #[arg(long, default_value = "/proc/stat")]
    proc_stat: PathBuf,

    /// Linux CPU sysfs root (overridable for containers and tests).
    #[arg(long, default_value = "/sys/devices/system/cpu")]
    cpu_sysfs_root: PathBuf,

    /// Linux thermal sysfs root (overridable for containers and tests).
    #[arg(long, default_value = "/sys/class/thermal")]
    thermal_sysfs_root: PathBuf,

    /// Linux sysfs root containing per-source wakeup event counters.
    #[arg(long, default_value = "/sys/class/wakeup")]
    wakeup_sources_root: PathBuf,

    /// Per-capture cgroup v2 voluntary-switch mode (ADR 0004).
    #[arg(long, value_enum, default_value_t = CgroupSwitchesChoice::Auto)]
    cgroup_switches: CgroupSwitchesChoice,

    /// Additional uid allowed to connect (repeatable). uid 0 and the
    /// daemon's own effective uid are always allowed.
    #[arg(long = "allow-uid", value_name = "UID")]
    allow_uid: Vec<u32>,

    /// Additional gid allowed to connect (repeatable). Matches the peer's
    /// EFFECTIVE gid only — supplementary group membership does not count;
    /// use the socket file's group permissions (or --allow-uid) for that.
    #[arg(long = "allow-gid", value_name = "GID")]
    allow_gid: Vec<u32>,
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();

    let args = Args::parse();
    validate_cli_combinations(&args)?;

    let linux_os_paths = LinuxOsPaths {
        proc_stat: args.proc_stat.clone(),
        proc_schedstat: PathBuf::from("/proc/schedstat"),
        cgroup_cpu_stat: PathBuf::from("/sys/fs/cgroup/cpu.stat"),
        cpu_root: args.cpu_sysfs_root.clone(),
        thermal_root: args.thermal_sysfs_root.clone(),
        wakeup_root: args.wakeup_sources_root.clone(),
    };
    let cgroup_telemetry = match args.cgroup_switches {
        CgroupSwitchesChoice::Off => None,
        mode => Some(CgroupTelemetryBackend::new(CgroupTelemetryConfig::new(
            args.node_id.clone(),
            mode.into(),
        ))),
    };
    let os_telemetry = match args.os_telemetry {
        OsTelemetryChoice::Off => None,
        OsTelemetryChoice::On => Some(
            LinuxOsBackend::new(linux_os_paths, &args.node_id)
                .context("required Linux OS telemetry unavailable")?,
        ),
        OsTelemetryChoice::Auto => match LinuxOsBackend::new(linux_os_paths, &args.node_id) {
            Ok(backend) => Some(backend),
            Err(error) => {
                tracing::info!(error = %error, "Linux OS telemetry unavailable; continuing");
                None
            }
        },
    };

    // Probe and validate the full source composition once. Each connection
    // then receives a clone of that prototype, so invalid descriptors fail
    // startup instead of panicking inside the server's infallible factory.
    let (backend, make_backend) = match args.backend {
        BackendChoice::LinuxRapl => {
            let probed = RaplBackend::new(&args.powercap_root, &args.node_id)
                .context("linux-rapl backend unavailable")?;
            let nvidia = resolve_nvidia_attachment(args.nvidia, &args.node_id, true)?;
            (
                BackendChoice::LinuxRapl,
                make_backend_factory(
                    probed,
                    nvidia,
                    os_telemetry.clone(),
                    cgroup_telemetry.clone(),
                )?,
            )
        }
        BackendChoice::LinuxPerfRapl => {
            let probed = PerfRaplBackend::new(&perf_paths(&args), &args.node_id).context(
                "linux-perf-rapl backend unavailable; needs Linux, CAP_PERFMON (or perf_event_paranoid < 1) and a kernel power PMU",
            )?;
            let nvidia = resolve_nvidia_attachment(args.nvidia, &args.node_id, true)?;
            (
                BackendChoice::LinuxPerfRapl,
                make_backend_factory(
                    probed,
                    nvidia,
                    os_telemetry.clone(),
                    cgroup_telemetry.clone(),
                )?,
            )
        }
        BackendChoice::NvidiaNvml => {
            let probed = NvidiaNvmlBackend::new(&args.node_id).context(
                "nvidia-nvml backend unavailable; needs Linux with NVIDIA drivers (libnvidia-ml.so.1) and a readable GPU power/energy source",
            )?;
            (
                BackendChoice::NvidiaNvml,
                make_backend_factory(probed, None, os_telemetry.clone(), cgroup_telemetry.clone())?,
            )
        }
        BackendChoice::Auto if !cfg!(target_os = "macos") => {
            select_linux_auto_backend(&args, os_telemetry.clone(), cgroup_telemetry.clone())?
        }
        BackendChoice::Auto | BackendChoice::ApplePowermetrics => {
            let nvidia = resolve_nvidia_attachment(args.nvidia, &args.node_id, false)?;
            let probed = PowermetricsBackend::new(&args.node_id, args.powermetrics_interval_ms)
                .context(
                    "apple-powermetrics backend unavailable; on macOS run wattch-powerd as root",
                )?;
            (
                BackendChoice::ApplePowermetrics,
                make_backend_factory(
                    probed,
                    nvidia,
                    os_telemetry.clone(),
                    cgroup_telemetry.clone(),
                )?,
            )
        }
        BackendChoice::Synthetic => {
            // Synthetic stays purely deterministic (`--nvidia on` is rejected in
            // `validate_cli_combinations` so fake and real `gpu/0/power` never collide).
            let probed = SyntheticBackend::new(&args.node_id, args.seed);
            (
                BackendChoice::Synthetic,
                make_backend_factory(probed, None, os_telemetry.clone(), cgroup_telemetry.clone())?,
            )
        }
    };

    // systemd socket activation: if systemd handed us a pre-bound socket
    // (LISTEN_FDS), serve on it. The listenfd crate owns the only unsafe
    // raw-fd conversion; this crate stays zero-unsafe.
    let activated = listenfd::ListenFd::from_env()
        .take_unix_listener(0)
        .context("systemd-activated fd 0 is not a Unix stream listener")?;

    let socket =
        match activated {
            Some(listener) => {
                if let Some(socket) = &args.socket {
                    anyhow::bail!(
                        "--socket {} conflicts with a systemd-activated socket \
                     (LISTEN_FDS is set); configure the path in the .socket \
                     unit or drop the flag",
                        socket.display()
                    );
                }
                tracing::info!("using systemd-activated socket");
                SocketSource::Activated(listener)
            }
            None => SocketSource::Bind(args.socket.clone().unwrap_or_else(|| {
                wattch_protocol::socket::default_bind_path("wattch-powerd.sock")
            })),
        };

    let handle = wattch_daemon::spawn(
        ServerConfig {
            socket,
            identity: DaemonIdentity {
                daemon_name: "wattch-powerd".to_string(),
                daemon_version: env!("CARGO_PKG_VERSION").to_string(),
                node_id: args.node_id.clone(),
            },
            peer_policy: PeerPolicy::with_grants(&args.allow_uid, &args.allow_gid),
            limits: Default::default(),
        },
        move || make_backend(),
    )
    .context("failed to start wattch-powerd")?;

    println!(
        "wattch-powerd ({:?}) serving on {} (ctrl-c to stop)",
        backend,
        handle.socket_path().display()
    );

    // `ServerHandle::shutdown` consumes `self` and unlinks the socket file;
    // `handle.wait()` alone never calls it, so Ctrl-C (or SIGTERM) would
    // leave a stale socket behind. Route the signal through a channel
    // instead of blocking on `wait()`, then shut down explicitly so the
    // socket is always removed on the way out.
    let (stop_tx, stop_rx) = std::sync::mpsc::channel();
    ctrlc::set_handler(move || {
        let _ = stop_tx.send(());
    })
    .context("failed to install signal handler")?;
    let _ = stop_rx.recv();
    handle.shutdown();
    Ok(())
}

fn validate_cli_combinations(args: &Args) -> Result<()> {
    if args.backend == BackendChoice::NvidiaNvml && args.nvidia == NvidiaChoice::Off {
        anyhow::bail!("--backend nvidia-nvml conflicts with --nvidia off");
    }
    if args.backend == BackendChoice::Synthetic && args.nvidia == NvidiaChoice::On {
        anyhow::bail!(
            "--backend synthetic conflicts with --nvidia on; synthetic already exposes a fake gpu/0/power source"
        );
    }
    Ok(())
}

fn perf_paths(args: &Args) -> PerfRaplPaths {
    PerfRaplPaths {
        event_source_root: args.perf_event_source_root.clone(),
        cpu_root: args.cpu_sysfs_root.clone(),
        powercap_root: args.powercap_root.clone(),
        proc_cpuinfo: args.proc_cpuinfo.clone(),
    }
}

fn resolve_nvidia_attachment(
    choice: NvidiaChoice,
    node_id: &str,
    allow_auto: bool,
) -> Result<Option<NvidiaNvmlBackend>> {
    resolve_nvidia_attachment_with(choice, node_id, allow_auto, NvidiaNvmlBackend::new)
}

fn resolve_nvidia_attachment_with(
    choice: NvidiaChoice,
    node_id: &str,
    allow_auto: bool,
    probe_nvml: impl FnOnce(&str) -> Result<NvidiaNvmlBackend, NvmlError>,
) -> Result<Option<NvidiaNvmlBackend>> {
    match choice {
        NvidiaChoice::Off => Ok(None),
        NvidiaChoice::On => Ok(Some(probe_nvml(node_id).context(
            "required NVIDIA NVML backend unavailable; needs Linux with NVIDIA drivers (libnvidia-ml.so.1) and a readable GPU power/energy source",
        )?)),
        NvidiaChoice::Auto if allow_auto => match probe_nvml(node_id) {
            Ok(backend) => Ok(Some(backend)),
            Err(error) => {
                tracing::info!(error = %error, "NVIDIA NVML unavailable; continuing");
                Ok(None)
            }
        },
        NvidiaChoice::Auto => Ok(None),
    }
}

fn select_linux_auto_backend(
    args: &Args,
    os_telemetry: Option<LinuxOsBackend>,
    cgroup_telemetry: Option<CgroupTelemetryBackend>,
) -> Result<(BackendChoice, BackendFactory)> {
    select_linux_auto_backend_with_probes(
        args,
        os_telemetry,
        cgroup_telemetry,
        PerfRaplBackend::new,
        NvidiaNvmlBackend::new,
    )
}

fn select_linux_auto_backend_with_probes(
    args: &Args,
    os_telemetry: Option<LinuxOsBackend>,
    cgroup_telemetry: Option<CgroupTelemetryBackend>,
    probe_perf: impl FnOnce(
        &PerfRaplPaths,
        &str,
    ) -> Result<PerfRaplBackend, wattch_powerd::perf_rapl::PerfRaplError>,
    probe_nvml: impl FnOnce(&str) -> Result<NvidiaNvmlBackend, NvmlError>,
) -> Result<(BackendChoice, BackendFactory)> {
    // Keep powercap first until the physical perf/powercap acceptance gate passes.
    let powercap = RaplBackend::new(&args.powercap_root, &args.node_id)
        .map_err(anyhow::Error::from)
        .and_then(|mut backend| {
            // Metadata is world-readable even when energy_uj is root-only.
            // Read every counter once before committing auto to this backend.
            let count = backend.sample().len();
            anyhow::ensure!(
                count == backend.descriptors().len(),
                "powercap counters are not all readable/representable"
            );
            Ok(backend)
        });
    match powercap {
        Ok(probed) => {
            let nvidia =
                resolve_nvidia_attachment_with(args.nvidia, &args.node_id, true, probe_nvml)?;
            return Ok((
                BackendChoice::LinuxRapl,
                make_backend_factory(probed, nvidia, os_telemetry, cgroup_telemetry)?,
            ));
        }
        Err(error) => tracing::info!(error=%error, "powercap RAPL unavailable; trying perf RAPL"),
    }
    match probe_perf(&perf_paths(args), &args.node_id) {
        Ok(probed) => {
            let nvidia =
                resolve_nvidia_attachment_with(args.nvidia, &args.node_id, true, probe_nvml)?;
            return Ok((
                BackendChoice::LinuxPerfRapl,
                make_backend_factory(probed, nvidia, os_telemetry, cgroup_telemetry)?,
            ));
        }
        Err(error) => {
            tracing::info!(error=%error, "perf RAPL unavailable; trying NVIDIA NVML");
        }
    }
    if let Some(probed) =
        resolve_nvidia_attachment_with(args.nvidia, &args.node_id, true, probe_nvml)?
    {
        return Ok((
            BackendChoice::NvidiaNvml,
            make_backend_factory(probed, None, os_telemetry, cgroup_telemetry)?,
        ));
    }
    Ok((
        BackendChoice::Synthetic,
        make_backend_factory(
            SyntheticBackend::new(&args.node_id, args.seed),
            None,
            os_telemetry,
            cgroup_telemetry,
        )?,
    ))
}

fn make_backend_factory<B>(
    powermeter: B,
    nvidia: Option<NvidiaNvmlBackend>,
    os_telemetry: Option<LinuxOsBackend>,
    cgroup_telemetry: Option<CgroupTelemetryBackend>,
) -> Result<BackendFactory>
where
    B: SampleBackend + Clone + Sync + 'static,
{
    if nvidia.is_none() && os_telemetry.is_none() && cgroup_telemetry.is_none() {
        return Ok(Box::new(move || Box::new(powermeter.clone())));
    }
    let mut children: Vec<Box<dyn CloneSampleBackend>> = vec![Box::new(powermeter)];
    if let Some(gpu) = nvidia {
        children.push(Box::new(gpu));
    }
    if let Some(os) = os_telemetry {
        children.push(Box::new(os));
    }
    if let Some(cg) = cgroup_telemetry {
        children.push(Box::new(cg));
    }
    let prototype = CompositeBackend::new(children)
        .context("powermeter and telemetry descriptors cannot be composed")?;
    Ok(Box::new(move || Box::new(prototype.clone())))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_perf_backend_and_discovery_paths() {
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--backend",
            "linux-perf-rapl",
            "--perf-event-source-root",
            "/fixture/pmu",
            "--proc-cpuinfo",
            "/fixture/cpuinfo",
        ])
        .unwrap();
        assert_eq!(args.backend, BackendChoice::LinuxPerfRapl);
        assert_eq!(args.perf_event_source_root, PathBuf::from("/fixture/pmu"));
        assert_eq!(args.proc_cpuinfo, PathBuf::from("/fixture/cpuinfo"));
    }

    #[test]
    fn auto_with_no_linux_meters_selects_synthetic() {
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            "/definitely/missing/powercap",
            "--perf-event-source-root",
            "/definitely/missing/pmu",
            "--nvidia",
            "off",
        ])
        .unwrap();
        let (choice, factory) = select_linux_auto_backend(&args, None, None).unwrap();
        assert_eq!(choice, BackendChoice::Synthetic);
        assert!(factory()
            .descriptors()
            .iter()
            .all(|s| s.backend == "synthetic"));
    }

    #[test]
    fn auto_keeps_powercap_first_until_live_perf_acceptance() {
        let root =
            std::env::temp_dir().join(format!("wattch-auto-powercap-{}", std::process::id()));
        let zone = root.join("intel-rapl:0");
        std::fs::create_dir_all(&zone).unwrap();
        std::fs::write(zone.join("name"), "package-0").unwrap();
        std::fs::write(zone.join("energy_uj"), "1000000").unwrap();
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            root.to_str().unwrap(),
            "--perf-event-source-root",
            "/definitely/missing/pmu",
            "--nvidia",
            "off",
        ])
        .unwrap();
        let (choice, factory) = select_linux_auto_backend(&args, None, None).unwrap();
        assert_eq!(choice, BackendChoice::LinuxRapl);
        assert_eq!(factory().descriptors()[0].backend, "linux-rapl");
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn auto_skips_unreadable_powercap_for_usable_perf() {
        use wattch_powerd::perf_rapl::{CounterOpener, CounterSpec, PerfCounter};
        struct Counter;
        impl PerfCounter for Counter {
            fn read(&mut self) -> std::io::Result<u64> {
                Ok(65536)
            }
        }
        struct Opener;
        impl CounterOpener for Opener {
            fn open(&mut self, _: &CounterSpec) -> std::io::Result<Box<dyn PerfCounter>> {
                Ok(Box::new(Counter))
            }
        }
        let root =
            std::env::temp_dir().join(format!("wattch-auto-unreadable-{}", std::process::id()));
        let zone = root.join("powercap/intel-rapl:0");
        std::fs::create_dir_all(zone.join("energy_uj")).unwrap();
        // A directory exists at energy_uj, so metadata discovery succeeds but
        // the actual counter read fails on every OS, including tests run as root.
        std::fs::write(zone.join("name"), "package-0").unwrap();
        let pmu = root.join("pmu/power");
        std::fs::create_dir_all(pmu.join("events")).unwrap();
        for (file, text) in [
            ("type", "23"),
            ("cpumask", "0"),
            ("events/energy-pkg", "event=0x02"),
            ("events/energy-pkg.scale", "2.3283064365386962890625e-10"),
            ("events/energy-pkg.unit", "Joules"),
        ] {
            std::fs::write(pmu.join(file), text).unwrap();
        }
        std::fs::create_dir_all(root.join("cpu/cpu0/topology")).unwrap();
        std::fs::write(root.join("cpu/cpu0/topology/physical_package_id"), "0").unwrap();
        std::fs::write(root.join("cpuinfo"), "flags : sse").unwrap();
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            root.join("powercap").to_str().unwrap(),
            "--perf-event-source-root",
            root.join("pmu").to_str().unwrap(),
            "--cpu-sysfs-root",
            root.join("cpu").to_str().unwrap(),
            "--proc-cpuinfo",
            root.join("cpuinfo").to_str().unwrap(),
        ])
        .unwrap();
        let (choice, factory) = select_linux_auto_backend_with_probes(
            &args,
            None,
            None,
            |paths, node| PerfRaplBackend::with_opener(paths, node, &mut Opener),
            |_| Err(NvmlError::Unavailable("stubbed".to_string())),
        )
        .unwrap();
        assert_eq!(choice, BackendChoice::LinuxPerfRapl);
        let mut backend = factory();
        assert_eq!(backend.descriptors()[0].backend, "linux-perf-rapl");
        assert_eq!(
            backend.sample(),
            vec![(1, wattch_core::RawValue::I64(65536))]
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    fn fake_nvidia_backend(node_id: &str) -> Result<NvidiaNvmlBackend, NvmlError> {
        use wattch_powerd::nvidia_nvml::{
            GpuDeviceInfo, GpuMemoryInfo, GpuUtilization, NvmlDeviceHandle, NvmlProvider,
            NvmlReadError,
        };
        struct StubGpu(GpuDeviceInfo);
        impl NvmlDeviceHandle for StubGpu {
            fn info(&self) -> &GpuDeviceInfo {
                &self.0
            }
            fn total_energy_mj(&mut self) -> Result<u64, NvmlReadError> {
                Ok(500_000)
            }
            fn power_usage_mw(&mut self) -> Result<u32, NvmlReadError> {
                Ok(120_000)
            }
            fn sm_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
                Ok(2_400)
            }
            fn mem_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
                Ok(10_500)
            }
            fn temperature_c(&mut self) -> Result<u32, NvmlReadError> {
                Ok(58)
            }
            fn utilization_rates(&mut self) -> Result<GpuUtilization, NvmlReadError> {
                Ok(GpuUtilization {
                    gpu_percent: 65,
                    memory_percent: 40,
                })
            }
            fn memory_info(&mut self) -> Result<GpuMemoryInfo, NvmlReadError> {
                Ok(GpuMemoryInfo {
                    used_bytes: 4_000_000_000,
                    total_bytes: 12_000_000_000,
                })
            }
        }
        struct StubProvider;
        impl NvmlProvider for StubProvider {
            fn discover(&mut self) -> Result<Vec<Box<dyn NvmlDeviceHandle>>, NvmlError> {
                Ok(vec![Box::new(StubGpu(GpuDeviceInfo {
                    index: 0,
                    uuid: "GPU-stub-0".to_string(),
                    name: "NVIDIA GeForce RTX 4070".to_string(),
                    pci_bus_id: "0000:01:00.0".to_string(),
                    driver_version: "560.35.03".to_string(),
                }))])
            }
        }
        NvidiaNvmlBackend::with_provider(node_id, &mut StubProvider)
    }

    #[test]
    fn parses_nvidia_backend_and_flag() {
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--backend",
            "nvidia-nvml",
            "--nvidia",
            "on",
        ])
        .unwrap();
        assert_eq!(args.backend, BackendChoice::NvidiaNvml);
        assert_eq!(args.nvidia, NvidiaChoice::On);
    }

    #[test]
    fn auto_composes_powercap_and_nvidia_when_both_available() {
        let root = std::env::temp_dir().join(format!(
            "wattch-auto-powercap-nvidia-{}",
            std::process::id()
        ));
        let zone = root.join("intel-rapl:0");
        std::fs::create_dir_all(&zone).unwrap();
        std::fs::write(zone.join("name"), "package-0").unwrap();
        std::fs::write(zone.join("energy_uj"), "1000000").unwrap();
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            root.to_str().unwrap(),
            "--perf-event-source-root",
            "/definitely/missing/pmu",
        ])
        .unwrap();
        let (choice, factory) = select_linux_auto_backend_with_probes(
            &args,
            None,
            None,
            |_, _| {
                Err(wattch_powerd::perf_rapl::PerfRaplError::NoPowerPmu(
                    "/missing".into(),
                ))
            },
            fake_nvidia_backend,
        )
        .unwrap();
        assert_eq!(choice, BackendChoice::LinuxRapl);
        let backend = factory();
        let backends: std::collections::BTreeSet<&str> = backend
            .descriptors()
            .iter()
            .map(|d| d.backend.as_str())
            .collect();
        assert!(backends.contains("linux-rapl"));
        assert!(backends.contains("nvidia-nvml"));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn auto_falls_back_to_nvidia_nvml_before_synthetic() {
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            "/definitely/missing/powercap",
            "--perf-event-source-root",
            "/definitely/missing/pmu",
        ])
        .unwrap();
        let (choice, factory) = select_linux_auto_backend_with_probes(
            &args,
            None,
            None,
            |_, _| {
                Err(wattch_powerd::perf_rapl::PerfRaplError::NoPowerPmu(
                    "/missing".into(),
                ))
            },
            fake_nvidia_backend,
        )
        .unwrap();
        assert_eq!(choice, BackendChoice::NvidiaNvml);
        assert!(factory()
            .descriptors()
            .iter()
            .all(|d| d.backend == "nvidia-nvml"));
    }

    #[test]
    fn auto_with_nvidia_on_fails_when_nvidia_unavailable() {
        let args = Args::try_parse_from([
            "wattch-powerd",
            "--powercap-root",
            "/definitely/missing/powercap",
            "--perf-event-source-root",
            "/definitely/missing/pmu",
            "--nvidia",
            "on",
        ])
        .unwrap();
        let res = select_linux_auto_backend_with_probes(
            &args,
            None,
            None,
            |_, _| {
                Err(wattch_powerd::perf_rapl::PerfRaplError::NoPowerPmu(
                    "/missing".into(),
                ))
            },
            |_| Err(NvmlError::Unavailable("missing driver".to_string())),
        );
        assert!(res.is_err());
    }

    #[test]
    fn synthetic_keeps_auto_nvidia_disabled_to_stay_deterministic() {
        let attached =
            resolve_nvidia_attachment_with(NvidiaChoice::Auto, "n", false, fake_nvidia_backend)
                .unwrap();
        assert!(attached.is_none());
    }

    #[test]
    fn rejects_conflicting_nvidia_cli_combinations() {
        let nvml_off = Args::try_parse_from([
            "wattch-powerd",
            "--backend",
            "nvidia-nvml",
            "--nvidia",
            "off",
        ])
        .unwrap();
        assert!(validate_cli_combinations(&nvml_off).is_err());

        let synthetic_on =
            Args::try_parse_from(["wattch-powerd", "--backend", "synthetic", "--nvidia", "on"])
                .unwrap();
        assert!(validate_cli_combinations(&synthetic_on).is_err());

        let synthetic_auto =
            Args::try_parse_from(["wattch-powerd", "--backend", "synthetic"]).unwrap();
        assert!(validate_cli_combinations(&synthetic_auto).is_ok());
    }

    #[cfg(not(target_os = "linux"))]
    #[test]
    fn explicit_perf_backend_is_unavailable_off_linux() {
        assert!(PerfRaplBackend::new(&PerfRaplPaths::default(), "n").is_err());
    }
}
