//! NVIDIA NVML power, cumulative energy, and GPU context telemetry backend.
//!
//! Discovery and descriptor planning stay platform-independent and testable
//! through [`NvmlProvider`] / [`NvmlDeviceHandle`]. On Linux, [`linux`] loads
//! `libnvidia-ml.so.1` dynamically at runtime via `nvml-wrapper` (`libloading`),
//! so hosts without NVIDIA drivers still run `wattch-powerd` cleanly.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, Mutex};
use std::time::Instant;
use thiserror::Error;
use tracing::warn;
use wattch_core::{
    validate_source_set, EvidenceClass, RawValue, SamplingMode, SourceDescriptor, SourceKind,
    Temporality, Unit,
};
use wattch_daemon::{AcquiredReading, SampleBackend};

#[cfg(target_os = "linux")]
pub mod linux;

const MHZ_TO_HZ: i64 = 1_000_000;

#[derive(Debug, Error)]
pub enum NvmlError {
    #[error("NVIDIA NVML unavailable: {0}")]
    Unavailable(String),

    #[error("NVIDIA NVML reported no GPU devices")]
    NoDevices,

    #[error("no NVIDIA GPU exposed a readable power or energy source")]
    NoSupportedSources,

    #[error("invalid NVIDIA NVML descriptors: {0}")]
    InvalidSources(#[from] wattch_core::Error),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum NvmlReadError {
    NotSupported,
    Failed(String),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GpuDeviceInfo {
    pub index: u32,
    pub uuid: String,
    pub name: String,
    pub pci_bus_id: String,
    pub driver_version: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GpuUtilization {
    pub gpu_percent: u32,
    pub memory_percent: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct GpuMemoryInfo {
    pub used_bytes: u64,
    pub total_bytes: u64,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct GpuReadRequest {
    pub energy: bool,
    pub power: bool,
    pub sm_clock: bool,
    pub mem_clock: bool,
    pub temperature: bool,
    pub utilization: bool,
    pub memory: bool,
}

impl GpuReadRequest {
    pub fn any(self) -> bool {
        self.energy
            || self.power
            || self.sm_clock
            || self.mem_clock
            || self.temperature
            || self.utilization
            || self.memory
    }
}

#[derive(Clone, Debug, Default)]
pub struct GpuReadResults {
    pub energy: Option<(Result<u64, NvmlReadError>, Instant)>,
    pub power: Option<(Result<u32, NvmlReadError>, Instant)>,
    pub sm_clock: Option<(Result<u32, NvmlReadError>, Instant)>,
    pub mem_clock: Option<(Result<u32, NvmlReadError>, Instant)>,
    pub temperature: Option<(Result<u32, NvmlReadError>, Instant)>,
    pub utilization: Option<(Result<GpuUtilization, NvmlReadError>, Instant)>,
    pub memory: Option<(Result<GpuMemoryInfo, NvmlReadError>, Instant)>,
}

/// Raw per-GPU NVML reader. Tests supply scripted handles.
pub trait NvmlDeviceHandle: Send {
    fn info(&self) -> &GpuDeviceInfo;
    fn total_energy_mj(&mut self) -> Result<u64, NvmlReadError>;
    fn power_usage_mw(&mut self) -> Result<u32, NvmlReadError>;
    fn sm_clock_mhz(&mut self) -> Result<u32, NvmlReadError>;
    fn mem_clock_mhz(&mut self) -> Result<u32, NvmlReadError>;
    fn temperature_c(&mut self) -> Result<u32, NvmlReadError>;
    fn utilization_rates(&mut self) -> Result<GpuUtilization, NvmlReadError>;
    fn memory_info(&mut self) -> Result<GpuMemoryInfo, NvmlReadError>;

    /// Read all requested metrics for one tick. Linux overrides this to look up
    /// the NVML device handle once per GPU per tick instead of once per metric.
    fn read_selected(&mut self, req: GpuReadRequest) -> GpuReadResults {
        let mut out = GpuReadResults::default();
        if req.energy {
            let res = self.total_energy_mj();
            out.energy = Some((res, Instant::now()));
        }
        if req.power {
            let res = self.power_usage_mw();
            out.power = Some((res, Instant::now()));
        }
        if req.sm_clock {
            let res = self.sm_clock_mhz();
            out.sm_clock = Some((res, Instant::now()));
        }
        if req.mem_clock {
            let res = self.mem_clock_mhz();
            out.mem_clock = Some((res, Instant::now()));
        }
        if req.temperature {
            let res = self.temperature_c();
            out.temperature = Some((res, Instant::now()));
        }
        if req.utilization {
            let res = self.utilization_rates();
            out.utilization = Some((res, Instant::now()));
        }
        if req.memory {
            let res = self.memory_info();
            out.memory = Some((res, Instant::now()));
        }
        out
    }
}

/// NVML discovery boundary.
pub trait NvmlProvider {
    fn discover(&mut self) -> Result<Vec<Box<dyn NvmlDeviceHandle>>, NvmlError>;
}

#[derive(Clone, Copy, Debug, Default)]
struct GpuChannelIds {
    energy: Option<u32>,
    power: Option<u32>,
    sm_clock: Option<u32>,
    mem_clock: Option<u32>,
    temperature: Option<u32>,
    util_gpu: Option<u32>,
    util_mem: Option<u32>,
    mem_used: Option<u32>,
    mem_total: Option<u32>,
}

struct OpenedGpu {
    handle: Box<dyn NvmlDeviceHandle>,
    channels: GpuChannelIds,
}

/// Probe-once NVIDIA NVML backend; connection clones share the same NVML handles.
#[derive(Clone)]
pub struct NvidiaNvmlBackend {
    descriptors: Vec<SourceDescriptor>,
    devices: Arc<Mutex<Vec<OpenedGpu>>>,
}

impl NvidiaNvmlBackend {
    /// Discover NVIDIA GPUs on the local Linux host using dynamic NVML loading.
    pub fn new(node_id: &str) -> Result<Self, NvmlError> {
        #[cfg(target_os = "linux")]
        {
            let mut provider = linux::LinuxNvmlProvider;
            Self::with_provider(node_id, &mut provider)
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = node_id;
            Err(NvmlError::Unavailable(
                "nvidia-nvml backend is only supported on Linux".to_string(),
            ))
        }
    }

    /// Discover GPUs through an injected [`NvmlProvider`] (used by tests and Linux entry).
    pub fn with_provider(
        node_id: &str,
        provider: &mut dyn NvmlProvider,
    ) -> Result<Self, NvmlError> {
        let handles = provider.discover()?;
        if handles.is_empty() {
            return Err(NvmlError::NoDevices);
        }

        let mut descriptors = Vec::new();
        let mut devices = Vec::with_capacity(handles.len());
        let mut has_power_or_energy = false;

        for mut handle in handles {
            let info = handle.info().clone();
            let mut channels = GpuChannelIds::default();

            if let Ok(energy_mj) = handle.total_energy_mj() {
                if i64::try_from(energy_mj).is_ok() {
                    let id = next_id(&descriptors)?;
                    let mut labels = base_labels(&info);
                    labels.insert(
                        "nvml_api".to_string(),
                        "nvmlDeviceGetTotalEnergyConsumption".to_string(),
                    );
                    descriptors.push(make_descriptor(
                        id,
                        node_id,
                        &format!("gpu/{}/energy", info.index),
                        SourceKind::GpuEnergy,
                        Unit::Millijoule,
                        Temporality::Cumulative,
                        None,
                        labels,
                    ));
                    channels.energy = Some(id);
                    has_power_or_energy = true;
                } else {
                    warn!(
                        gpu_index = info.index,
                        value = energy_mj,
                        "NVML energy counter exceeds i64::MAX during probe; omitting source"
                    );
                }
            }

            if handle.power_usage_mw().is_ok() {
                let id = next_id(&descriptors)?;
                let mut labels = base_labels(&info);
                labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetPowerUsage".to_string(),
                );
                labels.insert(
                    "nvml_power_semantics".to_string(),
                    "driver_or_board_windowed".to_string(),
                );
                descriptors.push(make_descriptor(
                    id,
                    node_id,
                    &format!("gpu/{}/power", info.index),
                    SourceKind::GpuPower,
                    Unit::Milliwatt,
                    Temporality::Instant,
                    None,
                    labels,
                ));
                channels.power = Some(id);
                has_power_or_energy = true;
            }

            if handle.sm_clock_mhz().is_ok() {
                let id = next_id(&descriptors)?;
                let mut labels = base_labels(&info);
                labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetClockInfo(SM)".to_string(),
                );
                labels.insert("clock_domain".to_string(), "sm".to_string());
                labels.insert("native_unit".to_string(), "megahertz".to_string());
                labels.insert("conversion".to_string(), "mhz_to_hz".to_string());
                descriptors.push(make_descriptor(
                    id,
                    node_id,
                    &format!("gpu/{}/clock/sm", info.index),
                    SourceKind::PStateFrequency,
                    Unit::Hertz,
                    Temporality::Gauge,
                    Some(MHZ_TO_HZ as f64),
                    labels,
                ));
                channels.sm_clock = Some(id);
            }

            if handle.mem_clock_mhz().is_ok() {
                let id = next_id(&descriptors)?;
                let mut labels = base_labels(&info);
                labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetClockInfo(MEM)".to_string(),
                );
                labels.insert("clock_domain".to_string(), "memory".to_string());
                labels.insert("native_unit".to_string(), "megahertz".to_string());
                labels.insert("conversion".to_string(), "mhz_to_hz".to_string());
                descriptors.push(make_descriptor(
                    id,
                    node_id,
                    &format!("gpu/{}/clock/memory", info.index),
                    SourceKind::PStateFrequency,
                    Unit::Hertz,
                    Temporality::Gauge,
                    Some(MHZ_TO_HZ as f64),
                    labels,
                ));
                channels.mem_clock = Some(id);
            }

            if handle.temperature_c().is_ok() {
                let id = next_id(&descriptors)?;
                let mut labels = base_labels(&info);
                labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetTemperature(GPU)".to_string(),
                );
                labels.insert("sensor".to_string(), "gpu_die".to_string());
                descriptors.push(make_descriptor(
                    id,
                    node_id,
                    &format!("gpu/{}/temperature", info.index),
                    SourceKind::Other,
                    Unit::Celsius,
                    Temporality::Gauge,
                    Some(1.0),
                    labels,
                ));
                channels.temperature = Some(id);
            }

            if handle.utilization_rates().is_ok() {
                let gpu_id = next_id(&descriptors)?;
                let mut gpu_labels = base_labels(&info);
                gpu_labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetUtilizationRates".to_string(),
                );
                gpu_labels.insert("utilization_domain".to_string(), "gpu".to_string());
                descriptors.push(make_descriptor(
                    gpu_id,
                    node_id,
                    &format!("gpu/{}/utilization/gpu", info.index),
                    SourceKind::Other,
                    Unit::Percent,
                    Temporality::Gauge,
                    Some(1.0),
                    gpu_labels,
                ));
                channels.util_gpu = Some(gpu_id);

                let mem_id = next_id(&descriptors)?;
                let mut mem_labels = base_labels(&info);
                mem_labels.insert(
                    "nvml_api".to_string(),
                    "nvmlDeviceGetUtilizationRates".to_string(),
                );
                mem_labels.insert("utilization_domain".to_string(), "memory".to_string());
                descriptors.push(make_descriptor(
                    mem_id,
                    node_id,
                    &format!("gpu/{}/utilization/memory", info.index),
                    SourceKind::Other,
                    Unit::Percent,
                    Temporality::Gauge,
                    Some(1.0),
                    mem_labels,
                ));
                channels.util_mem = Some(mem_id);
            }

            if let Ok(mem) = handle.memory_info() {
                if i64::try_from(mem.used_bytes).is_ok() {
                    let used_id = next_id(&descriptors)?;
                    let mut used_labels = base_labels(&info);
                    used_labels.insert(
                        "nvml_api".to_string(),
                        "nvmlDeviceGetMemoryInfo".to_string(),
                    );
                    used_labels.insert("memory_field".to_string(), "used".to_string());
                    descriptors.push(make_descriptor(
                        used_id,
                        node_id,
                        &format!("gpu/{}/memory/used", info.index),
                        SourceKind::Other,
                        Unit::Byte,
                        Temporality::Gauge,
                        Some(1.0),
                        used_labels,
                    ));
                    channels.mem_used = Some(used_id);
                }

                if i64::try_from(mem.total_bytes).is_ok() {
                    let total_id = next_id(&descriptors)?;
                    let mut total_labels = base_labels(&info);
                    total_labels.insert(
                        "nvml_api".to_string(),
                        "nvmlDeviceGetMemoryInfo".to_string(),
                    );
                    total_labels.insert("memory_field".to_string(), "total".to_string());
                    descriptors.push(make_descriptor(
                        total_id,
                        node_id,
                        &format!("gpu/{}/memory/total", info.index),
                        SourceKind::Other,
                        Unit::Byte,
                        Temporality::Gauge,
                        Some(1.0),
                        total_labels,
                    ));
                    channels.mem_total = Some(total_id);
                }
            }

            devices.push(OpenedGpu { handle, channels });
        }

        if !has_power_or_energy {
            return Err(NvmlError::NoSupportedSources);
        }

        validate_source_set(&descriptors)?;
        Ok(Self {
            descriptors,
            devices: Arc::new(Mutex::new(devices)),
        })
    }

