//! The only OS-specific boundary: all syscall unsafety stays in perf-event2.
use super::{CounterOpener, CounterSpec, PerfCounter};
use perf_event::{events::Raw, Builder, Counter};
use std::io;

pub struct LinuxPerfOpener;
struct LinuxPerfCounter(Counter);
impl PerfCounter for LinuxPerfCounter {
    fn read(&mut self) -> io::Result<u64> {
        self.0.read()
    }
}
impl CounterOpener for LinuxPerfOpener {
    fn open(&mut self, spec: &CounterSpec) -> io::Result<Box<dyn PerfCounter>> {
        let mut builder = Builder::new(Raw::new(spec.config));
        builder.attrs_mut().type_ = spec.pmu_type;
        builder
            .any_pid()
            .one_cpu(spec.cpu as usize)
            .include_kernel()
            .include_hv()
            .enabled(true);
        Ok(Box::new(LinuxPerfCounter(builder.build()?)))
    }
}
