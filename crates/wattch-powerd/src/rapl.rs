//! Linux RAPL acquisition through the powercap sysfs interface.
//!
//! Layout under the powercap root (default `/sys/class/powercap`):
//!
//! ```text
//! intel-rapl:0/            package (or psys) zone from the MSR driver
//!   name                   e.g. "package-0"
//!   energy_uj              cumulative microjoules
//!   max_energy_range_uj    wrap point
//!   intel-rapl:0:0/        subzone, e.g. "core", "uncore", "dram"
//! intel-rapl-mmio:0/       independent MMIO driver namespace
//! ```
//!
//! The scan is rooted at a configurable directory so it can be exercised on
//! any OS with a fake tree. Reads stay raw: cumulative microjoule counters,
//! no deltas, no aggregation.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime};
use thiserror::Error;
use tracing::warn;
use wattch_core::{
    EvidenceClass, RawValue, SamplingMode, SourceDescriptor, SourceKind, Temporality, Unit,
    WRAP_GUARD_INTERVAL_MS_LABEL,
};
use wattch_daemon::{AcquiredReading, SampleBackend};

/// Conservative package power ceiling (500 W in microwatts) used whenever
/// powercap constraints are absent, unlocked, or lower than 500 W.
const CONSERVATIVE_MAX_POWER_UW: u64 = 500_000_000;
const WRAP_GUARD_SAFETY_FACTOR: u128 = 3;
const MIN_WRAP_GUARD_INTERVAL: Duration = Duration::from_secs(5);
const MAX_WRAP_GUARD_INTERVAL: Duration = Duration::from_secs(3600);
const SUSPEND_DRIFT_TOLERANCE: Duration = Duration::from_secs(10);

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum DriverNamespace {
    Msr,
    Mmio,
}

impl DriverNamespace {
    fn sysfs_prefix(self) -> &'static str {
        match self {
            Self::Msr => "intel-rapl",
            Self::Mmio => "intel-rapl-mmio",
        }
    }
}

#[derive(Debug, Error)]
pub enum RaplError {
    #[error("powercap root {0} does not exist")]
    MissingRoot(PathBuf),

    #[error("no RAPL zones found under {0}")]
    NoZones(PathBuf),

    #[error("duplicate RAPL zone identity {identity:?} at {first} and {second}")]
    DuplicateZoneIdentity {
        identity: String,
        first: PathBuf,
        second: PathBuf,
    },

    #[error("failed to read {path}: {source}")]
    Read {
        path: PathBuf,
        source: std::io::Error,
    },

    #[error("failed to parse {path} content {content:?} as integer")]
    Parse { path: PathBuf, content: String },
}

fn read_trimmed(path: &Path) -> Result<String, RaplError> {
    fs::read_to_string(path)
        .map(|s| s.trim().to_string())
        .map_err(|source| RaplError::Read {
            path: path.to_path_buf(),
            source,
        })
}

fn read_u64(path: &Path) -> Result<u64, RaplError> {
    let content = read_trimmed(path)?;
    content.parse::<u64>().map_err(|_| RaplError::Parse {
        path: path.to_path_buf(),
        content,
    })
}

struct Zone {
    dir: PathBuf,
    /// Powercap driver namespace. Numeric ids are only unique within this
    /// namespace: `intel-rapl:0` and `intel-rapl-mmio:0` may coexist.
    driver_namespace: DriverNamespace,
    /// Zone id segments, e.g. `[0]` for a package, `[0, 1]` for a subzone.
    id_segments: Vec<u32>,
    name: String,
    max_energy_range_uj: Option<u64>,
    max_power_uw: u64,
}

fn read_zone_max_power_uw(zone_dir: &Path) -> u64 {
    let mut ceiling = CONSERVATIVE_MAX_POWER_UW;
    let Ok(entries) = fs::read_dir(zone_dir) else {
        return ceiling;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if name.starts_with("constraint_")
            && (name.ends_with("_power_limit_uw") || name.ends_with("_max_power_uw"))
        {
            if let Ok(uw) = read_u64(&entry.path()) {
                if uw > ceiling {
                    ceiling = uw;
                }
            }
        }
    }
    ceiling
}

