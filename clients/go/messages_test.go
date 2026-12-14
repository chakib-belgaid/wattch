package wattch

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func decodeAs[T any](t *testing.T, kind frameKind, payload string) *T {
	t.Helper()
	msg, err := decodePayload(kind, []byte(payload))
	if err != nil {
		t.Fatalf("decodePayload(%s): %v", kind, err)
	}
	typed, ok := msg.(*T)
	if !ok {
		t.Fatalf("decodePayload(%s) returned %T", kind, msg)
	}
	return typed
}

func TestRecordEventEncodingMatchesPythonBytes(t *testing.T) {
	encoded, err := encodeRecordEvent("run-1", "target-spawn", "TARGET_SPAWN", map[string]string{"program": "p1"})
	if err != nil {
		t.Fatal(err)
	}
	// pywattch: json.dumps(..., separators=(",", ":"), sort_keys=True)
	want := `{"event_id":"target-spawn","kind":"TARGET_SPAWN","labels":{"program":"p1"},"run_id":"run-1"}`
	if string(encoded) != want {
		t.Fatalf("got %s\nwant %s", encoded, want)
	}
	encoded, _ = encodeRecordEvent("run-1", "e", "K", nil)
	if !strings.Contains(string(encoded), `"labels":{}`) {
		t.Fatalf("nil labels must encode as an empty object: %s", encoded)
	}
}

func TestStartCaptureEncodingShapes(t *testing.T) {
	cases := []struct {
		got  func() ([]byte, error)
		want map[string]any
	}{
		{func() ([]byte, error) { return encodeStartCapture("run-1", 10, []uint32{1}, false, nil) },
			map[string]any{"run_id": "run-1", "interval_ms": 10.0, "source_ids": []any{1.0}}},
		{func() ([]byte, error) { return encodeStartCapture("run-1", 10, []uint32{1}, true, nil) },
			map[string]any{"run_id": "run-1", "interval_ms": 10.0, "source_ids": []any{1.0}, "event_reads": true}},
		{func() ([]byte, error) {
			path := "/wattch.slice/leaf"
			return encodeStartCapture("run-1", 0, nil, true, &path)
		}, map[string]any{"run_id": "run-1", "interval_ms": 0.0, "source_ids": []any{}, "event_reads": true,
			"cgroup_path": "/wattch.slice/leaf"}},
	}
	for i, c := range cases {
		encoded, err := c.got()
		if err != nil {
			t.Fatal(err)
		}
		var got map[string]any
		if err := json.Unmarshal(encoded, &got); err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(got, c.want) {
			t.Errorf("case %d: got %v, want %v", i, got, c.want)
		}
	}
}

func TestHelloRequestAndStopCaptureEncoding(t *testing.T) {
	hello, _ := encodeHelloRequest("gowattch", Version)
	if string(hello) != `{"client_name":"gowattch","client_version":"0.5.1","protocol_version":"0.4.0"}` {
		t.Fatalf("hello: %s", hello)
	}
	stop, _ := encodeStopCapture("run-1")
	if string(stop) != `{"run_id":"run-1"}` {
		t.Fatalf("stop: %s", stop)
	}
}

const eventPayload = `{"event_id":"target-spawn","run_id":"run-1","node_id":"node-0","monotonic_ns":42,` +
	`"kind":"TARGET_SPAWN","labels":{"program":"p1"}}`

func TestEventMessagesDecode(t *testing.T) {
	batch := decodeAs[EventBatch](t, frameEventBatch,
		`{"run_id":"run-1","node_id":"node-0","batch_sequence_no":3,"events":[`+eventPayload+`]}`)
	want := Event{EventID: "target-spawn", RunID: "run-1", NodeID: "node-0", MonotonicNs: 42,
		Kind: "TARGET_SPAWN", Labels: map[string]string{"program": "p1"}}
	if batch.RunID != "run-1" || batch.NodeID != "node-0" || batch.BatchSequenceNo != 3 ||
		len(batch.Events) != 1 || !reflect.DeepEqual(batch.Events[0], want) {
		t.Fatalf("event batch: %+v", batch)
	}
	ack := decodeAs[RecordEventAck](t, frameRecordEventAck, `{"event":`+eventPayload+`}`)
	if !reflect.DeepEqual(ack.Event, want) {
		t.Fatalf("ack: %+v", ack)
	}
}

