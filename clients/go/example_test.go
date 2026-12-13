package wattch_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"os"
	"time"

	wattch "github.com/chakib-belgaid/wattch/clients/go"
)

func loadData()        {}
func compute()         {}
func trainEpoch() bool { return true }

// A Meter splits work into tagged phases. The socket is auto-detected
// unless WithSocketPath is given.
func ExampleMeter() {
	ctx := context.Background()
	meter := wattch.NewMeter(wattch.WithSocketPath("/tmp/wattch-testd.sock"))
	if err := meter.Start(ctx, "setup"); err != nil {
		log.Fatal(err)
	}
	loadData()
	if err := meter.Record(ctx, "compute"); err != nil {
		log.Fatal(err)
	}
	compute()
	if err := meter.Stop(ctx); err != nil {
		log.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		log.Fatal(err)
	}
	for _, sample := range trace.Samples {
		fmt.Printf("%s: %.3f J in %s\n", sample.Tag, sample.TotalJoules(), sample.Duration)
	}
}

// Milestone-only mode: the daemon reads its counters only at Start, at
// each Record and at Stop, with no periodic wake-ups in between.
func ExampleMeter_milestoneOnly() {
	ctx := context.Background()
	meter := wattch.NewMeter(wattch.WithInterval(0))
	if err := meter.Start(ctx, "warmup"); err != nil {
		log.Fatal(err)
	}
	compute()
	if err := meter.Record(ctx, "steady"); err != nil {
		log.Fatal(err)
	}
	compute()
	if err := meter.Stop(ctx); err != nil {
		log.Fatal(err)
	}
	trace, err := meter.Trace()
	if err != nil {
		log.Fatal(err)
	}
	fmt.Printf("%.3f J\n", trace.TotalJoules())
}

// Measure is the equivalent of pywattch's EnergyContext: fn splits its
// work into phases with s.Record.
func ExampleMeasure() {
	ctx := context.Background()
	trace, err := wattch.Measure(ctx, func(ctx context.Context, s *wattch.Scope) error {
		loadData()
		if err := s.Record(ctx, "phase2"); err != nil {
			return err
		}
		compute()
		return nil
	}, wattch.WithTag("phase1"), wattch.WithHandler(wattch.PrintHandler{}))
	if err != nil {
		log.Fatal(err)
	}
	encoded, _ := json.Marshal(trace)
	fmt.Println(string(encoded))
}

// MeasureValue returns fn's value alongside the trace.
func ExampleMeasureValue() {
	accuracy, trace, err := wattch.MeasureValue(context.Background(),
		func(ctx context.Context, s *wattch.Scope) (float64, error) {
			if !trainEpoch() {
				return 0, errors.New("training diverged")
			}
			return 0.93, nil
		}, wattch.WithInterval(20*time.Millisecond))
	if err != nil {
		log.Fatal(err)
	}
	fmt.Printf("accuracy %.2f for %.3f J\n", accuracy, trace.TotalJoules())
}

// Wrap is the equivalent of pywattch's measure_energy decorator: every call
// is measured and its trace handed to the handler (PrintHandler on stdout
// by default).
func ExampleWrap() {
	fetch := func(ctx context.Context) (int, error) {
		compute()
		return 200, nil
	}
	measured := wattch.Wrap(fetch,
		wattch.WithTag("fetch"),
		wattch.WithHandler(wattch.CSVHandler{Path: "energy.csv"}))
	for i := 0; i < 3; i++ {
		if _, err := measured(context.Background()); err != nil {
			log.Fatal(err)
		}
	}
}

// The low-level client streams raw, validated batches to callbacks.
func ExampleClient_StartCapture() {
	ctx := context.Background()
	client, err := wattch.Dial(ctx, "/tmp/wattch-testd.sock")
	if err != nil {
		log.Fatal(err)
	}
	defer client.Close()
	for _, source := range client.Sources() {
		fmt.Println(source.LocalSourceID, source.SourcePath, source.Unit, source.Temporality)
	}

	ack, err := client.StartCapture(ctx, "run-1", wattch.CaptureOptions{
		Interval:   10 * time.Millisecond,
		EventReads: true,
		OnRawBatch: func(batch wattch.RawSampleBatch) error {
			fmt.Println("batch", batch.BatchSequenceNo, len(batch.Samples))
			return nil
		},
	})
	if err != nil {
		log.Fatal(err)
	}
	event, err := client.RecordEvent(ctx, ack.RunID, "spawn", "TARGET_SPAWN", map[string]string{"arm": "C1"})
	if err != nil {
		log.Fatal(err)
	}
	if event.Event.Read != nil {
		fmt.Println("read batch", event.Event.Read.BatchSequenceNo)
	}
	stop, err := client.StopCapture(ctx, ack.RunID)
	if err != nil {
		var daemonErr *wattch.DaemonError
		if errors.As(err, &daemonErr) {
			log.Fatalf("daemon refused: %d %s", daemonErr.Code, daemonErr.Message)
		}
		log.Fatal(err)
	}
	fmt.Println(stop.BatchesSent, "batches")
}

// Capture is the one-call form of a periodic capture.
func ExampleClient_Capture() {
	ctx := context.Background()
	client, err := wattch.Dial(ctx, "") // auto-detect the daemon socket
	if err != nil {
		log.Fatal(err)
	}
	defer client.Close()
	batches, err := client.Capture(ctx, 100*time.Millisecond, 10*time.Millisecond)
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(len(batches), "batches")
}

func ExampleCumulativeDelta() {
	// A 32-bit-style counter wrapped twice between the readings; the daemon
	// reports authoritative wrap counts.
	start, end := uint64(1), uint64(3)
	delta, err := wattch.CumulativeDelta(wattch.CounterInterval{
		Start: 900_000, End: 100_000, MaxValue: 1_000_000,
		StartWrapCount: &start, EndWrapCount: &end,
	})
	if err != nil {
		log.Fatal(err)
	}
	fmt.Printf("%.0f uJ\n", delta)
	// Output: 1200000 uJ
}

func ExamplePrintHandler() {
	trace := &wattch.EnergyTrace{Samples: []wattch.EnergySample{{
		Tag:             "compute",
		Duration:        512300 * time.Microsecond,
		Energy:          map[string]float64{"cpu/package/0/energy": 4.2, "cpu/package/0/dram/energy": 0.3},
		EstimatedEnergy: map[string]float64{"gpu/0/power": 1.1},
		TopLevelDomains: []string{"cpu/package/0/energy"},
	}}}
	_ = wattch.PrintHandler{Writer: os.Stdout}.Process(trace)
	// Output:
	// compute: 512.3 ms, 4.200000 J
	//   cpu/package/0/dram/energy: 0.300000 J
	//   cpu/package/0/energy: 4.200000 J
	//   gpu/0/power: 1.100000 J (estimated)
}

func ExampleHandlerFunc() {
	keepTotals := wattch.HandlerFunc(func(trace *wattch.EnergyTrace) error {
		fmt.Printf("%.2f J\n", trace.TotalJoules())
		return nil
	})
	_ = keepTotals.Process(&wattch.EnergyTrace{Samples: []wattch.EnergySample{
		{Tag: "a", Energy: map[string]float64{"pkg": 1.5}},
		{Tag: "b", Energy: map[string]float64{"pkg": 0.25}},
	}})
	// Output: 1.75 J
}