fn compute_wrap_windows(max_energy_range_uj: u64, max_power_uw: u64) -> (Duration, Duration) {
    let p_max = max_power_uw.max(CONSERVATIVE_MAX_POWER_UW) as u128;
    // max_energy_range_uj [uJ] / p_max [uW] = seconds; multiply by 1e9 for ns.
    let safe_ns = (u128::from(max_energy_range_uj) * 1_000_000_000) / p_max;
    let max_safe_window = Duration::from_nanos(safe_ns.min(u128::from(u64::MAX)) as u64);
    let raw_guard_ns = safe_ns / WRAP_GUARD_SAFETY_FACTOR;
    let guard_interval = Duration::from_nanos(raw_guard_ns.min(u128::from(u64::MAX)) as u64)
        .clamp(MIN_WRAP_GUARD_INTERVAL, MAX_WRAP_GUARD_INTERVAL);
    (max_safe_window, guard_interval)
}

/// Find RAPL zones (`intel-rapl:N` and `intel-rapl:N:M` directories,
/// including `intel-rapl-mmio` variants) under the root.
fn scan_zones(root: &Path) -> Result<Vec<Zone>, RaplError> {
    if !root.is_dir() {
        return Err(RaplError::MissingRoot(root.to_path_buf()));
    }

    let mut zones = Vec::new();
    let mut seen = BTreeSet::new();
    let mut stack: Vec<PathBuf> = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let entries = fs::read_dir(&dir).map_err(|source| RaplError::Read {
            path: dir.clone(),
            source,
        })?;
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let file_name = entry.file_name().to_string_lossy().to_string();
            if matches!(file_name.as_str(), "intel-rapl" | "intel-rapl-mmio") {
                // Current kernels commonly group zones under one directory
                // per driver. Older/alternate mounts may expose the zones
                // directly under the configured root, which remains
                // supported below.
                let canonical = fs::canonicalize(&path).map_err(|source| RaplError::Read {
                    path: path.clone(),
                    source,
                })?;
                if seen.insert(canonical.clone()) {
                    stack.push(canonical);
                }
                continue;
            }
            let (driver_namespace, id_part) =
                if let Some(id_part) = file_name.strip_prefix("intel-rapl-mmio:") {
                    (DriverNamespace::Mmio, id_part)
                } else if let Some(id_part) = file_name.strip_prefix("intel-rapl:") {
                    (DriverNamespace::Msr, id_part)
                } else {
                    continue;
                };
            let Ok(id_segments) = id_part
                .split(':')
                .map(|s| s.parse::<u32>())
                .collect::<Result<Vec<u32>, _>>()
            else {
                continue;
            };
            if !path.join("energy_uj").exists() {
                continue;
            }
            // /sys/class/powercap links both packages and their children.
            // A child is also reachable through its package, so compare
            // canonical directories before recording or descending a zone.
            let path = fs::canonicalize(&path).map_err(|source| RaplError::Read {
                path: path.clone(),
                source,
            })?;
            if !seen.insert(path.clone()) {
                continue;
            }
            let name = read_trimmed(&path.join("name"))?;
            let max_energy_range_uj = read_u64(&path.join("max_energy_range_uj")).ok();
            let max_power_uw = read_zone_max_power_uw(&path);
            stack.push(path.clone());
            zones.push(Zone {
                dir: path,
                driver_namespace,
                id_segments,
                name,
                max_energy_range_uj,
                max_power_uw,
            });
        }
    }

    if zones.is_empty() {
        return Err(RaplError::NoZones(root.to_path_buf()));
    }
    let mut identities = BTreeMap::new();
    for zone in &zones {
        let identity = zone_identity(zone);
        if let Some(first) = identities.insert(identity.clone(), zone.dir.clone()) {
            return Err(RaplError::DuplicateZoneIdentity {
                identity,
                first,
                second: zone.dir.clone(),
            });
        }
    }
    zones.sort_by(|a, b| {
        a.driver_namespace
            .cmp(&b.driver_namespace)
            .then(a.id_segments.cmp(&b.id_segments))
            .then(a.dir.cmp(&b.dir))
    });
    Ok(zones)
}

