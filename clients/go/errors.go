package wattch

import (
	"errors"
	"fmt"
)

// ErrWattch matches, with errors.Is, every error returned by this package.
var ErrWattch = errors.New("wattch")

// ErrConnection matches, with errors.Is, every [*ConnectionError].
var ErrConnection = errors.New("wattch: connection error")

// ErrProtocol matches, with errors.Is, every [*ProtocolError].
var ErrProtocol = errors.New("wattch: protocol error")

// ErrDaemon matches, with errors.Is, every [*DaemonError].
var ErrDaemon = errors.New("wattch: daemon error")

// ConnectionError reports that the daemon socket could not be reached, that
// an I/O operation on it failed or timed out, or that the connection was
// already closed.
type ConnectionError struct {
	// Msg describes the failed operation.
	Msg string
	// Err is the underlying cause, if any (for example a net.OpError or
	// io.EOF).
	Err error
}

// Error implements the error interface.
func (e *ConnectionError) Error() string {
	if e.Err != nil {
		return "wattch: connection error: " + e.Msg + ": " + e.Err.Error()
	}
	return "wattch: connection error: " + e.Msg
}

// Unwrap returns the underlying cause.
func (e *ConnectionError) Unwrap() error { return e.Err }

// Is reports whether target is [ErrWattch] or [ErrConnection].
func (e *ConnectionError) Is(target error) bool {
	return target == ErrWattch || target == ErrConnection
}

// ProtocolError reports that a frame or message violated protocol v0.4, or
// that a request was rejected by client-side validation before it was sent.
type ProtocolError struct {
	// Msg describes the violated invariant.
	Msg string
	// Err is the underlying cause, if any (for example a JSON syntax error
	// or context.DeadlineExceeded).
	Err error
}

// Error implements the error interface.
func (e *ProtocolError) Error() string {
	if e.Err != nil {
		return "wattch: protocol error: " + e.Msg + ": " + e.Err.Error()
	}
	return "wattch: protocol error: " + e.Msg
}

// Unwrap returns the underlying cause.
func (e *ProtocolError) Unwrap() error { return e.Err }

// Is reports whether target is [ErrWattch] or [ErrProtocol].
func (e *ProtocolError) Is(target error) bool {
	return target == ErrWattch || target == ErrProtocol
}

// DaemonError is an Error frame sent by the daemon.
//
// Codes follow docs/protocol-v0.md, for example 3 UNKNOWN_SOURCE_ID or
// 7 INVALID_REQUEST.
type DaemonError struct {
	// Code is the numeric protocol error code.
	Code uint32
	// Message is the daemon's human-readable explanation.
	Message string
}

// Error implements the error interface.
func (e *DaemonError) Error() string {
	return fmt.Sprintf("wattch: daemon error %d: %s", e.Code, e.Message)
}

// Is reports whether target is [ErrWattch] or [ErrDaemon].
func (e *DaemonError) Is(target error) bool {
	return target == ErrWattch || target == ErrDaemon
}

func protocolErrorf(format string, args ...any) *ProtocolError {
	return &ProtocolError{Msg: fmt.Sprintf(format, args...)}
}

// wattchErrorf returns an error matching ErrWattch. Use %w in format to wrap
// an underlying error.
func wattchErrorf(format string, args ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{ErrWattch}, args...)...)
}