    fn collect(&mut self, selected: Option<&BTreeSet<u32>>) -> Vec<AcquiredReading> {
        let Ok(mut devices) = self.devices.lock() else {
            warn!("nvidia-nvml device mutex poisoned; omitting tick");
            return Vec::new();
        };

        let is_wanted = |id: Option<u32>| -> Option<u32> {
            let id = id?;
            match selected {
                Some(filter) if !filter.contains(&id) => None,
                _ => Some(id),
            }
        };

        let mut readings = Vec::with_capacity(self.descriptors.len());
        for gpu in devices.iter_mut() {
            let gpu_index = gpu.handle.info().index;

            let want_energy = is_wanted(gpu.channels.energy);
            let want_power = is_wanted(gpu.channels.power);
            let want_sm_clock = is_wanted(gpu.channels.sm_clock);
            let want_mem_clock = is_wanted(gpu.channels.mem_clock);
            let want_temp = is_wanted(gpu.channels.temperature);
            let want_util_gpu = is_wanted(gpu.channels.util_gpu);
            let want_util_mem = is_wanted(gpu.channels.util_mem);
            let want_mem_used = is_wanted(gpu.channels.mem_used);
            let want_mem_total = is_wanted(gpu.channels.mem_total);

            let req = GpuReadRequest {
                energy: want_energy.is_some(),
                power: want_power.is_some(),
                sm_clock: want_sm_clock.is_some(),
                mem_clock: want_mem_clock.is_some(),
                temperature: want_temp.is_some(),
                utilization: want_util_gpu.is_some() || want_util_mem.is_some(),
                memory: want_mem_used.is_some() || want_mem_total.is_some(),
            };
            if !req.any() {
                continue;
            }

            let tick = gpu.handle.read_selected(req);

            if let (Some(id), Some((res, acquired_at))) = (want_energy, tick.energy) {
                match res {
                    Ok(mj) => match i64::try_from(mj) {
                        Ok(val) => {
                            readings.push(AcquiredReading::new(
                                id,
                                RawValue::I64(val),
                                acquired_at,
                            ));
                        }
                        Err(_) => warn!(
                            gpu_index,
                            value = mj,
                            "NVML energy counter exceeds i64::MAX; skipping reading"
                        ),
                    },
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML energy read failed; skipping reading"
                    ),
                }
            }

            if let (Some(id), Some((res, acquired_at))) = (want_power, tick.power) {
                match res {
                    Ok(mw) => {
                        readings.push(AcquiredReading::new(
                            id,
                            RawValue::I64(i64::from(mw)),
                            acquired_at,
                        ));
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML power read failed; skipping reading"
                    ),
                }
            }

            if let (Some(id), Some((res, acquired_at))) = (want_sm_clock, tick.sm_clock) {
                match res {
                    Ok(mhz) => {
                        if let Some(hz) = i64::from(mhz).checked_mul(MHZ_TO_HZ) {
                            readings.push(AcquiredReading::new(id, RawValue::I64(hz), acquired_at));
                        }
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML SM clock read failed; skipping reading"
                    ),
                }
            }

            if let (Some(id), Some((res, acquired_at))) = (want_mem_clock, tick.mem_clock) {
                match res {
                    Ok(mhz) => {
                        if let Some(hz) = i64::from(mhz).checked_mul(MHZ_TO_HZ) {
                            readings.push(AcquiredReading::new(id, RawValue::I64(hz), acquired_at));
                        }
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML memory clock read failed; skipping reading"
                    ),
                }
            }

            if let (Some(id), Some((res, acquired_at))) = (want_temp, tick.temperature) {
                match res {
                    Ok(temp_c) => {
                        readings.push(AcquiredReading::new(
                            id,
                            RawValue::I64(i64::from(temp_c)),
                            acquired_at,
                        ));
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML temperature read failed; skipping reading"
                    ),
                }
            }

            if let Some((res, acquired_at)) = tick.utilization {
                match res {
                    Ok(util) => {
                        if let Some(id) = want_util_gpu {
                            readings.push(AcquiredReading::new(
                                id,
                                RawValue::I64(i64::from(util.gpu_percent)),
                                acquired_at,
                            ));
                        }
                        if let Some(id) = want_util_mem {
                            readings.push(AcquiredReading::new(
                                id,
                                RawValue::I64(i64::from(util.memory_percent)),
                                acquired_at,
                            ));
                        }
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML utilization read failed; skipping reading"
                    ),
                }
            }

            if let Some((res, acquired_at)) = tick.memory {
                match res {
                    Ok(mem) => {
                        if let Some(id) = want_mem_used {
                            if let Ok(val) = i64::try_from(mem.used_bytes) {
                                readings.push(AcquiredReading::new(
                                    id,
                                    RawValue::I64(val),
                                    acquired_at,
                                ));
                            } else {
                                warn!(
                                    gpu_index,
                                    value = mem.used_bytes,
                                    "NVML used VRAM exceeds i64::MAX; skipping reading"
                                );
                            }
                        }
                        if let Some(id) = want_mem_total {
                            if let Ok(val) = i64::try_from(mem.total_bytes) {
                                readings.push(AcquiredReading::new(
                                    id,
                                    RawValue::I64(val),
                                    acquired_at,
                                ));
                            } else {
                                warn!(
                                    gpu_index,
                                    value = mem.total_bytes,
                                    "NVML total VRAM exceeds i64::MAX; skipping reading"
                                );
                            }
                        }
                    }
                    Err(err) => warn!(
                        gpu_index,
                        error = ?err,
                        "NVML memory info read failed; skipping reading"
                    ),
                }
            }
        }

