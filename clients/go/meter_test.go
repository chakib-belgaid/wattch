package wattch

import (
	"context"
	"errors"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestMilestoneMeterCapturesExactBoundariesAndMultiWraps(t *testing.T) {
	// Three reads: start (tick 0), record("phase2") (tick 1), stop (tick 2),
	// with 2 hardware wraps between ticks 0 and 1.
	readings := [][]fakeSample{
		{{id: 1, value: i64Value(900_000), wrapCount: u64(0)}},
		{{id: 1, value: i64Value(100_000), wrapCount: u64(2)}},
		{{id: 1, value: i64Value(350_000), wrapCount: u64(2)}},
	}
	events := make(chan []map[string]any, 1)
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		p.sources = fakeSources()[:1]
		p.values = func(tick int) []fakeSample { return readings[min(tick, len(readings)-1)] }
		if !p.hello("0.4.0") {
			return
		}
		seen, _ := p.serveMilestone()
		events <- seen
		p.expectEOF()
	})

	meter := NewMeter(WithSocketPath(path), WithInterval(0))
	ctx := context.Background()
	if err := meter.Start(ctx, "phase1"); err != nil {
		t.Fatal(err)
	}
	if err := meter.Record(ctx, "phase2"); err != nil {
		t.Fatal(err)
	}
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	if len(trace.Samples) != 2 || trace.Samples[0].Tag != "phase1" || trace.Samples[1].Tag != "phase2" {
		t.Fatalf("trace %+v", trace.Samples)
	}
	// phase1: (2 - 0) * 1_000_000 + (100_000 - 900_000) uJ = 1.2 J
	if got := trace.Samples[0].TotalJoules(); !approx(got, 1.2) {
		t.Fatalf("phase1 = %v J", got)
	}
	// phase2: (2 - 2) * 1_000_000 + (350_000 - 100_000) uJ = 0.25 J
	if got := trace.Samples[1].TotalJoules(); !approx(got, 0.25) {
		t.Fatalf("phase2 = %v J", got)
	}
	if meter.stopAck == nil || meter.stopAck.BatchesSent != 3 {
		t.Fatalf("stop ack %+v", meter.stopAck)
	}
	seen := <-events
	if len(seen) != 1 || seen[0]["event_id"] != "milestone-1" || seen[0]["kind"] != "MILESTONE" ||
		!reflect.DeepEqual(seen[0]["labels"], map[string]any{"tag": "phase2"}) {
		t.Fatalf("milestone events %v", seen)
	}
	if run, _ := seen[0]["run_id"].(string); !strings.HasPrefix(run, "gowattch-meter-") {
		t.Fatalf("run id %q", run)
	}
}

func TestMillijouleGPUEnergyConvertsWithoutDoubleCountingPower(t *testing.T) {
	gpuEnergy := fakeDescriptor(1, "gpu/0/energy", "GPU_ENERGY", "MILLIJOULE", "CUMULATIVE", "", nil)
	gpuPower := fakeDescriptor(2, "gpu/0/power", "GPU_POWER", "MILLIWATT", "INSTANT", "", nil)
	readings := [][]fakeSample{
		{{id: 1, value: i64Value(10_000)}, {id: 2, value: i64Value(150_000)}},
		{{id: 1, value: i64Value(12_500)}, {id: 2, value: i64Value(150_000)}},
	}
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		p.sources = []map[string]any{gpuEnergy, gpuPower}
		p.values = func(tick int) []fakeSample { return readings[min(tick, len(readings)-1)] }
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	meter := NewMeter(WithSocketPath(path), WithInterval(0))
	ctx := context.Background()
	if err := meter.Start(ctx, "infer"); err != nil {
		t.Fatal(err)
	}
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	sample := trace.Samples[0]
	// 2500 mJ = 2.5 J from the cumulative counter; the instant power
	// estimate (150 W over the fake clock's 2 ms) is reported, not summed.
	if !approx(sample.Energy["gpu/0/energy"], 2.5) || !approx(sample.TotalJoules(), 2.5) {
		t.Fatalf("sample %+v", sample)
	}
	if !approx(sample.EstimatedEnergy["gpu/0/power"], 150*0.002) {
		t.Fatalf("estimate %v", sample.EstimatedEnergy)
	}
}

