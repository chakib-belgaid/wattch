package wattch

import (
	"context"
	"errors"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"
)

// -- pure validation -----------------------------------------------------------

func TestCompatibleProtocolVersion(t *testing.T) {
	for version, want := range map[string]bool{
		"0.4.0": true, "0.4.99": true, "0.4": true,
		"0.3.99": false, "0.5.0": false, "1.4.0": false, "garbage": false, "": false,
	} {
		if got := compatibleProtocolVersion(version); got != want {
			t.Errorf("compatibleProtocolVersion(%q) = %v", version, got)
		}
	}
}

func TestValidateRunID(t *testing.T) {
	if err := validateRunID("run-1 ok"); err != nil {
		t.Fatal(err)
	}
	// Only C0 controls and DEL are rejected in run ids, as in pywattch.
	if err := validateRunID("run\u0085"); err != nil {
		t.Fatalf("C1 control in run id: %v", err)
	}
	cases := map[string]string{
		"":                                  "must not be empty",
		"  \t":                              "must not be empty",
		strings.Repeat("x", 257):            "exceeds 256",
		"run\x01":                           "control characters",
		"run\x7f":                           "control characters",
		"run\xff":                           "valid UTF-8",
		strings.Repeat("é", 129):            "exceeds 256", // 258 bytes
		strings.Repeat("x", 256)[1:] + "\n": "control characters",
	}
	for runID, substring := range cases {
		expectProtocolError(t, validateRunID(runID), substring)
	}
}

func TestValidateRecordEvent(t *testing.T) {
	if err := validateRecordEvent("r", "e", "K", map[string]string{"tag": ""}); err != nil {
		t.Fatalf("empty label value is allowed: %v", err)
	}
	tooMany := map[string]string{}
	for i := 0; i < 65; i++ {
		tooMany[strings.Repeat("k", i+1)] = "v"
	}
	cases := []struct {
		runID, eventID, kind string
		labels               map[string]string
		substring            string
	}{
		{"", "e", "K", nil, "run_id must not be empty"},
		{"r", " ", "K", nil, "event_id must not be empty"},
		{"r", strings.Repeat("e", 257), "K", nil, "event_id exceeds 256"},
		{"r", "e\u0085", "K", nil, "event_id must not contain control"},
		{"r", "e", "", nil, "event kind must not be empty"},
		{"r", "e", "K\x00", nil, "event kind must not contain control"},
		{"r", "e", "K", tooMany, "exceed 64 entries"},
		{"r", "e", "K", map[string]string{"": "v"}, "event label key must not be empty"},
		{"r", "e", "K", map[string]string{strings.Repeat("k", 129): "v"}, "event label key exceeds 128"},
		{"r", "e", "K", map[string]string{"k": strings.Repeat("v", 1025)}, "exceeds 1024"},
		{"r", "e", "K", map[string]string{"k": "a\nb"}, "event label value must not contain control"},
	}
	for _, c := range cases {
		expectProtocolError(t, validateRecordEvent(c.runID, c.eventID, c.kind, c.labels), c.substring)
	}
}

func validHello() HelloResponse {
	return HelloResponse{
		DaemonName: "d", DaemonVersion: "0", ProtocolVersion: ProtocolVersion, NodeID: "n", ClockInstanceID: "c",
		Sources: []SourceDescriptor{
			descriptorFor(descriptorSpec{uid: "u1", path: "p1", kind: "CPU_PACKAGE_ENERGY"}),
		},
	}
}

