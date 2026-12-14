/** Base class for every error this package throws on purpose. */
export class WattchError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "WattchError";
  }
}

/** The daemon socket could not be reached, timed out, or the connection dropped. */
export class WattchConnectionError extends WattchError {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "WattchConnectionError";
  }
}

/** A frame or message violated the Wattch protocol. */
export class WattchProtocolError extends WattchError {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "WattchProtocolError";
  }
}

/** The daemon answered with an Error frame. */
export class WattchDaemonError extends WattchError {
  /** Numeric protocol error code (for example 3 = UNKNOWN_SOURCE_ID). */
  readonly code: number;
  /** The daemon's message, without the "daemon error N:" prefix. */
  readonly daemonMessage: string;

  constructor(code: number, message: string) {
    super(`daemon error ${code}: ${message}`);
    this.name = "WattchDaemonError";
    this.code = code;
    this.daemonMessage = message;
  }
}
