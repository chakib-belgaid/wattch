//! Stable source identities and package-scoped hardware resolution metadata.
use super::{
    discovery::{read_trimmed, PmuDiscovery, EXPECTED_SCALE, EXPECTED_UNIT},
    CounterSpec, PerfRaplError, PerfRaplPaths,
};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};
use wattch_core::{EvidenceClass, SamplingMode, SourceDescriptor, SourceKind, Temporality, Unit};

pub struct PerfRaplPlan {
    pub descriptors: Vec<SourceDescriptor>,
    pub specs: Vec<CounterSpec>,
}

pub(crate) fn host_is_virtualized(path: &Path) -> Result<bool, PerfRaplError> {
    let text = read_trimmed(path)?;
    Ok(text
        .lines()
        .filter_map(|line| line.split_once(':'))
        .any(|(key, value)| {
            key.trim() == "flags" && value.split_whitespace().any(|flag| flag == "hypervisor")
        }))
}

pub(crate) fn package_of_cpu(root: &Path, cpu: u32) -> Option<u32> {
    fs::read_to_string(root.join(format!("cpu{cpu}/topology/physical_package_id")))
        .ok()?
        .trim()
        .parse()
        .ok()
}

pub(crate) fn kind_for_event(event: &str) -> SourceKind {
    match event {
        "energy-pkg" => SourceKind::CpuPackageEnergy,
        "energy-cores" | "energy-core" => SourceKind::CpuCoreEnergy,
        "energy-ram" => SourceKind::DramEnergy,
        "energy-psys" => SourceKind::PlatformEnergy,
        _ => SourceKind::Other,
    }
}

pub(crate) fn powercap_zone_name_for(event: &str, package: u32) -> Option<String> {
    Some(match event {
        "energy-pkg" => format!("package-{package}"),
        "energy-core" | "energy-cores" => "core".into(),
        "energy-ram" => "dram".into(),
        "energy-gpu" => "uncore".into(),
        "energy-psys" => {
            if package == 0 {
                "psys".into()
            } else {
                format!("psys-{package}")
            }
        }
        _ => return None,
    })
}

struct Zone {
    path: PathBuf,
    ids: Vec<u32>,
    name: String,
}
fn powercap_zones(root: &Path) -> Vec<Zone> {
    let mut stack = vec![root.to_owned()];
    let mut visited = BTreeSet::new();
    let mut zones = Vec::new();
    while let Some(dir) = stack.pop() {
        let Ok(real) = fs::canonicalize(&dir) else {
            continue;
        };
        if !visited.insert(real) {
            continue;
        }
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            if name == "intel-rapl" {
                stack.push(path);
                continue;
            }
            let Some(suffix) = name.strip_prefix("intel-rapl:") else {
                continue;
            };
            let Ok(ids) = suffix
                .split(':')
                .map(str::parse::<u32>)
                .collect::<Result<Vec<_>, _>>()
            else {
                continue;
            };
            if let Ok(name) = read_trimmed(&path.join("name")) {
                zones.push(Zone {
                    path: path.clone(),
                    ids,
                    name,
                });
            }
            stack.push(path);
        }
    }
    zones.sort_by(|a, b| a.ids.cmp(&b.ids).then(a.path.cmp(&b.path)));
    zones.dedup_by(|a, b| {
        a.ids == b.ids && fs::canonicalize(&a.path).ok() == fs::canonicalize(&b.path).ok()
    });
    zones
}
fn exponent_at(path: &Path) -> Option<u32> {
    let max = read_trimmed(&path.join("max_energy_range_uj"))
        .ok()?
        .parse::<u64>()
        .ok()?;
    if max == 0 {
        return None;
    }
    let esu = (32.0 + (1e6 / max as f64).log2()).round();
    if !(0.0..=32.0).contains(&esu) {
        return None;
    }
    let expected = 2f64.powi(32 - esu as i32) * 1e6;
    ((expected - max as f64).abs() <= max as f64 * 0.001).then_some(esu as u32)
}
pub(crate) fn probe_hardware_unit_exponent(root: &Path, zone_name: &str) -> Option<u32> {
    let zones = powercap_zones(root);
    let mut matches = zones
        .iter()
        .filter(|z| z.ids.len() == 1 && z.name == zone_name);
    let zone = matches.next()?;
    if matches.next().is_some() {
        return None;
    }
    exponent_at(&zone.path)
}
fn resolution_exponent(root: &Path, event: &str, package: u32) -> Option<u32> {
    let name = powercap_zone_name_for(event, package)?;
    if event == "energy-pkg" || event == "energy-psys" {
        return probe_hardware_unit_exponent(root, &name);
    }
    let zones = powercap_zones(root);
    let mut packages = zones
        .iter()
        .filter(|z| z.ids.len() == 1 && z.name == format!("package-{package}"));
    let parent = packages.next()?;
    if packages.next().is_some() {
        return None;
    }
    let mut matches = zones
        .iter()
        .filter(|z| z.ids.len() == 2 && z.ids.starts_with(&parent.ids) && z.name == name);
    let child = matches.next()?;
    if matches.next().is_some() {
        return None;
    }
    exponent_at(&child.path)
}

