package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;
import org.junit.jupiter.api.Test;

class EnergyAccountingTest {
    private static final OptionalDouble NO_MAX = OptionalDouble.empty();

    static SourceDescriptor descriptor(long id, String uid, String path, String kind, String unit,
            String temporality, String parent, Map<String, String> labels) {
        return new SourceDescriptor(id, uid, "n", "test", kind, unit, temporality, "RAW_HARDWARE_COUNTER", path,
                "monotonic", "POLLED", Optional.ofNullable(parent), OptionalLong.empty(), OptionalDouble.empty(),
                OptionalDouble.empty(), labels);
    }

    private static SourceDescriptor rapl(String uid, String path, String kind, String parent, String namespace) {
        return descriptor(1, uid, path, kind, "MICROJOULE", "CUMULATIVE", parent,
                Map.of("driver_namespace", namespace));
    }

    private static SourceDescriptor energy(String uid, String path, String kind, String unit,
            Map<String, String> labels) {
        return descriptor(1, uid, path, kind, unit, "CUMULATIVE", null, labels);
    }

    // -- cumulative delta -------------------------------------------------------------

    @Test
    void plainDelta() {
        assertEquals(250.0, EnergyAccounting.cumulativeDelta(100.0, 350.0, OptionalDouble.of(1000.0), null, null, false));
    }

    @Test
    void wrapCorrectionViaMaxValue() {
        // 950 -> 50 with max 1000 means 100 consumed.
        assertEquals(100.0, EnergyAccounting.cumulativeDelta(950.0, 50.0, OptionalDouble.of(1000.0), null, null, false),
                1e-9);
    }

    @Test
    void backwardsWithoutMaxValueFails() {
        WattchException e = assertThrows(WattchException.class,
                () -> EnergyAccounting.cumulativeDelta(950.0, 50.0, NO_MAX, null, null, false));
        assertTrue(e.getMessage().contains("wrap correction"), e.getMessage());
        assertThrows(WattchException.class,
                () -> EnergyAccounting.cumulativeDelta(950.0, 50.0, OptionalDouble.of(0.0), null, null, false));
    }

    @Test
    void wrapCountIsAuthoritativeForMultiWraps() {
        // 3 wraps across a 1_000_000 uJ counter: 3 * 1_000_000 + (200 - 900).
        assertEquals(2_999_300.0,
                EnergyAccounting.cumulativeDelta(900.0, 200.0, OptionalDouble.of(1_000_000.0), 1L, 4L, false));
        // Multiple wraps where end >= start still add full wrap multiples.
        assertEquals(2_000_400.0,
                EnergyAccounting.cumulativeDelta(100.0, 500.0, OptionalDouble.of(1_000_000.0), 0L, 2L, false));
        // A wrap count on only one endpoint falls back to max_value correction.
        assertEquals(100.0, EnergyAccounting.cumulativeDelta(950.0, 50.0, OptionalDouble.of(1000.0), null, 3L, false),
                1e-9);
    }

    @Test
    void discontinuityRefusesToGuess() {
        WattchException e = assertThrows(WattchException.class, () ->
                EnergyAccounting.cumulativeDelta(100.0, 500.0, OptionalDouble.of(1_000_000.0), 0L, 0L, true));
        assertTrue(e.getMessage().contains("discontinuity"), e.getMessage());
    }

    @Test
    void regressionsFail() {
        WattchException unchanged = assertThrows(WattchException.class, () ->
                EnergyAccounting.cumulativeDelta(500.0, 100.0, OptionalDouble.of(1_000_000.0), 2L, 2L, false));
        assertTrue(unchanged.getMessage().contains("unchanged wrap_count"), unchanged.getMessage());
        assertEquals("cumulative counter went backwards (500.0 -> 100.0) with unchanged wrap_count (2)",
                unchanged.getMessage());

        WattchException regressed = assertThrows(WattchException.class, () ->
                EnergyAccounting.cumulativeDelta(100.0, 500.0, OptionalDouble.of(1_000_000.0), 3L, 2L, false));
        assertEquals("wrap_count regressed (3 -> 2)", regressed.getMessage());

        WattchException noMax = assertThrows(WattchException.class, () ->
                EnergyAccounting.cumulativeDelta(100.0, 500.0, NO_MAX, 0L, 2L, false));
        assertTrue(noMax.getMessage().contains("wrapped 2 time(s)"), noMax.getMessage());
    }

    // -- trapezoid ---------------------------------------------------------------------

    @Test
    void trapezoidalIntegration() {
        // 10 W for 1 second = 10 J.
        assertEquals(10.0, EnergyAccounting.trapezoidalJoules(List.of(
                new EnergyAccounting.PowerPoint(0, 10.0),
                new EnergyAccounting.PowerPoint(500_000_000, 10.0),
                new EnergyAccounting.PowerPoint(1_000_000_000, 10.0))), 1e-12);
        // 0 -> 10 W over 1 s = 5 J.
        assertEquals(5.0, EnergyAccounting.trapezoidalJoules(List.of(
                new EnergyAccounting.PowerPoint(0, 0.0),
                new EnergyAccounting.PowerPoint(1_000_000_000, 10.0))), 1e-12);
        assertEquals(0.0, EnergyAccounting.trapezoidalJoules(List.of(new EnergyAccounting.PowerPoint(0, 10.0))));
        assertEquals(0.0, EnergyAccounting.trapezoidalJoules(List.of()));
    }

    // -- top-level domain selection ------------------------------------------------------

