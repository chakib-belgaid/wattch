package wattch

import (
	"encoding/json"
	"errors"
	"math"
	"reflect"
	"strings"
	"testing"
	"time"
)

func u64(v uint64) *uint64 { return &v }

func approx(a, b float64) bool { return math.Abs(a-b) <= 1e-9*math.Max(1, math.Abs(b)) }

func expectWattchError(t *testing.T, err error, substring string) {
	t.Helper()
	if err == nil {
		t.Fatalf("expected an error containing %q", substring)
	}
	if !errors.Is(err, ErrWattch) {
		t.Fatalf("error %v does not match ErrWattch", err)
	}
	if !strings.Contains(err.Error(), substring) {
		t.Fatalf("error %q does not contain %q", err, substring)
	}
}

func TestCumulativeDeltaPlainAndSingleWrap(t *testing.T) {
	delta, err := CumulativeDelta(CounterInterval{Start: 100, End: 350, MaxValue: 1000})
	if err != nil || delta != 250 {
		t.Fatalf("plain delta = %v, %v", delta, err)
	}
	// Counter wrapped: 950 -> 50 with max 1000 means 100 consumed.
	delta, err = CumulativeDelta(CounterInterval{Start: 950, End: 50, MaxValue: 1000})
	if err != nil || !approx(delta, 100) {
		t.Fatalf("wrap delta = %v, %v", delta, err)
	}
}

func TestCumulativeDeltaBackwardsWithoutMaxValueIsAnError(t *testing.T) {
	_, err := CumulativeDelta(CounterInterval{Start: 950, End: 50})
	expectWattchError(t, err, "went backwards")
	_, err = CumulativeDelta(CounterInterval{Start: 4294967296, End: 4294000000, MaxValue: -1})
	expectWattchError(t, err, "no max_value for wrap correction")
}

func TestCumulativeDeltaUsesAuthoritativeMultiWrapCount(t *testing.T) {
	// 3 wraps across a 1_000_000 uJ counter: 3 * 1_000_000 + (200 - 900).
	delta, err := CumulativeDelta(CounterInterval{Start: 900, End: 200, MaxValue: 1e6,
		StartWrapCount: u64(1), EndWrapCount: u64(4)})
	if err != nil || delta != 2_999_300 {
		t.Fatalf("multi wrap = %v, %v", delta, err)
	}
	// Wraps where end >= start still add full multiples.
	delta, err = CumulativeDelta(CounterInterval{Start: 100, End: 500, MaxValue: 1e6,
		StartWrapCount: u64(0), EndWrapCount: u64(2)})
	if err != nil || delta != 2_000_400 {
		t.Fatalf("multi wrap forward = %v, %v", delta, err)
	}
	// Unchanged wrap counts: the plain delta.
	delta, err = CumulativeDelta(CounterInterval{Start: 100, End: 500, MaxValue: 1e6,
		StartWrapCount: u64(2), EndWrapCount: u64(2)})
	if err != nil || delta != 400 {
		t.Fatalf("no wrap = %v, %v", delta, err)
	}
	// A wrap count on one side only falls back to the single-wrap rule.
	delta, err = CumulativeDelta(CounterInterval{Start: 950, End: 50, MaxValue: 1000, EndWrapCount: u64(1)})
	if err != nil || !approx(delta, 100) {
		t.Fatalf("one-sided wrap count = %v, %v", delta, err)
	}
}

func TestCumulativeDeltaRefusesToGuess(t *testing.T) {
	_, err := CumulativeDelta(CounterInterval{Start: 100, End: 500, MaxValue: 1e6,
		StartWrapCount: u64(0), EndWrapCount: u64(0), WrapDiscontinuous: true})
	expectWattchError(t, err, "discontinuity")

	_, err = CumulativeDelta(CounterInterval{Start: 500, End: 100, MaxValue: 1e6,
		StartWrapCount: u64(2), EndWrapCount: u64(2)})
	expectWattchError(t, err, "unchanged wrap_count")

	_, err = CumulativeDelta(CounterInterval{Start: 100, End: 500, MaxValue: 1e6,
		StartWrapCount: u64(3), EndWrapCount: u64(2)})
	expectWattchError(t, err, "wrap_count regressed")

	_, err = CumulativeDelta(CounterInterval{Start: 100, End: 500,
		StartWrapCount: u64(0), EndWrapCount: u64(1)})
	expectWattchError(t, err, "wrapped 1 time(s)")
}

