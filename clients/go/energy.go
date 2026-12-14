package wattch

import (
	"encoding/json"
	"math"
	"strings"
	"time"
)

// energyUnitScale returns the joules per unit of a cumulative energy unit.
func energyUnitScale(unit string) (float64, bool) {
	switch unit {
	case "JOULE":
		return 1, true
	case "MILLIJOULE":
		return 1e-3, true
	case "MICROJOULE":
		return 1e-6, true
	case "JOULE_2_NEG_32":
		return math.Ldexp(1, -32), true // exact fixed-point joules (perf RAPL)
	default:
		return 0, false
	}
}

// powerUnitScale returns the watts per unit of an instant power unit.
func powerUnitScale(unit string) (float64, bool) {
	switch unit {
	case "WATT":
		return 1, true
	case "MILLIWATT":
		return 1e-3, true
	default:
		return 0, false
	}
}

func isCumulativeEnergy(source SourceDescriptor) bool {
	_, ok := energyUnitScale(source.Unit)
	return source.Temporality == "CUMULATIVE" && ok
}

func isInstantPower(source SourceDescriptor) bool {
	_, ok := powerUnitScale(source.Unit)
	return source.Temporality == "INSTANT" && ok
}

// DomainsOf returns the energy domains (source paths of cumulative energy
// sources) among sources, in order.
func DomainsOf(sources []SourceDescriptor) []string {
	domains := []string{}
	for _, source := range sources {
		if isCumulativeEnergy(source) {
			domains = append(domains, source.SourcePath)
		}
	}
	return domains
}

// CounterInterval holds two readings of one cumulative counter, in the
// source's own unit, and the wrap evidence the daemon reported for them.
type CounterInterval struct {
	// Start and End are the raw counter readings.
	Start, End float64
	// MaxValue is the counter's declared wrap point; zero or negative means
	// the source declares none.
	MaxValue float64
	// StartWrapCount and EndWrapCount are the daemon-reported wrap counts
	// of the two readings, nil when absent.
	StartWrapCount, EndWrapCount *uint64
	// WrapDiscontinuous is true when the daemon reported that wraps may
	// have been missed between the readings (suspend, wrap-guard overrun).
	WrapDiscontinuous bool
}

// CumulativeDelta returns the wrap-corrected delta of a cumulative counter,
// in the source's unit.
//
// When both wrap counts are present they are authoritative, also across
// several wraps: delta = (endWraps - startWraps) * MaxValue + (End - Start).
// Without wrap counts a backwards step is corrected by one MaxValue. A
// reported discontinuity, a regressed wrap count, a backwards step with an
// unchanged wrap count, or a needed correction without MaxValue is an error
// instead of a guess.
func CumulativeDelta(c CounterInterval) (float64, error) {
	if c.WrapDiscontinuous {
		return 0, wattchErrorf("cumulative counter wrap tracking reported a discontinuity " +
			"(suspend or wrap-guard overrun); energy delta cannot be trusted")
	}
	if c.StartWrapCount != nil && c.EndWrapCount != nil {
		start, end := *c.StartWrapCount, *c.EndWrapCount
		if end < start {
			return 0, wattchErrorf("wrap_count regressed (%d -> %d)", start, end)
		}
		if wraps := end - start; wraps > 0 {
			if c.MaxValue <= 0 {
				return 0, wattchErrorf("cumulative counter wrapped %d time(s) "+
					"and the source declares no max_value for wrap correction", wraps)
			}
			return float64(wraps)*c.MaxValue + (c.End - c.Start), nil
		}
		delta := c.End - c.Start
		if delta < 0 {
			return 0, wattchErrorf("cumulative counter went backwards (%v -> %v) with unchanged wrap_count (%d)",
				c.Start, c.End, start)
		}
		return delta, nil
	}

	delta := c.End - c.Start
	if delta < 0 {
		if c.MaxValue <= 0 {
			return 0, wattchErrorf("cumulative counter went backwards (%v -> %v) "+
				"and the source declares no max_value for wrap correction", c.Start, c.End)
		}
		delta += c.MaxValue
	}
	return delta, nil
}

