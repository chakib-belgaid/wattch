package io.github.chakibbelgaid.wattch;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.OptionalDouble;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * Client-side energy accounting, ported from pywattch's {@code meter.py}.
 * This is interpretation, so it lives in the unprivileged client, never in the daemon.
 */
final class EnergyAccounting {
    static final Map<String, Double> ENERGY_UNIT_TO_JOULES = Map.of(
            "JOULE", 1.0,
            "MILLIJOULE", 1e-3,
            "MICROJOULE", 1e-6,
            "JOULE_2_NEG_32", 0x1p-32);
    static final Map<String, Double> POWER_UNIT_TO_WATTS = Map.of(
            "WATT", 1.0,
            "MILLIWATT", 1e-3);

    private static final Set<String> CPU_OR_PLATFORM_KINDS =
            Set.of("CPU_PACKAGE_ENERGY", "PLATFORM_ENERGY", "CPU_CORE_ENERGY", "DRAM_ENERGY");

    private EnergyAccounting() {}

    /** A point-in-time power reading. */
    record PowerPoint(long monotonicNs, double watts) {}

    static boolean isCumulativeEnergy(SourceDescriptor source) {
        return "CUMULATIVE".equals(source.temporality()) && ENERGY_UNIT_TO_JOULES.containsKey(source.unit());
    }

    static boolean isInstantPower(SourceDescriptor source) {
        return "INSTANT".equals(source.temporality()) && POWER_UNIT_TO_WATTS.containsKey(source.unit());
    }

    /**
     * Wrap-corrected delta of a cumulative counter, in the counter's own unit.
     *
     * <p>When daemon-reported wrap counts are present on both endpoints they are
     * authoritative for multi-wrap intervals:
     * {@code (wrapCountEnd - wrapCountStart) * maxValue + (end - start)}.
     * A reported discontinuity (suspend, wrap-guard overrun) fails instead of guessing.
     *
     * @param wrapCountStart wrap count at the start, or {@code null} when not reported
     * @param wrapCountEnd wrap count at the end, or {@code null} when not reported
     */
    static double cumulativeDelta(
            double start,
            double end,
            OptionalDouble maxValue,
            Long wrapCountStart,
            Long wrapCountEnd,
            boolean wrapDiscontinuous) {
        if (wrapDiscontinuous) {
            throw new WattchException("cumulative counter wrap tracking reported a discontinuity "
                    + "(suspend or wrap-guard overrun); energy delta cannot be trusted");
        }
        boolean hasMax = maxValue.isPresent() && maxValue.getAsDouble() > 0;
        if (wrapCountStart != null && wrapCountEnd != null) {
            if (wrapCountEnd < wrapCountStart) {
                throw new WattchException("wrap_count regressed (" + wrapCountStart + " -> " + wrapCountEnd + ")");
            }
            long wraps = wrapCountEnd - wrapCountStart;
            if (wraps > 0) {
                if (!hasMax) {
                    throw new WattchException("cumulative counter wrapped " + wraps
                            + " time(s) and the source declares no max_value for wrap correction");
                }
                return wraps * maxValue.getAsDouble() + (end - start);
            }
            double delta = end - start;
            if (delta < 0) {
                throw new WattchException("cumulative counter went backwards (" + PyFormat.repr(start)
                        + " -> " + PyFormat.repr(end) + ") with unchanged wrap_count (" + wrapCountStart + ")");
            }
            return delta;
        }
        double delta = end - start;
        if (delta < 0) {
            if (!hasMax) {
                throw new WattchException("cumulative counter went backwards (" + PyFormat.repr(start)
                        + " -> " + PyFormat.repr(end)
                        + ") and the source declares no max_value for wrap correction");
            }
            delta += maxValue.getAsDouble();
        }
        return delta;
    }

    /** Joules of one trapezoid between two power readings. */
    static double trapezoid(long t0Ns, double w0, long t1Ns, double w1) {
        return (w0 + w1) / 2.0 * (t1Ns - t0Ns) / 1e9;
    }