func TestGPUOnlyCaptureOnCPUAndGPUDaemonCountsTheGPU(t *testing.T) {
	cpu := fakeDescriptor(1, "powercap/intel-rapl/0/energy", "CPU_PACKAGE_ENERGY", "MICROJOULE", "CUMULATIVE", "", nil)
	gpu := fakeDescriptor(2, "gpu/0/energy", "GPU_ENERGY", "MILLIJOULE", "CUMULATIVE", "", nil)
	readings := [][]fakeSample{
		{{id: 1, value: i64Value(1_000_000)}, {id: 2, value: i64Value(10_000)}},
		{{id: 1, value: i64Value(4_000_000)}, {id: 2, value: i64Value(12_500)}},
	}
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		p.sources = []map[string]any{cpu, gpu}
		p.values = func(tick int) []fakeSample { return readings[min(tick, len(readings)-1)] }
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	meter := NewMeter(WithSocketPath(path), WithInterval(0), WithSourceIDs(2))
	ctx := context.Background()
	if err := meter.Start(ctx, "gpu-only"); err != nil {
		t.Fatal(err)
	}
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	sample := trace.Samples[0]
	if !approx(sample.Energy["gpu/0/energy"], 2.5) || !reflect.DeepEqual(sample.TopLevelDomains, []string{"gpu/0/energy"}) ||
		!approx(sample.TotalJoules(), 2.5) {
		t.Fatalf("sample %+v", sample)
	}
	if _, ok := sample.Energy["powercap/intel-rapl/0/energy"]; ok {
		t.Fatal("uncaptured CPU package must not appear")
	}
}

func TestMeterRefusesDiscontinuousCounters(t *testing.T) {
	readings := [][]fakeSample{
		{{id: 1, value: i64Value(100), wrapCount: u64(0)}},
		{{id: 1, value: i64Value(200), wrapCount: u64(0), discontinuous: true}},
	}
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		p.sources = fakeSources()[:1]
		p.values = func(tick int) []fakeSample { return readings[min(tick, len(readings)-1)] }
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	meter := NewMeter(WithSocketPath(path), WithInterval(0))
	ctx := context.Background()
	if err := meter.Start(ctx, "start"); err != nil {
		t.Fatal(err)
	}
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	_, err := meter.Trace()
	expectWattchError(t, err, "discontinuity")
}

func TestMeterLifecycleMisuse(t *testing.T) {
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	meter := NewMeter(WithSocketPath(path), WithInterval(0))
	ctx := context.Background()
	expectWattchError(t, meter.Record(ctx, "x"), "meter is not running")
	if err := meter.Stop(ctx); err != nil {
		t.Fatalf("stopping a stopped meter: %v", err)
	}
	if err := meter.Start(ctx, "start"); err != nil {
		t.Fatal(err)
	}
	expectWattchError(t, meter.Start(ctx, "again"), "meter already started")
	_, err := meter.Trace()
	expectWattchError(t, err, "stop the meter before reading the trace")
	if got := meter.Domains(); !reflect.DeepEqual(got, []string{"cpu/package/0/energy", "cpu/package/0/dram/energy"}) {
		t.Fatalf("domains %v", got)
	}
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil || len(trace.Samples) != 1 {
		t.Fatalf("trace %+v %v", trace, err)
	}
	sample := trace.Samples[0]
	// The fake package counter advances 1000 uJ per read and DRAM, nested
	// under package, 200 uJ: DRAM is reported but not added to the total.
	if !approx(sample.Energy["cpu/package/0/energy"], 0.001) || !approx(sample.Energy["cpu/package/0/dram/energy"], 0.0002) ||
		!approx(sample.TotalJoules(), 0.001) {
		t.Fatalf("sample %+v", sample)
	}
}

func TestMeterFirstSampleTimeout(t *testing.T) {
	path, done := startFakeDaemon(t, func(p *fakePeer) {
		if !p.hello("0.4.0") {
			return
		}
		p.start(true) // never send a batch
		p.expect(frameStopCapture)
		p.sendStopAck()
		p.expectEOF()
	})
	meter := NewMeter(WithSocketPath(path), WithInterval(0), WithFirstSampleTimeout(100*time.Millisecond))
	err := meter.Start(context.Background(), "start")
	expectWattchError(t, err, "no samples from daemon within 100ms")
	waitDone(t, done)
	if err := meter.Record(context.Background(), "x"); err == nil {
		t.Fatal("meter must not be running after a failed start")
	}
}

