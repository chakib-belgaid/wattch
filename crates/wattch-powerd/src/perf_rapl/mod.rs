//! Linux perf RAPL: pure PMU discovery, descriptor planning, then counter I/O.
//! Counts stay in the kernel's exact 2^-32 J unit throughout acquisition.

use std::path::PathBuf;

pub mod descriptors;
pub mod discovery;
#[cfg(target_os = "linux")]
pub mod linux;

#[derive(Clone, Debug)]
pub struct PerfRaplPaths {
    pub event_source_root: PathBuf,
    pub cpu_root: PathBuf,
    pub powercap_root: PathBuf,
    pub proc_cpuinfo: PathBuf,
}

impl Default for PerfRaplPaths {
    fn default() -> Self {
        Self {
            event_source_root: "/sys/bus/event_source/devices".into(),
            cpu_root: "/sys/devices/system/cpu".into(),
            powercap_root: "/sys/class/powercap".into(),
            proc_cpuinfo: "/proc/cpuinfo".into(),
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum PerfRaplError {
    #[error("perf event_source root {0} does not exist")]
    MissingRoot(PathBuf),
    #[error("no `power` PMU under {0}")]
    NoPowerPmu(PathBuf),
    #[error("PMU {pmu} exposes no energy events")]
    NoEnergyEvents { pmu: String },
    #[error("event {pmu}/{event} has unexpected scale {scale:?} or unit {unit:?}; expected 2^-32 Joules")]
    UnexpectedScale {
        pmu: String,
        event: String,
        scale: String,
        unit: String,
    },
    #[error(
        "cpu {cpu} listed in {pmu}/cpumask has no topology/physical_package_id under {cpu_root}"
    )]
    MissingTopology {
        pmu: String,
        cpu: u32,
        cpu_root: PathBuf,
    },
    #[error("power PMU package {package} has multiple or unknown die scopes for CPUs {cpus:?}; use linux-rapl")]
    AmbiguousDieTopology { package: u32, cpus: Vec<u32> },
    #[error("host reports the `hypervisor` cpu flag; perf RAPL values would be estimates, not hardware counters")]
    VirtualizedHost,
    #[error("failed to open perf counter {source_path}: {source}")]
    Open {
        source_path: String,
        #[source]
        source: std::io::Error,
    },
    #[error("failed to read {path}: {source}")]
    Read {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },
    #[error("failed to parse {path} content {content:?}")]
    Parse { path: PathBuf, content: String },
}

/// One opened perf counter, returning the unchanged kernel count.
pub trait PerfCounter: Send {
    fn read(&mut self) -> std::io::Result<u64>;
}

/// Counter-opening privilege boundary. Tests supply scripted counters.
pub trait CounterOpener {
    fn open(&mut self, spec: &CounterSpec) -> std::io::Result<Box<dyn PerfCounter>>;
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CounterSpec {
    pub local_source_id: u32,
    pub source_path: String,
    pub pmu_type: u32,
    pub config: u64,
    pub cpu: u32,
}

/// Open once at startup; connection clones share the same accumulator epoch.
#[derive(Clone)]
pub struct PerfRaplBackend {
    descriptors: Vec<wattch_core::SourceDescriptor>,
    counters: std::sync::Arc<std::sync::Mutex<Vec<OpenedCounter>>>,
}

struct OpenedCounter {
    source_id: u32,
    counter: Box<dyn PerfCounter>,
}

impl PerfRaplBackend {
    pub fn with_opener(
        paths: &PerfRaplPaths,
        node_id: &str,
        opener: &mut dyn CounterOpener,
    ) -> Result<Self, PerfRaplError> {
        let (pkg, core) = discovery::discover(&paths.event_source_root)?;
        let plan = descriptors::build_plan(&pkg, core.as_ref(), paths, node_id)?;
        let mut counters = Vec::with_capacity(plan.specs.len());
        for spec in &plan.specs {
            let counter = opener.open(spec).map_err(|source| PerfRaplError::Open {
                source_path: spec.source_path.clone(),
                source,
            })?;
            counters.push(OpenedCounter {
                source_id: spec.local_source_id,
                counter,
            });
        }
        Ok(Self {
            descriptors: plan.descriptors,
            counters: std::sync::Arc::new(std::sync::Mutex::new(counters)),
        })
    }