func TestValidateHello(t *testing.T) {
	hello := validHello()
	hello.Sources[0].NodeID = "n"
	if err := validateHello(&hello); err != nil {
		t.Fatal(err)
	}
	mutate := []struct {
		change    func(h *HelloResponse)
		substring string
	}{
		{func(h *HelloResponse) { h.ProtocolVersion = "0.3.0" }, "not compatible"},
		{func(h *HelloResponse) { h.NodeID = " " }, "node_id must not be empty"},
		{func(h *HelloResponse) { h.ClockInstanceID = "" }, "clock_instance_id must not be empty"},
		{func(h *HelloResponse) { h.Sources[0].Unit = "" }, "field unit must be a non-empty string"},
		{func(h *HelloResponse) { h.Sources[0].NodeID = "other" }, "belongs to node"},
		{func(h *HelloResponse) { h.Sources = append(h.Sources, h.Sources[0]) }, "duplicate local source id 1"},
		{func(h *HelloResponse) {
			second := h.Sources[0]
			second.LocalSourceID = 2
			h.Sources = append(h.Sources, second)
		}, `duplicate source uid "u1"`},
	}
	for _, m := range mutate {
		hello := validHello()
		hello.Sources[0].NodeID = "n"
		m.change(&hello)
		expectProtocolError(t, validateHello(&hello), m.substring)
	}
}

func TestIntervalMillisNeverRounds(t *testing.T) {
	for interval, want := range map[time.Duration]uint64{0: 0, 10 * time.Millisecond: 10, time.Second: 1000} {
		if got, err := intervalMillis(interval); err != nil || got != want {
			t.Errorf("intervalMillis(%s) = %d, %v", interval, got, err)
		}
	}
	_, err := intervalMillis(1500 * time.Microsecond)
	expectProtocolError(t, err, "whole number of milliseconds")
	_, err = intervalMillis(-time.Millisecond)
	expectProtocolError(t, err, "must not be negative")
}

func TestValidateStartAck(t *testing.T) {
	set := func(ids ...uint32) map[uint32]struct{} {
		m := map[uint32]struct{}{}
		for _, id := range ids {
			m[id] = struct{}{}
		}
		return m
	}
	advertised := set(1, 2, 3)
	accepted, err := validateStartAck(&StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 2, 3}}, "r", advertised, advertised)
	if err != nil || len(accepted) != 3 {
		t.Fatalf("valid ack: %v %v", accepted, err)
	}
	dynamic := descriptorFor(descriptorSpec{uid: "dyn", path: "cgroup/cpu/usage_ns", kind: "OTHER"})
	dynamic.LocalSourceID = 10
	accepted, err = validateStartAck(&StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 10},
		DynamicSources: []SourceDescriptor{dynamic}}, "r", set(1), advertised)
	if err != nil || !reflect.DeepEqual(accepted, set(1, 10)) {
		t.Fatalf("dynamic ack: %v %v", accepted, err)
	}

	overlapping := dynamic
	overlapping.LocalSourceID = 2
	cases := []struct {
		ack       StartCaptureAck
		substring string
	}{
		{StartCaptureAck{RunID: "other", AcceptedSourceIDs: []uint32{1}}, "run_id"},
		{StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 2}}, "accepted_source_ids do not match"},
		{StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 1}}, "accepted_source_ids do not match"},
		{StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 10}, DynamicSources: []SourceDescriptor{dynamic, dynamic}},
			"duplicate ids"},
		{StartCaptureAck{RunID: "r", AcceptedSourceIDs: []uint32{1, 2}, DynamicSources: []SourceDescriptor{overlapping}},
			"overlaps static"},
	}
	for _, c := range cases {
		_, err := validateStartAck(&c.ack, "r", set(1), advertised)
		expectProtocolError(t, err, c.substring)
	}
}

func newTestCapture(accepted ...uint32) *capture {
	set := map[uint32]struct{}{}
	for _, id := range accepted {
		set[id] = struct{}{}
	}
	return &capture{
		runID: "bound-run", nodeID: "fake-node", accepted: set,
		positions: map[uint32]samplePosition{}, eventsByID: map[string]Event{}, done: make(chan struct{}),
	}
}

func i64Sample(source uint32, sequence, monotonic uint64) RawSample {
	return RawSample{SourceID: source, SequenceNo: sequence, MonotonicNs: monotonic, Value: RawValue{Type: RawValueI64, I64: 1}}
}

