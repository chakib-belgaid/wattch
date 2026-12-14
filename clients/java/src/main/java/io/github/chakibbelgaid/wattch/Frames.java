package io.github.chakibbelgaid.wattch;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.channels.ReadableByteChannel;
import java.nio.channels.WritableByteChannel;

/**
 * Wattch wire envelope, byte-compatible with crates/wattch-protocol and
 * pywattch's {@code _frames.py}.
 *
 * <pre>
 * magic            4 bytes  "WCH0"
 * wire major       u16 LE   0
 * wire minor       u16 LE   4 (written); 1..4 accepted on read
 * frame kind       u16 LE
 * flags            u16 LE
 * payload length   u32 LE   at most 16 MiB
 * payload          length bytes (JSON in v0.1 through v0.4)
 * </pre>
 */
final class Frames {
    static final byte[] MAGIC = {'W', 'C', 'H', '0'};
    static final int HEADER_LEN = 16;
    static final int WIRE_VERSION_MAJOR = 0;
    static final int WIRE_VERSION_MINOR = 4;
    static final int MIN_READABLE_WIRE_VERSION_MINOR = 1;
    static final int MAX_PAYLOAD_LEN = 16 * 1024 * 1024;

    private Frames() {}

    /** A decoded frame header. {@code payloadLength} is already bounds-checked. */
    record Header(FrameKind kind, int flags, int payloadLength) {}

    /** One frame read from a channel. */
    record Frame(FrameKind kind, byte[] payload) {}

    static byte[] encode(FrameKind kind, byte[] payload) {
        return encode(kind, payload, 0);
    }

    static byte[] encode(FrameKind kind, byte[] payload, int flags) {
        if (payload.length > MAX_PAYLOAD_LEN) {
            throw new WattchProtocolException("payload too large: " + payload.length + " bytes");
        }
        if (flags < 0 || flags > 0xFFFF) {
            throw new IllegalArgumentException("flags must fit in u16");
        }
        ByteBuffer buffer = ByteBuffer.allocate(HEADER_LEN + payload.length).order(ByteOrder.LITTLE_ENDIAN);
        buffer.put(MAGIC);
        buffer.putShort((short) WIRE_VERSION_MAJOR);
        buffer.putShort((short) WIRE_VERSION_MINOR);
        buffer.putShort((short) kind.code());
        buffer.putShort((short) flags);
        buffer.putInt(payload.length);
        buffer.put(payload);
        return buffer.array();
    }

    /** Validates and decodes a 16-byte header (extra bytes are ignored). */
    static Header decodeHeader(byte[] bytes) {
        if (bytes.length < HEADER_LEN) {
            throw new WattchProtocolException("buffer too short for frame header");
        }
        ByteBuffer buffer = ByteBuffer.wrap(bytes, 0, HEADER_LEN).order(ByteOrder.LITTLE_ENDIAN);
        for (byte expected : MAGIC) {
            if (buffer.get() != expected) {
                throw new WattchProtocolException("invalid magic bytes");
            }
        }
        int major = Short.toUnsignedInt(buffer.getShort());
        int minor = Short.toUnsignedInt(buffer.getShort());
        int rawKind = Short.toUnsignedInt(buffer.getShort());
        int flags = Short.toUnsignedInt(buffer.getShort());
        long payloadLength = Integer.toUnsignedLong(buffer.getInt());
        if (major != WIRE_VERSION_MAJOR
                || minor < MIN_READABLE_WIRE_VERSION_MINOR
                || minor > WIRE_VERSION_MINOR) {
            throw new WattchProtocolException("unsupported wire version " + major + "." + minor);
        }
        FrameKind kind = FrameKind.fromCode(rawKind);
        if (kind == null) {
            throw new WattchProtocolException("unknown frame kind: " + rawKind);
        }
        if (minor < 2 && kind.requiresEventWireVersion()) {
            throw new WattchProtocolException(kind + " requires wire version 0.2");
        }
        if (payloadLength > MAX_PAYLOAD_LEN) {
            throw new WattchProtocolException("payload too large: " + payloadLength + " bytes");
        }
        return new Header(kind, flags, (int) payloadLength);
    }

    /** Blocks until one whole frame is read. */
    static Frame read(ReadableByteChannel channel) {
        byte[] header = readExact(channel, HEADER_LEN);
        Header decoded = decodeHeader(header);
        byte[] payload = decoded.payloadLength() == 0
                ? new byte[0]
                : readExact(channel, decoded.payloadLength());
        return new Frame(decoded.kind(), payload);
    }

    static void write(WritableByteChannel channel, FrameKind kind, byte[] payload) {
        ByteBuffer buffer = ByteBuffer.wrap(encode(kind, payload));
        try {
            while (buffer.hasRemaining()) {
                channel.write(buffer);
            }
        } catch (IOException e) {
            throw new WattchConnectionException("socket write failed: " + e, e);
        }
    }

    private static byte[] readExact(ReadableByteChannel channel, int length) {
        ByteBuffer buffer = ByteBuffer.allocate(length);
        try {
            while (buffer.hasRemaining()) {
                if (channel.read(buffer) < 0) {
                    throw new WattchConnectionException("daemon closed the connection");
                }
            }
        } catch (IOException e) {
            throw new WattchConnectionException("socket read failed: " + e, e);
        }
        return buffer.array();
    }
}