func TestMeasureStopsTheMeterWhenFnPanics(t *testing.T) {
	stopped := make(chan bool, 1)
	path, done := startFakeDaemon(t, func(p *fakePeer) {
		if !p.hello("0.4.0") {
			return
		}
		_, ok := p.serveMilestone()
		stopped <- ok
		p.expectEOF()
	})
	func() {
		defer func() {
			if r := recover(); r != "boom" {
				t.Fatalf("recovered %v, want the original panic value", r)
			}
		}()
		_, _ = Measure(context.Background(), func(ctx context.Context, s *Scope) error {
			panic("boom")
		}, WithSocketPath(path), WithInterval(0))
	}()
	waitDone(t, done) // the connection was closed
	if !<-stopped {
		t.Fatal("the capture was not stopped cleanly")
	}
}

func TestMeasureReturnsFnErrorAsIsWithTheTrace(t *testing.T) {
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	sentinel := errors.New("work failed")
	var handled *EnergyTrace
	trace, err := Measure(context.Background(), func(ctx context.Context, s *Scope) error {
		if err := s.Record(ctx, "second"); err != nil {
			return err
		}
		return sentinel
	}, WithSocketPath(path), WithInterval(0), WithTag("first"),
		WithHandler(HandlerFunc(func(t *EnergyTrace) error { handled = t; return nil })))
	if err != sentinel {
		t.Fatalf("got %v, want the fn error itself", err)
	}
	if trace == nil || handled != trace || len(trace.Samples) != 2 || trace.Samples[0].Tag != "first" ||
		trace.Samples[1].Tag != "second" {
		t.Fatalf("trace %+v handled %p", trace, handled)
	}
}

func TestMeasureJoinsFnAndHandlerErrors(t *testing.T) {
	path, _ := startFakeDaemon(t, func(p *fakePeer) {
		if p.hello("0.4.0") {
			p.serveMilestone()
			p.expectEOF()
		}
	})
	fnErr := errors.New("fn failed")
	handlerErr := errors.New("handler failed")
	_, err := Measure(context.Background(), func(ctx context.Context, s *Scope) error { return fnErr },
		WithSocketPath(path), WithInterval(0),
		WithHandler(HandlerFunc(func(*EnergyTrace) error { return handlerErr })))
	if !errors.Is(err, fnErr) || !errors.Is(err, handlerErr) || !errors.Is(err, ErrWattch) {
		t.Fatalf("got %v", err)
	}
}

func TestMeasureReportsStartFailureWithoutRunningFn(t *testing.T) {
	ran := false
	_, err := Measure(context.Background(), func(ctx context.Context, s *Scope) error {
		ran = true
		return nil
	}, WithSocketPath("/tmp/wattch-go-missing-socket.sock"))
	if ran || !errors.Is(err, ErrConnection) {
		t.Fatalf("ran=%v err=%v", ran, err)
	}
	_, err = Measure(context.Background(), nil)
	expectWattchError(t, err, "nil function")
}

func TestFunctionName(t *testing.T) {
	if got := functionName(TestFunctionName); got != "TestFunctionName" {
		t.Fatalf("named function: %q", got)
	}
	closure := func(context.Context) (int, error) { return 0, nil }
	if got := functionName(closure); !strings.HasPrefix(got, "TestFunctionName.func") {
		t.Fatalf("closure: %q", got)
	}
	var nilFn func()
	if got := functionName(nilFn); got != "start" {
		t.Fatalf("nil function: %q", got)
	}
}

func TestMeterStartReportsAReaderFailureBeforeTheFirstBatch(t *testing.T) {
	path, done := startFakeDaemon(t, func(p *fakePeer) {
		if !p.hello("0.4.0") {
			return
		}
		if _, ok := p.start(false); !ok {
			return
		}
		p.sendError(7, "sensor vanished")
		p.expectEOF()
	})
	meter := NewMeter(WithSocketPath(path))
	err := meter.Start(context.Background(), "start")
	var daemonErr *DaemonError
	if !errors.As(err, &daemonErr) || daemonErr.Code != 7 || daemonErr.Message != "sensor vanished" {
		t.Fatalf("Start error = %v, want the daemon error", err)
	}
	waitDone(t, done) // the connection was closed
}