func TestValidateBatchInvariants(t *testing.T) {
	run := newTestCapture(1, 2)
	batch := func(seq uint64, samples ...RawSample) *RawSampleBatch {
		return &RawSampleBatch{RunID: "bound-run", NodeID: "fake-node", BatchSequenceNo: seq, Samples: samples}
	}
	wrongRun := batch(0, i64Sample(1, 0, 1))
	wrongRun.RunID = "other-run"
	expectProtocolError(t, run.validateBatch(wrongRun), "batch run_id")
	wrongNode := batch(0, i64Sample(1, 0, 1))
	wrongNode.NodeID = "other-node"
	expectProtocolError(t, run.validateBatch(wrongNode), "batch node_id")

	if err := run.validateBatch(batch(0, i64Sample(1, 0, 10), i64Sample(2, 0, 10))); err != nil {
		t.Fatal(err)
	}
	expectProtocolError(t, run.validateBatch(batch(0, i64Sample(1, 1, 11))), "batch sequence replay")
	expectProtocolError(t, run.validateBatch(batch(1, i64Sample(1, 1, 11), i64Sample(2, 1, 11), i64Sample(3, 1, 11))),
		"more samples than accepted")
	expectProtocolError(t, run.validateBatch(batch(1, i64Sample(3, 1, 11))), "unaccepted source id 3")
	expectProtocolError(t, run.validateBatch(batch(1, i64Sample(1, 1, 11), i64Sample(1, 2, 12))), "repeats source id 1")
	expectProtocolError(t, run.validateBatch(batch(1, i64Sample(1, 0, 11))), "source 1 sequence replay")
	expectProtocolError(t, run.validateBatch(batch(1, i64Sample(1, 1, 9))), "source 1 monotonic timestamp regressed")
	nan := i64Sample(1, 1, 11)
	nan.Value = RawValue{Type: RawValueF64, F64: math.NaN()}
	expectProtocolError(t, run.validateBatch(batch(1, nan)), "must be finite")

	// A rejected batch commits nothing; a valid one advances the counters.
	if err := run.validateBatch(batch(1, i64Sample(1, 1, 10))); err != nil {
		t.Fatal(err)
	}
	if run.batchesSeen != 2 || run.samplesSeen != 3 {
		t.Fatalf("counts: %d batches, %d samples", run.batchesSeen, run.samplesSeen)
	}
	expectProtocolError(t, run.validateStopAck(&StopCaptureAck{RunID: "bound-run", BatchesSent: 2, SamplesSent: 2}),
		"counts do not match")
	expectProtocolError(t, run.validateStopAck(&StopCaptureAck{RunID: "other", BatchesSent: 2, SamplesSent: 3}),
		"StopCaptureAck run_id")
	if err := run.validateStopAck(&StopCaptureAck{RunID: "bound-run", BatchesSent: 2, SamplesSent: 3}); err != nil {
		t.Fatal(err)
	}
}

func testEvent(id string, monotonic uint64, read *EventRead) Event {
	return Event{EventID: id, RunID: "bound-run", NodeID: "fake-node", MonotonicNs: monotonic, Kind: "TARGET_SPAWN",
		Labels: map[string]string{}, Read: read}
}