    /** Integrates (monotonic_ns, watts) points into joules. */
    static double trapezoidalJoules(List<PowerPoint> points) {
        double total = 0.0;
        for (int i = 1; i < points.size(); i++) {
            PowerPoint a = points.get(i - 1);
            PowerPoint b = points.get(i);
            total += trapezoid(a.monotonicNs(), a.watts(), b.monotonicNs(), b.watts());
        }
        return total;
    }

    /** True only when every descriptor shares one disjoint group with unique members. */
    static boolean hasDeclaredDisjointGroup(List<SourceDescriptor> descriptors) {
        if (descriptors.isEmpty()) {
            return false;
        }
        Set<String> groups = descriptors.stream()
                .map(d -> d.labels().getOrDefault("wattch.disjoint_group", "").strip())
                .collect(Collectors.toSet());
        if (groups.size() != 1 || groups.contains("")) {
            return false;
        }
        List<String> members = descriptors.stream()
                .map(d -> d.labels().getOrDefault("wattch.disjoint_member", "").strip())
                .collect(Collectors.toList());
        return members.stream().noneMatch(String::isEmpty) && new HashSet<>(members).size() == members.size();
    }

    /**
     * Non-overlapping top-level cumulative energy source paths, for totals.
     *
     * <p>Excludes child zones whose parent is also present (RAPL core/dram under
     * package), drops the duplicate {@code intel-rapl-mmio} namespace when
     * {@code intel-rapl} is present, drops {@code PLATFORM_ENERGY} (psys) when
     * {@code CPU_PACKAGE_ENERGY} is present, and keeps {@code GPU_ENERGY} out of
     * CPU/platform totals unless all top-level domains declare one
     * {@code wattch.disjoint_group} with unique {@code wattch.disjoint_member} labels.
     */
    static List<String> selectTopLevelCumulativeDomains(List<SourceDescriptor> descriptors) {
        List<SourceDescriptor> cumulative = descriptors.stream()
                .filter(EnergyAccounting::isCumulativeEnergy)
                .collect(Collectors.toList());
        if (cumulative.isEmpty()) {
            return List.of();
        }
        Set<String> cumulativeUids = cumulative.stream()
                .map(SourceDescriptor::sourceUid)
                .collect(Collectors.toSet());
        List<SourceDescriptor> roots = cumulative.stream()
                .filter(d -> d.parentSourceUid().isEmpty() || !cumulativeUids.contains(d.parentSourceUid().get()))
                .collect(Collectors.toList());
        if (roots.isEmpty()) {
            roots = cumulative;
        }

        Set<String> namespaces = new HashSet<>();
        for (SourceDescriptor d : roots) {
            namespaces.add(d.labels().get("driver_namespace"));
        }
        if (namespaces.contains("intel-rapl") && namespaces.contains("intel-rapl-mmio")) {
            roots = roots.stream()
                    .filter(d -> !"intel-rapl-mmio".equals(d.labels().get("driver_namespace")))
                    .collect(Collectors.toList());
        }

        Set<String> kinds = roots.stream().map(SourceDescriptor::kind).collect(Collectors.toSet());
        if (kinds.contains("CPU_PACKAGE_ENERGY") && kinds.contains("PLATFORM_ENERGY")) {
            roots = roots.stream()
                    .filter(d -> !"PLATFORM_ENERGY".equals(d.kind()))
                    .collect(Collectors.toList());
        }

        kinds = roots.stream().map(SourceDescriptor::kind).collect(Collectors.toSet());
        boolean hasCpuOrPlatform = kinds.stream().anyMatch(CPU_OR_PLATFORM_KINDS::contains);
        if (hasCpuOrPlatform && kinds.contains("GPU_ENERGY") && !hasDeclaredDisjointGroup(roots)) {
            roots = roots.stream()
                    .filter(d -> !"GPU_ENERGY".equals(d.kind()))
                    .collect(Collectors.toList());
        }

        Set<String> paths = new LinkedHashSet<>();
        for (SourceDescriptor d : roots) {
            paths.add(d.sourcePath());
        }
        return List.copyOf(new ArrayList<>(paths));
    }
}