func TestEventReadIsOptionalAndNullable(t *testing.T) {
	withRead := `{"event_id":"e","run_id":"r","node_id":"n","monotonic_ns":42,"kind":"K","labels":{},` +
		`"read":{"batch_sequence_no":7,"read_start_ns":100,"read_end_ns":130}}`
	var event Event
	if err := json.Unmarshal([]byte(withRead), &event); err != nil {
		t.Fatal(err)
	}
	if event.Read == nil || *event.Read != (EventRead{BatchSequenceNo: 7, ReadStartNs: 100, ReadEndNs: 130}) {
		t.Fatalf("read: %+v", event.Read)
	}
	encoded, _ := json.Marshal(event)
	if string(encoded) != withRead {
		t.Fatalf("round trip:\n got %s\nwant %s", encoded, withRead)
	}
	for _, payload := range []string{
		`{"event_id":"e","run_id":"r","node_id":"n","monotonic_ns":42,"kind":"K"}`,
		`{"event_id":"e","run_id":"r","node_id":"n","monotonic_ns":42,"kind":"K","labels":null,"read":null}`,
	} {
		var event Event
		if err := json.Unmarshal([]byte(payload), &event); err != nil {
			t.Fatal(err)
		}
		if event.Read != nil || event.Labels == nil || len(event.Labels) != 0 {
			t.Fatalf("%s decoded as %+v", payload, event)
		}
		encoded, _ := json.Marshal(event)
		if strings.Contains(string(encoded), "read") || !strings.Contains(string(encoded), `"labels":{}`) {
			t.Fatalf("encoded %s", encoded)
		}
	}
}

func TestLegacyHelloDefaultsClockIdentity(t *testing.T) {
	hello := decodeAs[HelloResponse](t, frameHelloResponse,
		`{"daemon_name":"d","daemon_version":"0.1.0","protocol_version":"0.1.0","node_id":"n","sources":[]}`)
	if hello.ClockInstanceID != "" || hello.Sources == nil || len(hello.Sources) != 0 {
		t.Fatalf("hello: %+v", hello)
	}
}

func TestRawSampleShapeRoundTrips(t *testing.T) {
	batch := RawSampleBatch{RunID: "legacy", NodeID: "n", Samples: []RawSample{
		{SourceID: 7, SequenceNo: 9, MonotonicNs: 99, Value: RawValue{Type: RawValueF64, F64: 12.5}},
	}}
	encoded, err := json.Marshal(batch)
	if err != nil {
		t.Fatal(err)
	}
	want := `{"run_id":"legacy","node_id":"n","batch_sequence_no":0,"samples":[` +
		`{"source_id":7,"sequence_no":9,"monotonic_ns":99,"value":{"type":"f64","value":12.5}}]}`
	if string(encoded) != want {
		t.Fatalf("got %s\nwant %s", encoded, want)
	}
	wraps := uint64(3)
	sample := RawSample{SourceID: 1, Value: RawValue{Type: RawValueBytes, Bytes: []byte{0, 255}},
		WrapCount: &wraps, WrapDiscontinuous: true}
	encoded, _ = json.Marshal(sample)
	var decoded RawSample
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatalf("%s: %v", encoded, err)
	}
	if !reflect.DeepEqual(decoded, sample) {
		t.Fatalf("round trip %s: %+v", encoded, decoded)
	}
}