func TestTrapezoidalJoules(t *testing.T) {
	// 10 W for 1 s = 10 J.
	constant := []PowerPoint{{0, 10}, {500_000_000, 10}, {1_000_000_000, 10}}
	if got := TrapezoidalJoules(constant); !approx(got, 10) {
		t.Fatalf("constant power = %v", got)
	}
	// 0 -> 10 W over 1 s = 5 J.
	if got := TrapezoidalJoules([]PowerPoint{{0, 0}, {1_000_000_000, 10}}); !approx(got, 5) {
		t.Fatalf("ramp = %v", got)
	}
	if got := TrapezoidalJoules([]PowerPoint{{0, 10}}); got != 0 {
		t.Fatalf("single point = %v", got)
	}
	if got := TrapezoidalJoules(nil); got != 0 {
		t.Fatalf("no points = %v", got)
	}
}

func TestUnitScales(t *testing.T) {
	scale, ok := energyUnitScale("JOULE_2_NEG_32")
	if !ok || scale != math.Pow(2, -32) || 65536*scale != math.Pow(2, -16) {
		t.Fatalf("JOULE_2_NEG_32 scale = %v", scale)
	}
	for unit, want := range map[string]float64{"JOULE": 1, "MILLIJOULE": 1e-3, "MICROJOULE": 1e-6} {
		if got, ok := energyUnitScale(unit); !ok || got != want {
			t.Errorf("%s = %v", unit, got)
		}
	}
	for unit, want := range map[string]float64{"WATT": 1, "MILLIWATT": 1e-3} {
		if got, ok := powerUnitScale(unit); !ok || got != want {
			t.Errorf("%s = %v", unit, got)
		}
	}
	for _, unit := range []string{"WATT", "NANOSECOND", "PERCENT", ""} {
		if _, ok := energyUnitScale(unit); ok {
			t.Errorf("%s must not be an energy unit", unit)
		}
	}
}

type descriptorSpec struct {
	uid, path, kind, unit, parent, namespace, group, member string
}

func descriptorFor(spec descriptorSpec) SourceDescriptor {
	unit := spec.unit
	if unit == "" {
		unit = "MICROJOULE"
	}
	d := SourceDescriptor{
		LocalSourceID: 1, SourceUID: spec.uid, NodeID: "n", Backend: "linux-rapl", Kind: spec.kind, Unit: unit,
		Temporality: "CUMULATIVE", EvidenceClass: "RAW_HARDWARE_COUNTER", SourcePath: spec.path,
		ClockDomain: "monotonic", SamplingMode: "POLLED", Labels: map[string]string{},
	}
	if spec.parent != "" {
		parent := spec.parent
		d.ParentSourceUID = &parent
	}
	if spec.namespace != "" {
		d.Labels["driver_namespace"] = spec.namespace
	}
	if spec.group != "" {
		d.Labels["wattch.disjoint_group"] = spec.group
	}
	if spec.member != "" {
		d.Labels["wattch.disjoint_member"] = spec.member
	}
	return d
}

func TestTopLevelSelectionExcludesCapturedChildren(t *testing.T) {
	pkg := descriptorFor(descriptorSpec{uid: "det://n/pkg", path: "cpu/package/0/energy", kind: "CPU_PACKAGE_ENERGY"})
	core := descriptorFor(descriptorSpec{uid: "det://n/core", path: "cpu/package/0/core/0/energy",
		kind: "CPU_CORE_ENERGY", parent: "det://n/pkg"})
	dram := descriptorFor(descriptorSpec{uid: "det://n/dram", path: "cpu/package/0/dram/energy",
		kind: "DRAM_ENERGY", parent: "det://n/pkg"})
	power := descriptorFor(descriptorSpec{uid: "det://n/gpu", path: "gpu/0/power", kind: "GPU_POWER", unit: "WATT"})
	power.Temporality = "INSTANT"

	if got := selectTopLevelCumulativeDomains([]SourceDescriptor{pkg, core, dram, power}); !reflect.DeepEqual(got, []string{"cpu/package/0/energy"}) {
		t.Fatalf("nested: %v", got)
	}
	// A child whose parent is not captured is itself top level.
	if got := selectTopLevelCumulativeDomains([]SourceDescriptor{dram}); !reflect.DeepEqual(got, []string{"cpu/package/0/dram/energy"}) {
		t.Fatalf("child only: %v", got)
	}
	if got := selectTopLevelCumulativeDomains([]SourceDescriptor{power}); got == nil || len(got) != 0 {
		t.Fatalf("no cumulative energy must select an empty, non-nil set: %#v", got)
	}
}