fn kind_for(zone_name: &str) -> SourceKind {
    if zone_name.starts_with("package") {
        SourceKind::CpuPackageEnergy
    } else {
        match zone_name {
            "psys" => SourceKind::PlatformEnergy,
            "core" => SourceKind::CpuCoreEnergy,
            "dram" => SourceKind::DramEnergy,
            _ => SourceKind::Other,
        }
    }
}

fn zone_identity(zone: &Zone) -> String {
    let ids = zone
        .id_segments
        .iter()
        .map(u32::to_string)
        .collect::<Vec<_>>()
        .join(":");
    format!("{}:{ids}", zone.driver_namespace.sysfs_prefix())
}

fn source_path_for(zone: &Zone) -> String {
    let ids = zone
        .id_segments
        .iter()
        .map(u32::to_string)
        .collect::<Vec<_>>()
        .join("/");
    format!(
        "powercap/{}/{ids}/energy",
        zone.driver_namespace.sysfs_prefix()
    )
}

#[derive(Debug)]
struct TrackedZone {
    source_id: u32,
    energy_file: PathBuf,
    max_safe_window: Option<Duration>,
    last_raw: Option<u64>,
    wrap_count: u64,
    discontinuous: bool,
    last_read_mono: Option<Instant>,
    last_read_wall: Option<SystemTime>,
}

#[derive(Debug)]
struct RaplSharedState {
    zones: Mutex<Vec<TrackedZone>>,
    guard_stop: Mutex<Option<mpsc::Sender<()>>>,
    guard_thread: Mutex<Option<thread::JoinHandle<()>>>,
}

impl RaplSharedState {
    fn sample_all(&self) -> Vec<AcquiredReading> {
        let mut zones = self
            .zones
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let mut readings = Vec::with_capacity(zones.len());
        for zone in zones.iter_mut() {
            match read_u64(&zone.energy_file) {
                Ok(raw) => match i64::try_from(raw) {
                    Ok(raw_i64) => {
                        let now_mono = Instant::now();
                        let now_wall = SystemTime::now();
                        if let (Some(prev_mono), Some(prev_wall)) =
                            (zone.last_read_mono, zone.last_read_wall)
                        {
                            let mono_elapsed = now_mono.saturating_duration_since(prev_mono);
                            if let Some(max_safe) = zone.max_safe_window {
                                if mono_elapsed > max_safe {
                                    zone.discontinuous = true;
                                }
                            }
                            if let Ok(wall_elapsed) = now_wall.duration_since(prev_wall) {
                                if wall_elapsed > mono_elapsed + SUSPEND_DRIFT_TOLERANCE {
                                    zone.discontinuous = true;
                                }
                            }
                        }
                        // Strict `<` (never `<=`): idle domains and sub-1 ms
                        // reads legitimately return equal raw values.
                        if let Some(prev_raw) = zone.last_raw {
                            if raw < prev_raw && !zone.discontinuous {
                                zone.wrap_count = zone.wrap_count.saturating_add(1);
                            }
                        }
                        zone.last_raw = Some(raw);
                        zone.last_read_mono = Some(now_mono);
                        zone.last_read_wall = Some(now_wall);

                        let mut reading =
                            AcquiredReading::new(zone.source_id, RawValue::I64(raw_i64), now_mono);
                        if zone.max_safe_window.is_some() {
                            reading = reading.with_wrap(zone.wrap_count, zone.discontinuous);
                        }
                        readings.push(reading);
                    }
                    Err(_) => {
                        warn!(
                            source_id = zone.source_id,
                            value = raw,
                            "skipping RAPL counter that exceeds the i64 sample range"
                        );
                    }
                },
                Err(err) => {
                    warn!(
                        source_id = zone.source_id,
                        error = %err,
                        "skipping unreadable RAPL zone"
                    );
                }
            }
        }
        readings
    }
}

