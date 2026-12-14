package wattch

// A scripted fake daemon speaking protocol v0.4, for deterministic client
// and meter tests. Each test drives one connection with a linear script.

import (
	"context"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"net"
	"os"
	"testing"
	"time"
)

type fakeSample struct {
	id            uint32
	value         map[string]any
	wrapCount     *uint64
	discontinuous bool
}

func i64Value(v int64) map[string]any   { return map[string]any{"type": "i64", "value": v} }
func f64Value(v float64) map[string]any { return map[string]any{"type": "f64", "value": v} }

func fakeDescriptor(id uint32, path, kind, unit, temporality, parentPath string, maxValue any) map[string]any {
	d := map[string]any{
		"local_source_id": id, "source_uid": "fake://fake-node/" + path, "node_id": "fake-node",
		"backend": "fake", "kind": kind, "unit": unit, "temporality": temporality,
		"evidence_class": "RAW_HARDWARE_COUNTER", "source_path": path, "parent_source_uid": nil,
		"clock_domain": "monotonic", "sampling_mode": "SYNTHETIC", "nominal_period_ns": nil,
		"max_value": maxValue, "resolution": 1.0, "labels": map[string]any{},
	}
	if parentPath != "" {
		d["parent_source_uid"] = "fake://fake-node/" + parentPath
	}
	return d
}

// fakeSources: package (uJ, wraps at 1e6), DRAM nested under package, GPU
// instant power in watts.
func fakeSources() []map[string]any {
	return []map[string]any{
		fakeDescriptor(1, "cpu/package/0/energy", "CPU_PACKAGE_ENERGY", "MICROJOULE", "CUMULATIVE", "", 1e6),
		fakeDescriptor(2, "cpu/package/0/dram/energy", "DRAM_ENERGY", "MICROJOULE", "CUMULATIVE", "cpu/package/0/energy", 1e6),
		fakeDescriptor(3, "gpu/0/power", "GPU_POWER", "WATT", "INSTANT", "", nil),
	}
}

// fakeValues: package +1000 uJ/tick, DRAM +200 uJ/tick, GPU 10 W.
func fakeValues(tick int) []fakeSample {
	return []fakeSample{
		{id: 1, value: i64Value(10_000 + 1_000*int64(tick))},
		{id: 2, value: i64Value(5_000 + 200*int64(tick))},
		{id: 3, value: f64Value(10)},
	}
}

type fakePeer struct {
	t        *testing.T
	conn     net.Conn
	nodeID   string
	sources  []map[string]any
	values   func(tick int) []fakeSample
	runID    string
	accepted map[uint32]bool
	tick     int
	clockNs  uint64

	batchSeq, eventSeq       uint64
	batchesSent, samplesSent uint64
}

func newFakePeer(t *testing.T, conn net.Conn) *fakePeer {
	return &fakePeer{t: t, conn: conn, nodeID: "fake-node", sources: fakeSources(), values: fakeValues}
}

// now is a deterministic daemon clock: 1 ms per reading.
func (p *fakePeer) now() uint64 {
	p.clockNs += 1_000_000
	return p.clockNs
}

func (p *fakePeer) read() (frameKind, map[string]any, bool) {
	kind, payload, err := readFrame(p.conn)
	if err != nil {
		return 0, nil, false
	}
	var body map[string]any
	if err := json.Unmarshal(payload, &body); err != nil {
		p.t.Errorf("fake daemon: invalid JSON %q: %v", payload, err)
		return 0, nil, false
	}
	return kind, body, true
}

func (p *fakePeer) expect(kind frameKind) (map[string]any, bool) {
	got, body, ok := p.read()
	if !ok {
		p.t.Errorf("fake daemon: connection ended while waiting for %s", kind)
		return nil, false
	}
	if got != kind {
		p.t.Errorf("fake daemon: got %s, want %s", got, kind)
		return nil, false
	}
	return body, true
}

// expectEOF waits for the client to close the connection.
func (p *fakePeer) expectEOF() {
	if kind, _, ok := p.read(); ok {
		p.t.Errorf("fake daemon: got %s, want the connection to close", kind)
	}
}

func (p *fakePeer) send(kind frameKind, payload any) bool {
	body, err := json.Marshal(payload)
	if err != nil {
		p.t.Errorf("fake daemon: marshal %s: %v", kind, err)
		return false
	}
	return writeFrame(p.conn, kind, body) == nil
}

func (p *fakePeer) sendError(code uint32, message string) bool {
	return p.send(frameError, map[string]any{"code": code, "message": message})
}

func (p *fakePeer) hello(protocolVersion string) bool {
	if _, ok := p.expect(frameHelloRequest); !ok {
		return false
	}
	return p.send(frameHelloResponse, map[string]any{
		"daemon_name": "fake-daemon", "daemon_version": "0.0.0", "protocol_version": protocolVersion,
		"node_id": p.nodeID, "clock_instance_id": "fake-clock", "sources": p.sources,
	})
}