// PowerPoint is one instant power reading on the daemon monotonic clock.
type PowerPoint struct {
	// MonotonicNs is the daemon monotonic timestamp in nanoseconds.
	MonotonicNs uint64
	// Watts is the reading converted to watts.
	Watts float64
}

// TrapezoidalJoules integrates power points into joules with the
// trapezoidal rule. Fewer than two points integrate to zero.
func TrapezoidalJoules(points []PowerPoint) float64 {
	total := 0.0
	for i := 1; i < len(points); i++ {
		total += trapezoid(points[i-1], points[i])
	}
	return total
}

func trapezoid(a, b PowerPoint) float64 {
	elapsedNs := int64(b.MonotonicNs - a.MonotonicNs) // exact signed difference
	return (a.Watts + b.Watts) / 2 * float64(elapsedNs) / 1e9
}

// hasDeclaredDisjointGroup is true only when every descriptor shares one
// non-empty wattch.disjoint_group with unique wattch.disjoint_member labels.
func hasDeclaredDisjointGroup(descriptors []SourceDescriptor) bool {
	if len(descriptors) == 0 {
		return false
	}
	group := strings.TrimSpace(descriptors[0].Labels["wattch.disjoint_group"])
	if group == "" {
		return false
	}
	members := make(map[string]struct{}, len(descriptors))
	for _, d := range descriptors {
		if strings.TrimSpace(d.Labels["wattch.disjoint_group"]) != group {
			return false
		}
		member := strings.TrimSpace(d.Labels["wattch.disjoint_member"])
		if member == "" {
			return false
		}
		if _, dup := members[member]; dup {
			return false
		}
		members[member] = struct{}{}
	}
	return true
}

// selectTopLevelCumulativeDomains selects the non-overlapping top-level
// cumulative energy source paths that TotalJoules sums:
//
//   - child zones whose parent is also captured (RAPL core/dram under
//     package) are excluded;
//   - duplicate intel-rapl-mmio namespaces are dropped when intel-rapl is
//     present;
//   - PLATFORM_ENERGY (psys) is dropped when CPU_PACKAGE_ENERGY is present;
//   - GPU_ENERGY stays separate from CPU/platform domains unless every
//     top-level domain declares one wattch.disjoint_group with unique
//     wattch.disjoint_member labels.
//
// The result is never nil.
func selectTopLevelCumulativeDomains(descriptors []SourceDescriptor) []string {
	var cumulative []SourceDescriptor
	for _, d := range descriptors {
		if isCumulativeEnergy(d) {
			cumulative = append(cumulative, d)
		}
	}
	if len(cumulative) == 0 {
		return []string{}
	}

	uids := make(map[string]struct{}, len(cumulative))
	for _, d := range cumulative {
		uids[d.SourceUID] = struct{}{}
	}
	roots := filterDescriptors(cumulative, func(d SourceDescriptor) bool {
		if d.ParentSourceUID == nil {
			return true
		}
		_, parentCaptured := uids[*d.ParentSourceUID]
		return !parentCaptured
	})
	if len(roots) == 0 {
		roots = cumulative
	}

	if hasLabelValue(roots, "driver_namespace", "intel-rapl") && hasLabelValue(roots, "driver_namespace", "intel-rapl-mmio") {
		roots = filterDescriptors(roots, func(d SourceDescriptor) bool {
			return d.Labels["driver_namespace"] != "intel-rapl-mmio"
		})
	}

	if hasKind(roots, "CPU_PACKAGE_ENERGY") && hasKind(roots, "PLATFORM_ENERGY") {
		roots = filterDescriptors(roots, func(d SourceDescriptor) bool { return d.Kind != "PLATFORM_ENERGY" })
	}

	hasCPUOrPlatform := hasKind(roots, "CPU_PACKAGE_ENERGY") || hasKind(roots, "PLATFORM_ENERGY") ||
		hasKind(roots, "CPU_CORE_ENERGY") || hasKind(roots, "DRAM_ENERGY")
	if hasCPUOrPlatform && hasKind(roots, "GPU_ENERGY") && !hasDeclaredDisjointGroup(roots) {
		roots = filterDescriptors(roots, func(d SourceDescriptor) bool { return d.Kind != "GPU_ENERGY" })
	}

	paths := []string{}
	seen := make(map[string]struct{}, len(roots))
	for _, d := range roots {
		if _, dup := seen[d.SourcePath]; !dup {
			seen[d.SourcePath] = struct{}{}
			paths = append(paths, d.SourcePath)
		}
	}
	return paths
}

