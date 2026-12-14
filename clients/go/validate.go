package wattch

// Protocol invariants checked by the client, ported from pywattch/client.py
// (_validate_hello, _validate_run_id, _validate_record_event,
// _validate_batch, _validate_event_batch, _validate_event_ack,
// _validate_stop_ack). They are part of the protocol, not decoration: a
// stream that violates them is rejected and the connection is closed.

import (
	"maps"
	"math"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

const (
	maxEventTextBytes      = 256
	maxEventLabels         = 64
	maxEventLabelKeyBytes  = 128
	maxEventLabelValueByte = 1024
)

type samplePosition struct {
	sequenceNo  uint64
	monotonicNs uint64
}

// capture is the state of one active capture. After StartCapture returns,
// every field except done, err and stopAck is owned by the reader
// goroutine; err and stopAck are written before done is closed and may be
// read by others only after it is.
type capture struct {
	runID          string
	nodeID         string
	readTimeout    time.Duration // zero: no read deadline (milestone-only)
	accepted       map[uint32]struct{}
	dynamicSources []SourceDescriptor
	onRawBatch     func(RawSampleBatch) error
	onEventBatch   func(EventBatch) error

	hasLastBatch         bool
	lastBatchSequenceNo  uint64
	hasLastEventBatch    bool
	lastEventBatchSeqNo  uint64
	hasLastEventNs       bool
	lastEventMonotonicNs uint64
	positions            map[uint32]samplePosition
	eventsByID           map[string]Event
	batchesSeen          uint64
	samplesSeen          uint64

	done    chan struct{}
	err     error
	stopAck *StopCaptureAck
}

// failure explains why the reader ended while what was awaited.
func (run *capture) failure(what string) error {
	if run.err != nil {
		return run.err
	}
	return protocolErrorf("capture ended before the daemon acknowledged %s", what)
}

func (run *capture) validateBatch(batch *RawSampleBatch) error {
	if batch.RunID != run.runID {
		return protocolErrorf("batch run_id %q does not match %q", batch.RunID, run.runID)
	}
	if batch.NodeID != run.nodeID {
		return protocolErrorf("batch node_id %q does not match %q", batch.NodeID, run.nodeID)
	}
	if run.hasLastBatch && batch.BatchSequenceNo <= run.lastBatchSequenceNo {
		return protocolErrorf("batch sequence replay or reordering detected")
	}
	if len(batch.Samples) > len(run.accepted) {
		return protocolErrorf("batch contains more samples than accepted sources")
	}
	seen := make(map[uint32]struct{}, len(batch.Samples))
	for _, sample := range batch.Samples {
		switch sample.Value.Type {
		case RawValueF64:
			if math.IsNaN(sample.Value.F64) || math.IsInf(sample.Value.F64, 0) {
				return protocolErrorf("floating raw sample value must be finite")
			}
		case RawValueI64, RawValueBytes:
		default:
			return protocolErrorf("unknown raw value type %q", sample.Value.Type)
		}
		if _, ok := run.accepted[sample.SourceID]; !ok {
			return protocolErrorf("sample references unaccepted source id %d", sample.SourceID)
		}
		if _, ok := seen[sample.SourceID]; ok {
			return protocolErrorf("batch repeats source id %d", sample.SourceID)
		}
		seen[sample.SourceID] = struct{}{}
		if previous, ok := run.positions[sample.SourceID]; ok {
			if sample.SequenceNo <= previous.sequenceNo {
				return protocolErrorf("source %d sequence replay or reordering detected", sample.SourceID)
			}
			if sample.MonotonicNs < previous.monotonicNs {
				return protocolErrorf("source %d monotonic timestamp regressed", sample.SourceID)
			}
		}
	}
	for _, sample := range batch.Samples {
		run.positions[sample.SourceID] = samplePosition{sequenceNo: sample.SequenceNo, monotonicNs: sample.MonotonicNs}
	}
	run.hasLastBatch = true
	run.lastBatchSequenceNo = batch.BatchSequenceNo
	run.batchesSeen++
	run.samplesSeen += uint64(len(batch.Samples))
	return nil
}

func (run *capture) validateEventBatch(batch *EventBatch) error {
	if batch.RunID != run.runID {
		return protocolErrorf("event batch run_id %q does not match %q", batch.RunID, run.runID)
	}
	if batch.NodeID != run.nodeID {
		return protocolErrorf("event batch node_id %q does not match %q", batch.NodeID, run.nodeID)
	}
	if run.hasLastEventBatch && batch.BatchSequenceNo <= run.lastEventBatchSeqNo {
		return protocolErrorf("event batch sequence replay or reordering detected")
	}

	seenInBatch := make(map[string]struct{}, len(batch.Events))
	hasLast, lastNs := run.hasLastEventNs, run.lastEventMonotonicNs
	for _, event := range batch.Events {
		if err := validateRecordEvent(event.RunID, event.EventID, event.Kind, event.Labels); err != nil {
			return err
		}
		if event.RunID != batch.RunID || event.NodeID != batch.NodeID {
			return protocolErrorf("event identity does not match its EventBatch envelope")
		}
		if event.Read != nil && !(event.MonotonicNs <= event.Read.ReadStartNs && event.Read.ReadStartNs <= event.Read.ReadEndNs) {
			return protocolErrorf("event read stamps out of order: expected monotonic_ns <= read_start_ns <= read_end_ns")
		}
		_, known := run.eventsByID[event.EventID]
		_, repeated := seenInBatch[event.EventID]
		if known || repeated {
			return protocolErrorf("duplicate event_id %q in capture stream", event.EventID)
		}
		if hasLast && event.MonotonicNs < lastNs {
			return protocolErrorf("event monotonic timestamp regressed")
		}
		seenInBatch[event.EventID] = struct{}{}
		hasLast, lastNs = true, event.MonotonicNs
	}

	run.hasLastEventBatch = true
	run.lastEventBatchSeqNo = batch.BatchSequenceNo
	run.hasLastEventNs, run.lastEventMonotonicNs = hasLast, lastNs
	for _, event := range batch.Events {
		run.eventsByID[event.EventID] = event
	}
	return nil
}

func (run *capture) validateEventAck(ack *RecordEventAck) error {
	authoritative, ok := run.eventsByID[ack.Event.EventID]
	if !ok {
		return protocolErrorf("RecordEventAck arrived before its authoritative EventBatch")
	}
	if !eventsEqual(ack.Event, authoritative) {
		return protocolErrorf("RecordEventAck event does not match its authoritative EventBatch")
	}
	return nil
}

func (run *capture) validateStopAck(ack *StopCaptureAck) error {
	if ack.RunID != run.runID {
		return protocolErrorf("StopCaptureAck run_id %q does not match %q", ack.RunID, run.runID)
	}
	if ack.BatchesSent != run.batchesSeen || ack.SamplesSent != run.samplesSeen {
		return protocolErrorf("StopCaptureAck counts do not match the batches observed by the client")
	}
	return nil
}

// validateStartAck checks the StartCaptureAck against the request and
// returns the accepted source set (static plus dynamic).
func validateStartAck(ack *StartCaptureAck, runID string, expected, advertised map[uint32]struct{}) (map[uint32]struct{}, error) {
	dynamic := make(map[uint32]struct{}, len(ack.DynamicSources))
	for _, source := range ack.DynamicSources {
		if _, ok := dynamic[source.LocalSourceID]; ok {
			return nil, protocolErrorf("StartCaptureAck dynamic_sources has duplicate ids")
		}
		dynamic[source.LocalSourceID] = struct{}{}
	}
	for id := range dynamic {
		if _, ok := advertised[id]; ok {
			return nil, protocolErrorf("StartCaptureAck dynamic_sources overlaps static HelloResponse sources")
		}
	}
	if ack.RunID != runID {
		return nil, protocolErrorf("StartCaptureAck run_id %q does not match %q", ack.RunID, runID)
	}
	accepted := make(map[uint32]struct{}, len(ack.AcceptedSourceIDs))
	for _, id := range ack.AcceptedSourceIDs {
		accepted[id] = struct{}{}
	}
	want := make(map[uint32]struct{}, len(expected)+len(dynamic))
	for id := range expected {
		want[id] = struct{}{}
	}
	for id := range dynamic {
		want[id] = struct{}{}
	}
	if len(accepted) != len(ack.AcceptedSourceIDs) || !maps.Equal(accepted, want) {
		return nil, protocolErrorf("StartCaptureAck accepted_source_ids do not match the requested source set")
	}
	return accepted, nil
}

// compatibleProtocolVersion accepts patch differences within the client's
// major.minor.
func compatibleProtocolVersion(daemonVersion string) bool {
	daemonParts := strings.Split(daemonVersion, ".")
	clientParts := strings.Split(ProtocolVersion, ".")
	return len(daemonParts) >= 2 && daemonParts[0] == clientParts[0] && daemonParts[1] == clientParts[1]
}

func validateHello(hello *HelloResponse) error {
	if !compatibleProtocolVersion(hello.ProtocolVersion) {
		return protocolErrorf("daemon protocol %q is not compatible with client protocol %q", hello.ProtocolVersion, ProtocolVersion)
	}
	if strings.TrimSpace(hello.NodeID) == "" {
		return protocolErrorf("HelloResponse node_id must not be empty")
	}
	if strings.TrimSpace(hello.ClockInstanceID) == "" {
		return protocolErrorf("HelloResponse clock_instance_id must not be empty in protocol v0.2")
	}
	ids := make(map[uint32]struct{}, len(hello.Sources))
	uids := make(map[string]struct{}, len(hello.Sources))
	for _, source := range hello.Sources {
		required := []struct{ name, value string }{
			{"source_uid", source.SourceUID},
			{"node_id", source.NodeID},
			{"backend", source.Backend},
			{"kind", source.Kind},
			{"unit", source.Unit},
			{"temporality", source.Temporality},
			{"evidence_class", source.EvidenceClass},
			{"source_path", source.SourcePath},
			{"clock_domain", source.ClockDomain},
			{"sampling_mode", source.SamplingMode},
		}
		for _, field := range required {
			if strings.TrimSpace(field.value) == "" {
				return protocolErrorf("source descriptor field %s must be a non-empty string", field.name)
			}
		}
		if _, ok := ids[source.LocalSourceID]; ok {
			return protocolErrorf("duplicate local source id %d", source.LocalSourceID)
		}
		if _, ok := uids[source.SourceUID]; ok {
			return protocolErrorf("duplicate source uid %q", source.SourceUID)
		}
		if source.NodeID != hello.NodeID {
			return protocolErrorf("source %q belongs to node %q, not %q", source.SourceUID, source.NodeID, hello.NodeID)
		}
		ids[source.LocalSourceID] = struct{}{}
		uids[source.SourceUID] = struct{}{}
	}
	return nil
}

// validateRunID: non-empty, valid UTF-8, at most 256 bytes, and no C0
// control characters or DEL.
func validateRunID(runID string) error {
	if strings.TrimSpace(runID) == "" {
		return protocolErrorf("run_id must not be empty")
	}
	if !utf8.ValidString(runID) {
		return protocolErrorf("run_id must be valid UTF-8")
	}
	if len(runID) > maxRunIDBytes {
		return protocolErrorf("run_id exceeds 256 UTF-8 bytes")
	}
	for _, r := range runID {
		if r < 32 || r == 127 {
			return protocolErrorf("run_id must not contain control characters")
		}
	}
	return nil
}

func validateRecordEvent(runID, eventID, kind string, labels map[string]string) error {
	if err := validateRunID(runID); err != nil {
		return err
	}
	if err := validateEventText(eventID, "event_id", maxEventTextBytes); err != nil {
		return err
	}
	if err := validateEventText(kind, "event kind", maxEventTextBytes); err != nil {
		return err
	}
	if len(labels) > maxEventLabels {
		return protocolErrorf("event labels exceed 64 entries")
	}
	for _, key := range sortedKeys(labels) {
		if err := validateEventText(key, "event label key", maxEventLabelKeyBytes); err != nil {
			return err
		}
		value := labels[key]
		if !utf8.ValidString(value) {
			return protocolErrorf("event label value must be valid UTF-8")
		}
		if len(value) > maxEventLabelValueByte {
			return protocolErrorf("event label value exceeds 1024 UTF-8 bytes")
		}
		if containsControl(value) {
			return protocolErrorf("event label value must not contain control characters")
		}
	}
	return nil
}

func validateEventText(value, name string, limit int) error {
	if strings.TrimSpace(value) == "" {
		return protocolErrorf("%s must not be empty", name)
	}
	if !utf8.ValidString(value) {
		return protocolErrorf("%s must be valid UTF-8", name)
	}
	if len(value) > limit {
		return protocolErrorf("%s exceeds %d UTF-8 bytes", name, limit)
	}
	if containsControl(value) {
		return protocolErrorf("%s must not contain control characters", name)
	}
	return nil
}

// containsControl reports Unicode category Cc characters (C0, DEL, C1).
func containsControl(value string) bool {
	return strings.IndexFunc(value, unicode.IsControl) >= 0
}

func validateRequestedEvent(event Event, runID, eventID, kind string, labels map[string]string) error {
	if event.RunID != runID || event.EventID != eventID || event.Kind != kind || !maps.Equal(event.Labels, labels) {
		return protocolErrorf("RecordEventAck does not match the requested event fields")
	}
	return nil
}

func eventsEqual(a, b Event) bool {
	if a.EventID != b.EventID || a.RunID != b.RunID || a.NodeID != b.NodeID ||
		a.MonotonicNs != b.MonotonicNs || a.Kind != b.Kind || !maps.Equal(a.Labels, b.Labels) {
		return false
	}
	if a.Read == nil || b.Read == nil {
		return a.Read == nil && b.Read == nil
	}
	return *a.Read == *b.Read
}