func TestValidateEventBatchInvariants(t *testing.T) {
	run := newTestCapture(1)
	batch := func(seq uint64, events ...Event) *EventBatch {
		return &EventBatch{RunID: "bound-run", NodeID: "fake-node", BatchSequenceNo: seq, Events: events}
	}
	// The read starts before the event's stamp, or ends before it starts.
	for _, read := range []EventRead{{3, 90, 130}, {3, 120, 110}} {
		expectProtocolError(t, run.validateEventBatch(batch(0, testEvent("e1", 100, &read))), "out of order")
	}
	foreign := testEvent("e1", 100, nil)
	foreign.RunID = "other"
	expectProtocolError(t, run.validateEventBatch(batch(0, foreign)), "does not match")
	badKind := testEvent("e1", 100, nil)
	badKind.Kind = "K\x07"
	expectProtocolError(t, run.validateEventBatch(batch(0, badKind)), "control characters")
	expectProtocolError(t, run.validateEventBatch(batch(0, testEvent("e1", 100, nil), testEvent("e1", 101, nil))),
		`duplicate event_id "e1"`)
	expectProtocolError(t, run.validateEventBatch(batch(0, testEvent("e1", 100, nil), testEvent("e2", 99, nil))),
		"monotonic timestamp regressed")

	if err := run.validateEventBatch(batch(0, testEvent("e1", 100, &EventRead{3, 100, 130}))); err != nil {
		t.Fatal(err)
	}
	expectProtocolError(t, run.validateEventBatch(batch(0, testEvent("e2", 200, nil))), "event batch sequence replay")
	expectProtocolError(t, run.validateEventBatch(batch(1, testEvent("e1", 200, nil))), `duplicate event_id "e1"`)
	expectProtocolError(t, run.validateEventBatch(batch(1, testEvent("e2", 50, nil))), "monotonic timestamp regressed")

	if err := run.validateEventAck(&RecordEventAck{Event: testEvent("e1", 100, &EventRead{3, 100, 130})}); err != nil {
		t.Fatal(err)
	}
	expectProtocolError(t, run.validateEventAck(&RecordEventAck{Event: testEvent("e1", 100, nil)}),
		"does not match its authoritative EventBatch")
	expectProtocolError(t, run.validateEventAck(&RecordEventAck{Event: testEvent("e9", 100, nil)}),
		"arrived before its authoritative EventBatch")
}

// -- socket discovery ----------------------------------------------------------

func TestFirstExisting(t *testing.T) {
	exists := func(path string) bool { return path == "/b" || path == "/c" }
	if got := firstExisting([]string{"/a", "/b", "/c"}, exists); got != "/b" {
		t.Fatalf("got %s", got)
	}
	if got := firstExisting([]string{"/a", "/z"}, exists); got != "/a" {
		t.Fatalf("fallback got %s", got)
	}
}

func TestDefaultSocketCandidatesUseOnlyTrustedRuntimeDirs(t *testing.T) {
	runtimeDir := "/run/user/4242"
	t.Setenv("XDG_RUNTIME_DIR", runtimeDir)
	want := []string{RunWattchSocket, filepath.Join(runtimeDir, "wattch", "wattch-powerd.sock")}
	if got := DefaultSocketCandidates(); !reflect.DeepEqual(got, want) {
		t.Fatalf("candidates %v", got)
	}
	for _, candidate := range DefaultSocketCandidates() {
		if strings.HasPrefix(candidate, "/tmp/") {
			t.Fatalf("auto-discovery must never probe /tmp: %s", candidate)
		}
	}
	t.Setenv("XDG_RUNTIME_DIR", "")
	if got := DefaultSocketCandidates(); !reflect.DeepEqual(got, []string{RunWattchSocket}) {
		t.Fatalf("empty XDG_RUNTIME_DIR: %v", got)
	}
}

