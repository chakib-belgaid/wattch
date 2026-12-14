package wattch

// Integration against the real Rust wattch-testd, when a binary exists.
// Build it with: cargo build -p wattch-testd

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

func startTestd(t *testing.T) string {
	t.Helper()
	root, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	binary := filepath.Join(root, "target", "debug", "wattch-testd")
	scenario := filepath.Join(root, "examples", "scenarios", "laptop_cpu_gpu_nested.json")
	if _, err := os.Stat(binary); err != nil {
		t.Skipf("build wattch-testd first: cargo build -p wattch-testd (%v)", err)
	}
	socket := uniqueSocketPath("testd")
	cmd := exec.Command(binary, "--scenario", scenario, "--socket", socket)
	if err := cmd.Start(); err != nil {
		t.Fatalf("start wattch-testd: %v", err)
	}
	t.Cleanup(func() {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		_ = os.Remove(socket)
	})
	deadline := time.Now().Add(5 * time.Second)
	for !pathExists(socket) {
		if time.Now().After(deadline) {
			t.Fatal("wattch-testd did not bind its socket")
		}
		time.Sleep(20 * time.Millisecond)
	}
	return socket
}

// expectNoGoroutineLeak fails if the goroutine count does not return to
// baseline shortly after the test body ran.
func expectNoGoroutineLeak(t *testing.T, baseline int) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for runtime.NumGoroutine() > baseline {
		if time.Now().After(deadline) {
			buf := make([]byte, 1<<16)
			t.Fatalf("goroutines: %d > baseline %d\n%s", runtime.NumGoroutine(), baseline, buf[:runtime.Stack(buf, true)])
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestIntegrationHelloAndCapture(t *testing.T) {
	socket := startTestd(t)
	ctx := context.Background()
	client, err := Dial(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if client.Hello().DaemonName != "wattch-testd" || len(client.Sources()) != 6 {
		t.Fatalf("hello %+v", client.Hello())
	}
	batches, err := client.Capture(ctx, 100*time.Millisecond, 10*time.Millisecond)
	if err != nil {
		t.Fatal(err)
	}
	if len(batches) == 0 {
		t.Fatal("no batches")
	}
	for _, batch := range batches {
		if len(batch.Samples) != 6 {
			t.Fatalf("batch %d has %d samples", batch.BatchSequenceNo, len(batch.Samples))
		}
	}
}

func TestIntegrationConnectionReusableAfterCapture(t *testing.T) {
	socket := startTestd(t)
	baseline := runtime.NumGoroutine()
	ctx := context.Background()
	client, err := Dial(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	// Stop a capture right after its first batch: the stop must drain the
	// in-flight batches so the connection stays usable.
	first := make(chan struct{})
	var once sync.Once
	if _, err := client.StartCapture(ctx, "run-abandoned", CaptureOptions{
		Interval:   10 * time.Millisecond,
		OnRawBatch: func(RawSampleBatch) error { once.Do(func() { close(first) }); return nil },
	}); err != nil {
		t.Fatal(err)
	}
	<-first
	if _, err := client.StopCapture(ctx, "run-abandoned"); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		batches, err := client.Capture(ctx, 50*time.Millisecond, 10*time.Millisecond, 1, 3)
		if err != nil {
			t.Fatal(err)
		}
		if len(batches) == 0 {
			t.Fatal("no batches")
		}
		for _, batch := range batches {
			for _, sample := range batch.Samples {
				if sample.SourceID != 1 && sample.SourceID != 3 {
					t.Fatalf("unrequested source %d", sample.SourceID)
				}
			}
		}
	}
	if err := client.Close(); err != nil {
		t.Fatal(err)
	}
	expectNoGoroutineLeak(t, baseline)
}

func TestIntegrationDaemonErrorKeepsSessionUsable(t *testing.T) {
	socket := startTestd(t)
	ctx := context.Background()
	client, err := Dial(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	// The default daemon policy rejects periodic intervals below 10 ms.
	_, err = client.StartCapture(ctx, "run-too-fast", CaptureOptions{Interval: 5 * time.Millisecond})
	var daemonErr *DaemonError
	if !errors.As(err, &daemonErr) || !errors.Is(err, ErrDaemon) || !errors.Is(err, ErrWattch) {
		t.Fatalf("got %v", err)
	}
	if _, err := client.Capture(ctx, 30*time.Millisecond, 10*time.Millisecond); err != nil {
		t.Fatalf("session unusable after a daemon error: %v", err)
	}
}

func TestIntegrationPeriodicMeter(t *testing.T) {
	socket := startTestd(t)
	baseline := runtime.NumGoroutine()
	ctx := context.Background()
	meter := NewMeter(WithSocketPath(socket), WithInterval(10*time.Millisecond))
	if err := meter.Start(ctx, "start"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(80 * time.Millisecond)
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	if len(trace.Samples) != 1 {
		t.Fatalf("samples %+v", trace.Samples)
	}
	sample := trace.Samples[0]
	// The scenario's package counter ramps 0.42 J per tick, so energy is
	// strictly positive over any window.
	pkg := sample.Energy["cpu/package/0/energy"]
	if pkg <= 0 {
		t.Fatalf("package energy %v", pkg)
	}
	// Core and DRAM are nested under package and never double counted.
	if sample.Energy["cpu/package/0/core/0/energy"] <= 0 || sample.Energy["cpu/package/0/dram/energy"] <= 0 ||
		!approx(sample.TotalJoules(), pkg) {
		t.Fatalf("nested domains: %+v total %v", sample.Energy, sample.TotalJoules())
	}
	if sample.EstimatedEnergy["gpu/0/power"] <= 0 {
		t.Fatalf("GPU instant power estimate %+v", sample.EstimatedEnergy)
	}
	if _, ok := sample.Energy["scheduler/wakeups"]; ok {
		t.Fatal("a COUNTER source is not an energy domain")
	}
	expectNoGoroutineLeak(t, baseline)
}

func TestIntegrationChildOnlyCaptureCountsTheChild(t *testing.T) {
	socket := startTestd(t)
	ctx := context.Background()
	meter := NewMeter(WithSocketPath(socket), WithSourceIDs(3))
	if err := meter.Start(ctx, "dram-only"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(50 * time.Millisecond)
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	sample := trace.Samples[0]
	dram := sample.Energy["cpu/package/0/dram/energy"]
	if len(sample.Energy) != 1 || dram <= 0 || !approx(sample.TotalJoules(), dram) {
		t.Fatalf("sample %+v", sample)
	}
}

func TestIntegrationMilestoneMeter(t *testing.T) {
	socket := startTestd(t)
	ctx := context.Background()
	meter := NewMeter(WithSocketPath(socket), WithInterval(0))
	if err := meter.Start(ctx, "start"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(50 * time.Millisecond)
	if err := meter.Record(ctx, "mid"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(50 * time.Millisecond)
	if err := meter.Stop(ctx); err != nil {
		t.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		t.Fatal(err)
	}
	if len(trace.Samples) != 2 || trace.Samples[0].Tag != "start" || trace.Samples[1].Tag != "mid" {
		t.Fatalf("samples %+v", trace.Samples)
	}
	for _, sample := range trace.Samples {
		if sample.Energy["cpu/package/0/energy"] <= 0 {
			t.Fatalf("%s: package energy %v", sample.Tag, sample.Energy["cpu/package/0/energy"])
		}
	}
	// Opening read, one event read, closing read.
	if meter.stopAck == nil || meter.stopAck.BatchesSent != 3 {
		t.Fatalf("stop ack %+v", meter.stopAck)
	}
}

func TestIntegrationEventReadsTieABatchToTheEvent(t *testing.T) {
	socket := startTestd(t)
	ctx := context.Background()
	client, err := Dial(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()

	var mu sync.Mutex
	var seen []uint64
	opening := make(chan struct{})
	var once sync.Once
	// A long interval keeps periodic reads away from the event: an event
	// within the daemon's minimum read spacing (10 ms) of the capture's
	// previous read is stamped without a read.
	ack, err := client.StartCapture(ctx, "run-event-read", CaptureOptions{
		Interval:   time.Second,
		EventReads: true,
		OnRawBatch: func(batch RawSampleBatch) error {
			mu.Lock()
			seen = append(seen, batch.BatchSequenceNo)
			mu.Unlock()
			once.Do(func() { close(opening) })
			return nil
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if !ack.EventReads {
		t.Fatal("event reads not granted")
	}
	<-opening
	time.Sleep(30 * time.Millisecond) // past the 10 ms spacing after the opening read
	eventAck, err := client.RecordEvent(ctx, "run-event-read", "e1", "TARGET_SPAWN", nil)
	if err != nil {
		t.Fatal(err)
	}
	read := eventAck.Event.Read
	if read == nil || read.ReadStartNs > read.ReadEndNs || eventAck.Event.MonotonicNs > read.ReadStartNs {
		t.Fatalf("event %+v read %+v", eventAck.Event, read)
	}
	// The read batch is written before the event's EventBatch, so it has
	// already been dispatched when RecordEvent returns.
	mu.Lock()
	dispatched := slices.Contains(seen, read.BatchSequenceNo)
	mu.Unlock()
	if !dispatched {
		t.Fatalf("read batch %d not among %v", read.BatchSequenceNo, seen)
	}
	if _, err := client.StopCapture(ctx, "run-event-read"); err != nil {
		t.Fatal(err)
	}
}

func TestIntegrationMeasureWithScopeRecord(t *testing.T) {
	socket := startTestd(t)
	baseline := runtime.NumGoroutine()
	trace, err := Measure(context.Background(), func(ctx context.Context, s *Scope) error {
		time.Sleep(40 * time.Millisecond)
		if err := s.Record(ctx, "phase2"); err != nil {
			return err
		}
		time.Sleep(40 * time.Millisecond)
		return nil
	}, WithSocketPath(socket), WithTag("phase1"))
	if err != nil {
		t.Fatal(err)
	}
	if len(trace.Samples) != 2 || trace.Samples[0].Tag != "phase1" || trace.Samples[1].Tag != "phase2" {
		t.Fatalf("samples %+v", trace.Samples)
	}
	for _, sample := range trace.Samples {
		if sample.Duration < 20*time.Millisecond || sample.Energy["cpu/package/0/energy"] <= 0 {
			t.Fatalf("sample %+v", sample)
		}
	}
	if !approx(trace.TotalJoules(), trace.Samples[0].TotalJoules()+trace.Samples[1].TotalJoules()) {
		t.Fatal("trace total is not the sum of its phases")
	}
	expectNoGoroutineLeak(t, baseline)
}

func TestIntegrationMeasureValueMilestoneOnly(t *testing.T) {
	socket := startTestd(t)
	value, trace, err := MeasureValue(context.Background(), func(ctx context.Context, s *Scope) (int, error) {
		time.Sleep(30 * time.Millisecond)
		return 42, nil
	}, WithSocketPath(socket), WithInterval(0))
	if err != nil {
		t.Fatal(err)
	}
	if value != 42 || len(trace.Samples) != 1 || trace.Samples[0].Tag != "start" ||
		trace.Samples[0].Energy["cpu/package/0/energy"] <= 0 {
		t.Fatalf("value %d trace %+v", value, trace)
	}
}

func busyWork(ctx context.Context) (string, error) {
	time.Sleep(40 * time.Millisecond)
	return "done", nil
}

func TestIntegrationWrap(t *testing.T) {
	socket := startTestd(t)
	var traces []*EnergyTrace
	measured := Wrap(busyWork, WithSocketPath(socket),
		WithHandler(HandlerFunc(func(trace *EnergyTrace) error { traces = append(traces, trace); return nil })))
	for i := 0; i < 2; i++ {
		value, err := measured(context.Background())
		if err != nil || value != "done" {
			t.Fatalf("call %d: %q %v", i, value, err)
		}
	}
	if len(traces) != 2 {
		t.Fatalf("%d traces", len(traces))
	}
	for _, trace := range traces {
		if len(trace.Samples) != 1 || trace.Samples[0].Tag != "busyWork" ||
			trace.Samples[0].Energy["cpu/package/0/energy"] <= 0 {
			t.Fatalf("trace %+v", trace.Samples)
		}
	}

	var out bytes.Buffer
	printed := Wrap(busyWork, WithSocketPath(socket), WithTag("printed"), WithHandler(PrintHandler{Writer: &out}))
	if _, err := printed(context.Background()); err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(out.String(), "printed: ") || !strings.Contains(out.String(), "  cpu/package/0/energy: ") {
		t.Fatalf("print handler output %q", out.String())
	}
}

func TestIntegrationHelpersReturnFnErrors(t *testing.T) {
	socket := startTestd(t)
	sentinel := errors.New("work failed")

	trace, err := Measure(context.Background(), func(ctx context.Context, s *Scope) error {
		time.Sleep(20 * time.Millisecond)
		return sentinel
	}, WithSocketPath(socket))
	if err != sentinel || trace == nil || len(trace.Samples) != 1 {
		t.Fatalf("Measure: trace %+v err %v", trace, err)
	}

	value, _, err := MeasureValue(context.Background(), func(ctx context.Context, s *Scope) (int, error) {
		return 7, sentinel
	}, WithSocketPath(socket), WithInterval(0))
	if !errors.Is(err, sentinel) || value != 7 {
		t.Fatalf("MeasureValue: %d %v", value, err)
	}

	handled := 0
	failing := Wrap(func(ctx context.Context) (int, error) { return 0, sentinel },
		WithSocketPath(socket), WithHandler(HandlerFunc(func(*EnergyTrace) error { handled++; return nil })))
	if _, err := failing(context.Background()); err != sentinel || handled != 1 {
		t.Fatalf("Wrap: err %v handled %d", err, handled)
	}
}
