//! Per-capture raw cgroup v2 telemetry backend (ADR 0004).
//!
//! Exposes raw cumulative counters for one target cgroup requested via
//! `StartCapture.cgroup_path`:
//! - `cgroup/cpu/usage_ns`: exact clock-measured `usage_usec * 1000` from
//!   `<cgroup_path>/cpu.stat` (`sum_exec_runtime`, hierarchical, includes exited tasks).
//! - `cgroup/scheduler/voluntary_switches` and `system/scheduler/voluntary_switches`:
//!   dual-mode (`auto` | `perf` | `proc` | `off`):
//!   - `perf` (Linux): `perf_event_open` on `sched:sched_switch` with kernel
//!     filter `prev_state & 255` (`PERF_FLAG_PID_CGROUP` + system-wide),
//!     guarded by a high-switch-rate ceiling (`DEFAULT_SWITCH_RATE_CEILING_HZ`)
//!     that closes perf fds and flags `cgroup/scheduler/high_switch_rate = 1`
//!     if system switch rate exceeds the threshold (protecting against Exp 15's
//!     high-rate instrumentation tax).
//!   - `proc`: zero-hook edge-only summation of `voluntary_ctxt_switches` across
//!     `/proc/<tid>/status` for threads in `<cgroup_path>/cgroup.threads` paired
//!     with `/proc/stat` `ctxt`.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;
#[cfg(target_os = "linux")]
use tracing::{info, warn};
use wattch_core::{
    EvidenceClass, RawValue, SamplingMode, SourceDescriptor, SourceKind, Temporality, Unit,
};
use wattch_daemon::SampleBackend;

/// Total system context-switch rate ceiling (`ctxt/s` from `/proc/stat`, falling
/// back to filtered voluntary switches only when `/proc/stat` is unavailable).
/// Kernel `sched_switch` tracepoint cost scales with *total* switches, so the
/// ceiling guards total switches rather than only filtered voluntary switches.
pub const DEFAULT_SWITCH_RATE_CEILING_HZ: f64 = 100_000.0;

const SRC_CGROUP_CPU_NS: u32 = 1;
const SRC_CGROUP_VOL_SWITCHES: u32 = 2;
const SRC_SYSTEM_VOL_SWITCHES: u32 = 3;
const SRC_HIGH_SWITCH_RATE: u32 = 4;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CgroupSwitchMode {
    Auto,
    Perf,
    Proc,
    Off,
}

#[derive(Clone, Debug)]
pub struct CgroupTelemetryConfig {
    pub node_id: String,
    pub cgroup_root: PathBuf,
    pub proc_root: PathBuf,
    pub switch_mode: CgroupSwitchMode,
    pub switch_rate_ceiling_hz: f64,
}

impl CgroupTelemetryConfig {
    pub fn new(node_id: impl Into<String>, switch_mode: CgroupSwitchMode) -> Self {
        Self {
            node_id: node_id.into(),
            cgroup_root: PathBuf::from("/sys/fs/cgroup"),
            proc_root: PathBuf::from("/proc"),
            switch_mode,
            switch_rate_ceiling_hz: DEFAULT_SWITCH_RATE_CEILING_HZ,
        }
    }
}

enum ActiveSwitchBackend {
    Off,
    Proc,
    #[cfg(target_os = "linux")]
    Perf(linux_perf::PerfSwitchPair),
    /// Perf tracepoint was disabled after exceeding the switch-rate ceiling.
    /// Stops emitting `perf_filtered` switch counters rather than mixing `/proc`
    /// total-switch counters under the same advertised source IDs.
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    Tripped,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SwitchRateSource {
    ProcStatCtxt,
    PerfVoluntary,
}

#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
#[derive(Clone, Copy, Debug)]
struct SwitchRateTracker {
    last: Option<(SwitchRateSource, Instant, u64)>,
}

#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
impl SwitchRateTracker {
    fn new() -> Self {
        Self { last: None }
    }

