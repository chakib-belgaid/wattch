package wattch

// Wattch wire envelope, byte-compatible with crates/wattch-protocol.
//
// Frame layout (little-endian):
//
//	magic            4 bytes  "WCH0"
//	wire major       u16      0
//	wire minor       u16      4
//	frame kind       u16
//	flags            u16
//	payload length   u32
//	payload          length bytes (JSON in v0.1 through v0.4)

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
)

const (
	frameMagic                  = "WCH0"
	frameHeaderLen              = 16
	wireVersionMajor            = 0
	wireVersionMinor            = 4
	minReadableWireVersionMinor = 1
	maxPayloadLen               = 16 * 1024 * 1024
)

// frameKind is the u16 frame kind of the wire envelope.
type frameKind uint16

const (
	frameHelloRequest    frameKind = 1
	frameHelloResponse   frameKind = 2
	frameStartCapture    frameKind = 3
	frameStopCapture     frameKind = 4
	frameStartCaptureAck frameKind = 5
	frameStopCaptureAck  frameKind = 6
	frameRecordEvent     frameKind = 7
	frameRecordEventAck  frameKind = 8
	frameRawSampleBatch  frameKind = 10
	frameEventBatch      frameKind = 11
	frameError           frameKind = 255
)

// String returns the protocol name of the frame kind, for error messages.
func (k frameKind) String() string {
	switch k {
	case frameHelloRequest:
		return "HELLO_REQUEST"
	case frameHelloResponse:
		return "HELLO_RESPONSE"
	case frameStartCapture:
		return "START_CAPTURE"
	case frameStopCapture:
		return "STOP_CAPTURE"
	case frameStartCaptureAck:
		return "START_CAPTURE_ACK"
	case frameStopCaptureAck:
		return "STOP_CAPTURE_ACK"
	case frameRecordEvent:
		return "RECORD_EVENT"
	case frameRecordEventAck:
		return "RECORD_EVENT_ACK"
	case frameRawSampleBatch:
		return "RAW_SAMPLE_BATCH"
	case frameEventBatch:
		return "EVENT_BATCH"
	case frameError:
		return "ERROR"
	default:
		return fmt.Sprintf("FRAME_KIND_%d", uint16(k))
	}
}

func (k frameKind) known() bool {
	switch k {
	case frameHelloRequest, frameHelloResponse, frameStartCapture, frameStopCapture,
		frameStartCaptureAck, frameStopCaptureAck, frameRecordEvent, frameRecordEventAck,
		frameRawSampleBatch, frameEventBatch, frameError:
		return true
	default:
		return false
	}
}

// requiresMinor2 reports whether the kind was introduced by wire version 0.2.
func (k frameKind) requiresMinor2() bool {
	return k == frameRecordEvent || k == frameRecordEventAck || k == frameEventBatch
}

// encodeFrame returns the 16-byte header followed by payload. Frames are
// always written with wire version 0.4.
func encodeFrame(kind frameKind, payload []byte, flags uint16) ([]byte, error) {
	if len(payload) > maxPayloadLen {
		return nil, protocolErrorf("payload too large: %d bytes", len(payload))
	}
	frame := make([]byte, frameHeaderLen+len(payload))
	copy(frame[0:4], frameMagic)
	binary.LittleEndian.PutUint16(frame[4:6], wireVersionMajor)
	binary.LittleEndian.PutUint16(frame[6:8], wireVersionMinor)
	binary.LittleEndian.PutUint16(frame[8:10], uint16(kind))
	binary.LittleEndian.PutUint16(frame[10:12], flags)
	binary.LittleEndian.PutUint32(frame[12:16], uint32(len(payload)))
	copy(frame[frameHeaderLen:], payload)
	return frame, nil
}

// frameHeader is a decoded and validated frame header.
type frameHeader struct {
	kind       frameKind
	flags      uint16
	payloadLen uint32
}

// decodeHeader validates the first 16 bytes of buf: magic, wire version
// 0.1 through 0.4, a known frame kind, event kinds only at minor >= 2, and
// the 16 MiB payload cap.
func decodeHeader(buf []byte) (frameHeader, error) {
	if len(buf) < frameHeaderLen {
		return frameHeader{}, protocolErrorf("buffer too short for frame header")
	}
	if string(buf[0:4]) != frameMagic {
		return frameHeader{}, protocolErrorf("invalid magic bytes")
	}
	major := binary.LittleEndian.Uint16(buf[4:6])
	minor := binary.LittleEndian.Uint16(buf[6:8])
	if major != wireVersionMajor || minor < minReadableWireVersionMinor || minor > wireVersionMinor {
		return frameHeader{}, protocolErrorf("unsupported wire version %d.%d", major, minor)
	}
	kind := frameKind(binary.LittleEndian.Uint16(buf[8:10]))
	if !kind.known() {
		return frameHeader{}, protocolErrorf("unknown frame kind: %d", uint16(kind))
	}
	if minor < 2 && kind.requiresMinor2() {
		return frameHeader{}, protocolErrorf("%s requires wire version 0.2", kind)
	}
	payloadLen := binary.LittleEndian.Uint32(buf[12:16])
	if payloadLen > maxPayloadLen {
		return frameHeader{}, protocolErrorf("payload too large: %d bytes", payloadLen)
	}
	return frameHeader{
		kind:       kind,
		flags:      binary.LittleEndian.Uint16(buf[10:12]),
		payloadLen: payloadLen,
	}, nil
}

// readFrame reads one complete frame. Deadlines are the caller's business
// (net.Conn.SetReadDeadline); a deadline covers header and payload.
func readFrame(r io.Reader) (frameKind, []byte, error) {
	var header [frameHeaderLen]byte
	if err := readExact(r, header[:]); err != nil {
		return 0, nil, err
	}
	decoded, err := decodeHeader(header[:])
	if err != nil {
		return 0, nil, err
	}
	payload := make([]byte, decoded.payloadLen)
	if err := readExact(r, payload); err != nil {
		return 0, nil, err
	}
	return decoded.kind, payload, nil
}

func readExact(r io.Reader, buf []byte) error {
	if len(buf) == 0 {
		return nil
	}
	if _, err := io.ReadFull(r, buf); err != nil {
		if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) {
			return &ConnectionError{Msg: "daemon closed the connection", Err: err}
		}
		return &ConnectionError{Msg: "socket read failed", Err: err}
	}
	return nil
}

// writeFrame writes one complete frame.
func writeFrame(w io.Writer, kind frameKind, payload []byte) error {
	frame, err := encodeFrame(kind, payload, 0)
	if err != nil {
		return err
	}
	if _, err := w.Write(frame); err != nil {
		return &ConnectionError{Msg: "socket write failed", Err: err}
	}
	return nil
}