impl Drop for RaplSharedState {
    fn drop(&mut self) {
        if let Some(tx) = self
            .guard_stop
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take()
        {
            let _ = tx.send(());
        }
        if let Some(handle) = self
            .guard_thread
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take()
        {
            let _ = handle.join();
        }
    }
}

/// RAPL backend: one source per powercap zone, cumulative microjoules.
///
/// Cheaply `Clone`: clones share one daemon-wide wrap-guard tracker and
/// background guard thread, keeping wrap counts consistent across concurrent
/// captures while emitting zero periodic wire samples in milestone-only mode.
#[derive(Clone, Debug)]
pub struct RaplBackend {
    descriptors: Vec<SourceDescriptor>,
    shared: Arc<RaplSharedState>,
}

impl RaplBackend {
    pub fn new(powercap_root: &Path, node_id: &str) -> Result<Self, RaplError> {
        Self::new_with_guard_override(powercap_root, node_id, None)
    }

    fn new_with_guard_override(
        powercap_root: &Path,
        node_id: &str,
        guard_override: Option<Duration>,
    ) -> Result<Self, RaplError> {
        let zones = scan_zones(powercap_root)?;

        let mut descriptors = Vec::new();
        let mut tracked = Vec::new();
        let mut min_guard: Option<Duration> = None;

        for (index, zone) in zones.iter().enumerate() {
            let local_source_id = index as u32 + 1;
            let parent = if zone.id_segments.len() > 1 {
                zones.iter().find(|candidate| {
                    candidate.driver_namespace == zone.driver_namespace
                        && candidate.id_segments == zone.id_segments[..zone.id_segments.len() - 1]
                })
            } else {
                None
            };

            let identity = zone_identity(zone);
            let mut labels = BTreeMap::new();
            labels.insert("zone".to_string(), identity.clone());
            labels.insert("zone_name".to_string(), zone.name.clone());
            labels.insert(
                "driver_namespace".to_string(),
                zone.driver_namespace.sysfs_prefix().to_string(),
            );

            let max_safe_window = if let Some(max_uj) = zone.max_energy_range_uj {
                let (safe, guard) = compute_wrap_windows(max_uj, zone.max_power_uw);
                let effective_guard = guard_override.unwrap_or(guard);
                min_guard = Some(match min_guard {
                    Some(current) => current.min(effective_guard),
                    None => effective_guard,
                });
                labels.insert(
                    WRAP_GUARD_INTERVAL_MS_LABEL.to_string(),
                    effective_guard.as_millis().to_string(),
                );
                Some(safe)
            } else {
                None
            };

            descriptors.push(SourceDescriptor {
                local_source_id,
                source_uid: format!("rapl://{node_id}/{identity}"),
                node_id: node_id.to_string(),
                backend: "linux-rapl".to_string(),
                kind: kind_for(&zone.name),
                unit: Unit::Microjoule,
                temporality: Temporality::Cumulative,
                evidence_class: EvidenceClass::RawHardwareCounter,
                source_path: source_path_for(zone),
                parent_source_uid: parent
                    .map(|parent| format!("rapl://{node_id}/{}", zone_identity(parent))),
                clock_domain: "monotonic".to_string(),
                sampling_mode: SamplingMode::Polled,
                nominal_period_ns: None,
                max_value: zone.max_energy_range_uj.map(|v| v as f64),
                resolution: Some(1.0),
                labels,
            });
            tracked.push(TrackedZone {
                source_id: local_source_id,
                energy_file: zone.dir.join("energy_uj"),
                max_safe_window,
                last_raw: None,
                wrap_count: 0,
                discontinuous: false,
                last_read_mono: None,
                last_read_wall: None,
            });
        }

        let shared = Arc::new(RaplSharedState {
            zones: Mutex::new(tracked),
            guard_stop: Mutex::new(None),
            guard_thread: Mutex::new(None),
        });

        // Prime initial counter state and start one shared wrap-guard thread
        // when at least one zone has a finite wrap range.
        let _ = shared.sample_all();
        if let Some(guard_interval) = min_guard {
            let (stop_tx, stop_rx) = mpsc::channel();
            let weak = Arc::downgrade(&shared);
            let handle = thread::Builder::new()
                .name("wattch-rapl-wrap-guard".to_string())
                .spawn(move || loop {
                    match stop_rx.recv_timeout(guard_interval) {
                        Ok(()) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
                        Err(mpsc::RecvTimeoutError::Timeout) => {
                            let Some(state) = weak.upgrade() else {
                                break;
                            };
                            let _ = state.sample_all();
                        }
                    }
                })
                .ok();
            *shared.guard_stop.lock().unwrap_or_else(|p| p.into_inner()) = Some(stop_tx);
            *shared
                .guard_thread
                .lock()
                .unwrap_or_else(|p| p.into_inner()) = handle;
        }

        Ok(Self {
            descriptors,
            shared,
        })
    }
}