    /// Evaluate whether `current_switches` from `source` exceeds `ceiling_hz`
    /// relative to the retained same-source anchor (`dt > 0.05 s`). Retains the
    /// prior anchor while `dt <= 0.05 s` so sub-50ms bursts cannot reset the window.
    fn check_and_update(
        &mut self,
        source: SwitchRateSource,
        now: Instant,
        current_switches: u64,
        ceiling_hz: f64,
    ) -> Option<f64> {
        let prev = self
            .last
            .filter(|(src, _, _)| *src == source)
            .map(|(_, t, sw)| (t, sw));
        let tripped = exceeds_switch_rate_ceiling(prev, now, current_switches, ceiling_hz);
        if prev.map_or(true, |(t, _)| {
            now.saturating_duration_since(t).as_secs_f64() > 0.05
        }) {
            self.last = Some((source, now, current_switches));
        }
        tripped
    }
}

struct ActiveCgroup {
    path: PathBuf,
    descriptors: Vec<SourceDescriptor>,
    switch_backend: ActiveSwitchBackend,
    #[cfg(target_os = "linux")]
    rate_tracker: SwitchRateTracker,
    high_switch_rate: bool,
}

/// Dynamic per-capture cgroup raw collector; static `descriptors()` is empty so
/// captures without `cgroup_path` incur zero overhead and zero wire change.
pub struct CgroupTelemetryBackend {
    config: CgroupTelemetryConfig,
    active: Option<ActiveCgroup>,
}

impl Clone for CgroupTelemetryBackend {
    fn clone(&self) -> Self {
        Self {
            config: self.config.clone(),
            active: None,
        }
    }
}

impl CgroupTelemetryBackend {
    pub fn new(config: CgroupTelemetryConfig) -> Self {
        Self {
            config,
            active: None,
        }
    }

