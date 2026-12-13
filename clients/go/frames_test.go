package wattch

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"strings"
	"testing"
)

func mustEncodeFrame(t *testing.T, kind frameKind, payload []byte) []byte {
	t.Helper()
	frame, err := encodeFrame(kind, payload, 0)
	if err != nil {
		t.Fatalf("encodeFrame: %v", err)
	}
	return frame
}

func TestFrameLayoutIsByteCompatibleWithRust(t *testing.T) {
	// Golden bytes: WCH0, wire 0.4 LE, kind=1 LE, flags=0, len=3 LE, payload.
	frame := mustEncodeFrame(t, frameHelloRequest, []byte("abc"))
	want, _ := hex.DecodeString("57434830" + "0000" + "0400" + "0100" + "0000" + "03000000")
	want = append(want, "abc"...)
	if !bytes.Equal(frame, want) {
		t.Fatalf("frame = %x, want %x", frame, want)
	}
	if len(frame) != frameHeaderLen+3 {
		t.Fatalf("frame length = %d", len(frame))
	}
}

func TestFrameKindValuesMatchProtocol(t *testing.T) {
	want := map[frameKind]uint16{
		frameHelloRequest: 1, frameHelloResponse: 2, frameStartCapture: 3, frameStopCapture: 4,
		frameStartCaptureAck: 5, frameStopCaptureAck: 6, frameRecordEvent: 7, frameRecordEventAck: 8,
		frameRawSampleBatch: 10, frameEventBatch: 11, frameError: 255,
	}
	for kind, value := range want {
		if uint16(kind) != value {
			t.Errorf("%s = %d, want %d", kind, uint16(kind), value)
		}
	}
}

func TestHeaderRoundTripAllKinds(t *testing.T) {
	for _, kind := range []frameKind{
		frameHelloRequest, frameHelloResponse, frameStartCapture, frameStopCapture,
		frameStartCaptureAck, frameStopCaptureAck, frameRecordEvent, frameRecordEventAck,
		frameRawSampleBatch, frameEventBatch, frameError,
	} {
		header, err := decodeHeader(mustEncodeFrame(t, kind, []byte("{}")))
		if err != nil {
			t.Fatalf("%s: %v", kind, err)
		}
		if header.kind != kind || header.flags != 0 || header.payloadLen != 2 {
			t.Fatalf("%s: decoded %+v", kind, header)
		}
	}
}

func expectProtocolError(t *testing.T, err error, substring string) {
	t.Helper()
	if err == nil {
		t.Fatalf("expected a protocol error containing %q, got nil", substring)
	}
	var protocolErr *ProtocolError
	if !errors.As(err, &protocolErr) || !errors.Is(err, ErrProtocol) || !errors.Is(err, ErrWattch) {
		t.Fatalf("expected *ProtocolError, got %T: %v", err, err)
	}
	if !strings.Contains(err.Error(), substring) {
		t.Fatalf("error %q does not contain %q", err, substring)
	}
}

func TestDecodeHeaderRejectsBadMagic(t *testing.T) {
	frame := mustEncodeFrame(t, frameHelloRequest, nil)
	frame[0] = 'X'
	_, err := decodeHeader(frame)
	expectProtocolError(t, err, "magic")
}

func TestDecodeHeaderRejectsUnknownKind(t *testing.T) {
	frame := mustEncodeFrame(t, frameHelloRequest, nil)
	binary.LittleEndian.PutUint16(frame[8:10], 42)
	_, err := decodeHeader(frame)
	expectProtocolError(t, err, "unknown frame kind: 42")
}

func TestDecodeHeaderRejectsWrongWireVersion(t *testing.T) {
	for _, version := range []struct{ major, minor uint16 }{{9, 4}, {0, 0}, {0, 5}} {
		frame := mustEncodeFrame(t, frameHelloRequest, nil)
		binary.LittleEndian.PutUint16(frame[4:6], version.major)
		binary.LittleEndian.PutUint16(frame[6:8], version.minor)
		_, err := decodeHeader(frame)
		expectProtocolError(t, err, "wire version")
	}
}

func TestDecodeHeaderReadsOlderMinors(t *testing.T) {
	for minor := uint16(1); minor <= 4; minor++ {
		frame := mustEncodeFrame(t, frameRawSampleBatch, []byte("{}"))
		binary.LittleEndian.PutUint16(frame[6:8], minor)
		header, err := decodeHeader(frame)
		if err != nil || header.kind != frameRawSampleBatch || header.payloadLen != 2 {
			t.Fatalf("minor %d: header %+v, err %v", minor, header, err)
		}
	}
}

func TestDecodeHeaderRejectsEventKindsAtMinor1(t *testing.T) {
	for _, kind := range []frameKind{frameRecordEvent, frameRecordEventAck, frameEventBatch} {
		frame := mustEncodeFrame(t, kind, []byte("{}"))
		binary.LittleEndian.PutUint16(frame[6:8], 1)
		_, err := decodeHeader(frame)
		expectProtocolError(t, err, "requires wire version 0.2")

		binary.LittleEndian.PutUint16(frame[6:8], 2)
		if _, err := decodeHeader(frame); err != nil {
			t.Fatalf("%s at minor 2: %v", kind, err)
		}
	}
}

func TestDecodeHeaderRejectsOversizedPayload(t *testing.T) {
	frame := mustEncodeFrame(t, frameRawSampleBatch, nil)
	binary.LittleEndian.PutUint32(frame[12:16], maxPayloadLen+1)
	_, err := decodeHeader(frame)
	expectProtocolError(t, err, "payload too large")

	binary.LittleEndian.PutUint32(frame[12:16], maxPayloadLen)
	if _, err := decodeHeader(frame); err != nil {
		t.Fatalf("payload at the cap: %v", err)
	}
}

func TestDecodeHeaderRejectsShortBuffer(t *testing.T) {
	_, err := decodeHeader(make([]byte, frameHeaderLen-1))
	expectProtocolError(t, err, "too short")
}

func TestEncodeFrameRejectsOversizedPayload(t *testing.T) {
	_, err := encodeFrame(frameRawSampleBatch, make([]byte, maxPayloadLen+1), 0)
	expectProtocolError(t, err, "payload too large")
}

func TestReadFrameReadsHeaderAndPayload(t *testing.T) {
	var stream bytes.Buffer
	stream.Write(mustEncodeFrame(t, frameStopCaptureAck, []byte(`{"a":1}`)))
	stream.Write(mustEncodeFrame(t, frameError, nil))
	kind, payload, err := readFrame(&stream)
	if err != nil || kind != frameStopCaptureAck || string(payload) != `{"a":1}` {
		t.Fatalf("first frame: %s %q %v", kind, payload, err)
	}
	kind, payload, err = readFrame(&stream)
	if err != nil || kind != frameError || len(payload) != 0 {
		t.Fatalf("second frame: %s %q %v", kind, payload, err)
	}
}

func TestReadFrameReportsTruncationAsConnectionError(t *testing.T) {
	frame := mustEncodeFrame(t, frameStopCaptureAck, []byte(`{"a":1}`))
	for _, cut := range []int{0, 5, frameHeaderLen + 2} {
		_, _, err := readFrame(bytes.NewReader(frame[:cut]))
		var connErr *ConnectionError
		if !errors.As(err, &connErr) || !errors.Is(err, ErrConnection) || !strings.Contains(err.Error(), "closed the connection") {
			t.Fatalf("cut %d: expected connection error, got %v", cut, err)
		}
	}
}