func TestRawValueDecodingIsExactAndStrict(t *testing.T) {
	var value RawValue
	// 2^53 + 1 is not representable as a float64: an i64 must stay exact.
	if err := json.Unmarshal([]byte(`{"type":"i64","value":9007199254740993}`), &value); err != nil {
		t.Fatal(err)
	}
	if value.Type != RawValueI64 || value.I64 != 9007199254740993 {
		t.Fatalf("i64: %+v", value)
	}
	if err := json.Unmarshal([]byte(`{"type":"i64","value":-9223372036854775808}`), &value); err != nil || value.I64 != -1<<63 {
		t.Fatalf("i64 min: %+v %v", value, err)
	}
	if err := json.Unmarshal([]byte(`{"type":"f64","value":3}`), &value); err != nil || value.F64 != 3 {
		t.Fatalf("f64 from integer literal: %+v %v", value, err)
	}
	if err := json.Unmarshal([]byte(`{"type":"bytes","value":[1,2,255]}`), &value); err != nil ||
		string(value.Bytes) != "\x01\x02\xff" {
		t.Fatalf("bytes: %+v %v", value, err)
	}
	if _, err := value.Float64(); err == nil {
		t.Fatal("bytes must have no numeric value")
	}

	for _, bad := range []string{
		`{"type":"u64","value":1}`,
		`{"type":"i64","value":1.5}`,
		`{"type":"i64","value":9223372036854775808}`,
		`{"type":"i64","value":"12"}`,
		`{"type":"i64"}`,
		`{"type":"i64","value":null}`,
		`{"type":"f64","value":1e999}`,
		`{"type":"f64","value":"1.5"}`,
		`{"type":"f64","value":true}`,
		`{"type":"bytes","value":[256]}`,
		`{"type":"bytes","value":[-1]}`,
		`{"type":"bytes","value":"AAE="}`,
		`{"value":1}`,
		`null`,
	} {
		var value RawValue
		if err := json.Unmarshal([]byte(bad), &value); err == nil {
			t.Errorf("%s decoded as %+v, want an error", bad, value)
		}
	}
}

func TestStartCaptureAckDecoding(t *testing.T) {
	base := `{"run_id":"run-1","accepted_source_ids":[1]`
	if ack := decodeAs[StartCaptureAck](t, frameStartCaptureAck, base+`}`); ack.EventReads || len(ack.DynamicSources) != 0 {
		t.Fatalf("defaults: %+v", ack)
	}
	if ack := decodeAs[StartCaptureAck](t, frameStartCaptureAck, base+`,"event_reads":true}`); !ack.EventReads {
		t.Fatalf("event_reads true: %+v", ack)
	}
	if ack := decodeAs[StartCaptureAck](t, frameStartCaptureAck, base+`,"dynamic_sources":null}`); len(ack.DynamicSources) != 0 {
		t.Fatalf("null dynamic_sources: %+v", ack)
	}
	for _, value := range []string{`"false"`, `1`, `null`} {
		_, err := decodePayload(frameStartCaptureAck, []byte(base+`,"event_reads":`+value+`}`))
		expectProtocolError(t, err, "event_reads must be a bool")
	}

	ack := decodeAs[StartCaptureAck](t, frameStartCaptureAck, `{"run_id":"run-1","accepted_source_ids":[1,10],
		"event_reads":true,"dynamic_sources":[{"local_source_id":10,
		"source_uid":"linux-cgroup://node/cgroup/cpu/usage_ns","node_id":"node","backend":"linux-cgroup",
		"kind":"OTHER","unit":"NANOSECOND","temporality":"CUMULATIVE","evidence_class":"RAW_OS_COUNTER",
		"source_path":"cgroup/cpu/usage_ns","clock_domain":"monotonic","sampling_mode":"POLLING",
		"labels":{"cgroup_path":"/wattch.slice/leaf"}}]}`)
	if len(ack.DynamicSources) != 1 || ack.DynamicSources[0].LocalSourceID != 10 ||
		ack.DynamicSources[0].SourcePath != "cgroup/cpu/usage_ns" || ack.DynamicSources[0].ParentSourceUID != nil {
		t.Fatalf("dynamic sources: %+v", ack.DynamicSources)
	}
}

func TestSourceDescriptorDecoding(t *testing.T) {
	payload := `{"local_source_id":1,"source_uid":"u","node_id":"n","backend":"b","kind":"CPU_PACKAGE_ENERGY",
		"unit":"MICROJOULE","temporality":"CUMULATIVE","evidence_class":"RAW_HARDWARE_COUNTER","source_path":"p",
		"parent_source_uid":"parent","clock_domain":"monotonic","sampling_mode":"POLLED","nominal_period_ns":10,
		"max_value":1000000.0,"resolution":1.0}`
	var source SourceDescriptor
	if err := json.Unmarshal([]byte(payload), &source); err != nil {
		t.Fatal(err)
	}
	if source.ParentSourceUID == nil || *source.ParentSourceUID != "parent" || *source.MaxValue != 1e6 ||
		*source.NominalPeriodNs != 10 || source.Labels == nil {
		t.Fatalf("descriptor: %+v", source)
	}
	encoded, _ := json.Marshal(SourceDescriptor{})
	if !strings.Contains(string(encoded), `"labels":{}`) || !strings.Contains(string(encoded), `"parent_source_uid":null`) {
		t.Fatalf("descriptor encoding: %s", encoded)
	}
}