    fn build_descriptor(
        &self,
        local_source_id: u32,
        path: &str,
        kind: SourceKind,
        unit: Unit,
        temporality: Temporality,
        mut labels: BTreeMap<String, String>,
    ) -> SourceDescriptor {
        labels
            .entry("scope".to_string())
            .or_insert_with(|| "cgroup".to_string());
        SourceDescriptor {
            local_source_id,
            source_uid: format!("linux-cgroup://{}/{path}", self.config.node_id),
            node_id: self.config.node_id.clone(),
            backend: "linux-cgroup".to_string(),
            kind,
            unit,
            temporality,
            evidence_class: EvidenceClass::OsTelemetry,
            source_path: path.to_string(),
            parent_source_uid: None,
            clock_domain: "monotonic".to_string(),
            sampling_mode: SamplingMode::Polled,
            nominal_period_ns: None,
            max_value: None,
            resolution: Some(1.0),
            labels,
        }
    }
}

impl SampleBackend for CgroupTelemetryBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &[]
    }

    fn configure_cgroup(
        &mut self,
        cgroup_path: Option<&str>,
    ) -> Result<Vec<SourceDescriptor>, String> {
        self.active = None;
        let Some(raw_path) = cgroup_path else {
            return Ok(Vec::new());
        };

        let canonical_root = fs::canonicalize(&self.config.cgroup_root)
            .unwrap_or_else(|_| self.config.cgroup_root.clone());
        let canonical_target = fs::canonicalize(raw_path)
            .map_err(|e| format!("cgroup_path '{raw_path}' cannot be resolved: {e}"))?;
        if !canonical_target.starts_with(&canonical_root) {
            return Err(format!(
                "cgroup_path '{raw_path}' must reside under '{}'",
                canonical_root.display()
            ));
        }
        if !canonical_target.is_dir() {
            return Err(format!("cgroup_path '{raw_path}' is not a directory"));
        }
        let cpu_stat_path = canonical_target.join("cpu.stat");
        if !cpu_stat_path.is_file() {
            return Err(format!(
                "cgroup_path '{raw_path}' does not expose cpu.stat (cgroup v2 required)"
            ));
        }

        let (switch_backend, switch_mode_label) = match self.config.switch_mode {
            CgroupSwitchMode::Off => (ActiveSwitchBackend::Off, "off"),
            CgroupSwitchMode::Proc => (ActiveSwitchBackend::Proc, "proc"),
            CgroupSwitchMode::Perf => {
                #[cfg(target_os = "linux")]
                {
                    let pair = linux_perf::PerfSwitchPair::open(&canonical_target)
                        .map_err(|e| format!("perf sched_switch open failed: {e}"))?;
                    (ActiveSwitchBackend::Perf(pair), "perf_filtered")
                }
                #[cfg(not(target_os = "linux"))]
                {
                    return Err("perf cgroup switches require Linux".to_string());
                }
            }
            CgroupSwitchMode::Auto => {
                #[cfg(target_os = "linux")]
                {
                    match linux_perf::PerfSwitchPair::open(&canonical_target) {
                        Ok(pair) => (ActiveSwitchBackend::Perf(pair), "perf_filtered"),
                        Err(err) => {
                            info!(
                                error = %err,
                                "perf sched_switch unavailable; falling back to zero-hook proc mode"
                            );
                            (ActiveSwitchBackend::Proc, "proc")
                        }
                    }
                }
                #[cfg(not(target_os = "linux"))]
                {
                    (ActiveSwitchBackend::Proc, "proc")
                }
            }
        };

        let mut base_labels = BTreeMap::new();
        base_labels.insert(
            "cgroup_path".to_string(),
            canonical_target.to_string_lossy().to_string(),
        );
        base_labels.insert("switch_mode".to_string(), switch_mode_label.to_string());

        let mut cpu_labels = base_labels.clone();
        cpu_labels.insert("native_unit".to_string(), "microsecond".to_string());
        cpu_labels.insert("conversion".to_string(), "us_to_ns".to_string());

        let mut descriptors = vec![self.build_descriptor(
            SRC_CGROUP_CPU_NS,
            "cgroup/cpu/usage_ns",
            SourceKind::Other,
            Unit::Nanosecond,
            Temporality::Cumulative,
            cpu_labels,
        )];

        if !matches!(switch_backend, ActiveSwitchBackend::Off) {
            descriptors.push(self.build_descriptor(
                SRC_CGROUP_VOL_SWITCHES,
                "cgroup/scheduler/voluntary_switches",
                SourceKind::ContextSwitchCounter,
                Unit::Counter,
                Temporality::Cumulative,
                base_labels.clone(),
            ));
            let mut sys_labels = base_labels.clone();
            sys_labels.insert("scope".to_string(), "system".to_string());
            descriptors.push(self.build_descriptor(
                SRC_SYSTEM_VOL_SWITCHES,
                "system/scheduler/voluntary_switches",
                SourceKind::ContextSwitchCounter,
                Unit::Counter,
                Temporality::Cumulative,
                sys_labels,
            ));
            descriptors.push(self.build_descriptor(
                SRC_HIGH_SWITCH_RATE,
                "cgroup/scheduler/high_switch_rate",
                SourceKind::Other,
                Unit::Counter,
                Temporality::Gauge,
                base_labels,
            ));
        }

        let out = descriptors.clone();
        self.active = Some(ActiveCgroup {
            path: canonical_target,
            descriptors,
            switch_backend,
            #[cfg(target_os = "linux")]
            rate_tracker: SwitchRateTracker::new(),
            high_switch_rate: false,
        });
        Ok(out)
    }

    fn end_capture(&mut self) {
        self.active = None;
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        let Some(active) = self.active.as_mut() else {
            return Vec::new();
        };
        let mut out = Vec::with_capacity(active.descriptors.len());

        if let Some(usage_usec) = read_cgroup_usage_usec(&active.path.join("cpu.stat")) {
            if let Some(ns) = usage_usec
                .checked_mul(1_000)
                .and_then(|v| i64::try_from(v).ok())
            {
                out.push((SRC_CGROUP_CPU_NS, RawValue::I64(ns)));
            }
        }

        #[cfg(target_os = "linux")]
        let now = Instant::now();
        #[cfg_attr(not(target_os = "linux"), allow(unused_mut))]
        let mut tripped_ceiling = false;
        let switch_pair: Option<(u64, u64)> = match &mut active.switch_backend {
            ActiveSwitchBackend::Off | ActiveSwitchBackend::Tripped => None,
            ActiveSwitchBackend::Proc => {
                let cg_sw =
                    read_proc_cgroup_voluntary_switches(&active.path, &self.config.proc_root);
                let sys_sw = read_proc_stat_ctxt(&self.config.proc_root.join("stat"));
                match (cg_sw, sys_sw) {
                    (Some(c), Some(s)) => Some((c, s)),
                    _ => None,
                }
            }
            #[cfg(target_os = "linux")]
            ActiveSwitchBackend::Perf(perf) => {
                // Check total `/proc/stat` context-switch rate BEFORE reading perf fds:
                // kernel `sched_switch` tracepoint overhead scales with total switches
                // (including preemptions and short-lived threads), not only voluntary
                // filtered switches (~0.47x on ping-pong). Both the total-ctxt and
                // voluntary-fallback paths return `None` symmetrically on the trip batch
                // while latching `high_switch_rate = 1` and closing perf fds immediately.
                if let Some(sys_total) = read_proc_stat_ctxt(&self.config.proc_root.join("stat")) {
                    if let Some(rate) = active.rate_tracker.check_and_update(
                        SwitchRateSource::ProcStatCtxt,
                        now,
                        sys_total,
                        self.config.switch_rate_ceiling_hz,
                    ) {
                        tripped_ceiling = true;
                        warn!(
                            rate_hz = rate,
                            ceiling_hz = self.config.switch_rate_ceiling_hz,
                            counter = "proc_stat_ctxt",
                            "system total switch rate exceeded ceiling; disabling perf sched_switch tracepoint to protect observer tax"
                        );
                    }
                    if tripped_ceiling {
                        None
                    } else {
                        perf.read()
                    }
                } else {
                    let vals = perf.read();
                    if let Some((_, sys_sw)) = vals {
                        if let Some(rate) = active.rate_tracker.check_and_update(
                            SwitchRateSource::PerfVoluntary,
                            now,
                            sys_sw,
                            self.config.switch_rate_ceiling_hz,
                        ) {
                            tripped_ceiling = true;
                            warn!(
                                rate_hz = rate,
                                ceiling_hz = self.config.switch_rate_ceiling_hz,
                                counter = "perf_voluntary",
                                "system switch rate exceeded ceiling; disabling perf sched_switch tracepoint to protect observer tax"
                            );
                        }
                    }
                    if tripped_ceiling {
                        None
                    } else {
                        vals
                    }
                }
            }
        };

        if tripped_ceiling {
            active.high_switch_rate = true;
            // Drop perf fds immediately to prevent Exp 15 high-rate overhead on subsequent reads,
            // and stop emitting switch counters under the `perf_filtered` descriptor IDs so raw
            // consumers never see mixed `/proc` total-switch deltas under unchanged metadata.
            active.switch_backend = ActiveSwitchBackend::Tripped;
        }

        if let Some((cg_sw, sys_sw)) = switch_pair {
            if let Ok(v) = i64::try_from(cg_sw) {
                out.push((SRC_CGROUP_VOL_SWITCHES, RawValue::I64(v)));
            }
            if let Ok(v) = i64::try_from(sys_sw) {
                out.push((SRC_SYSTEM_VOL_SWITCHES, RawValue::I64(v)));
            }
        }
        if !matches!(active.switch_backend, ActiveSwitchBackend::Off) {
            out.push((
                SRC_HIGH_SWITCH_RATE,
                RawValue::I64(if active.high_switch_rate { 1 } else { 0 }),
            ));
        }

        out
    }
}