        readings
    }
}

impl SampleBackend for NvidiaNvmlBackend {
    fn descriptors(&self) -> &[SourceDescriptor] {
        &self.descriptors
    }

    fn sample(&mut self) -> Vec<(u32, RawValue)> {
        self.collect(None)
            .into_iter()
            .map(|reading| (reading.local_source_id, reading.value))
            .collect()
    }

    fn sample_acquired(&mut self) -> Vec<AcquiredReading> {
        self.collect(None)
    }

    fn sample_selected_acquired(&mut self, selected: &BTreeSet<u32>) -> Vec<AcquiredReading> {
        self.collect(Some(selected))
    }
}

fn next_id(descriptors: &[SourceDescriptor]) -> Result<u32, NvmlError> {
    let one_based = descriptors
        .len()
        .checked_add(1)
        .ok_or_else(|| NvmlError::Unavailable("too many NVIDIA NVML sources".to_string()))?;
    u32::try_from(one_based)
        .map_err(|_| NvmlError::Unavailable("too many NVIDIA NVML sources".to_string()))
}

fn base_labels(info: &GpuDeviceInfo) -> BTreeMap<String, String> {
    let mut labels = BTreeMap::new();
    labels.insert("scope".to_string(), "gpu".to_string());
    labels.insert("gpu_index".to_string(), info.index.to_string());
    if !info.uuid.is_empty() {
        labels.insert("gpu_uuid".to_string(), info.uuid.clone());
    }
    if !info.name.is_empty() {
        labels.insert("gpu_name".to_string(), info.name.clone());
    }
    if !info.pci_bus_id.is_empty() {
        labels.insert("pci_bus_id".to_string(), info.pci_bus_id.clone());
    }
    if !info.driver_version.is_empty() {
        labels.insert("driver_version".to_string(), info.driver_version.clone());
    }
    labels
}

