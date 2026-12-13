package wattch

// Typed protocol v0.4 messages (JSON payloads), mirroring
// crates/wattch-protocol/src/messages.rs and pywattch/_messages.py.
//
// Decoding is strict: required fields must be present and non-null, integer
// fields must fit their unsigned width, optional bools must be JSON bools,
// and raw sample values must be well-typed and finite.

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"strconv"
)

// ProtocolVersion is the Wattch protocol version this client speaks. A
// daemon is compatible when it reports the same major.minor version.
const ProtocolVersion = "0.4.0"

// SourceDescriptor says what a raw value means. Samples refer to it by
// LocalSourceID only.
type SourceDescriptor struct {
	// LocalSourceID is the id raw samples use to refer to this source.
	LocalSourceID uint32 `json:"local_source_id"`
	// SourceUID is the globally unique source identity.
	SourceUID string `json:"source_uid"`
	// NodeID is the node that owns the source.
	NodeID string `json:"node_id"`
	// Backend is the acquisition backend, for example "linux-rapl".
	Backend string `json:"backend"`
	// Kind is the protocol SourceKind, for example "CPU_PACKAGE_ENERGY".
	Kind string `json:"kind"`
	// Unit is the protocol Unit, for example "MICROJOULE" or "WATT".
	Unit string `json:"unit"`
	// Temporality is the protocol Temporality, for example "CUMULATIVE".
	Temporality string `json:"temporality"`
	// EvidenceClass is the protocol EvidenceClass.
	EvidenceClass string `json:"evidence_class"`
	// SourcePath is the stable hierarchical path, for example
	// "cpu/package/0/energy". Energy results are keyed by it.
	SourcePath string `json:"source_path"`
	// ParentSourceUID names the enclosing domain of a nested source, if any.
	ParentSourceUID *string `json:"parent_source_uid"`
	// ClockDomain names the clock sample timestamps come from.
	ClockDomain string `json:"clock_domain"`
	// SamplingMode is the protocol SamplingMode.
	SamplingMode string `json:"sampling_mode"`
	// NominalPeriodNs is the source's nominal sampling period, if known.
	NominalPeriodNs *uint64 `json:"nominal_period_ns"`
	// MaxValue is the wrap point of a bounded cumulative counter, if any.
	MaxValue *float64 `json:"max_value"`
	// Resolution is the smallest representable step, if known.
	Resolution *float64 `json:"resolution"`
	// Labels are free-form source labels.
	Labels map[string]string `json:"labels"`
}

