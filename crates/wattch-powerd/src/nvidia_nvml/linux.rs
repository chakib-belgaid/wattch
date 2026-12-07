//! Linux NVML boundary using runtime dynamic loading via `nvml-wrapper`.
//!
//! No `unsafe` blocks live here; `nvml-wrapper` / `libloading` own dynamic
//! loading of `libnvidia-ml.so.1`.

use super::{
    GpuDeviceInfo, GpuMemoryInfo, GpuUtilization, NvmlDeviceHandle, NvmlError, NvmlProvider,
    NvmlReadError,
};
use nvml_wrapper::enum_wrappers::device::{Clock, TemperatureSensor};
use nvml_wrapper::error::NvmlError as RawNvmlError;
use nvml_wrapper::Nvml;
use std::sync::Arc;

pub struct LinuxNvmlProvider;

struct LinuxNvmlDevice {
    nvml: Arc<Nvml>,
    info: GpuDeviceInfo,
}

fn map_read_err(err: RawNvmlError) -> NvmlReadError {
    match err {
        RawNvmlError::NotSupported => NvmlReadError::NotSupported,
        other => NvmlReadError::Failed(other.to_string()),
    }
}

impl NvmlProvider for LinuxNvmlProvider {
    fn discover(&mut self) -> Result<Vec<Box<dyn NvmlDeviceHandle>>, NvmlError> {
        let nvml = Arc::new(Nvml::init().map_err(|err| NvmlError::Unavailable(err.to_string()))?);
        let count = nvml
            .device_count()
            .map_err(|err| NvmlError::Unavailable(err.to_string()))?;
        if count == 0 {
            return Err(NvmlError::NoDevices);
        }

        let driver_version = nvml.sys_driver_version().unwrap_or_default();
        let mut devices: Vec<Box<dyn NvmlDeviceHandle>> = Vec::with_capacity(count as usize);

        for index in 0..count {
            let dev = nvml
                .device_by_index(index)
                .map_err(|err| NvmlError::Unavailable(format!("gpu {index}: {err}")))?;
            let uuid = dev.uuid().unwrap_or_default();
            let name = dev.name().unwrap_or_default();
            let pci_bus_id = dev.pci_info().map(|pci| pci.bus_id).unwrap_or_default();
            devices.push(Box::new(LinuxNvmlDevice {
                nvml: Arc::clone(&nvml),
                info: GpuDeviceInfo {
                    index,
                    uuid,
                    name,
                    pci_bus_id,
                    driver_version: driver_version.clone(),
                },
            }));
        }

        Ok(devices)
    }
}

impl NvmlDeviceHandle for LinuxNvmlDevice {
    fn info(&self) -> &GpuDeviceInfo {
        &self.info
    }

    fn total_energy_mj(&mut self) -> Result<u64, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        dev.total_energy_consumption().map_err(map_read_err)
    }

    fn power_usage_mw(&mut self) -> Result<u32, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        dev.power_usage().map_err(map_read_err)
    }

    fn sm_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        dev.clock_info(Clock::SM).map_err(map_read_err)
    }

    fn mem_clock_mhz(&mut self) -> Result<u32, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        dev.clock_info(Clock::Memory).map_err(map_read_err)
    }

    fn temperature_c(&mut self) -> Result<u32, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        dev.temperature(TemperatureSensor::Gpu)
            .map_err(map_read_err)
    }

    fn utilization_rates(&mut self) -> Result<GpuUtilization, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        let rates = dev.utilization_rates().map_err(map_read_err)?;
        Ok(GpuUtilization {
            gpu_percent: rates.gpu,
            memory_percent: rates.memory,
        })
    }

    fn memory_info(&mut self) -> Result<GpuMemoryInfo, NvmlReadError> {
        let dev = self
            .nvml
            .device_by_index(self.info.index)
            .map_err(map_read_err)?;
        let info = dev.memory_info().map_err(map_read_err)?;
        Ok(GpuMemoryInfo {
            used_bytes: info.used,
            total_bytes: info.total,
        })
    }
}