func TestDefaultSocketPathPrefersExistingXDGSocket(t *testing.T) {
	if pathExists(RunWattchSocket) {
		t.Skip("a system wattch-powerd socket exists on this machine")
	}
	runtimeDir := t.TempDir()
	t.Setenv("XDG_RUNTIME_DIR", runtimeDir)
	if got := DefaultSocketPath(); got != RunWattchSocket {
		t.Fatalf("no socket exists: got %s", got)
	}
	socket := filepath.Join(runtimeDir, "wattch", "wattch-powerd.sock")
	if err := os.MkdirAll(filepath.Dir(socket), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(socket, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if got := DefaultSocketPath(); got != socket {
		t.Fatalf("got %s, want %s", got, socket)
	}
}

func TestAutodetectConnectionErrorListsEveryCandidate(t *testing.T) {
	if pathExists(RunWattchSocket) {
		t.Skip("a system wattch-powerd socket exists on this machine")
	}
	runtimeDir := t.TempDir()
	t.Setenv("XDG_RUNTIME_DIR", runtimeDir)
	_, err := Dial(context.Background(), "")
	var connErr *ConnectionError
	if !errors.As(err, &connErr) || !errors.Is(err, ErrConnection) || !errors.Is(err, ErrWattch) {
		t.Fatalf("expected a connection error, got %v", err)
	}
	for _, want := range append([]string{"auto-detected"}, DefaultSocketCandidates()...) {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error %q does not mention %q", err, want)
		}
	}
}

func TestDialMissingExplicitSocket(t *testing.T) {
	_, err := Dial(context.Background(), "/tmp/wattch-go-missing-socket.sock")
	var connErr *ConnectionError
	if !errors.As(err, &connErr) || !strings.Contains(err.Error(), "failed to connect") ||
		strings.Contains(err.Error(), "auto-detected") {
		t.Fatalf("got %v", err)
	}
}

// -- scripted daemon -----------------------------------------------------------

func TestHelloExposesSources(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if client.NodeID() != "fake-node" || client.ProtocolVersion() != "0.4.0" || client.ClockInstanceID() != "fake-clock" ||
		client.Hello().DaemonName != "fake-daemon" {
		t.Fatalf("hello: %+v", client.Hello())
	}
	var paths []string
	for _, source := range client.Sources() {
		paths = append(paths, source.SourcePath)
	}
	if !reflect.DeepEqual(paths, []string{"cpu/package/0/energy", "cpu/package/0/dram/energy", "gpu/0/power"}) {
		t.Fatalf("paths %v", paths)
	}
	pkg, ok := client.SourceByID(1)
	if !ok || pkg.Unit != "MICROJOULE" || pkg.Temporality != "CUMULATIVE" || *pkg.MaxValue != 1e6 {
		t.Fatalf("source 1: %+v", pkg)
	}
	if _, ok := client.SourceByID(99); ok {
		t.Fatal("unknown source id found")
	}
}

func TestDialRejectsIncompatibleDaemonAndClosesConnection(t *testing.T) {
	_, done, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.3.0")
		p.expectEOF()
	})
	expectProtocolError(t, err, "not compatible")
	waitDone(t, done)
}

func TestDialSurfacesDaemonErrorDuringHello(t *testing.T) {
	_, _, err := dialPipe(t, func(p *fakePeer) {
		p.expect(frameHelloRequest)
		p.sendError(2, "unsupported version")
		p.expectEOF()
	})
	var daemonErr *DaemonError
	if !errors.As(err, &daemonErr) || daemonErr.Code != 2 || daemonErr.Message != "unsupported version" ||
		!errors.Is(err, ErrDaemon) || !errors.Is(err, ErrWattch) {
		t.Fatalf("got %v", err)
	}
}

func TestDialRejectsWrongAnswerKind(t *testing.T) {
	_, _, err := dialPipe(t, func(p *fakePeer) {
		p.expect(frameHelloRequest)
		p.send(frameStopCaptureAck, map[string]any{"run_id": "r", "batches_sent": 0, "samples_sent": 0})
		p.expectEOF()
	})
	expectProtocolError(t, err, "unexpected STOP_CAPTURE_ACK, expected HELLO_RESPONSE")
}

func TestStartCaptureRejectsBadRequestsBeforeSending(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.expectEOF() // nothing else may be sent
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	_, err = client.StartCapture(ctx, "run-x", CaptureOptions{Interval: 10 * time.Millisecond, SourceIDs: []uint32{99}})
	expectProtocolError(t, err, "unknown source ids requested: [99]")
	_, err = client.StartCapture(ctx, "run-x", CaptureOptions{Interval: 10 * time.Millisecond, SourceIDs: []uint32{1, 1}})
	expectProtocolError(t, err, "duplicates")
	_, err = client.StartCapture(ctx, strings.Repeat("x", 257), CaptureOptions{Interval: 10 * time.Millisecond})
	expectProtocolError(t, err, "256")
	_, err = client.RecordEvent(ctx, "run-x", "e1", "K", nil)
	expectProtocolError(t, err, "cannot record event")
	_, err = client.StopCapture(ctx, "run-x")
	expectProtocolError(t, err, "cannot stop run")
}

