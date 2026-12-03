//! Discover only the kernel-published power PMUs; never guess encodings or units.
use super::PerfRaplError;
use std::{collections::BTreeSet, fs, path::Path};

pub const EXPECTED_SCALE: &str = "2.3283064365386962890625e-10";
pub const EXPECTED_UNIT: &str = "Joules";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EnergyEvent {
    pub name: String,
    pub config: u64,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PmuDiscovery {
    pub name: String,
    pub pmu_type: u32,
    pub cpus: Vec<u32>,
    pub events: Vec<EnergyEvent>,
}

pub(super) fn read_trimmed(path: &Path) -> Result<String, PerfRaplError> {
    fs::read_to_string(path)
        .map(|s| s.trim().to_owned())
        .map_err(|source| PerfRaplError::Read {
            path: path.to_owned(),
            source,
        })
}

pub(crate) fn parse_cpu_list(text: &str) -> Option<Vec<u32>> {
    let mut cpus = BTreeSet::new();
    for part in text.trim().split(',') {
        let (start, end) = match part.split_once('-') {
            Some((start, end)) => (start.parse::<u32>().ok()?, end.parse::<u32>().ok()?),
            None => {
                let cpu = part.parse::<u32>().ok()?;
                (cpu, cpu)
            }
        };
        // Bound expansion of malformed sysfs fixtures and fit perf's signed CPU ABI.
        if start > end || end > i32::MAX as u32 || end - start > 1_048_576 {
            return None;
        }
        cpus.extend(start..=end);
        if cpus.len() > 1_048_576 {
            return None;
        }
    }
    if cpus.is_empty() {
        None
    } else {
        Some(cpus.into_iter().collect())
    }
}

pub(crate) fn parse_event_config(text: &str) -> Option<u64> {
    let config = u64::from_str_radix(text.trim().strip_prefix("event=0x")?, 16).ok()?;
    (config <= 0xff).then_some(config)
}

fn discover_pmu(root: &Path, name: &str) -> Result<PmuDiscovery, PerfRaplError> {
    let dir = root.join(name);
    let type_path = dir.join("type");
    let content = read_trimmed(&type_path)?;
    let pmu_type = content.parse().map_err(|_| PerfRaplError::Parse {
        path: type_path,
        content,
    })?;
    let cpumask = dir.join("cpumask");
    let content = read_trimmed(&cpumask).unwrap_or_default();
    let cpus = parse_cpu_list(&content).ok_or(PerfRaplError::Parse {
        path: cpumask,
        content,
    })?;
    let events_dir = dir.join("events");
    let entries = fs::read_dir(&events_dir).map_err(|source| PerfRaplError::Read {
        path: events_dir.clone(),
        source,
    })?;
    let mut events = Vec::new();
    for entry in entries {
        let entry = entry.map_err(|source| PerfRaplError::Read {
            path: events_dir.clone(),
            source,
        })?;
        let event = entry.file_name().to_string_lossy().into_owned();
        if !event.starts_with("energy-") || event.contains('.') {
            continue;
        }
        let content = read_trimmed(&entry.path())?;
        let config = parse_event_config(&content).ok_or_else(|| PerfRaplError::Parse {
            path: entry.path(),
            content,
        })?;
        let scale = read_trimmed(&events_dir.join(format!("{event}.scale")))?;
        let unit = read_trimmed(&events_dir.join(format!("{event}.unit")))?;
        if scale != EXPECTED_SCALE || unit != EXPECTED_UNIT {
            return Err(PerfRaplError::UnexpectedScale {
                pmu: name.to_owned(),
                event,
                scale,
                unit,
            });
        }
        events.push(EnergyEvent {
            name: event,
            config,
        });
    }
    if events.is_empty() {
        return Err(PerfRaplError::NoEnergyEvents {
            pmu: name.to_owned(),
        });
    }
    events.sort_by(|a, b| a.config.cmp(&b.config).then(a.name.cmp(&b.name)));
    Ok(PmuDiscovery {
        name: name.to_owned(),
        pmu_type,
        cpus,
        events,
    })
}

pub fn discover(root: &Path) -> Result<(PmuDiscovery, Option<PmuDiscovery>), PerfRaplError> {
    if !root.is_dir() {
        return Err(PerfRaplError::MissingRoot(root.to_owned()));
    }
    if !root.join("power").is_dir() {
        return Err(PerfRaplError::NoPowerPmu(root.to_owned()));
    }
    let power = discover_pmu(root, "power")?;
    let core = if root.join("power_core").exists() {
        Some(discover_pmu(root, "power_core")?)
    } else {
        None
    };
    Ok((power, core))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::perf_rapl::test_support::TestTree;
    use crate::perf_rapl::PerfRaplError;
    use std::{fs, path::Path};

    pub(crate) fn fake_pmu(
        root: &Path,
        name: &str,
        type_: u32,
        cpus: &str,
        events: &[(&str, &str, &str, &str)],
    ) {
        let dir = root.join(name);
        fs::create_dir_all(dir.join("events")).unwrap();
        fs::write(dir.join("type"), type_.to_string()).unwrap();
        fs::write(dir.join("cpumask"), cpus).unwrap();
        for (event, config, scale, unit) in events {
            fs::write(dir.join("events").join(event), config).unwrap();
            fs::write(dir.join("events").join(format!("{event}.scale")), scale).unwrap();
            fs::write(dir.join("events").join(format!("{event}.unit")), unit).unwrap();
        }
    }

    fn package(root: &Path) {
        fake_pmu(
            root,
            "power",
            23,
            "0,8",
            &[
                ("energy-pkg", "event=0x02", EXPECTED_SCALE, EXPECTED_UNIT),
                ("energy-cores", "event=0x01", EXPECTED_SCALE, EXPECTED_UNIT),
                ("energy-ram", "event=0x03", EXPECTED_SCALE, EXPECTED_UNIT),
                ("energy-psys", "event=0x05", EXPECTED_SCALE, EXPECTED_UNIT),
            ],
        );
    }

    #[test]
    fn discovers_power_pmu_events_type_and_cpus() {
        let tree = TestTree::new("discovery");
        package(&tree.0);
        let (pmu, core) = discover(&tree.0).unwrap();
        assert_eq!(pmu.pmu_type, 23);
        assert_eq!(pmu.cpus, [0, 8]);
        assert_eq!(
            pmu.events.iter().map(|e| e.config).collect::<Vec<_>>(),
            [1, 2, 3, 5]
        );
        assert_eq!(pmu.events[1].name, "energy-pkg");
        assert!(core.is_none());
    }
    #[test]
    fn discovers_optional_power_core_pmu() {
        let tree = TestTree::new("core");
        package(&tree.0);
        fake_pmu(
            &tree.0,
            "power_core",
            24,
            "0-3",
            &[("energy-core", "event=0x01", EXPECTED_SCALE, EXPECTED_UNIT)],
        );
        let core = discover(&tree.0).unwrap().1.unwrap();
        assert_eq!(core.cpus, [0, 1, 2, 3]);
        assert_eq!(core.pmu_type, 24);
    }
    #[test]
    fn rejects_unexpected_scale_and_unit() {
        for (scale, unit) in [("1.0e-6", EXPECTED_UNIT), (EXPECTED_SCALE, "mJ")] {
            let tree = TestTree::new("bad-scale");
            fake_pmu(
                &tree.0,
                "power",
                23,
                "0",
                &[("energy-pkg", "event=0x02", scale, unit)],
            );
            let err = discover(&tree.0).unwrap_err();
            assert!(
                matches!(&err, PerfRaplError::UnexpectedScale { event, .. } if event == "energy-pkg")
            );
            assert!(err.to_string().contains(scale));
            assert!(err.to_string().contains(unit));
        }
    }
    #[test]
    fn missing_power_pmu_is_an_error() {
        let tree = TestTree::new("missing");
        assert!(matches!(
            discover(&tree.0),
            Err(PerfRaplError::NoPowerPmu(_))
        ));
        assert!(matches!(
            discover(&tree.0.join("absent")),
            Err(PerfRaplError::MissingRoot(_))
        ));
    }
    #[test]
    fn ignores_non_energy_event_files() {
        let tree = TestTree::new("ignored");
        package(&tree.0);
        fs::write(tree.0.join("power/events/foo"), "something").unwrap();
        assert_eq!(discover(&tree.0).unwrap().0.events.len(), 4);
    }
    #[test]
    fn parses_cpu_list_ranges() {
        assert_eq!(parse_cpu_list("0-3,8\n"), Some(vec![0, 1, 2, 3, 8]));
        assert_eq!(parse_cpu_list("8,0,8"), Some(vec![0, 8]));
        for bad in ["", "x", "3-1", "0,,1", "0-4294967295"] {
            assert_eq!(parse_cpu_list(bad), None);
        }
        assert_eq!(parse_event_config("event=0x02\n"), Some(2));
        for bad in ["event=2", "event=0x100", "umask=0x02", "event=0x02,foo=1"] {
            assert_eq!(parse_event_config(bad), None);
        }
    }
    #[test]
    fn rejects_empty_events_and_invalid_cpu_masks() {
        let tree = TestTree::new("invalid");
        fake_pmu(&tree.0, "power", 23, "0", &[]);
        assert!(matches!(
            discover(&tree.0),
            Err(PerfRaplError::NoEnergyEvents { .. })
        ));
        fs::write(tree.0.join("power/cpumask"), "garbage").unwrap();
        assert!(
            matches!(discover(&tree.0), Err(PerfRaplError::Parse { path, .. }) if path.ends_with("cpumask"))
        );
        fs::remove_file(tree.0.join("power/cpumask")).unwrap();
        assert!(
            matches!(discover(&tree.0), Err(PerfRaplError::Parse { path, .. }) if path.ends_with("cpumask"))
        );
    }
}