pub fn read_cgroup_usage_usec(cpu_stat_path: &Path) -> Option<u64> {
    let raw = fs::read_to_string(cpu_stat_path).ok()?;
    for line in raw.lines() {
        let mut parts = line.split_whitespace();
        if parts.next() == Some("usage_usec") {
            return parts.next()?.parse::<u64>().ok();
        }
    }
    None
}

pub fn read_proc_cgroup_voluntary_switches(cgroup_dir: &Path, proc_root: &Path) -> Option<u64> {
    let threads_raw = fs::read_to_string(cgroup_dir.join("cgroup.threads"))
        .or_else(|_| fs::read_to_string(cgroup_dir.join("cgroup.procs")))
        .ok()?;
    let mut total: u64 = 0;
    for line in threads_raw.lines() {
        let tid = line.trim();
        if tid.is_empty() || !tid.chars().all(|c| c.is_ascii_digit()) {
            continue;
        }
        let status_path = proc_root.join(tid).join("status");
        if let Ok(status) = fs::read_to_string(status_path) {
            for sline in status.lines() {
                if let Some(rest) = sline.strip_prefix("voluntary_ctxt_switches:") {
                    if let Ok(v) = rest.trim().parse::<u64>() {
                        total = total.saturating_add(v);
                    }
                    break;
                }
            }
        }
    }
    Some(total)
}

pub fn exceeds_switch_rate_ceiling(
    prev: Option<(Instant, u64)>,
    now: Instant,
    current_switches: u64,
    ceiling_hz: f64,
) -> Option<f64> {
    let (prev_t, prev_sw) = prev?;
    let dt = now.saturating_duration_since(prev_t).as_secs_f64();
    if dt <= 0.05 || current_switches < prev_sw {
        return None;
    }
    let rate = (current_switches - prev_sw) as f64 / dt;
    if rate > ceiling_hz {
        Some(rate)
    } else {
        None
    }
}