func TestDaemonErrorOnStartKeepsSessionUsable(t *testing.T) {
	requests := make(chan map[string]any, 2)
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		req, _ := p.expect(frameStartCapture)
		requests <- req
		p.sendError(7, "interval_ms below the daemon minimum")
		req, _ = p.start(true)
		requests <- req
		p.emitBatch()
		p.expect(frameStopCapture)
		p.emitBatch()
		p.sendStopAck()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	_, err = client.StartCapture(ctx, "run-a", CaptureOptions{Interval: 5 * time.Millisecond})
	var daemonErr *DaemonError
	if !errors.As(err, &daemonErr) || daemonErr.Code != 7 {
		t.Fatalf("got %v", err)
	}
	first := <-requests
	if first["interval_ms"] != 5.0 || first["event_reads"] != nil {
		t.Fatalf("first request %v", first)
	}

	var batches []RawSampleBatch
	ack, err := client.StartCapture(ctx, "run-b", CaptureOptions{
		SourceIDs:  []uint32{1},
		OnRawBatch: func(b RawSampleBatch) error { batches = append(batches, b); return nil },
	})
	if err != nil || !ack.EventReads {
		t.Fatalf("second start: %+v %v", ack, err)
	}
	second := <-requests
	if second["interval_ms"] != 0.0 || second["event_reads"] != true || !reflect.DeepEqual(second["source_ids"], []any{1.0}) {
		t.Fatalf("milestone-only start must request event reads: %v", second)
	}
	stop, err := client.StopCapture(ctx, "run-b")
	if err != nil {
		t.Fatal(err)
	}
	if stop.BatchesSent != 2 || stop.SamplesSent != 2 || len(batches) != 2 {
		t.Fatalf("stop %+v, %d batches", stop, len(batches))
	}
}

func TestRecordEventDispatchesReadAndEventBatchBeforeAck(t *testing.T) {
	recordPayload := make(chan map[string]any, 1)
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.emitBatch()
		req, _ := p.expect(frameRecordEvent)
		recordPayload <- req
		p.answerEvent(req, true)
		p.expect(frameStopCapture)
		p.emitBatch()
		p.sendStopAck()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()

	var mu sync.Mutex
	var order []string
	note := func(s string) {
		mu.Lock()
		order = append(order, s)
		mu.Unlock()
	}
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-e", CaptureOptions{
		OnRawBatch: func(b RawSampleBatch) error {
			note("raw")
			return nil
		},
		OnEventBatch: func(b EventBatch) error {
			note("event:" + b.Events[0].EventID)
			return nil
		},
	}); err != nil {
		t.Fatal(err)
	}
	ack, err := client.RecordEvent(ctx, "run-e", "spawn", "TARGET_SPAWN", map[string]string{"arm": "C1"})
	if err != nil {
		t.Fatal(err)
	}
	note("ack")
	if ack.Event.EventID != "spawn" || ack.Event.Kind != "TARGET_SPAWN" || ack.Event.Labels["arm"] != "C1" ||
		ack.Event.Read == nil || ack.Event.Read.BatchSequenceNo != 1 {
		t.Fatalf("ack %+v", ack.Event)
	}
	if got := <-recordPayload; !reflect.DeepEqual(got, map[string]any{
		"run_id": "run-e", "event_id": "spawn", "kind": "TARGET_SPAWN", "labels": map[string]any{"arm": "C1"},
	}) {
		t.Fatalf("RecordEvent payload %v", got)
	}
	if _, err := client.StopCapture(ctx, "run-e"); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	defer mu.Unlock()
	if !reflect.DeepEqual(order, []string{"raw", "raw", "event:spawn", "ack", "raw"}) {
		t.Fatalf("dispatch order %v", order)
	}
}

func TestStopAckCountMismatchFailsClosed(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.emitBatch()
		p.expect(frameStopCapture)
		p.batchesSent = 5
		p.sendStopAck()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-m", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	_, err = client.StopCapture(ctx, "run-m")
	expectProtocolError(t, err, "counts do not match")
	_, err = client.StartCapture(ctx, "run-n", CaptureOptions{})
	if !errors.Is(err, ErrConnection) || !strings.Contains(err.Error(), "connection is closed") {
		t.Fatalf("after failure: %v", err)
	}
}