    @Test
    void nestedChildrenMmioDuplicatesAndPsysAreExcluded() {
        List<String> selected = EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                rapl("rapl://n/intel-rapl:0", "powercap/intel-rapl/0/energy", "CPU_PACKAGE_ENERGY", null, "intel-rapl"),
                rapl("rapl://n/intel-rapl:0:0", "powercap/intel-rapl/0/0/energy", "CPU_CORE_ENERGY",
                        "rapl://n/intel-rapl:0", "intel-rapl"),
                rapl("rapl://n/intel-rapl:1", "powercap/intel-rapl/1/energy", "PLATFORM_ENERGY", null, "intel-rapl"),
                rapl("rapl://n/intel-rapl-mmio:0", "powercap/intel-rapl-mmio/0/energy", "CPU_PACKAGE_ENERGY", null,
                        "intel-rapl-mmio")));
        assertEquals(List.of("powercap/intel-rapl/0/energy"), selected);
    }

    @Test
    void psysAloneAndChildWithoutCapturedParentAreTopLevel() {
        assertEquals(List.of("powercap/intel-rapl/1/energy"), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                rapl("rapl://n/intel-rapl:1", "powercap/intel-rapl/1/energy", "PLATFORM_ENERGY", null, "intel-rapl"))));
        // The parent is not among the descriptors, so the child is a root.
        assertEquals(List.of("cpu/package/0/dram/energy"), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                descriptor(2, "u:dram", "cpu/package/0/dram/energy", "DRAM_ENERGY", "MICROJOULE", "CUMULATIVE",
                        "u:package", Map.of()))));
    }

    @Test
    void nonEnergySourcesAreIgnoredAndDuplicatePathsCollapse() {
        assertEquals(List.of(), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                descriptor(1, "u:w", "scheduler/wakeups", "WAKEUP_COUNTER", "COUNTER", "CUMULATIVE", null, Map.of()),
                descriptor(2, "u:gpu", "gpu/0/power", "GPU_POWER", "WATT", "INSTANT", null, Map.of()))));
        assertEquals(List.of("same/path"), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                energy("u:1", "same/path", "OTHER", "JOULE", Map.of()),
                energy("u:2", "same/path", "OTHER", "JOULE", Map.of()))));
    }

    @Test
    void parentCycleFallsBackToAllCumulativeSources() {
        assertEquals(List.of("a", "b"), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(
                descriptor(1, "u:a", "a", "OTHER", "JOULE", "CUMULATIVE", "u:b", Map.of()),
                descriptor(2, "u:b", "b", "OTHER", "JOULE", "CUMULATIVE", "u:a", Map.of()))));
    }

    @Test
    void gpuEnergyStaysSeparateUnlessDisjointGroupDeclared() {
        SourceDescriptor cpu = energy("linux-rapl://n/powercap/intel-rapl/0/energy", "powercap/intel-rapl/0/energy",
                "CPU_PACKAGE_ENERGY", "MICROJOULE", Map.of());
        SourceDescriptor gpu = energy("nvidia-nvml://n/gpu/0/energy", "gpu/0/energy", "GPU_ENERGY", "MILLIJOULE",
                Map.of());
        SourceDescriptor core = energy("linux-rapl://n/powercap/intel-rapl/0/0/energy",
                "powercap/intel-rapl/0/0/energy", "CPU_CORE_ENERGY", "MICROJOULE", Map.of());

        // A standalone GPU exposes GPU_ENERGY as a top-level domain.
        assertEquals(List.of("gpu/0/energy"), EnergyAccounting.selectTopLevelCumulativeDomains(List.of(gpu)));
        // CPU + GPU without disjoint labels are not silently summed.
        assertEquals(List.of("powercap/intel-rapl/0/energy"),
                EnergyAccounting.selectTopLevelCumulativeDomains(List.of(cpu, gpu)));
        assertEquals(List.of("powercap/intel-rapl/0/0/energy"),
                EnergyAccounting.selectTopLevelCumulativeDomains(List.of(core, gpu)));

        SourceDescriptor cpuDisjoint = energy(cpu.sourceUid(), cpu.sourcePath(), cpu.kind(), cpu.unit(),
                Map.of("wattch.disjoint_group", "desktop-0", "wattch.disjoint_member", "cpu0"));
        SourceDescriptor gpuDisjoint = energy(gpu.sourceUid(), gpu.sourcePath(), gpu.kind(), gpu.unit(),
                Map.of("wattch.disjoint_group", "desktop-0", "wattch.disjoint_member", "gpu0"));
        assertEquals(List.of("powercap/intel-rapl/0/energy", "gpu/0/energy"),
                EnergyAccounting.selectTopLevelCumulativeDomains(List.of(cpuDisjoint, gpuDisjoint)));

        // Same member name, or one descriptor outside the group: not disjoint.
        SourceDescriptor gpuSameMember = energy(gpu.sourceUid(), gpu.sourcePath(), gpu.kind(), gpu.unit(),
                Map.of("wattch.disjoint_group", "desktop-0", "wattch.disjoint_member", "cpu0"));
        assertEquals(List.of("powercap/intel-rapl/0/energy"),
                EnergyAccounting.selectTopLevelCumulativeDomains(List.of(cpuDisjoint, gpuSameMember)));
        assertEquals(List.of("powercap/intel-rapl/0/energy"),
                EnergyAccounting.selectTopLevelCumulativeDomains(List.of(cpuDisjoint, gpu)));
        assertFalse(EnergyAccounting.hasDeclaredDisjointGroup(List.of()));
    }
}