    #[cfg(target_os = "linux")]
    pub fn new(paths: &PerfRaplPaths, node_id: &str) -> Result<Self, PerfRaplError> {
        Self::with_opener(paths, node_id, &mut linux::LinuxPerfOpener)
    }
    #[cfg(not(target_os = "linux"))]
    pub fn new(paths: &PerfRaplPaths, _node_id: &str) -> Result<Self, PerfRaplError> {
        Err(PerfRaplError::NoPowerPmu(paths.event_source_root.clone()))
    }
}

impl wattch_daemon::SampleBackend for PerfRaplBackend {
    fn descriptors(&self) -> &[wattch_core::SourceDescriptor] {
        &self.descriptors
    }

    fn sample(&mut self) -> Vec<(u32, wattch_core::RawValue)> {
        self.sample_acquired()
            .into_iter()
            .map(|r| (r.local_source_id, r.value))
            .collect()
    }

    fn sample_acquired(&mut self) -> Vec<wattch_daemon::AcquiredReading> {
        let Ok(mut counters) = self.counters.lock() else {
            tracing::warn!("skipping perf RAPL tick: counter lock poisoned");
            return Vec::new();
        };
        counters.iter_mut().filter_map(|opened| {
            let source_id=opened.source_id;
            match opened.counter.read() {
                Ok(value) => match i64::try_from(value) {
                    Ok(value) => Some(wattch_daemon::AcquiredReading::new(source_id,wattch_core::RawValue::I64(value),std::time::Instant::now())),
                    Err(_) => {tracing::warn!(source_id,value,"skipping perf RAPL counter that exceeds the i64 sample range");None},
                },
                Err(error) => {tracing::warn!(source_id,error=%error,"skipping unreadable perf RAPL counter");None},
            }
        }).collect()
    }
}

#[cfg(test)]
pub(crate) mod test_support {
    use std::{
        fs,
        path::PathBuf,
        sync::atomic::{AtomicU64, Ordering},
    };
    static NEXT: AtomicU64 = AtomicU64::new(0);
    pub(crate) struct TestTree(pub PathBuf);
    impl TestTree {
        pub(crate) fn new(tag: &str) -> Self {
            let root = std::env::temp_dir().join(format!(
                "wattch-perf-{tag}-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::create_dir_all(&root).unwrap();
            Self(root)
        }
    }
    impl Drop for TestTree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use super::{
        descriptors::tests::paths,
        discovery::{tests::fake_pmu, EXPECTED_SCALE, EXPECTED_UNIT},
        test_support::TestTree,
    };
    use std::{collections::VecDeque, io};
    use wattch_core::{validate_source_set, RawValue};
    use wattch_daemon::SampleBackend;

    struct ScriptedCounter(VecDeque<io::Result<u64>>);
    impl PerfCounter for ScriptedCounter {
        fn read(&mut self) -> io::Result<u64> {
            self.0.pop_front().unwrap_or(Ok(0))
        }
    }
    struct ScriptedOpener {
        values: VecDeque<Vec<io::Result<u64>>>,
        fail_on: Option<String>,
        opened: usize,
    }
    impl CounterOpener for ScriptedOpener {
        fn open(&mut self, spec: &CounterSpec) -> io::Result<Box<dyn PerfCounter>> {
            self.opened += 1;
            if self.fail_on.as_deref() == Some(&spec.source_path) {
                return Err(io::Error::from(io::ErrorKind::PermissionDenied));
            }
            Ok(Box::new(ScriptedCounter(
                self.values.pop_front().unwrap_or_default().into(),
            )))
        }
    }
    fn setup() -> (TestTree, PerfRaplPaths) {
        let tree = TestTree::new("backend");
        let paths = paths(&tree.0);
        fake_pmu(
            &paths.event_source_root,
            "power",
            23,
            "0",
            &[
                ("energy-pkg", "event=0x02", EXPECTED_SCALE, EXPECTED_UNIT),
                ("energy-ram", "event=0x03", EXPECTED_SCALE, EXPECTED_UNIT),
            ],
        );
        (tree, paths)
    }
    fn opener(values: Vec<Vec<io::Result<u64>>>) -> ScriptedOpener {
        ScriptedOpener {
            values: values.into(),
            fail_on: None,
            opened: 0,
        }
    }
    #[test]
    fn samples_raw_counts_as_i64() {
        let (_tree, paths) = setup();
        let mut opener = opener(vec![
            vec![Ok(4294967296), Ok(4295229440)],
            vec![Ok(65536), Ok(131072)],
        ]);
        let mut backend = PerfRaplBackend::with_opener(&paths, "n", &mut opener).unwrap();
        assert_eq!(
            backend.sample(),
            vec![(1, RawValue::I64(4294967296)), (2, RawValue::I64(65536))]
        );
        assert_eq!(
            backend.sample(),
            vec![(1, RawValue::I64(4295229440)), (2, RawValue::I64(131072))]
        );
        assert_eq!(opener.opened, 2);
    }
    #[test]
    fn unreadable_counter_is_skipped_not_fatal() {
        let (_tree, paths) = setup();
        let mut opener = opener(vec![
            vec![Ok(10), Err(io::ErrorKind::Other.into()), Ok(12)],
            vec![Ok(20), Ok(21), Ok(22)],
        ]);
        let mut backend = PerfRaplBackend::with_opener(&paths, "n", &mut opener).unwrap();
        assert_eq!(backend.sample().len(), 2);
        assert_eq!(backend.sample(), vec![(2, RawValue::I64(21))]);
        assert_eq!(
            backend.sample(),
            vec![(1, RawValue::I64(12)), (2, RawValue::I64(22))]
        );
    }
    #[test]
    fn count_above_i64_range_is_skipped() {
        let (_tree, paths) = setup();
        let mut opener = opener(vec![vec![Ok(u64::MAX)], vec![Ok(i64::MAX as u64)]]);
        let mut backend = PerfRaplBackend::with_opener(&paths, "n", &mut opener).unwrap();
        assert_eq!(backend.sample(), vec![(2, RawValue::I64(i64::MAX))]);
    }
    #[test]
    fn open_failure_fails_the_whole_backend() {
        let (_tree, paths) = setup();
        let mut opener = opener(vec![]);
        opener.fail_on = Some("perf/power/0/energy-ram".into());
        let Err(PerfRaplError::Open {
            source_path,
            source,
        }) = PerfRaplBackend::with_opener(&paths, "n", &mut opener)
        else {
            panic!("must fail the whole backend")
        };
        assert_eq!(source_path, "perf/power/0/energy-ram");
        assert_eq!(source.kind(), io::ErrorKind::PermissionDenied);
        assert_eq!(opener.opened, 2);
    }
    #[test]
    fn clones_share_opened_counters() {
        let (_tree, paths) = setup();
        let mut opener = opener(vec![
            vec![Ok(10), Ok(11), Ok(12)],
            vec![Ok(20), Ok(21), Ok(22)],
        ]);
        let mut backend = PerfRaplBackend::with_opener(&paths, "n", &mut opener).unwrap();
        let mut clone = backend.clone();
        assert_eq!(backend.sample()[0], (1, RawValue::I64(10)));
        clone.begin_capture();
        assert_eq!(clone.sample()[0], (1, RawValue::I64(11)));
        backend.begin_capture();
        assert_eq!(backend.sample()[0], (1, RawValue::I64(12)));
        assert_eq!(opener.opened, 2);
    }
    #[test]
    fn descriptors_validate_as_a_source_set() {
        let (_tree, paths) = setup();
        let backend = PerfRaplBackend::with_opener(&paths, "n", &mut opener(vec![])).unwrap();
        validate_source_set(backend.descriptors()).unwrap();
    }
    #[test]
    fn backwards_raw_counts_are_preserved() {
        let (_tree, paths) = setup();
        let mut backend = PerfRaplBackend::with_opener(
            &paths,
            "n",
            &mut opener(vec![vec![Ok(4294967296), Ok(4294000000)]]),
        )
        .unwrap();
        assert_eq!(backend.sample()[0].1, RawValue::I64(4294967296));
        assert_eq!(backend.sample()[0].1, RawValue::I64(4294000000));
        assert_eq!(backend.descriptors()[0].max_value, None);
    }
}