func TestInvalidBatchFailsTheCapture(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.runID = "other-run"
		p.emitBatch()
		p.read() // StopCapture, if it was written before the client closed
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-v", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	_, err = client.StopCapture(ctx, "run-v")
	expectProtocolError(t, err, `batch run_id "other-run" does not match "run-v"`)
}

func TestDaemonErrorDuringCaptureReachesTheWaiter(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.emitBatch()
		p.expect(frameRecordEvent)
		p.sendError(7, "duplicate event id")
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-d", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	_, err = client.RecordEvent(ctx, "run-d", "e1", "K", nil)
	var daemonErr *DaemonError
	if !errors.As(err, &daemonErr) || daemonErr.Code != 7 {
		t.Fatalf("got %v", err)
	}
	_, err = client.StopCapture(ctx, "run-d")
	if !errors.As(err, &daemonErr) {
		t.Fatalf("stop after failure: %v", err)
	}
}

func TestUnexpectedFrameDuringCapture(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.send(frameStartCaptureAck, map[string]any{"run_id": p.runID, "accepted_source_ids": []uint32{1, 2, 3}})
		p.read()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-u", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	_, err = client.StopCapture(ctx, "run-u")
	expectProtocolError(t, err, "unexpected START_CAPTURE_ACK during capture")
}

func TestCallbackErrorEndsCapture(t *testing.T) {
	sentinel := errors.New("consumer full")
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.emitBatch()
		p.read()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	ctx := context.Background()
	if _, err := client.StartCapture(ctx, "run-c", CaptureOptions{
		OnRawBatch: func(RawSampleBatch) error { return sentinel },
	}); err != nil {
		t.Fatal(err)
	}
	_, err = client.StopCapture(ctx, "run-c")
	if !errors.Is(err, sentinel) || !errors.Is(err, ErrWattch) {
		t.Fatalf("got %v", err)
	}
}

func TestStopWithoutAckTimesOutAndCloses(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.expect(frameStopCapture)
		p.expectEOF() // never acknowledge
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if _, err := client.StartCapture(context.Background(), "run-t", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	started := time.Now()
	_, err = client.StopCapture(ctx, "run-t")
	expectProtocolError(t, err, "did not acknowledge StopCapture")
	if !errors.Is(err, context.DeadlineExceeded) || time.Since(started) > 2*time.Second {
		t.Fatalf("got %v after %s", err, time.Since(started))
	}
	if run := client.activeCapture(); run != nil {
		t.Fatal("capture still active after a failed stop")
	}
}

func TestRecordEventHonoursContextCancellation(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.expect(frameRecordEvent) // never answer
		p.expect(frameStopCapture)
		p.sendStopAck()
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	if _, err := client.StartCapture(context.Background(), "run-x", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(50*time.Millisecond, cancel)
	_, err = client.RecordEvent(ctx, "run-x", "e1", "K", nil)
	if !errors.Is(err, context.Canceled) || !errors.Is(err, ErrWattch) {
		t.Fatalf("got %v", err)
	}
	// The capture is still consistent: it stops cleanly.
	if _, err := client.StopCapture(context.Background(), "run-x"); err != nil {
		t.Fatal(err)
	}
}

func TestCloseIsIdempotentAndEndsTheReader(t *testing.T) {
	client, _, err := dialPipe(t, func(p *fakePeer) {
		p.hello("0.4.0")
		p.start(true)
		p.expectEOF()
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := client.StartCapture(context.Background(), "run-z", CaptureOptions{}); err != nil {
		t.Fatal(err)
	}
	run := client.activeCapture()
	if err := client.Close(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-run.done:
	default:
		t.Fatal("reader goroutine still running after Close")
	}
	if err := client.Close(); err != nil {
		t.Fatalf("second Close: %v", err)
	}
}