pub fn read_proc_stat_ctxt(proc_stat: &Path) -> Option<u64> {
    let raw = fs::read_to_string(proc_stat).ok()?;
    for line in raw.lines() {
        let mut parts = line.split_whitespace();
        if parts.next() == Some("ctxt") {
            return parts.next()?.parse::<u64>().ok();
        }
    }
    None
}

#[cfg(target_os = "linux")]
mod linux_perf {
    use std::ffi::CString;
    use std::fs::{self, File};
    use std::os::unix::io::{AsRawFd, RawFd};
    use std::path::Path;

    const PERF_TYPE_TRACEPOINT: u32 = 2;
    const PERF_FLAG_PID_CGROUP: libc::c_ulong = 1 << 2;
    const PERF_FLAG_FD_CLOEXEC: libc::c_ulong = 1 << 3;
    // `libc::Ioctl` is c_ulong on glibc and c_int on musl; both values fit either.
    const PERF_EVENT_IOC_ENABLE: libc::Ioctl = 0x2400;
    // _IOW('$', 6, char *) on x86_64/arm64 Linux = 0x40082406
    const PERF_EVENT_IOC_SET_FILTER: libc::Ioctl = 0x4008_2406;

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct PerfEventAttr {
        type_: u32,
        size: u32,
        config: u64,
        sample_period: u64,
        sample_type: u64,
        read_format: u64,
        flags: u64,
        wakeup_events: u32,
        bp_type: u32,
        config1: u64,
        config2: u64,
        branch_sample_type: u64,
        sample_regs_user: u64,
        sample_stack_user: u32,
        clockid: i32,
        sample_regs_intr: u64,
        aux_watermark: u32,
        sample_max_stack: u16,
        __reserved_2: u16,
        aux_sample_size: u32,
        __reserved_3: u32,
        sig_data: u64,
        config3: u64,
    }

    impl PerfEventAttr {
        fn tracepoint(id: u64) -> Self {
            Self {
                type_: PERF_TYPE_TRACEPOINT,
                size: std::mem::size_of::<Self>() as u32,
                config: id,
                sample_period: 0,
                sample_type: 0,
                read_format: 0,
                flags: 1, // disabled = 1
                wakeup_events: 0,
                bp_type: 0,
                config1: 0,
                config2: 0,
                branch_sample_type: 0,
                sample_regs_user: 0,
                sample_stack_user: 0,
                clockid: 0,
                sample_regs_intr: 0,
                aux_watermark: 0,
                sample_max_stack: 0,
                __reserved_2: 0,
                aux_sample_size: 0,
                __reserved_3: 0,
                sig_data: 0,
                config3: 0,
            }
        }
    }

    pub struct PerfSwitchPair {
        _cg_dir: File,
        cg_fds: Vec<RawFd>,
        sys_fds: Vec<RawFd>,
    }

    impl Drop for PerfSwitchPair {
        fn drop(&mut self) {
            for fd in self.cg_fds.iter().chain(self.sys_fds.iter()) {
                unsafe {
                    libc::close(*fd);
                }
            }
        }
    }

    fn read_sched_switch_id() -> Result<u64, String> {
        for p in [
            "/sys/kernel/tracing/events/sched/sched_switch/id",
            "/sys/kernel/debug/tracing/events/sched/sched_switch/id",
        ] {
            if let Ok(raw) = fs::read_to_string(p) {
                if let Ok(id) = raw.trim().parse::<u64>() {
                    return Ok(id);
                }
            }
        }
        Err("cannot read sched:sched_switch tracepoint id from tracefs".to_string())
    }

    fn online_cpus() -> Result<Vec<i32>, String> {
        let raw = fs::read_to_string("/sys/devices/system/cpu/online")
            .map_err(|e| format!("cannot read online CPUs: {e}"))?;
        let mut cpus = Vec::new();
        for part in raw.trim().split(',') {
            if let Some((a, b)) = part.split_once('-') {
                let start: i32 = a.parse().map_err(|_| "bad cpu range".to_string())?;
                let end: i32 = b.parse().map_err(|_| "bad cpu range".to_string())?;
                for c in start..=end {
                    cpus.push(c);
                }
            } else if !part.is_empty() {
                cpus.push(part.parse().map_err(|_| "bad cpu id".to_string())?);
            }
        }
        if cpus.is_empty() {
            return Err("no online CPUs found".to_string());
        }
        Ok(cpus)
    }