func filterDescriptors(descriptors []SourceDescriptor, keep func(SourceDescriptor) bool) []SourceDescriptor {
	var out []SourceDescriptor
	for _, d := range descriptors {
		if keep(d) {
			out = append(out, d)
		}
	}
	return out
}

func hasKind(descriptors []SourceDescriptor, kind string) bool {
	for _, d := range descriptors {
		if d.Kind == kind {
			return true
		}
	}
	return false
}

func hasLabelValue(descriptors []SourceDescriptor, key, value string) bool {
	for _, d := range descriptors {
		if d.Labels[key] == value {
			return true
		}
	}
	return false
}

// EnergySample is the energy attributed to one tagged phase.
type EnergySample struct {
	// Tag names the phase.
	Tag string
	// Duration is the wall-clock length of the phase.
	Duration time.Duration
	// Energy holds joules per domain (source path) from cumulative
	// counters.
	Energy map[string]float64
	// EstimatedEnergy holds joules per domain integrated from instant power
	// sources; these are estimates.
	EstimatedEnergy map[string]float64
	// TopLevelDomains are the non-overlapping cumulative domains that
	// TotalJoules sums. Nil means the topology is unknown and every domain
	// in Energy is summed; a non-nil slice, even empty, restricts the sum.
	TopLevelDomains []string
}

// TotalJoules is a convenience total: the sum of the top-level cumulative
// domains, so nested child domains are never double counted. A sample with
// no cumulative energy reports the sum of its instant-power estimates
// instead of a misleading zero.
func (s EnergySample) TotalJoules() float64 {
	if len(s.Energy) > 0 {
		total := 0.0
		if s.TopLevelDomains != nil {
			for _, domain := range s.TopLevelDomains {
				total += s.Energy[domain]
			}
			return total
		}
		for _, joules := range s.Energy {
			total += joules
		}
		return total
	}
	total := 0.0
	for _, joules := range s.EstimatedEnergy {
		total += joules
	}
	return total
}

// MarshalJSON encodes the sample with pywattch's EnergyTrace.to_dict keys:
// tag, duration_s, energy_joules, estimated_energy_joules, total_joules.
func (s EnergySample) MarshalJSON() ([]byte, error) {
	energy := s.Energy
	if energy == nil {
		energy = map[string]float64{}
	}
	estimated := s.EstimatedEnergy
	if estimated == nil {
		estimated = map[string]float64{}
	}
	return json.Marshal(struct {
		Tag                   string             `json:"tag"`
		DurationS             float64            `json:"duration_s"`
		EnergyJoules          map[string]float64 `json:"energy_joules"`
		EstimatedEnergyJoules map[string]float64 `json:"estimated_energy_joules"`
		TotalJoules           float64            `json:"total_joules"`
	}{s.Tag, s.Duration.Seconds(), energy, estimated, s.TotalJoules()})
}

// EnergyTrace is the ordered list of phases measured by one meter run.
type EnergyTrace struct {
	// Samples holds one entry per tagged phase, in order.
	Samples []EnergySample
}

// TotalJoules sums [EnergySample.TotalJoules] over every phase.
func (t EnergyTrace) TotalJoules() float64 {
	total := 0.0
	for _, sample := range t.Samples {
		total += sample.TotalJoules()
	}
	return total
}

// MarshalJSON encodes the trace with pywattch's EnergyTrace.to_dict keys:
// samples and total_joules.
func (t EnergyTrace) MarshalJSON() ([]byte, error) {
	samples := t.Samples
	if samples == nil {
		samples = []EnergySample{}
	}
	return json.Marshal(struct {
		Samples     []EnergySample `json:"samples"`
		TotalJoules float64        `json:"total_joules"`
	}{samples, t.TotalJoules()})
}