#[allow(clippy::too_many_arguments)]
fn make_descriptor(
    local_source_id: u32,
    node_id: &str,
    path: &str,
    kind: SourceKind,
    unit: Unit,
    temporality: Temporality,
    resolution: Option<f64>,
    labels: BTreeMap<String, String>,
) -> SourceDescriptor {
    SourceDescriptor {
        local_source_id,
        source_uid: format!("nvidia-nvml://{node_id}/{path}"),
        node_id: node_id.to_string(),
        backend: "nvidia-nvml".to_string(),
        kind,
        unit,
        temporality,
        evidence_class: EvidenceClass::RawSensorReading,
        source_path: path.to_string(),
        parent_source_uid: None,
        clock_domain: "monotonic".to_string(),
        sampling_mode: SamplingMode::Polled,
        nominal_period_ns: None,
        max_value: None,
        resolution,
        labels,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct FakeGpu {
        info: GpuDeviceInfo,
        energy: Result<u64, NvmlReadError>,
        power: Result<u32, NvmlReadError>,
        sm_clock: Result<u32, NvmlReadError>,
        mem_clock: Result<u32, NvmlReadError>,
        temp: Result<u32, NvmlReadError>,
        util: Result<GpuUtilization, NvmlReadError>,
        mem: Result<GpuMemoryInfo, NvmlReadError>,
        energy_step: u64,
        energy_calls: Arc<AtomicUsize>,
        power_calls: Arc<AtomicUsize>,
        util_calls: Arc<AtomicUsize>,
        mem_calls: Arc<AtomicUsize>,
    }

    impl FakeGpu {
        fn rtx_4070(index: u32) -> Self {
            Self {
                info: GpuDeviceInfo {
                    index,
                    uuid: format!("GPU-11111111-2222-3333-4444-55555555555{index}"),
                    name: "NVIDIA GeForce RTX 4070".to_string(),
                    pci_bus_id: format!("0000:0{}:00.0", index + 1),
                    driver_version: "560.35.03".to_string(),
                },
                energy: Ok(1_000_000),
                power: Ok(142_500),
                sm_clock: Ok(2_475),
                mem_clock: Ok(10_501),
                temp: Ok(63),
                util: Ok(GpuUtilization {
                    gpu_percent: 87,
                    memory_percent: 54,
                }),
                mem: Ok(GpuMemoryInfo {
                    used_bytes: 8_589_934_592,
                    total_bytes: 12_884_901_888,
                }),
                energy_step: 250,
                energy_calls: Arc::new(AtomicUsize::new(0)),
                power_calls: Arc::new(AtomicUsize::new(0)),
                util_calls: Arc::new(AtomicUsize::new(0)),
                mem_calls: Arc::new(AtomicUsize::new(0)),
            }
        }
    }

    impl NvmlDeviceHandle for FakeGpu {
        fn info(&self) -> &GpuDeviceInfo {
            &self.info
        }

        fn total_energy_mj(&mut self) -> Result<u64, NvmlReadError> {
            let call = self.energy_calls.fetch_add(1, Ordering::SeqCst) as u64;
            self.energy
                .clone()
                .map(|base| base.saturating_add(call * self.energy_step))
        }

        fn power_usage_mw(&mut self) -> Result<u32, NvmlReadError> {
            self.power_calls.fetch_add(1, Ordering::SeqCst);
            self.power.clone()
        }

        fn sm_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
            self.sm_clock.clone()
        }

        fn mem_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
            self.mem_clock.clone()
        }

        fn temperature_c(&mut self) -> Result<u32, NvmlReadError> {
            self.temp.clone()
        }

        fn utilization_rates(&mut self) -> Result<GpuUtilization, NvmlReadError> {
            self.util_calls.fetch_add(1, Ordering::SeqCst);
            self.util.clone()
        }

        fn memory_info(&mut self) -> Result<GpuMemoryInfo, NvmlReadError> {
            self.mem_calls.fetch_add(1, Ordering::SeqCst);
            self.mem.clone()
        }
    }

    struct FakeProvider(Vec<Box<dyn NvmlDeviceHandle>>);

    impl NvmlProvider for FakeProvider {
        fn discover(&mut self) -> Result<Vec<Box<dyn NvmlDeviceHandle>>, NvmlError> {
            Ok(std::mem::take(&mut self.0))
        }
    }

    #[test]
    fn discovers_full_rtx_4070_power_energy_and_context_channels() {
        let mut provider = FakeProvider(vec![Box::new(FakeGpu::rtx_4070(0))]);
        let mut backend = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        let descs = backend.descriptors().to_vec();
        assert_eq!(descs.len(), 9);

        let by_path: BTreeMap<&str, &SourceDescriptor> =
            descs.iter().map(|d| (d.source_path.as_str(), d)).collect();

        let energy = by_path["gpu/0/energy"];
        assert_eq!(energy.source_uid, "nvidia-nvml://rig-0/gpu/0/energy");
        assert_eq!(energy.backend, "nvidia-nvml");
        assert_eq!(energy.kind, SourceKind::GpuEnergy);
        assert_eq!(energy.unit, Unit::Millijoule);
        assert_eq!(energy.temporality, Temporality::Cumulative);
        assert_eq!(energy.evidence_class, EvidenceClass::RawSensorReading);
        assert_eq!(energy.resolution, None);
        assert_eq!(energy.max_value, None);
        assert_eq!(energy.labels["gpu_name"], "NVIDIA GeForce RTX 4070");
        assert_eq!(energy.labels["driver_version"], "560.35.03");

        let power = by_path["gpu/0/power"];
        assert_eq!(power.kind, SourceKind::GpuPower);
        assert_eq!(power.unit, Unit::Milliwatt);
        assert_eq!(power.temporality, Temporality::Instant);

        let sm = by_path["gpu/0/clock/sm"];
        assert_eq!(sm.kind, SourceKind::PStateFrequency);
        assert_eq!(sm.unit, Unit::Hertz);
        assert_eq!(sm.temporality, Temporality::Gauge);
        assert_eq!(sm.labels["native_unit"], "megahertz");
        assert_eq!(sm.labels["conversion"], "mhz_to_hz");

        assert_eq!(by_path["gpu/0/clock/memory"].unit, Unit::Hertz);
        assert_eq!(by_path["gpu/0/temperature"].unit, Unit::Celsius);
        assert_eq!(by_path["gpu/0/utilization/gpu"].unit, Unit::Percent);
        assert_eq!(by_path["gpu/0/utilization/memory"].unit, Unit::Percent);
        assert_eq!(by_path["gpu/0/memory/used"].unit, Unit::Byte);
        assert_eq!(by_path["gpu/0/memory/total"].unit, Unit::Byte);

        let readings: BTreeMap<u32, RawValue> = backend.sample().into_iter().collect();
        assert_eq!(readings.len(), 9);
        // Probe consumed call 0; first sample is call 1 => 1_000_000 + 250.
        assert_eq!(readings[&energy.local_source_id], RawValue::I64(1_000_250));
        assert_eq!(readings[&power.local_source_id], RawValue::I64(142_500));
        assert_eq!(readings[&sm.local_source_id], RawValue::I64(2_475_000_000));
        assert_eq!(
            readings[&by_path["gpu/0/clock/memory"].local_source_id],
            RawValue::I64(10_501_000_000)
        );
        assert_eq!(
            readings[&by_path["gpu/0/temperature"].local_source_id],
            RawValue::I64(63)
        );
        assert_eq!(
            readings[&by_path["gpu/0/utilization/gpu"].local_source_id],
            RawValue::I64(87)
        );
        assert_eq!(
            readings[&by_path["gpu/0/utilization/memory"].local_source_id],
            RawValue::I64(54)
        );
        assert_eq!(
            readings[&by_path["gpu/0/memory/used"].local_source_id],
            RawValue::I64(8_589_934_592)
        );
        assert_eq!(
            readings[&by_path["gpu/0/memory/total"].local_source_id],
            RawValue::I64(12_884_901_888)
        );
    }

    #[test]
    fn omits_unsupported_energy_on_older_gpu_but_keeps_power() {
        let mut gpu = FakeGpu::rtx_4070(0);
        gpu.energy = Err(NvmlReadError::NotSupported);
        let mut provider = FakeProvider(vec![Box::new(gpu)]);
        let backend = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        let paths: Vec<&str> = backend
            .descriptors()
            .iter()
            .map(|d| d.source_path.as_str())
            .collect();
        assert!(!paths.contains(&"gpu/0/energy"));
        assert!(paths.contains(&"gpu/0/power"));
    }

    #[test]
    fn fails_discovery_when_no_gpu_exposes_power_or_energy() {
        let mut gpu = FakeGpu::rtx_4070(0);
        gpu.energy = Err(NvmlReadError::NotSupported);
        gpu.power = Err(NvmlReadError::NotSupported);
        let mut provider = FakeProvider(vec![Box::new(gpu)]);
        assert!(matches!(
            NvidiaNvmlBackend::with_provider("rig-0", &mut provider),
            Err(NvmlError::NoSupportedSources)
        ));
    }

    #[test]
    fn fails_discovery_when_no_devices_found() {
        let mut provider = FakeProvider(Vec::new());
        assert!(matches!(
            NvidiaNvmlBackend::with_provider("rig-0", &mut provider),
            Err(NvmlError::NoDevices)
        ));
    }

    #[test]
    fn sample_selected_skips_unselected_calls_and_deduplicates_paired_queries() {
        let gpu = FakeGpu::rtx_4070(0);
        let energy_calls = Arc::clone(&gpu.energy_calls);
        let power_calls = Arc::clone(&gpu.power_calls);
        let util_calls = Arc::clone(&gpu.util_calls);
        let mem_calls = Arc::clone(&gpu.mem_calls);

        let mut provider = FakeProvider(vec![Box::new(gpu)]);
        let mut backend = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        // Reset probe counts by recording baselines.
        let base_energy = energy_calls.load(Ordering::SeqCst);
        let base_power = power_calls.load(Ordering::SeqCst);
        let base_util = util_calls.load(Ordering::SeqCst);
        let base_mem = mem_calls.load(Ordering::SeqCst);

        let id_of = |path: &str| {
            backend
                .descriptors()
                .iter()
                .find(|d| d.source_path == path)
                .unwrap()
                .local_source_id
        };

        let selected: BTreeSet<u32> = [
            id_of("gpu/0/energy"),
            id_of("gpu/0/utilization/gpu"),
            id_of("gpu/0/utilization/memory"),
            id_of("gpu/0/memory/used"),
            id_of("gpu/0/memory/total"),
        ]
        .into_iter()
        .collect();

        let readings = backend.sample_selected_acquired(&selected);
        assert_eq!(readings.len(), 5);
        assert_eq!(energy_calls.load(Ordering::SeqCst) - base_energy, 1);
        assert_eq!(power_calls.load(Ordering::SeqCst) - base_power, 0);
        assert_eq!(util_calls.load(Ordering::SeqCst) - base_util, 1);
        assert_eq!(mem_calls.load(Ordering::SeqCst) - base_mem, 1);
    }

    #[test]
    fn skips_overflowing_u64_energy_at_runtime_and_shares_state_across_clones() {
        let mut gpu = FakeGpu::rtx_4070(0);
        gpu.energy = Ok(i64::MAX as u64);
        gpu.energy_step = 1;
        let mut provider = FakeProvider(vec![Box::new(gpu)]);
        let mut first = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        let mut second = first.clone();

        // Probe used call 0 (value = i64::MAX, accepted).
        // First runtime sample uses call 1 (value = i64::MAX + 1 -> overflows i64, skipped).
        let readings = first.sample();
        let energy_id = first
            .descriptors()
            .iter()
            .find(|d| d.source_path == "gpu/0/energy")
            .unwrap()
            .local_source_id;
        assert!(!readings.iter().any(|(id, _)| *id == energy_id));
        assert_eq!(readings.len(), 8);

        // Clone shares the same Arc<Mutex<...>>, so descriptors match and sampling still succeeds.
        assert_eq!(second.descriptors(), first.descriptors());
        assert_eq!(second.sample().len(), 8);
    }

    #[test]
    fn multi_gpu_preserves_unique_source_uids_and_indices() {
        let mut provider = FakeProvider(vec![
            Box::new(FakeGpu::rtx_4070(0)),
            Box::new(FakeGpu::rtx_4070(1)),
        ]);
        let backend = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        assert_eq!(backend.descriptors().len(), 18);
        assert!(backend
            .descriptors()
            .iter()
            .any(|d| d.source_uid == "nvidia-nvml://rig-0/gpu/1/energy"));
        assert!(backend
            .descriptors()
            .iter()
            .any(|d| d.source_uid == "nvidia-nvml://rig-0/gpu/1/power"));
    }

    #[test]
    fn read_selected_batches_one_lookup_per_selected_gpu_and_skips_unselected_gpus() {
        struct CountingBatchGpu {
            inner: FakeGpu,
            batch_calls: Arc<AtomicUsize>,
        }
        impl NvmlDeviceHandle for CountingBatchGpu {
            fn info(&self) -> &GpuDeviceInfo {
                self.inner.info()
            }
            fn total_energy_mj(&mut self) -> Result<u64, NvmlReadError> {
                self.inner.total_energy_mj()
            }
            fn power_usage_mw(&mut self) -> Result<u32, NvmlReadError> {
                self.inner.power_usage_mw()
            }
            fn sm_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
                self.inner.sm_clock_mhz()
            }
            fn mem_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
                self.inner.mem_clock_mhz()
            }
            fn temperature_c(&mut self) -> Result<u32, NvmlReadError> {
                self.inner.temperature_c()
            }
            fn utilization_rates(&mut self) -> Result<GpuUtilization, NvmlReadError> {
                self.inner.utilization_rates()
            }
            fn memory_info(&mut self) -> Result<GpuMemoryInfo, NvmlReadError> {
                self.inner.memory_info()
            }
            fn read_selected(&mut self, req: GpuReadRequest) -> GpuReadResults {
                self.batch_calls.fetch_add(1, Ordering::SeqCst);
                self.inner.read_selected(req)
            }
        }

        let gpu0_calls = Arc::new(AtomicUsize::new(0));
        let gpu1_calls = Arc::new(AtomicUsize::new(0));
        let mut provider = FakeProvider(vec![
            Box::new(CountingBatchGpu {
                inner: FakeGpu::rtx_4070(0),
                batch_calls: Arc::clone(&gpu0_calls),
            }),
            Box::new(CountingBatchGpu {
                inner: FakeGpu::rtx_4070(1),
                batch_calls: Arc::clone(&gpu1_calls),
            }),
        ]);
        let mut backend = NvidiaNvmlBackend::with_provider("rig-0", &mut provider).unwrap();
        let gpu0_ids: BTreeSet<u32> = backend
            .descriptors()
            .iter()
            .filter(|d| d.source_path.starts_with("gpu/0/"))
            .map(|d| d.local_source_id)
            .collect();
        let readings = backend.sample_selected_acquired(&gpu0_ids);
        assert_eq!(readings.len(), 9);
        assert_eq!(gpu0_calls.load(Ordering::SeqCst), 1);
        assert_eq!(gpu1_calls.load(Ordering::SeqCst), 0);
    }

    #[cfg(not(target_os = "linux"))]
    #[test]
    fn default_constructor_is_unavailable_off_linux() {
        assert!(matches!(
            NvidiaNvmlBackend::new("node-0"),
            Err(NvmlError::Unavailable(_))
        ));
    }
}