    fn open_one(
        attr: &PerfEventAttr,
        pid: i32,
        cpu: i32,
        flags: libc::c_ulong,
        filter: &CString,
    ) -> Result<RawFd, String> {
        let fd = unsafe {
            libc::syscall(
                libc::SYS_perf_event_open,
                attr as *const PerfEventAttr,
                pid as libc::pid_t,
                cpu as libc::c_int,
                -1 as libc::c_int,
                flags,
            )
        };
        if fd < 0 {
            return Err(format!(
                "perf_event_open(pid={pid}, cpu={cpu}) failed: {}",
                std::io::Error::last_os_error()
            ));
        }
        let fd = fd as RawFd;
        let rc = unsafe { libc::ioctl(fd, PERF_EVENT_IOC_SET_FILTER, filter.as_ptr()) };
        if rc < 0 {
            let err = std::io::Error::last_os_error();
            unsafe { libc::close(fd) };
            return Err(format!("PERF_EVENT_IOC_SET_FILTER failed: {err}"));
        }
        // Freshly opened `disabled = 1` tracepoint fds start at 0, so a separate
        // `PERF_EVENT_IOC_RESET` ioctl is redundant and would fire 32 extra cross-CPU IPIs.
        unsafe {
            libc::ioctl(fd, PERF_EVENT_IOC_ENABLE, 0);
        }
        Ok(fd)
    }

    impl PerfSwitchPair {
        pub fn open(cgroup_dir: &Path) -> Result<Self, String> {
            let id = read_sched_switch_id()?;
            let cpus = online_cpus()?;
            let cg_file =
                File::open(cgroup_dir).map_err(|e| format!("open cgroup dir failed: {e}"))?;
            let filter = CString::new("prev_state & 255").unwrap();
            let attr = PerfEventAttr::tracepoint(id);

            let mut pair = Self {
                _cg_dir: cg_file,
                cg_fds: Vec::with_capacity(cpus.len()),
                sys_fds: Vec::with_capacity(cpus.len()),
            };
            let cg_fd = pair._cg_dir.as_raw_fd();
            for cpu in cpus {
                let cfd = open_one(
                    &attr,
                    cg_fd,
                    cpu,
                    PERF_FLAG_PID_CGROUP | PERF_FLAG_FD_CLOEXEC,
                    &filter,
                )?;
                pair.cg_fds.push(cfd);
                let sfd = open_one(&attr, -1, cpu, PERF_FLAG_FD_CLOEXEC, &filter)?;
                pair.sys_fds.push(sfd);
            }
            Ok(pair)
        }

        fn sum_fds(fds: &[RawFd]) -> Option<u64> {
            let mut sum: u64 = 0;
            for &fd in fds {
                let mut val: u64 = 0;
                let n = unsafe {
                    libc::read(
                        fd,
                        (&mut val as *mut u64).cast::<libc::c_void>(),
                        std::mem::size_of::<u64>(),
                    )
                };
                if n != std::mem::size_of::<u64>() as isize {
                    return None;
                }
                sum = sum.saturating_add(val);
            }
            Some(sum)
        }