pub fn build_plan(
    pkg: &PmuDiscovery,
    core: Option<&PmuDiscovery>,
    paths: &PerfRaplPaths,
    node_id: &str,
) -> Result<PerfRaplPlan, PerfRaplError> {
    if host_is_virtualized(&paths.proc_cpuinfo)? {
        return Err(PerfRaplError::VirtualizedHost);
    }
    let mut plan = PerfRaplPlan {
        descriptors: Vec::new(),
        specs: Vec::new(),
    };
    let mut packages = BTreeSet::new();
    for pmu in std::iter::once(pkg).chain(core) {
        let mut instances = BTreeMap::new();
        let mut package_cpus: BTreeMap<u32, Vec<u32>> = BTreeMap::new();
        for &cpu in &pmu.cpus {
            let package = package_of_cpu(&paths.cpu_root, cpu).ok_or_else(|| {
                PerfRaplError::MissingTopology {
                    pmu: pmu.name.clone(),
                    cpu,
                    cpu_root: paths.cpu_root.clone(),
                }
            })?;
            package_cpus.entry(package).or_default().push(cpu);
            let instance = if pmu.name == "power" { package } else { cpu };
            instances
                .entry(instance)
                .and_modify(|value: &mut (u32, u32)| value.1 = value.1.min(cpu))
                .or_insert((package, cpu));
        }
        if pmu.name == "power" {
            for (package, mut cpus) in package_cpus {
                cpus.sort_unstable();
                cpus.dedup();
                if cpus.len() < 2 {
                    continue;
                }
                let dies = cpus
                    .iter()
                    .map(|cpu| {
                        read_trimmed(&paths.cpu_root.join(format!("cpu{cpu}/topology/die_id")))
                            .ok()?
                            .parse::<u32>()
                            .ok()
                    })
                    .collect::<Option<BTreeSet<_>>>();
                // Intel power PMUs can be die-scoped. Only deduplicate when
                // repeated package CPUs are proven to belong to the same die.
                if !matches!(dies, Some(ref ids) if ids.len() == 1) {
                    return Err(PerfRaplError::AmbiguousDieTopology { package, cpus });
                }
            }
        }
        let mut events = pmu.events.iter().collect::<Vec<_>>();
        events.sort_by(|a, b| a.config.cmp(&b.config).then(a.name.cmp(&b.name)));
        if pmu.name == "power" && events.iter().any(|event| event.name == "energy-pkg") {
            packages.extend(instances.keys().copied());
        }
        for (instance, (package, cpu)) in instances {
            for event in &events {
                let local_source_id = plan.descriptors.len() as u32 + 1;
                let source_path = format!("perf/{}/{instance}/{}", pmu.name, event.name);
                let mut labels = BTreeMap::from([
                    ("pmu".into(), pmu.name.clone()),
                    ("pmu_type".into(), pmu.pmu_type.to_string()),
                    ("event".into(), event.name.clone()),
                    ("perf_config".into(), format!("0x{:02x}", event.config)),
                    ("perf_cpu".into(), cpu.to_string()),
                    ("perf_scale".into(), EXPECTED_SCALE.into()),
                    ("perf_unit".into(), EXPECTED_UNIT.into()),
                    (
                        "perf_cpumask".into(),
                        pmu.cpus
                            .iter()
                            .map(u32::to_string)
                            .collect::<Vec<_>>()
                            .join(","),
                    ),
                    (
                        "kernel_rescaled".into(),
                        "2^-32 J fixed point; count starts at 0 when the daemon opens the event"
                            .into(),
                    ),
                ]);
                if let Ok(release) = read_trimmed(Path::new("/proc/sys/kernel/osrelease")) {
                    labels.insert("kernel_release".into(), release);
                }
                if let Some(esu) = resolution_exponent(&paths.powercap_root, &event.name, package) {
                    labels.insert("hardware_energy_unit_exponent".into(), esu.to_string());
                    labels.insert(
                        "hardware_energy_unit_exponent_source".into(),
                        "powercap_max_energy_range_uj".into(),
                    );
                }
                // The arch and powercap PMU providers can use different integer
                // multipliers for the same inferred ESU. Sysfs does not identify
                // that provider, so ESU alone cannot prove the stored-count quantum.
                labels.insert("resolution_source".into(), "unknown".into());
                labels.insert(
                    "resolution_unknown_reason".into(),
                    "perf PMU provider count multiplier is not exposed".into(),
                );
                let parent_source_uid = if event.name != "energy-pkg"
                    && event.name != "energy-psys"
                    && packages.contains(&package)
                {
                    Some(format!("perf-rapl://{node_id}/power/{package}/energy-pkg"))
                } else {
                    None
                };
                plan.descriptors.push(SourceDescriptor {
                    local_source_id,
                    source_uid: format!(
                        "perf-rapl://{node_id}/{}/{instance}/{}",
                        pmu.name, event.name
                    ),
                    node_id: node_id.into(),
                    backend: "linux-perf-rapl".into(),
                    kind: kind_for_event(&event.name),
                    unit: Unit::JouleTwoPowMinus32,
                    temporality: Temporality::Cumulative,
                    evidence_class: EvidenceClass::RawHardwareCounter,
                    source_path: source_path.clone(),
                    parent_source_uid,
                    clock_domain: "monotonic".into(),
                    sampling_mode: SamplingMode::Polled,
                    nominal_period_ns: None,
                    max_value: None,
                    resolution: None,
                    labels,
                });
                plan.specs.push(CounterSpec {
                    local_source_id,
                    source_path,
                    pmu_type: pmu.pmu_type,
                    config: event.config,
                    cpu,
                });
            }
        }
    }
    Ok(plan)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::perf_rapl::{
        discovery::{EnergyEvent, PmuDiscovery},
        test_support::TestTree,
        PerfRaplPaths,
    };
    use std::fs;
    use wattch_core::validate_source_set;

    pub(crate) fn paths(root: &Path) -> PerfRaplPaths {
        let paths = PerfRaplPaths {
            event_source_root: root.join("pmu"),
            cpu_root: root.join("cpu"),
            powercap_root: root.join("powercap"),
            proc_cpuinfo: root.join("cpuinfo"),
        };
        fs::write(&paths.proc_cpuinfo, "flags\t: fpu sse\n").unwrap();
        fake_cpu_topology(&paths.cpu_root, &[(0, 0), (1, 0), (8, 1)]);
        paths
    }
    pub(crate) fn fake_cpu_topology(root: &Path, topology: &[(u32, u32)]) {
        for (cpu, pkg) in topology {
            let dir = root.join(format!("cpu{cpu}/topology"));
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("physical_package_id"), pkg.to_string()).unwrap();
            fs::write(dir.join("die_id"), "0").unwrap();
        }
    }
    fn pmu() -> PmuDiscovery {
        PmuDiscovery {
            name: "power".into(),
            pmu_type: 23,
            cpus: vec![0, 8],
            events: vec![
                EnergyEvent {
                    name: "energy-cores".into(),
                    config: 1,
                },
                EnergyEvent {
                    name: "energy-pkg".into(),
                    config: 2,
                },
                EnergyEvent {
                    name: "energy-ram".into(),
                    config: 3,
                },
                EnergyEvent {
                    name: "energy-psys".into(),
                    config: 5,
                },
            ],
        }
    }
    fn zone(root: &Path, dir: &str, name: &str, max: u64) {
        let dir = root.join(dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("name"), name).unwrap();
        fs::write(dir.join("max_energy_range_uj"), max.to_string()).unwrap();
    }
    #[test]
    fn builds_package_hierarchy_with_fixed_point_unit() {
        let tree = TestTree::new("descriptors");
        let paths = paths(&tree.0);
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        assert_eq!(plan.descriptors.len(), 8);
        assert_eq!(plan.specs.len(), 8);
        validate_source_set(&plan.descriptors).unwrap();
        for (index, (d, s)) in plan.descriptors.iter().zip(&plan.specs).enumerate() {
            assert_eq!(d.local_source_id, index as u32 + 1);
            assert_eq!(d.local_source_id, s.local_source_id);
            assert_eq!(d.source_path, s.source_path);
            assert_eq!(d.unit, Unit::JouleTwoPowMinus32);
            assert_eq!(d.max_value, None);
            assert_eq!(d.evidence_class, EvidenceClass::RawHardwareCounter);
            assert_eq!(d.temporality, Temporality::Cumulative);
            assert_eq!(d.backend, "linux-perf-rapl");
            assert_eq!(s.cpu, if index < 4 { 0 } else { 8 });
            if d.labels["event"] == "energy-pkg" {
                assert_eq!(d.parent_source_uid, None);
                assert_eq!(d.kind, SourceKind::CpuPackageEnergy);
            } else if d.labels["event"] == "energy-psys" {
                assert_eq!(d.parent_source_uid, None);
                assert_eq!(d.kind, SourceKind::PlatformEnergy);
            } else {
                assert_eq!(
                    d.parent_source_uid,
                    Some(format!(
                        "perf-rapl://n/power/{}/energy-pkg",
                        if index < 4 { 0 } else { 1 }
                    ))
                );
            }
        }
    }
    #[test]
    fn exponent_probed_without_assuming_perf_resolution() {
        let tree = TestTree::new("resolution");
        let paths = paths(&tree.0);
        zone(
            &paths.powercap_root,
            "intel-rapl/intel-rapl:0",
            "package-0",
            65_532_611_002,
        );
        zone(
            &paths.powercap_root,
            "intel-rapl/intel-rapl:0/intel-rapl:0:0",
            "dram",
            65_532_611_002,
        );
        zone(
            &paths.powercap_root,
            "intel-rapl/intel-rapl:1",
            "package-1",
            262_143_328_911,
        );
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        for d in plan
            .descriptors
            .iter()
            .filter(|d| ["energy-pkg", "energy-ram"].contains(&d.labels["event"].as_str()))
        {
            if d.source_path.contains("/0/") {
                assert_eq!(d.resolution, None);
                assert_eq!(d.labels["hardware_energy_unit_exponent"], "16");
                assert_eq!(
                    d.labels["hardware_energy_unit_exponent_source"],
                    "powercap_max_energy_range_uj"
                );
            } else if d.labels["event"] == "energy-pkg" {
                assert_eq!(d.resolution, None);
                assert_eq!(d.labels["hardware_energy_unit_exponent"], "14");
            } else {
                assert_eq!(
                    d.resolution, None,
                    "must not probe another package's DRAM zone"
                );
            }
        }
    }
    #[test]
    fn resolution_unknown_when_powercap_absent() {
        let tree = TestTree::new("no-powercap");
        let paths = paths(&tree.0);
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        for d in plan.descriptors {
            assert_eq!(d.resolution, None);
            assert_eq!(d.labels["resolution_source"], "unknown");
        }
    }
    #[test]
    fn power_core_sources_parent_to_their_package() {
        let tree = TestTree::new("core-parent");
        let paths = paths(&tree.0);
        let core = PmuDiscovery {
            name: "power_core".into(),
            pmu_type: 24,
            cpus: vec![0, 1, 8],
            events: vec![EnergyEvent {
                name: "energy-core".into(),
                config: 1,
            }],
        };
        let plan = build_plan(&pmu(), Some(&core), &paths, "n").unwrap();
        let d = plan.descriptors.last().unwrap();
        assert_eq!(d.source_path, "perf/power_core/8/energy-core");
        assert_eq!(d.kind, SourceKind::CpuCoreEnergy);
        assert_eq!(
            d.parent_source_uid.as_deref(),
            Some("perf-rapl://n/power/1/energy-pkg")
        );
        validate_source_set(&plan.descriptors).unwrap();
    }
    #[test]
    fn missing_topology_is_an_error() {
        let tree = TestTree::new("no-topology");
        let paths = paths(&tree.0);
        fs::remove_dir_all(paths.cpu_root.join("cpu8")).unwrap();
        assert!(matches!(
            build_plan(&pmu(), None, &paths, "n"),
            Err(PerfRaplError::MissingTopology { cpu: 8, .. })
        ));
    }
    #[test]
    fn virtualized_host_is_refused() {
        let tree = TestTree::new("vm");
        let paths = paths(&tree.0);
        fs::write(&paths.proc_cpuinfo, "flags : sse hypervisor fpu\n").unwrap();
        assert!(matches!(
            build_plan(&pmu(), None, &paths, "n"),
            Err(PerfRaplError::VirtualizedHost)
        ));
        fs::write(&paths.proc_cpuinfo, "flags : nonhypervisor fpu\n").unwrap();
        assert!(!host_is_virtualized(&paths.proc_cpuinfo).unwrap());
    }
    #[test]
    fn esu_probe_rejects_inconsistent_range() {
        let tree = TestTree::new("bad-esu");
        let paths = paths(&tree.0);
        zone(&paths.powercap_root, "intel-rapl:0", "package-0", 12345);
        assert_eq!(
            probe_hardware_unit_exponent(&paths.powercap_root, "package-0"),
            None
        );
    }

    #[test]
    fn rejects_package_cpumask_spanning_multiple_dies() {
        let tree = TestTree::new("multi-die");
        let paths = paths(&tree.0);
        let mut pkg = pmu();
        pkg.cpus = vec![0, 1];
        for (cpu, die) in [(0, 0), (1, 1)] {
            fs::write(
                paths.cpu_root.join(format!("cpu{cpu}/topology/die_id")),
                die.to_string(),
            )
            .unwrap();
        }
        let result = build_plan(&pkg, None, &paths, "n");
        assert!(
            result.is_err(),
            "multiple die-scoped counters must not collapse into one package"
        );
        assert!(result.err().unwrap().to_string().contains("die"));
    }

    #[test]
    fn rejects_deduplication_when_die_metadata_is_missing() {
        let tree = TestTree::new("unknown-die");
        let paths = paths(&tree.0);
        let mut pkg = pmu();
        pkg.cpus = vec![0, 1];
        let _ = fs::remove_file(paths.cpu_root.join("cpu1/topology/die_id"));
        assert!(
            build_plan(&pkg, None, &paths, "n").is_err(),
            "cannot guess whether these are distinct dies"
        );
    }

    #[test]
    fn single_representative_does_not_require_die_metadata() {
        let tree = TestTree::new("single-representative");
        let paths = paths(&tree.0);
        fs::remove_file(paths.cpu_root.join("cpu0/topology/die_id")).unwrap();
        fs::remove_file(paths.cpu_root.join("cpu8/topology/die_id")).unwrap();
        assert!(build_plan(&pmu(), None, &paths, "n").is_ok());
    }

    #[test]
    fn provider_dependent_perf_quantum_remains_unknown() {
        let tree = TestTree::new("provider-quantum");
        let paths = paths(&tree.0);
        zone(
            &paths.powercap_root,
            "intel-rapl:0",
            "package-0",
            65_535_999_716,
        );
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        let pkg = plan
            .descriptors
            .iter()
            .find(|s| s.source_path == "perf/power/0/energy-pkg")
            .unwrap();
        assert_eq!(
            pkg.resolution, None,
            "powercap-provider quantum can be 65535, not 65536"
        );
    }

    #[test]
    fn psys_metadata_is_scoped_to_its_package() {
        let tree = TestTree::new("psys-package");
        let paths = paths(&tree.0);
        zone(&paths.powercap_root, "intel-rapl:2", "psys", 65_532_611_002);
        zone(
            &paths.powercap_root,
            "intel-rapl:3",
            "psys-1",
            262_143_328_911,
        );
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        let psys = |package| {
            plan.descriptors
                .iter()
                .find(|s| s.source_path == format!("perf/power/{package}/energy-psys"))
                .unwrap()
        };
        assert_eq!(psys(0).labels["hardware_energy_unit_exponent"], "16");
        assert_eq!(psys(1).labels["hardware_energy_unit_exponent"], "14");
        fs::remove_dir_all(paths.powercap_root.join("intel-rapl:3")).unwrap();
        let plan = build_plan(&pmu(), None, &paths, "n").unwrap();
        let psys = plan
            .descriptors
            .iter()
            .find(|s| s.source_path == "perf/power/1/energy-psys")
            .unwrap();
        assert!(
            !psys.labels.contains_key("hardware_energy_unit_exponent"),
            "must not borrow package-0 PSYS metadata"
        );
    }

    #[test]
    fn package_cpumask_selects_one_representative_per_package() {
        let tree = TestTree::new("all-package-cpus");
        let paths = paths(&tree.0);
        let mut pmu = pmu();
        pmu.cpus = vec![8, 1, 0];
        let plan = build_plan(&pmu, None, &paths, "n").unwrap();
        assert_eq!(plan.descriptors.len(), 8);
        assert_eq!(plan.specs[0].cpu, 0);
        validate_source_set(&plan.descriptors).unwrap();
    }
}