func TestTopLevelSelectionAvoidsDuplicateRAPLNamespacesAndPsys(t *testing.T) {
	selected := selectTopLevelCumulativeDomains([]SourceDescriptor{
		descriptorFor(descriptorSpec{uid: "rapl://n/intel-rapl:0", path: "powercap/intel-rapl/0/energy",
			kind: "CPU_PACKAGE_ENERGY", namespace: "intel-rapl"}),
		descriptorFor(descriptorSpec{uid: "rapl://n/intel-rapl:0:0", path: "powercap/intel-rapl/0/0/energy",
			kind: "CPU_CORE_ENERGY", parent: "rapl://n/intel-rapl:0", namespace: "intel-rapl"}),
		descriptorFor(descriptorSpec{uid: "rapl://n/intel-rapl:1", path: "powercap/intel-rapl/1/energy",
			kind: "PLATFORM_ENERGY", namespace: "intel-rapl"}),
		descriptorFor(descriptorSpec{uid: "rapl://n/intel-rapl-mmio:0", path: "powercap/intel-rapl-mmio/0/energy",
			kind: "CPU_PACKAGE_ENERGY", namespace: "intel-rapl-mmio"}),
	})
	if !reflect.DeepEqual(selected, []string{"powercap/intel-rapl/0/energy"}) {
		t.Fatalf("selected %v", selected)
	}
	// psys alone stays.
	psys := descriptorFor(descriptorSpec{uid: "rapl://n/intel-rapl:1", path: "powercap/intel-rapl/1/energy",
		kind: "PLATFORM_ENERGY", namespace: "intel-rapl"})
	if got := selectTopLevelCumulativeDomains([]SourceDescriptor{psys}); !reflect.DeepEqual(got, []string{psys.SourcePath}) {
		t.Fatalf("psys only: %v", got)
	}
}

func TestTopLevelSelectionKeepsGPUSeparateUnlessDisjointDeclared(t *testing.T) {
	cpu := descriptorFor(descriptorSpec{uid: "linux-rapl://n/powercap/intel-rapl/0/energy",
		path: "powercap/intel-rapl/0/energy", kind: "CPU_PACKAGE_ENERGY"})
	gpu := descriptorFor(descriptorSpec{uid: "nvidia-nvml://n/gpu/0/energy", path: "gpu/0/energy",
		kind: "GPU_ENERGY", unit: "MILLIJOULE"})
	core := descriptorFor(descriptorSpec{uid: "linux-rapl://n/powercap/intel-rapl/0/0/energy",
		path: "powercap/intel-rapl/0/0/energy", kind: "CPU_CORE_ENERGY"})

	cases := []struct {
		name  string
		input []SourceDescriptor
		want  []string
	}{
		{"standalone GPU", []SourceDescriptor{gpu}, []string{"gpu/0/energy"}},
		{"CPU and GPU", []SourceDescriptor{cpu, gpu}, []string{"powercap/intel-rapl/0/energy"}},
		{"core and GPU", []SourceDescriptor{core, gpu}, []string{"powercap/intel-rapl/0/0/energy"}},
	}
	cpuDisjoint := descriptorFor(descriptorSpec{uid: cpu.SourceUID, path: cpu.SourcePath, kind: cpu.Kind,
		group: "desktop-0", member: "cpu0"})
	gpuDisjoint := descriptorFor(descriptorSpec{uid: gpu.SourceUID, path: gpu.SourcePath, kind: gpu.Kind,
		unit: "MILLIJOULE", group: "desktop-0", member: "gpu0"})
	gpuSameMember := descriptorFor(descriptorSpec{uid: gpu.SourceUID, path: gpu.SourcePath, kind: gpu.Kind,
		unit: "MILLIJOULE", group: "desktop-0", member: "cpu0"})
	gpuOtherGroup := descriptorFor(descriptorSpec{uid: gpu.SourceUID, path: gpu.SourcePath, kind: gpu.Kind,
		unit: "MILLIJOULE", group: "desktop-1", member: "gpu0"})
	cases = append(cases,
		struct {
			name  string
			input []SourceDescriptor
			want  []string
		}{"declared disjoint", []SourceDescriptor{cpuDisjoint, gpuDisjoint},
			[]string{"powercap/intel-rapl/0/energy", "gpu/0/energy"}},
		struct {
			name  string
			input []SourceDescriptor
			want  []string
		}{"duplicate member", []SourceDescriptor{cpuDisjoint, gpuSameMember}, []string{"powercap/intel-rapl/0/energy"}},
		struct {
			name  string
			input []SourceDescriptor
			want  []string
		}{"two groups", []SourceDescriptor{cpuDisjoint, gpuOtherGroup}, []string{"powercap/intel-rapl/0/energy"}},
	)
	for _, c := range cases {
		if got := selectTopLevelCumulativeDomains(c.input); !reflect.DeepEqual(got, c.want) {
			t.Errorf("%s: got %v, want %v", c.name, got, c.want)
		}
	}
}