// start reads a StartCapture and acknowledges the requested (or all)
// sources.
func (p *fakePeer) start(eventReads bool) (map[string]any, bool) {
	req, ok := p.expect(frameStartCapture)
	if !ok {
		return nil, false
	}
	p.runID, _ = req["run_id"].(string)
	requested, _ := req["source_ids"].([]any)
	accepted := []uint32{}
	if len(requested) == 0 {
		for _, source := range p.sources {
			accepted = append(accepted, source["local_source_id"].(uint32))
		}
	} else {
		for _, id := range requested {
			accepted = append(accepted, uint32(id.(float64)))
		}
	}
	p.accepted = map[uint32]bool{}
	for _, id := range accepted {
		p.accepted[id] = true
	}
	p.tick, p.batchSeq, p.eventSeq, p.batchesSent, p.samplesSent = 0, 0, 0, 0, 0
	ack := map[string]any{"run_id": p.runID, "accepted_source_ids": accepted}
	if eventReads {
		ack["event_reads"] = true
	}
	return req, p.send(frameStartCaptureAck, ack)
}

// emitBatch reads the fake sources once and sends the batch.
func (p *fakePeer) emitBatch() (seq, readStart, readEnd uint64, ok bool) {
	readStart = p.now()
	samples := []map[string]any{}
	if p.values != nil {
		for _, s := range p.values(p.tick) {
			if !p.accepted[s.id] {
				continue
			}
			sample := map[string]any{"source_id": s.id, "sequence_no": p.tick, "monotonic_ns": readStart, "value": s.value}
			if s.wrapCount != nil {
				sample["wrap_count"] = *s.wrapCount
			}
			if s.discontinuous {
				sample["wrap_discontinuous"] = true
			}
			samples = append(samples, sample)
		}
	}
	readEnd = p.now()
	seq = p.batchSeq
	ok = p.send(frameRawSampleBatch, map[string]any{
		"run_id": p.runID, "node_id": p.nodeID, "batch_sequence_no": seq, "samples": samples,
	})
	p.tick++
	p.batchSeq++
	p.batchesSent++
	p.samplesSent += uint64(len(samples))
	return seq, readStart, readEnd, ok
}

// answerEvent stamps a RecordEvent: optional read batch, then the
// authoritative EventBatch, then the ack.
func (p *fakePeer) answerEvent(req map[string]any, withRead bool) bool {
	event := map[string]any{
		"event_id": req["event_id"], "run_id": req["run_id"], "node_id": p.nodeID,
		"monotonic_ns": p.now(), "kind": req["kind"], "labels": req["labels"],
	}
	if withRead {
		seq, start, end, ok := p.emitBatch()
		if !ok {
			return false
		}
		event["read"] = map[string]any{"batch_sequence_no": seq, "read_start_ns": start, "read_end_ns": end}
	}
	if !p.send(frameEventBatch, map[string]any{
		"run_id": p.runID, "node_id": p.nodeID, "batch_sequence_no": p.eventSeq, "events": []any{event},
	}) {
		return false
	}
	p.eventSeq++
	return p.send(frameRecordEventAck, map[string]any{"event": event})
}

func (p *fakePeer) sendStopAck() bool {
	return p.send(frameStopCaptureAck, map[string]any{
		"run_id": p.runID, "batches_sent": p.batchesSent, "samples_sent": p.samplesSent,
	})
}

// serveMilestone serves one milestone-only capture: an opening read, a
// read per event and a closing read on stop. It returns the RecordEvent
// requests it saw.
func (p *fakePeer) serveMilestone() ([]map[string]any, bool) {
	if _, ok := p.start(true); !ok {
		return nil, false
	}
	if _, _, _, ok := p.emitBatch(); !ok {
		return nil, false
	}
	var events []map[string]any
	for {
		kind, body, ok := p.read()
		if !ok {
			p.t.Errorf("fake daemon: connection ended during the capture")
			return events, false
		}
		switch kind {
		case frameRecordEvent:
			events = append(events, body)
			if !p.answerEvent(body, true) {
				return events, false
			}
		case frameStopCapture:
			if _, _, _, ok := p.emitBatch(); !ok {
				return events, false
			}
			return events, p.sendStopAck()
		default:
			p.t.Errorf("fake daemon: unexpected %s during capture", kind)
			return events, false
		}
	}
}

func waitDone(t *testing.T, done <-chan struct{}) {
	t.Helper()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Errorf("fake daemon script did not finish")
	}
}

// dialPipe connects a Client to a scripted fake daemon over net.Pipe.
func dialPipe(t *testing.T, script func(p *fakePeer)) (*Client, <-chan struct{}, error) {
	t.Helper()
	clientConn, serverConn := net.Pipe()
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer serverConn.Close()
		script(newFakePeer(t, serverConn))
	}()
	t.Cleanup(func() {
		_ = clientConn.Close()
		waitDone(t, done)
	})
	client, err := newClient(context.Background(), clientConn, "pipe", "gowattch-test")
	return client, done, err
}

func uniqueSocketPath(kind string) string {
	return fmt.Sprintf("/tmp/wattch-go-%s-%d-%x.sock", kind, os.Getpid(), rand.Uint64())
}

// startFakeDaemon serves one connection on a Unix socket with script.
func startFakeDaemon(t *testing.T, script func(p *fakePeer)) (string, <-chan struct{}) {
	t.Helper()
	path := uniqueSocketPath("fake")
	listener, err := net.Listen("unix", path)
	if err != nil {
		t.Fatalf("listen %s: %v", path, err)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		script(newFakePeer(t, conn))
	}()
	t.Cleanup(func() {
		_ = listener.Close()
		waitDone(t, done)
		_ = os.Remove(path)
	})
	return path, done
}