        pub fn read(&self) -> Option<(u64, u64)> {
            Some((Self::sum_fds(&self.cg_fds)?, Self::sum_fds(&self.sys_fds)?))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_tmp(name: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("wattch-cg-test-{name}-{nanos}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn proc_mode_reads_cpu_stat_and_voluntary_switches() {
        let root = unique_tmp("proc");
        let cg_root = root.join("cgroup");
        let target_cg = cg_root.join("wattch-job");
        let proc_root = root.join("proc");
        fs::create_dir_all(&target_cg).unwrap();
        fs::create_dir_all(proc_root.join("101")).unwrap();
        fs::create_dir_all(proc_root.join("102")).unwrap();

        fs::write(
            target_cg.join("cpu.stat"),
            "usage_usec 123456\nuser_usec 100000\n",
        )
        .unwrap();
        fs::write(target_cg.join("cgroup.threads"), "101\n102\n").unwrap();
        fs::write(
            proc_root.join("101/status"),
            "Name:\tw1\nvoluntary_ctxt_switches:\t400\n",
        )
        .unwrap();
        fs::write(
            proc_root.join("102/status"),
            "Name:\tw2\nvoluntary_ctxt_switches:\t250\n",
        )
        .unwrap();
        fs::write(proc_root.join("stat"), "cpu 1 2 3 4\nctxt 987654\n").unwrap();

        let mut backend = CgroupTelemetryBackend::new(CgroupTelemetryConfig {
            node_id: "test-node".to_string(),
            cgroup_root: cg_root.clone(),
            proc_root,
            switch_mode: CgroupSwitchMode::Proc,
            switch_rate_ceiling_hz: DEFAULT_SWITCH_RATE_CEILING_HZ,
        });

        assert!(backend.descriptors().is_empty());
        let dyn_srcs = backend
            .configure_cgroup(Some(target_cg.to_str().unwrap()))
            .unwrap();
        assert_eq!(dyn_srcs.len(), 4);
        let sys_sw_desc = dyn_srcs
            .iter()
            .find(|s| s.source_path == "system/scheduler/voluntary_switches")
            .unwrap();
        assert_eq!(
            sys_sw_desc.labels.get("scope").map(String::as_str),
            Some("system")
        );
        let cg_sw_desc = dyn_srcs
            .iter()
            .find(|s| s.source_path == "cgroup/scheduler/voluntary_switches")
            .unwrap();
        assert_eq!(
            cg_sw_desc.labels.get("scope").map(String::as_str),
            Some("cgroup")
        );

        let readings: BTreeMap<u32, RawValue> = backend.sample().into_iter().collect();
        assert_eq!(
            readings.get(&SRC_CGROUP_CPU_NS),
            Some(&RawValue::I64(123_456_000))
        );
        assert_eq!(
            readings.get(&SRC_CGROUP_VOL_SWITCHES),
            Some(&RawValue::I64(650))
        );
        assert_eq!(
            readings.get(&SRC_SYSTEM_VOL_SWITCHES),
            Some(&RawValue::I64(987_654))
        );
        assert_eq!(readings.get(&SRC_HIGH_SWITCH_RATE), Some(&RawValue::I64(0)));

        // Reject path outside cgroup_root
        let outside = unique_tmp("outside");
        assert!(backend
            .configure_cgroup(Some(outside.to_str().unwrap()))
            .is_err());

        backend.end_capture();
        assert!(backend.sample().is_empty());

        let _ = fs::remove_dir_all(root);
        let _ = fs::remove_dir_all(outside);
    }

    #[test]
    fn off_mode_still_exposes_cpu_stat_without_switch_counters() {
        let root = unique_tmp("off");
        let cg_root = root.join("cgroup");
        let target_cg = cg_root.join("wattch-job");
        fs::create_dir_all(&target_cg).unwrap();
        fs::write(target_cg.join("cpu.stat"), "usage_usec 42000\n").unwrap();

        let mut backend = CgroupTelemetryBackend::new(CgroupTelemetryConfig {
            node_id: "test-node".to_string(),
            cgroup_root: cg_root,
            proc_root: root.join("proc"),
            switch_mode: CgroupSwitchMode::Off,
            switch_rate_ceiling_hz: DEFAULT_SWITCH_RATE_CEILING_HZ,
        });

        let dyn_srcs = backend
            .configure_cgroup(Some(target_cg.to_str().unwrap()))
            .unwrap();
        assert_eq!(dyn_srcs.len(), 1);
        assert_eq!(dyn_srcs[0].source_path, "cgroup/cpu/usage_ns");
        let readings: BTreeMap<u32, RawValue> = backend.sample().into_iter().collect();
        assert_eq!(
            readings.get(&SRC_CGROUP_CPU_NS),
            Some(&RawValue::I64(42_000_000))
        );
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn switch_rate_ceiling_triggers_only_above_threshold_after_min_dt() {
        use std::time::Duration;
        let t0 = Instant::now();
        // No previous sample -> never trips
        assert_eq!(
            exceeds_switch_rate_ceiling(None, t0, 500_000, DEFAULT_SWITCH_RATE_CEILING_HZ),
            None
        );
        // Too short interval (<= 50 ms) -> ignored to prevent jitter trips
        assert_eq!(
            exceeds_switch_rate_ceiling(
                Some((t0, 1_000)),
                t0 + Duration::from_millis(20),
                100_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ,
            ),
            None
        );
        // Below ceiling (50k/s over 0.5 s = 25k switches)
        assert_eq!(
            exceeds_switch_rate_ceiling(
                Some((t0, 10_000)),
                t0 + Duration::from_millis(500),
                35_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ,
            ),
            None
        );
        // Above ceiling (250k/s over 0.5 s = 125k switches)
        let rate = exceeds_switch_rate_ceiling(
            Some((t0, 10_000)),
            t0 + Duration::from_millis(500),
            135_000,
            DEFAULT_SWITCH_RATE_CEILING_HZ,
        )
        .expect("should trip above 100k/s");
        assert!((rate - 250_000.0).abs() < 1.0);
        // Non-monotonic counter -> ignored
        assert_eq!(
            exceeds_switch_rate_ceiling(
                Some((t0, 50_000)),
                t0 + Duration::from_millis(500),
                10_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ,
            ),
            None
        );
    }

    #[test]
    fn switch_rate_tracker_retains_anchor_across_short_dt_and_isolates_sources() {
        use std::time::Duration;
        let t0 = Instant::now();
        let mut tracker = SwitchRateTracker::new();

        // Seed ProcStatCtxt anchor at t0
        assert_eq!(
            tracker.check_and_update(
                SwitchRateSource::ProcStatCtxt,
                t0,
                1_000_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ
            ),
            None
        );
        // Sub-50ms sample (25ms) retains the t0 anchor rather than resetting it
        assert_eq!(
            tracker.check_and_update(
                SwitchRateSource::ProcStatCtxt,
                t0 + Duration::from_millis(25),
                1_005_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ
            ),
            None
        );
        // At 60ms from t0 (+15k switches => 250k/s > 100k/s), trips against retained t0 anchor
        let rate = tracker
            .check_and_update(
                SwitchRateSource::ProcStatCtxt,
                t0 + Duration::from_millis(60),
                1_015_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ,
            )
            .expect("should trip using retained t0 anchor");
        assert!((rate - 250_000.0).abs() < 1.0);

        // Switching to PerfVoluntary (zero-based domain) reseeds cleanly without false trip
        assert_eq!(
            tracker.check_and_update(
                SwitchRateSource::PerfVoluntary,
                t0 + Duration::from_millis(200),
                100,
                DEFAULT_SWITCH_RATE_CEILING_HZ
            ),
            None
        );
        // Switching back to ProcStatCtxt (boot-cumulative) reseeds cleanly without false trip
        assert_eq!(
            tracker.check_and_update(
                SwitchRateSource::ProcStatCtxt,
                t0 + Duration::from_millis(300),
                9_000_000,
                DEFAULT_SWITCH_RATE_CEILING_HZ
            ),
            None
        );
    }

    #[test]
    fn tripped_backend_stops_emitting_switch_counters_and_keeps_high_switch_rate() {
        let root = unique_tmp("tripped");
        let leaf = root.join("leaf");
        fs::create_dir_all(&leaf).unwrap();
        fs::write(leaf.join("cpu.stat"), "usage_usec 1234\n").unwrap();

        let mut backend = CgroupTelemetryBackend::new(CgroupTelemetryConfig {
            node_id: "test-node".to_string(),
            cgroup_root: root.clone(),
            proc_root: root.join("proc"),
            switch_mode: CgroupSwitchMode::Proc,
            switch_rate_ceiling_hz: DEFAULT_SWITCH_RATE_CEILING_HZ,
        });
        let descs = backend
            .configure_cgroup(Some(leaf.to_str().unwrap()))
            .unwrap();
        assert_eq!(descs.len(), 4);

        // Simulate post-trip state: backend must stop emitting switch counters under
        // the existing perf_filtered/proc descriptor IDs while continuing cpu_ns & high_switch_rate=1.
        let active = backend.active.as_mut().unwrap();
        active.high_switch_rate = true;
        active.switch_backend = ActiveSwitchBackend::Tripped;

        let readings = backend.sample();
        assert!(readings.contains(&(SRC_CGROUP_CPU_NS, RawValue::I64(1_234_000))));
        assert!(readings.contains(&(SRC_HIGH_SWITCH_RATE, RawValue::I64(1))));
        assert!(readings
            .iter()
            .all(|(id, _)| *id != SRC_CGROUP_VOL_SWITCHES));
        assert!(readings
            .iter()
            .all(|(id, _)| *id != SRC_SYSTEM_VOL_SWITCHES));

        fs::remove_dir_all(&root).unwrap();
    }
}