impl SampleBackend for RaplBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    /// Read every zone's counter. A zone that fails to read (hot-unplug,
    /// permission change) is skipped for that tick rather than aborting the
    /// capture; trace consumers see the gap.
    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        self.sample_acquired()
            .into_iter()
            .map(|r| (r.local_source_id, r.value))
            .collect()
    }

    fn sample_acquired(&mut self) -> Vec<AcquiredReading> {
        self.shared.sample_all()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    fn write_zone(dir: &Path, name: &str, energy: u64, max: u64) {
        fs::create_dir_all(dir).unwrap();
        fs::write(dir.join("name"), format!("{name}\n")).unwrap();
        fs::write(dir.join("energy_uj"), format!("{energy}\n")).unwrap();
        fs::write(dir.join("max_energy_range_uj"), format!("{max}\n")).unwrap();
    }

    fn fake_tree(tag: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "wattch-powercap-{tag}-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        let _ = fs::remove_dir_all(&root);
        let msr_root = root.join("intel-rapl");
        let pkg0 = msr_root.join("intel-rapl:0");
        write_zone(&pkg0, "package-0", 1_000_000, 262_143_328_850);
        write_zone(
            &pkg0.join("intel-rapl:0:0"),
            "core",
            400_000,
            262_143_328_850,
        );
        write_zone(
            &pkg0.join("intel-rapl:0:1"),
            "dram",
            200_000,
            65_712_999_613,
        );
        write_zone(
            &msr_root.join("intel-rapl:1"),
            "psys",
            5_000_000,
            262_143_328_850,
        );
        root
    }

    #[test]
    fn scans_zone_hierarchy_into_descriptors() {
        let root = fake_tree("scan");
        let backend = RaplBackend::new(&root, "node-x").unwrap();
        let descriptors = backend.descriptors();
        assert_eq!(descriptors.len(), 4);

        let package = &descriptors[0];
        assert_eq!(package.source_path, "powercap/intel-rapl/0/energy");
        assert_eq!(package.kind, SourceKind::CpuPackageEnergy);
        assert_eq!(package.unit, Unit::Microjoule);
        assert_eq!(package.temporality, Temporality::Cumulative);
        assert_eq!(package.evidence_class, EvidenceClass::RawHardwareCounter);
        assert_eq!(package.max_value, Some(262_143_328_850.0));
        assert_eq!(package.parent_source_uid, None);
        assert_eq!(package.source_uid, "rapl://node-x/intel-rapl:0");
        assert_eq!(
            package.labels.get("driver_namespace").map(String::as_str),
            Some("intel-rapl")
        );

        let core = descriptors
            .iter()
            .find(|d| d.source_path == "powercap/intel-rapl/0/0/energy")
            .expect("core subzone");
        assert_eq!(core.kind, SourceKind::CpuCoreEnergy);
        assert_eq!(
            core.parent_source_uid.as_deref(),
            Some("rapl://node-x/intel-rapl:0")
        );

        let dram = descriptors
            .iter()
            .find(|d| d.source_path == "powercap/intel-rapl/0/1/energy")
            .expect("dram subzone");
        assert_eq!(dram.kind, SourceKind::DramEnergy);

        let psys = descriptors
            .iter()
            .find(|d| d.source_path == "powercap/intel-rapl/1/energy")
            .expect("psys zone");
        assert_eq!(psys.kind, SourceKind::PlatformEnergy);

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn overlapping_msr_and_mmio_zone_ids_keep_independent_topologies() {
        let root = fake_tree("dual-driver");
        let mmio_package = root.join("intel-rapl-mmio/intel-rapl-mmio:0");
        write_zone(&mmio_package, "package-0", 2_000_000, 262_143_328_850);
        write_zone(
            &mmio_package.join("intel-rapl-mmio:0:0"),
            "core",
            800_000,
            262_143_328_850,
        );

        let backend = RaplBackend::new(&root, "node-x").unwrap();
        let descriptors = backend.descriptors();
        assert_eq!(descriptors.len(), 6);

        let source_uids = descriptors
            .iter()
            .map(|source| source.source_uid.as_str())
            .collect::<BTreeSet<_>>();
        let source_paths = descriptors
            .iter()
            .map(|source| source.source_path.as_str())
            .collect::<BTreeSet<_>>();
        assert_eq!(source_uids.len(), descriptors.len());
        assert_eq!(source_paths.len(), descriptors.len());

        let msr_package = descriptors
            .iter()
            .find(|source| source.source_uid == "rapl://node-x/intel-rapl:0")
            .unwrap();
        let msr_core = descriptors
            .iter()
            .find(|source| source.source_uid == "rapl://node-x/intel-rapl:0:0")
            .unwrap();
        let mmio_package = descriptors
            .iter()
            .find(|source| source.source_uid == "rapl://node-x/intel-rapl-mmio:0")
            .unwrap();
        let mmio_core = descriptors
            .iter()
            .find(|source| source.source_uid == "rapl://node-x/intel-rapl-mmio:0:0")
            .unwrap();

        assert_eq!(
            msr_core.parent_source_uid.as_deref(),
            Some(msr_package.source_uid.as_str())
        );
        assert_eq!(
            mmio_core.parent_source_uid.as_deref(),
            Some(mmio_package.source_uid.as_str())
        );
        assert_ne!(msr_package.source_path, mmio_package.source_path);
        assert_ne!(msr_core.source_path, mmio_core.source_path);
        assert_eq!(
            msr_core.labels.get("driver_namespace").map(String::as_str),
            Some("intel-rapl")
        );
        assert_eq!(
            mmio_core.labels.get("driver_namespace").map(String::as_str),
            Some("intel-rapl-mmio")
        );
        wattch_core::validate_source_set(descriptors).unwrap();

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn duplicate_identity_is_rejected_instead_of_emitting_ambiguous_uids() {
        let root = fake_tree("duplicate-zone-identity");
        write_zone(
            &root.join("intel-rapl/intel-rapl:0/intel-rapl:0"),
            "duplicate-package-0",
            3_000_000,
            262_143_328_850,
        );

        let error = RaplBackend::new(&root, "node-x").unwrap_err();
        assert!(matches!(error, RaplError::DuplicateZoneIdentity { .. }));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn samples_raw_microjoule_counters() {
        let root = fake_tree("sample");
        let mut backend = RaplBackend::new(&root, "node-x").unwrap();
        let readings = backend.sample();
        assert_eq!(readings.len(), 4);
        let package = readings.iter().find(|(id, _)| *id == 1).unwrap();
        assert_eq!(package.1, RawValue::I64(1_000_000));

        // Counter advances between reads.
        fs::write(root.join("intel-rapl/intel-rapl:0/energy_uj"), "1500000\n").unwrap();
        let readings = backend.sample();
        let package = readings.iter().find(|(id, _)| *id == 1).unwrap();
        assert_eq!(package.1, RawValue::I64(1_500_000));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn unreadable_zone_is_skipped_not_fatal() {
        let root = fake_tree("skip");
        let mut backend = RaplBackend::new(&root, "node-x").unwrap();
        fs::write(root.join("intel-rapl/intel-rapl:0/energy_uj"), "garbage\n").unwrap();
        let readings = backend.sample();
        assert_eq!(readings.len(), 3);
        assert!(!readings.iter().any(|(id, _)| *id == 1));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn out_of_range_counter_is_skipped_not_wrapped() {
        let root = fake_tree("overflow");
        let mut backend = RaplBackend::new(&root, "node-x").unwrap();
        fs::write(
            root.join("intel-rapl/intel-rapl:0/energy_uj"),
            format!("{}\n", u64::MAX),
        )
        .unwrap();
        let readings = backend.sample();
        assert_eq!(readings.len(), 3);
        assert!(!readings.iter().any(|(id, _)| *id == 1));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn cloned_backend_keeps_sampling_after_root_removed() {
        // Exercises the option (b) design from the powerd factory fix: a
        // backend probed once at startup is cloned per connection instead
        // of re-scanning the powercap tree. If the tree disappears at
        // runtime, a clone made *before* the disappearance must still
        // sample without panicking (unreadable zones are skipped, per
        // `SampleBackend::sample`'s documented behavior) rather than
        // requiring a fresh, now-failing `RaplBackend::new` rescan.
        let root = fake_tree("clone-removed");
        let backend = RaplBackend::new(&root, "node-x").unwrap();
        let mut cloned = backend.clone();

        fs::remove_dir_all(&root).unwrap();

        let readings = cloned.sample();
        assert!(
            readings.is_empty(),
            "every zone file is gone; all reads should be skipped, not panic"
        );
        assert_eq!(
            cloned.descriptors().len(),
            4,
            "descriptors survive independent of disk"
        );
    }

    #[test]
    fn missing_root_is_an_error() {
        let err = RaplBackend::new(Path::new("/definitely/missing/powercap"), "n").unwrap_err();
        assert!(matches!(err, RaplError::MissingRoot(_)));
    }

    #[cfg(unix)]
    #[test]
    fn sysfs_class_aliases_emit_each_zone_once() {
        use std::os::unix::fs::symlink;

        let root = fake_tree("class-aliases");
        let class_root = root.join("class");
        fs::create_dir(&class_root).unwrap();
        // Linux exposes each zone in /sys/class/powercap as a symlink,
        // including the driver directory and children already reachable
        // through the package link.
        symlink(root.join("intel-rapl"), class_root.join("intel-rapl")).unwrap();
        for relative in [
            "intel-rapl/intel-rapl:0",
            "intel-rapl/intel-rapl:0/intel-rapl:0:0",
            "intel-rapl/intel-rapl:0/intel-rapl:0:1",
            "intel-rapl/intel-rapl:1",
        ] {
            let zone = root.join(relative);
            symlink(&zone, class_root.join(zone.file_name().unwrap())).unwrap();
        }

        let mut backend = RaplBackend::new(&class_root, "node-x").unwrap();
        assert_eq!(backend.descriptors().len(), 4, "one source per real zone");
        wattch_core::validate_source_set(backend.descriptors()).unwrap();
        assert_eq!(backend.sample().len(), 4, "read every counter only once");
        let core = backend
            .descriptors()
            .iter()
            .find(|d| d.kind == SourceKind::CpuCoreEnergy)
            .unwrap();
        assert_eq!(
            core.parent_source_uid.as_deref(),
            Some("rapl://node-x/intel-rapl:0")
        );

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn empty_root_reports_no_zones() {
        let root =
            std::env::temp_dir().join(format!("wattch-powercap-empty-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let err = RaplBackend::new(&root, "n").unwrap_err();
        assert!(matches!(err, RaplError::NoZones(_)));
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn wrap_guard_tracks_strict_wraps_ignores_equal_reads_and_skips_errors() {
        let root = fake_tree("wrap-strict");
        let pkg0_energy = root.join("intel-rapl/intel-rapl:0/energy_uj");
        let mut backend = RaplBackend::new(&root, "node-x").unwrap();

        // Descriptor exposes the computed wrap-guard interval.
        let pkg0_desc = &backend.descriptors()[0];
        let guard_ms: u64 = pkg0_desc
            .labels
            .get(WRAP_GUARD_INTERVAL_MS_LABEL)
            .expect("wrap_guard_interval_ms label")
            .parse()
            .unwrap();
        assert!(guard_ms >= 5_000, "guard interval should be >= 5 s");

        // Equal consecutive readings must NOT increment wrap_count (strict <).
        let r1 = backend.sample_acquired();
        let p1 = r1.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(p1.value, RawValue::I64(1_000_000));
        assert_eq!(p1.wrap_count, Some(0));
        assert!(!p1.wrap_discontinuous);

        let r2 = backend.sample_acquired();
        let p2 = r2.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(p2.value, RawValue::I64(1_000_000));
        assert_eq!(
            p2.wrap_count,
            Some(0),
            "equal reading must not count as wrap"
        );

        // Unreadable glitch must not corrupt last_raw or fabricate a wrap.
        fs::write(&pkg0_energy, "not-a-number\n").unwrap();
        let r_err = backend.sample_acquired();
        assert!(!r_err.iter().any(|r| r.local_source_id == 1));

        // Counter recovers above previous value -> still 0 wraps.
        fs::write(&pkg0_energy, "2000000\n").unwrap();
        let r3 = backend.sample_acquired();
        let p3 = r3.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(p3.wrap_count, Some(0));

        // First hardware wrap (2_000_000 -> 100_000).
        fs::write(&pkg0_energy, "100000\n").unwrap();
        let r4 = backend.sample_acquired();
        let p4 = r4.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(p4.value, RawValue::I64(100_000));
        assert_eq!(p4.wrap_count, Some(1));
        assert!(!p4.wrap_discontinuous);

        // Second hardware wrap (100_000 -> 50_000).
        fs::write(&pkg0_energy, "50000\n").unwrap();
        let r5 = backend.sample_acquired();
        let p5 = r5.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(p5.value, RawValue::I64(50_000));
        assert_eq!(p5.wrap_count, Some(2));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn background_wrap_guard_tracks_wraps_silently_between_client_reads() {
        let root = fake_tree("wrap-bg");
        let pkg0_energy = root.join("intel-rapl/intel-rapl:0/energy_uj");
        let mut backend =
            RaplBackend::new_with_guard_override(&root, "node-x", Some(Duration::from_millis(15)))
                .unwrap();

        // Simulate two wraps occurring while no client is reading.
        fs::write(&pkg0_energy, "500000\n").unwrap();
        thread::sleep(Duration::from_millis(45));
        fs::write(&pkg0_energy, "200000\n").unwrap();
        thread::sleep(Duration::from_millis(45));

        let readings = backend.sample_acquired();
        let pkg0 = readings.iter().find(|r| r.local_source_id == 1).unwrap();
        assert_eq!(pkg0.value, RawValue::I64(200_000));
        assert_eq!(pkg0.wrap_count, Some(2));
        assert!(!pkg0.wrap_discontinuous);

        drop(backend);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn wrap_guard_formula_respects_powercap_constraints_and_floor() {
        // 262.14 kJ @ 500 W floor, safety 3 -> ~174.76 s
        let (safe, guard) = compute_wrap_windows(262_143_328_850, 125_000_000);
        assert!(safe.as_secs() >= 520 && safe.as_secs() <= 530);
        assert!(guard.as_secs() >= 170 && guard.as_secs() <= 180);

        // 65.54 kJ @ 1000 W PL2, safety 3 -> ~21.8 s
        let (safe_hi, guard_hi) = compute_wrap_windows(65_536_000_000, 1_000_000_000);
        assert!(safe_hi.as_secs() >= 65 && safe_hi.as_secs() <= 66);
        assert!(guard_hi.as_secs() >= 21 && guard_hi.as_secs() <= 22);
    }
}