// UnmarshalJSON decodes a descriptor and rejects missing required fields.
func (d *SourceDescriptor) UnmarshalJSON(data []byte) error {
	var wire struct {
		LocalSourceID   *uint32           `json:"local_source_id"`
		SourceUID       *string           `json:"source_uid"`
		NodeID          *string           `json:"node_id"`
		Backend         *string           `json:"backend"`
		Kind            *string           `json:"kind"`
		Unit            *string           `json:"unit"`
		Temporality     *string           `json:"temporality"`
		EvidenceClass   *string           `json:"evidence_class"`
		SourcePath      *string           `json:"source_path"`
		ParentSourceUID *string           `json:"parent_source_uid"`
		ClockDomain     *string           `json:"clock_domain"`
		SamplingMode    *string           `json:"sampling_mode"`
		NominalPeriodNs *uint64           `json:"nominal_period_ns"`
		MaxValue        *float64          `json:"max_value"`
		Resolution      *float64          `json:"resolution"`
		Labels          map[string]string `json:"labels"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("source descriptor",
		field("local_source_id", wire.LocalSourceID == nil),
		field("source_uid", wire.SourceUID == nil),
		field("node_id", wire.NodeID == nil),
		field("backend", wire.Backend == nil),
		field("kind", wire.Kind == nil),
		field("unit", wire.Unit == nil),
		field("temporality", wire.Temporality == nil),
		field("evidence_class", wire.EvidenceClass == nil),
		field("source_path", wire.SourcePath == nil),
		field("clock_domain", wire.ClockDomain == nil),
		field("sampling_mode", wire.SamplingMode == nil),
	); err != nil {
		return err
	}
	labels := wire.Labels
	if labels == nil {
		labels = map[string]string{}
	}
	*d = SourceDescriptor{
		LocalSourceID:   *wire.LocalSourceID,
		SourceUID:       *wire.SourceUID,
		NodeID:          *wire.NodeID,
		Backend:         *wire.Backend,
		Kind:            *wire.Kind,
		Unit:            *wire.Unit,
		Temporality:     *wire.Temporality,
		EvidenceClass:   *wire.EvidenceClass,
		SourcePath:      *wire.SourcePath,
		ParentSourceUID: wire.ParentSourceUID,
		ClockDomain:     *wire.ClockDomain,
		SamplingMode:    *wire.SamplingMode,
		NominalPeriodNs: wire.NominalPeriodNs,
		MaxValue:        wire.MaxValue,
		Resolution:      wire.Resolution,
		Labels:          labels,
	}
	return nil
}

// MarshalJSON encodes the descriptor with every key present; nil labels are
// written as an empty object.
func (d SourceDescriptor) MarshalJSON() ([]byte, error) {
	type plain SourceDescriptor
	p := plain(d)
	if p.Labels == nil {
		p.Labels = map[string]string{}
	}
	return json.Marshal(p)
}

// RawValueType is the tag of a raw sample value.
type RawValueType string

const (
	// RawValueF64 tags a 64-bit float value.
	RawValueF64 RawValueType = "f64"
	// RawValueI64 tags a signed 64-bit integer value.
	RawValueI64 RawValueType = "i64"
	// RawValueBytes tags an opaque byte string.
	RawValueBytes RawValueType = "bytes"
)

// RawValue is the untouched value of one raw sample, tagged by type. Only
// the field matching Type is meaningful.
type RawValue struct {
	// Type selects which of F64, I64 or Bytes holds the value.
	Type RawValueType
	// F64 holds the value when Type is RawValueF64.
	F64 float64
	// I64 holds the value when Type is RawValueI64.
	I64 int64
	// Bytes holds the value when Type is RawValueBytes.
	Bytes []byte
}

// Float64 returns the numeric value. Byte values have no numeric value and
// return a *ProtocolError.
func (v RawValue) Float64() (float64, error) {
	switch v.Type {
	case RawValueF64:
		return v.F64, nil
	case RawValueI64:
		return float64(v.I64), nil
	case RawValueBytes:
		return 0, protocolErrorf("bytes sample has no numeric value")
	default:
		return 0, protocolErrorf("unknown raw value type %q", v.Type)
	}
}

// MarshalJSON encodes the value as {"type": ..., "value": ...}.
func (v RawValue) MarshalJSON() ([]byte, error) {
	switch v.Type {
	case RawValueF64:
		if math.IsNaN(v.F64) || math.IsInf(v.F64, 0) {
			return nil, errors.New("f64 raw value must be finite")
		}
		return json.Marshal(struct {
			Type  RawValueType `json:"type"`
			Value float64      `json:"value"`
		}{v.Type, v.F64})
	case RawValueI64:
		return json.Marshal(struct {
			Type  RawValueType `json:"type"`
			Value int64        `json:"value"`
		}{v.Type, v.I64})
	case RawValueBytes:
		items := make([]uint16, len(v.Bytes))
		for i, b := range v.Bytes {
			items[i] = uint16(b)
		}
		return json.Marshal(struct {
			Type  RawValueType `json:"type"`
			Value []uint16     `json:"value"`
		}{v.Type, items})
	default:
		return nil, fmt.Errorf("unknown raw value type %q", v.Type)
	}
}

// UnmarshalJSON decodes {"type": "i64"|"f64"|"bytes", "value": ...}. i64
// values are decoded exactly; non-integer i64 values, non-finite or
// out-of-range f64 values, byte items outside 0..255 and unknown types are
// rejected.
func (v *RawValue) UnmarshalJSON(data []byte) error {
	var wire struct {
		Type  *string         `json:"type"`
		Value json.RawMessage `json:"value"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if wire.Type == nil {
		return errors.New("raw value has no type")
	}
	if isJSONNull(wire.Value) {
		return fmt.Errorf("raw %s value is missing", *wire.Type)
	}
	switch RawValueType(*wire.Type) {
	case RawValueF64:
		literal, err := jsonNumberLiteral(wire.Value)
		if err != nil {
			return fmt.Errorf("f64 raw value: %w", err)
		}
		f, err := strconv.ParseFloat(literal, 64)
		if err != nil || math.IsInf(f, 0) || math.IsNaN(f) {
			return fmt.Errorf("f64 raw value %s is not a finite float", literal)
		}
		*v = RawValue{Type: RawValueF64, F64: f}
	case RawValueI64:
		literal, err := jsonNumberLiteral(wire.Value)
		if err != nil {
			return fmt.Errorf("i64 raw value: %w", err)
		}
		i, err := strconv.ParseInt(literal, 10, 64)
		if err != nil {
			return fmt.Errorf("i64 raw value %s is not a signed 64-bit integer", literal)
		}
		*v = RawValue{Type: RawValueI64, I64: i}
	case RawValueBytes:
		var items []json.RawMessage
		if err := json.Unmarshal(wire.Value, &items); err != nil {
			return fmt.Errorf("bytes raw value must be a list of integers: %w", err)
		}
		out := make([]byte, len(items))
		for i, item := range items {
			literal, err := jsonNumberLiteral(item)
			if err != nil {
				return fmt.Errorf("bytes raw value item %d: %w", i, err)
			}
			b, err := strconv.ParseUint(literal, 10, 8)
			if err != nil {
				return fmt.Errorf("bytes raw value item %s is not in 0..255", literal)
			}
			out[i] = byte(b)
		}
		*v = RawValue{Type: RawValueBytes, Bytes: out}
	default:
		return fmt.Errorf("unknown raw value type %q", *wire.Type)
	}
	return nil
}

// RawSample is one hot-path sample: a source id, its per-source sequence
// number, the daemon monotonic timestamp and the untouched value.
type RawSample struct {
	// SourceID refers to SourceDescriptor.LocalSourceID.
	SourceID uint32 `json:"source_id"`
	// SequenceNo increases strictly per source within a capture.
	SequenceNo uint64 `json:"sequence_no"`
	// MonotonicNs is the daemon monotonic timestamp in nanoseconds.
	MonotonicNs uint64 `json:"monotonic_ns"`
	// Value is the raw reading.
	Value RawValue `json:"value"`
	// WrapCount is the daemon-tracked wrap count of a bounded cumulative
	// counter, nil when the daemon does not report one.
	WrapCount *uint64 `json:"wrap_count,omitempty"`
	// WrapDiscontinuous is true when wraps may have been missed (suspend or
	// wrap-guard overrun); deltas across it cannot be trusted.
	WrapDiscontinuous bool `json:"wrap_discontinuous,omitempty"`
}

// UnmarshalJSON decodes a sample and rejects missing required fields and a
// non-bool wrap_discontinuous.
func (s *RawSample) UnmarshalJSON(data []byte) error {
	var wire struct {
		SourceID          *uint32         `json:"source_id"`
		SequenceNo        *uint64         `json:"sequence_no"`
		MonotonicNs       *uint64         `json:"monotonic_ns"`
		Value             *RawValue       `json:"value"`
		WrapCount         *uint64         `json:"wrap_count"`
		WrapDiscontinuous json.RawMessage `json:"wrap_discontinuous"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("raw sample",
		field("source_id", wire.SourceID == nil),
		field("sequence_no", wire.SequenceNo == nil),
		field("monotonic_ns", wire.MonotonicNs == nil),
		field("value", wire.Value == nil),
	); err != nil {
		return err
	}
	discontinuous, err := optionalBool(wire.WrapDiscontinuous, "wrap_discontinuous")
	if err != nil {
		return err
	}
	*s = RawSample{
		SourceID:          *wire.SourceID,
		SequenceNo:        *wire.SequenceNo,
		MonotonicNs:       *wire.MonotonicNs,
		Value:             *wire.Value,
		WrapCount:         wire.WrapCount,
		WrapDiscontinuous: discontinuous,
	}
	return nil
}

// RawSampleBatch is one batch of raw samples of a capture.
type RawSampleBatch struct {
	// RunID is the capture's run id.
	RunID string `json:"run_id"`
	// NodeID is the daemon's node id.
	NodeID string `json:"node_id"`
	// BatchSequenceNo increases strictly within a capture.
	BatchSequenceNo uint64 `json:"batch_sequence_no"`
	// Samples holds at most one sample per accepted source.
	Samples []RawSample `json:"samples"`
}

// UnmarshalJSON decodes a batch and rejects missing required fields.
func (b *RawSampleBatch) UnmarshalJSON(data []byte) error {
	var wire struct {
		RunID           *string      `json:"run_id"`
		NodeID          *string      `json:"node_id"`
		BatchSequenceNo *uint64      `json:"batch_sequence_no"`
		Samples         *[]RawSample `json:"samples"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("raw sample batch",
		field("run_id", wire.RunID == nil),
		field("node_id", wire.NodeID == nil),
		field("batch_sequence_no", wire.BatchSequenceNo == nil),
		field("samples", wire.Samples == nil),
	); err != nil {
		return err
	}
	samples := *wire.Samples
	if samples == nil {
		samples = []RawSample{}
	}
	*b = RawSampleBatch{
		RunID:           *wire.RunID,
		NodeID:          *wire.NodeID,
		BatchSequenceNo: *wire.BatchSequenceNo,
		Samples:         samples,
	}
	return nil
}

// MarshalJSON encodes the batch; nil samples are written as an empty list.
func (b RawSampleBatch) MarshalJSON() ([]byte, error) {
	type plain RawSampleBatch
	p := plain(b)
	if p.Samples == nil {
		p.Samples = []RawSample{}
	}
	return json.Marshal(p)
}

// EventRead ties an event to the raw batch the daemon read for it, and
// brackets that read on the daemon monotonic clock.
type EventRead struct {
	// BatchSequenceNo is the batch_sequence_no of the RawSampleBatch read for
	// the event.
	BatchSequenceNo uint64 `json:"batch_sequence_no"`
	// ReadStartNs is the daemon monotonic time just before the read.
	ReadStartNs uint64 `json:"read_start_ns"`
	// ReadEndNs is the daemon monotonic time just after the read.
	ReadEndNs uint64 `json:"read_end_ns"`
}

// UnmarshalJSON decodes an event read and rejects missing fields.
func (r *EventRead) UnmarshalJSON(data []byte) error {
	var wire struct {
		BatchSequenceNo *uint64 `json:"batch_sequence_no"`
		ReadStartNs     *uint64 `json:"read_start_ns"`
		ReadEndNs       *uint64 `json:"read_end_ns"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("event read",
		field("batch_sequence_no", wire.BatchSequenceNo == nil),
		field("read_start_ns", wire.ReadStartNs == nil),
		field("read_end_ns", wire.ReadEndNs == nil),
	); err != nil {
		return err
	}
	*r = EventRead{
		BatchSequenceNo: *wire.BatchSequenceNo,
		ReadStartNs:     *wire.ReadStartNs,
		ReadEndNs:       *wire.ReadEndNs,
	}
	return nil
}

// Event is a daemon-stamped marker.
type Event struct {
	// EventID is unique within a capture.
	EventID string `json:"event_id"`
	// RunID is the capture's run id.
	RunID string `json:"run_id"`
	// NodeID is the daemon's node id.
	NodeID string `json:"node_id"`
	// MonotonicNs is the daemon receipt stamp of the event.
	MonotonicNs uint64 `json:"monotonic_ns"`
	// Kind is the event kind, for example "MILESTONE".
	Kind string `json:"kind"`
	// Labels are the event's labels.
	Labels map[string]string `json:"labels"`
	// Read is the raw batch read for this event, when event reads were
	// granted and the daemon read its sources. A client must not assume
	// every event has one.
	Read *EventRead `json:"read,omitempty"`
}

// UnmarshalJSON decodes an event. Absent or null labels decode as empty;
// an absent or null read decodes as nil.
func (e *Event) UnmarshalJSON(data []byte) error {
	var wire struct {
		EventID     *string           `json:"event_id"`
		RunID       *string           `json:"run_id"`
		NodeID      *string           `json:"node_id"`
		MonotonicNs *uint64           `json:"monotonic_ns"`
		Kind        *string           `json:"kind"`
		Labels      map[string]string `json:"labels"`
		Read        *EventRead        `json:"read"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("event",
		field("event_id", wire.EventID == nil),
		field("run_id", wire.RunID == nil),
		field("node_id", wire.NodeID == nil),
		field("monotonic_ns", wire.MonotonicNs == nil),
		field("kind", wire.Kind == nil),
	); err != nil {
		return err
	}
	labels := wire.Labels
	if labels == nil {
		labels = map[string]string{}
	}
	*e = Event{
		EventID:     *wire.EventID,
		RunID:       *wire.RunID,
		NodeID:      *wire.NodeID,
		MonotonicNs: *wire.MonotonicNs,
		Kind:        *wire.Kind,
		Labels:      labels,
		Read:        wire.Read,
	}
	return nil
}

// MarshalJSON encodes the event; nil labels are written as an empty object
// and a nil read is omitted.
func (e Event) MarshalJSON() ([]byte, error) {
	type plain Event
	p := plain(e)
	if p.Labels == nil {
		p.Labels = map[string]string{}
	}
	return json.Marshal(p)
}

// EventBatch is one batch of daemon-stamped events.
type EventBatch struct {
	// RunID is the capture's run id.
	RunID string `json:"run_id"`
	// NodeID is the daemon's node id.
	NodeID string `json:"node_id"`
	// BatchSequenceNo increases strictly within a capture, in a sequence
	// space separate from raw batches.
	BatchSequenceNo uint64 `json:"batch_sequence_no"`
	// Events are ordered by MonotonicNs.
	Events []Event `json:"events"`
}

// UnmarshalJSON decodes an event batch and rejects missing fields.
func (b *EventBatch) UnmarshalJSON(data []byte) error {
	var wire struct {
		RunID           *string  `json:"run_id"`
		NodeID          *string  `json:"node_id"`
		BatchSequenceNo *uint64  `json:"batch_sequence_no"`
		Events          *[]Event `json:"events"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("event batch",
		field("run_id", wire.RunID == nil),
		field("node_id", wire.NodeID == nil),
		field("batch_sequence_no", wire.BatchSequenceNo == nil),
		field("events", wire.Events == nil),
	); err != nil {
		return err
	}
	events := *wire.Events
	if events == nil {
		events = []Event{}
	}
	*b = EventBatch{
		RunID:           *wire.RunID,
		NodeID:          *wire.NodeID,
		BatchSequenceNo: *wire.BatchSequenceNo,
		Events:          events,
	}
	return nil
}

// MarshalJSON encodes the batch; nil events are written as an empty list.
func (b EventBatch) MarshalJSON() ([]byte, error) {
	type plain EventBatch
	p := plain(b)
	if p.Events == nil {
		p.Events = []Event{}
	}
	return json.Marshal(p)
}

// RecordEventAck acknowledges a RecordEvent request with the authoritative
// daemon-stamped event.
type RecordEventAck struct {
	// Event is the same event the daemon sent in its EventBatch.
	Event Event `json:"event"`
}

// UnmarshalJSON decodes the ack and rejects a missing event.
func (a *RecordEventAck) UnmarshalJSON(data []byte) error {
	var wire struct {
		Event *Event `json:"event"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("record event ack", field("event", wire.Event == nil)); err != nil {
		return err
	}
	*a = RecordEventAck{Event: *wire.Event}
	return nil
}

// HelloResponse is the daemon's handshake answer.
type HelloResponse struct {
	// DaemonName is, for example, "wattch-powerd" or "wattch-testd".
	DaemonName string `json:"daemon_name"`
	// DaemonVersion is the daemon's software version.
	DaemonVersion string `json:"daemon_version"`
	// ProtocolVersion is the daemon's protocol version.
	ProtocolVersion string `json:"protocol_version"`
	// NodeID identifies the daemon's node.
	NodeID string `json:"node_id"`
	// Sources are the static sources the daemon advertises.
	Sources []SourceDescriptor `json:"sources"`
	// ClockInstanceID identifies the daemon's monotonic clock epoch. It is
	// empty only when decoding a legacy v0.1 response.
	ClockInstanceID string `json:"clock_instance_id"`
}

// UnmarshalJSON decodes the response and rejects missing required fields.
func (h *HelloResponse) UnmarshalJSON(data []byte) error {
	var wire struct {
		DaemonName      *string             `json:"daemon_name"`
		DaemonVersion   *string             `json:"daemon_version"`
		ProtocolVersion *string             `json:"protocol_version"`
		NodeID          *string             `json:"node_id"`
		Sources         *[]SourceDescriptor `json:"sources"`
		ClockInstanceID *string             `json:"clock_instance_id"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("hello response",
		field("daemon_name", wire.DaemonName == nil),
		field("daemon_version", wire.DaemonVersion == nil),
		field("protocol_version", wire.ProtocolVersion == nil),
		field("node_id", wire.NodeID == nil),
		field("sources", wire.Sources == nil),
	); err != nil {
		return err
	}
	sources := *wire.Sources
	if sources == nil {
		sources = []SourceDescriptor{}
	}
	clock := ""
	if wire.ClockInstanceID != nil {
		clock = *wire.ClockInstanceID
	}
	*h = HelloResponse{
		DaemonName:      *wire.DaemonName,
		DaemonVersion:   *wire.DaemonVersion,
		ProtocolVersion: *wire.ProtocolVersion,
		NodeID:          *wire.NodeID,
		Sources:         sources,
		ClockInstanceID: clock,
	}
	return nil
}

// StartCaptureAck acknowledges a StartCapture request.
type StartCaptureAck struct {
	// RunID echoes the requested run id.
	RunID string `json:"run_id"`
	// AcceptedSourceIDs are the sources the capture samples, including any
	// dynamic sources.
	AcceptedSourceIDs []uint32 `json:"accepted_source_ids"`
	// EventReads is true when the daemon granted event reads. A daemon may
	// decline the request; that is not an error.
	EventReads bool `json:"event_reads,omitempty"`
	// DynamicSources are per-capture sources (protocol 0.4 cgroup
	// telemetry), whose ids are also in AcceptedSourceIDs.
	DynamicSources []SourceDescriptor `json:"dynamic_sources,omitempty"`
}

// UnmarshalJSON decodes the ack. An absent event_reads means false and must
// otherwise be a JSON bool; absent or null dynamic_sources decode as empty.
func (a *StartCaptureAck) UnmarshalJSON(data []byte) error {
	var wire struct {
		RunID             *string            `json:"run_id"`
		AcceptedSourceIDs *[]uint32          `json:"accepted_source_ids"`
		EventReads        json.RawMessage    `json:"event_reads"`
		DynamicSources    []SourceDescriptor `json:"dynamic_sources"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("start capture ack",
		field("run_id", wire.RunID == nil),
		field("accepted_source_ids", wire.AcceptedSourceIDs == nil),
	); err != nil {
		return err
	}
	eventReads, err := optionalBool(wire.EventReads, "event_reads")
	if err != nil {
		return err
	}
	accepted := *wire.AcceptedSourceIDs
	if accepted == nil {
		accepted = []uint32{}
	}
	*a = StartCaptureAck{
		RunID:             *wire.RunID,
		AcceptedSourceIDs: accepted,
		EventReads:        eventReads,
		DynamicSources:    wire.DynamicSources,
	}
	return nil
}

// StopCaptureAck acknowledges a StopCapture request after the daemon drained
// its in-flight batches.
type StopCaptureAck struct {
	// RunID echoes the stopped run id.
	RunID string `json:"run_id"`
	// BatchesSent is the number of raw batches the daemon sent.
	BatchesSent uint64 `json:"batches_sent"`
	// SamplesSent is the number of raw samples the daemon sent.
	SamplesSent uint64 `json:"samples_sent"`
}

// UnmarshalJSON decodes the ack and rejects missing fields.
func (a *StopCaptureAck) UnmarshalJSON(data []byte) error {
	var wire struct {
		RunID       *string `json:"run_id"`
		BatchesSent *uint64 `json:"batches_sent"`
		SamplesSent *uint64 `json:"samples_sent"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("stop capture ack",
		field("run_id", wire.RunID == nil),
		field("batches_sent", wire.BatchesSent == nil),
		field("samples_sent", wire.SamplesSent == nil),
	); err != nil {
		return err
	}
	*a = StopCaptureAck{RunID: *wire.RunID, BatchesSent: *wire.BatchesSent, SamplesSent: *wire.SamplesSent}
	return nil
}

// errorMessage is the payload of an Error frame.
type errorMessage struct {
	Code    uint32
	Message string
}

func (m *errorMessage) UnmarshalJSON(data []byte) error {
	var wire struct {
		Code    *uint32 `json:"code"`
		Message *string `json:"message"`
	}
	if err := json.Unmarshal(data, &wire); err != nil {
		return err
	}
	if err := requireFields("error message",
		field("code", wire.Code == nil),
		field("message", wire.Message == nil),
	); err != nil {
		return err
	}
	*m = errorMessage{Code: *wire.Code, Message: *wire.Message}
	return nil
}

// -- requests (client -> daemon) ---------------------------------------------

type helloRequest struct {
	ClientName      string `json:"client_name"`
	ClientVersion   string `json:"client_version"`
	ProtocolVersion string `json:"protocol_version"`
}

type startCaptureRequest struct {
	RunID      string   `json:"run_id"`
	IntervalMs uint64   `json:"interval_ms"`
	SourceIDs  []uint32 `json:"source_ids"`
	EventReads bool     `json:"event_reads,omitempty"`
	CgroupPath *string  `json:"cgroup_path,omitempty"`
}

type stopCaptureRequest struct {
	RunID string `json:"run_id"`
}

// recordEventRequest fields are in key order, matching pywattch's
// sort_keys encoding byte for byte.
type recordEventRequest struct {
	EventID string            `json:"event_id"`
	Kind    string            `json:"kind"`
	Labels  map[string]string `json:"labels"`
	RunID   string            `json:"run_id"`
}

func encodeHelloRequest(clientName, clientVersion string) ([]byte, error) {
	return marshalCompact(helloRequest{
		ClientName:      clientName,
		ClientVersion:   clientVersion,
		ProtocolVersion: ProtocolVersion,
	})
}

func encodeStartCapture(runID string, intervalMs uint64, sourceIDs []uint32, eventReads bool, cgroupPath *string) ([]byte, error) {
	ids := sourceIDs
	if ids == nil {
		ids = []uint32{}
	}
	return marshalCompact(startCaptureRequest{
		RunID:      runID,
		IntervalMs: intervalMs,
		SourceIDs:  ids,
		EventReads: eventReads,
		CgroupPath: cgroupPath,
	})
}

func encodeStopCapture(runID string) ([]byte, error) {
	return marshalCompact(stopCaptureRequest{RunID: runID})
}

func encodeRecordEvent(runID, eventID, kind string, labels map[string]string) ([]byte, error) {
	if labels == nil {
		labels = map[string]string{}
	}
	return marshalCompact(recordEventRequest{EventID: eventID, Kind: kind, Labels: labels, RunID: runID})
}

// decodePayload decodes a daemon -> client payload into a pointer to its
// message type.
func decodePayload(kind frameKind, payload []byte) (any, error) {
	var target any
	switch kind {
	case frameHelloResponse:
		target = &HelloResponse{}
	case frameStartCaptureAck:
		target = &StartCaptureAck{}
	case frameStopCaptureAck:
		target = &StopCaptureAck{}
	case frameRecordEventAck:
		target = &RecordEventAck{}
	case frameRawSampleBatch:
		target = &RawSampleBatch{}
	case frameEventBatch:
		target = &EventBatch{}
	case frameError:
		target = &errorMessage{}
	default:
		return nil, protocolErrorf("unexpected frame kind %s for a client", kind)
	}
	if err := json.Unmarshal(payload, target); err != nil {
		var syntaxErr *json.SyntaxError
		if errors.As(err, &syntaxErr) || len(bytes.TrimSpace(payload)) == 0 {
			return nil, &ProtocolError{Msg: fmt.Sprintf("invalid JSON payload for %s", kind), Err: err}
		}
		return nil, &ProtocolError{Msg: fmt.Sprintf("malformed %s payload", kind), Err: err}
	}
	return target, nil
}

// -- helpers ------------------------------------------------------------------

type requiredField struct {
	name    string
	missing bool
}

func field(name string, missing bool) requiredField {
	return requiredField{name: name, missing: missing}
}

func requireFields(what string, fields ...requiredField) error {
	for _, f := range fields {
		if f.missing {
			return fmt.Errorf("%s missing field %q", what, f.name)
		}
	}
	return nil
}

func isJSONNull(raw json.RawMessage) bool {
	trimmed := bytes.TrimSpace(raw)
	return len(trimmed) == 0 || string(trimmed) == "null"
}

// optionalBool decodes an optional protocol bool: absent means false, and
// only a JSON bool is accepted (null included in the rejected values).
func optionalBool(raw json.RawMessage, name string) (bool, error) {
	if raw == nil {
		return false, nil
	}
	switch string(bytes.TrimSpace(raw)) {
	case "true":
		return true, nil
	case "false":
		return false, nil
	default:
		return false, fmt.Errorf("%s must be a bool, got %s", name, raw)
	}
}

// jsonNumberLiteral returns raw as a JSON number literal, rejecting strings
// (which encoding/json would otherwise accept into a json.Number), bools,
// null, arrays and objects.
func jsonNumberLiteral(raw json.RawMessage) (string, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || !(trimmed[0] == '-' || (trimmed[0] >= '0' && trimmed[0] <= '9')) {
		return "", fmt.Errorf("expected a JSON number, got %s", raw)
	}
	var n json.Number
	if err := json.Unmarshal(trimmed, &n); err != nil {
		return "", err
	}
	return n.String(), nil
}

// marshalCompact encodes v as compact JSON without HTML escaping.
func marshalCompact(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n")), nil
}