func TestEnergySampleTotalJoulesRules(t *testing.T) {
	nested := EnergySample{
		Energy:          map[string]float64{"pkg": 2, "pkg/dram": 0.5},
		EstimatedEnergy: map[string]float64{"gpu/0/power": 7},
		TopLevelDomains: []string{"pkg"},
	}
	if got := nested.TotalJoules(); got != 2 {
		t.Fatalf("top-level total = %v", got)
	}
	unknownTopology := EnergySample{Energy: map[string]float64{"a": 1, "b": 2}}
	if got := unknownTopology.TotalJoules(); got != 3 {
		t.Fatalf("unknown topology total = %v", got)
	}
	instantOnly := EnergySample{EstimatedEnergy: map[string]float64{"gpu/0/power": 0.75, "cpu/power": 0.25},
		TopLevelDomains: []string{}}
	if got := instantOnly.TotalJoules(); got != 1 {
		t.Fatalf("estimates-only total = %v", got)
	}
	missingDomain := EnergySample{Energy: map[string]float64{"a": 1}, TopLevelDomains: []string{"a", "gone"}}
	if got := missingDomain.TotalJoules(); got != 1 {
		t.Fatalf("missing top-level domain total = %v", got)
	}
	trace := EnergyTrace{Samples: []EnergySample{nested, unknownTopology}}
	if got := trace.TotalJoules(); got != 5 {
		t.Fatalf("trace total = %v", got)
	}
}

func TestEnergyTraceJSONKeysMatchPython(t *testing.T) {
	trace := EnergyTrace{Samples: []EnergySample{{
		Tag: "phase1", Duration: 500 * time.Millisecond,
		Energy: map[string]float64{"cpu/package/0/energy": 1.25}, TopLevelDomains: []string{"cpu/package/0/energy"},
	}}}
	encoded, err := json.Marshal(&trace)
	if err != nil {
		t.Fatal(err)
	}
	want := `{"samples":[{"tag":"phase1","duration_s":0.5,"energy_joules":{"cpu/package/0/energy":1.25},` +
		`"estimated_energy_joules":{},"total_joules":1.25}],"total_joules":1.25}`
	if string(encoded) != want {
		t.Fatalf("got  %s\nwant %s", encoded, want)
	}
	empty, _ := json.Marshal(EnergyTrace{})
	if string(empty) != `{"samples":[],"total_joules":0}` {
		t.Fatalf("empty trace: %s", empty)
	}
}

func TestDomainsOf(t *testing.T) {
	pkg := descriptorFor(descriptorSpec{uid: "a", path: "cpu/package/0/energy", kind: "CPU_PACKAGE_ENERGY"})
	power := descriptorFor(descriptorSpec{uid: "b", path: "gpu/0/power", kind: "GPU_POWER", unit: "WATT"})
	power.Temporality = "INSTANT"
	residency := descriptorFor(descriptorSpec{uid: "c", path: "cpu/cstate", kind: "C_STATE_RESIDENCY", unit: "PERCENT"})
	residency.Temporality = "GAUGE"
	if got := DomainsOf([]SourceDescriptor{pkg, power, residency}); !reflect.DeepEqual(got, []string{"cpu/package/0/energy"}) {
		t.Fatalf("domains = %v", got)
	}
}