func TestMalformedPayloadsAreProtocolErrors(t *testing.T) {
	cases := []struct {
		kind      frameKind
		payload   string
		substring string
	}{
		{frameHelloResponse, `{"daemon_name":`, "invalid JSON payload for HELLO_RESPONSE"},
		{frameHelloResponse, ``, "invalid JSON payload"},
		{frameHelloResponse, `[]`, "malformed HELLO_RESPONSE payload"},
		{frameHelloResponse, `null`, `missing field "daemon_name"`},
		{frameHelloResponse, `{"daemon_name":"d","daemon_version":"v","protocol_version":"0.4.0","node_id":"n",
			"sources":[{"local_source_id":1}]}`, `source descriptor missing field "source_uid"`},
		{frameHelloResponse, `{"daemon_name":"d","daemon_version":"v","protocol_version":"0.4.0","node_id":"n",
			"sources":[{"local_source_id":-1}]}`, "malformed"},
		{frameStopCaptureAck, `{"run_id":"r","batches_sent":1}`, `missing field "samples_sent"`},
		{frameStopCaptureAck, `{"run_id":"r","batches_sent":-1,"samples_sent":0}`, "malformed STOP_CAPTURE_ACK"},
		{frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0}`, `missing field "samples"`},
		{frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"samples":[{"source_id":1,
			"sequence_no":0,"monotonic_ns":1,"value":{"type":"u8","value":1}}]}`, "unknown raw value type"},
		{frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"samples":[{"source_id":1,
			"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},"wrap_discontinuous":1}]}`,
			"wrap_discontinuous must be a bool"},
		{frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"samples":[{"source_id":1,
			"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},"wrap_count":true}]}`, "malformed"},
		{frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"samples":[{"source_id":4294967296,
			"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1}}]}`, "malformed"},
		{frameEventBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"events":[{"event_id":"e"}]}`,
			`event missing field "run_id"`},
		{frameEventBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,"events":[{"event_id":"e","run_id":"r",
			"node_id":"n","monotonic_ns":1,"kind":"K","read":{"batch_sequence_no":1}}]}`,
			`event read missing field "read_start_ns"`},
		{frameRecordEventAck, `{}`, `missing field "event"`},
		{frameError, `{"code":1}`, `missing field "message"`},
		{frameStartCapture, `{}`, "unexpected frame kind START_CAPTURE for a client"},
		{frameHelloRequest, `{}`, "unexpected frame kind HELLO_REQUEST for a client"},
	}
	for _, c := range cases {
		_, err := decodePayload(c.kind, []byte(c.payload))
		expectProtocolError(t, err, c.substring)
	}
}

func TestRawSampleWrapFieldsDecode(t *testing.T) {
	batch := decodeAs[RawSampleBatch](t, frameRawSampleBatch, `{"run_id":"r","node_id":"n","batch_sequence_no":0,
		"samples":[{"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},
		"wrap_count":2,"wrap_discontinuous":true},{"source_id":2,"sequence_no":0,"monotonic_ns":1,
		"value":{"type":"i64","value":1},"wrap_count":null}]}`)
	first, second := batch.Samples[0], batch.Samples[1]
	if first.WrapCount == nil || *first.WrapCount != 2 || !first.WrapDiscontinuous {
		t.Fatalf("first: %+v", first)
	}
	if second.WrapCount != nil || second.WrapDiscontinuous {
		t.Fatalf("second: %+v", second)
	}
}

func TestDaemonErrorMessageDecodes(t *testing.T) {
	msg := decodeAs[errorMessage](t, frameError, `{"code":7,"message":"bad interval"}`)
	if msg.Code != 7 || msg.Message != "bad interval" {
		t.Fatalf("error message: %+v", msg)
	}
}
