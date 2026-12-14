package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.Pipe;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.Test;

class FramesTest {

    private static byte[] hex(String hex) {
        byte[] out = new byte[hex.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(hex.substring(2 * i, 2 * i + 2), 16);
        }
        return out;
    }

    private static void putU16(byte[] frame, int offset, int value) {
        frame[offset] = (byte) value;
        frame[offset + 1] = (byte) (value >>> 8);
    }

    @Test
    void frameLayoutIsByteCompatibleWithRust() {
        byte[] frame = Frames.encode(FrameKind.HELLO_REQUEST, "abc".getBytes(StandardCharsets.US_ASCII));
        byte[] expected = new byte[19];
        System.arraycopy(hex("57434830" + "0000" + "0400" + "0100" + "0000" + "03000000"), 0, expected, 0, 16);
        expected[16] = 'a';
        expected[17] = 'b';
        expected[18] = 'c';
        assertArrayEquals(expected, frame);
        assertEquals(Frames.HEADER_LEN + 3, frame.length);
    }

    @Test
    void headerRoundTripsAllKinds() {
        for (FrameKind kind : FrameKind.values()) {
            Frames.Header header = Frames.decodeHeader(Frames.encode(kind, "{}".getBytes(StandardCharsets.UTF_8)));
            assertEquals(new Frames.Header(kind, 0, 2), header);
        }
    }

    @Test
    void kindCodesMatchProtocol() {
        assertEquals(1, FrameKind.HELLO_REQUEST.code());
        assertEquals(2, FrameKind.HELLO_RESPONSE.code());
        assertEquals(3, FrameKind.START_CAPTURE.code());
        assertEquals(4, FrameKind.STOP_CAPTURE.code());
        assertEquals(5, FrameKind.START_CAPTURE_ACK.code());
        assertEquals(6, FrameKind.STOP_CAPTURE_ACK.code());
        assertEquals(7, FrameKind.RECORD_EVENT.code());
        assertEquals(8, FrameKind.RECORD_EVENT_ACK.code());
        assertEquals(10, FrameKind.RAW_SAMPLE_BATCH.code());
        assertEquals(11, FrameKind.EVENT_BATCH.code());
        assertEquals(255, FrameKind.ERROR.code());
    }

    @Test
    void flagsAreReturnedButNotInterpreted() {
        Frames.Header header = Frames.decodeHeader(Frames.encode(FrameKind.RAW_SAMPLE_BATCH, new byte[0], 0xFFFF));
        assertEquals(0xFFFF, header.flags());
    }

    @Test
    void rejectsBadMagic() {
        byte[] frame = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        frame[0] = 'X';
        WattchProtocolException e = assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(frame));
        assertTrue(e.getMessage().contains("magic"));
    }

    @Test
    void rejectsUnknownKind() {
        byte[] frame = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        putU16(frame, 8, 42);
        WattchProtocolException e = assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(frame));
        assertEquals("unknown frame kind: 42", e.getMessage());
    }

    @Test
    void rejectsWrongWireVersions() {
        byte[] major = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        putU16(major, 4, 9);
        assertTrue(assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(major))
                .getMessage().contains("wire version 9.4"));

        byte[] newerMinor = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        putU16(newerMinor, 6, 5);
        assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(newerMinor));

        byte[] minorZero = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        putU16(minorZero, 6, 0);
        assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(minorZero));
    }

    @Test
    void readsLegacyMinorHeadersButRejectsEventKindsAtMinorOne() {
        for (int minor = 1; minor <= 4; minor++) {
            byte[] raw = Frames.encode(FrameKind.RAW_SAMPLE_BATCH, "{}".getBytes(StandardCharsets.UTF_8));
            putU16(raw, 6, minor);
            assertEquals(new Frames.Header(FrameKind.RAW_SAMPLE_BATCH, 0, 2), Frames.decodeHeader(raw));
        }
        for (FrameKind eventKind : new FrameKind[] {
                FrameKind.RECORD_EVENT, FrameKind.RECORD_EVENT_ACK, FrameKind.EVENT_BATCH}) {
            byte[] legacy = Frames.encode(eventKind, new byte[0]);
            putU16(legacy, 6, 1);
            WattchProtocolException e =
                    assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(legacy));
            assertTrue(e.getMessage().contains("requires wire version 0.2"), e.getMessage());

            byte[] minorTwo = Frames.encode(eventKind, new byte[0]);
            putU16(minorTwo, 6, 2);
            assertEquals(eventKind, Frames.decodeHeader(minorTwo).kind());
        }
    }

    @Test
    void rejectsOversizedPayloadHeader() {
        byte[] frame = Frames.encode(FrameKind.HELLO_REQUEST, new byte[0]);
        ByteBuffer.wrap(frame, 12, 4).order(java.nio.ByteOrder.LITTLE_ENDIAN).putInt(Frames.MAX_PAYLOAD_LEN + 1);
        assertTrue(assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(frame))
                .getMessage().contains("too large"));

        // A u32 length above 2^31 must not wrap negative and slip through.
        ByteBuffer.wrap(frame, 12, 4).order(java.nio.ByteOrder.LITTLE_ENDIAN).putInt(0xFFFF_FFFF);
        assertTrue(assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(frame))
                .getMessage().contains("4294967295"));

        ByteBuffer.wrap(frame, 12, 4).order(java.nio.ByteOrder.LITTLE_ENDIAN).putInt(Frames.MAX_PAYLOAD_LEN);
        assertEquals(Frames.MAX_PAYLOAD_LEN, Frames.decodeHeader(frame).payloadLength());
    }

    @Test
    void encodeRejectsOversizedPayload() {
        assertThrows(WattchProtocolException.class,
                () -> Frames.encode(FrameKind.HELLO_REQUEST, new byte[Frames.MAX_PAYLOAD_LEN + 1]));
    }

    @Test
    void rejectsShortHeaderBuffer() {
        assertThrows(WattchProtocolException.class, () -> Frames.decodeHeader(new byte[15]));
    }

    @Test
    void readsFramesFromAChannelAndReportsEof() throws IOException {
        Pipe pipe = Pipe.open();
        byte[] payload = "{\"a\":1}".getBytes(StandardCharsets.UTF_8);
        Frames.write(pipe.sink(), FrameKind.ERROR, payload);
        Frames.write(pipe.sink(), FrameKind.STOP_CAPTURE_ACK, new byte[0]);
        // A truncated frame: header promises 4 bytes, only 1 follows.
        byte[] truncated = Frames.encode(FrameKind.HELLO_RESPONSE, new byte[4]);
        pipe.sink().write(ByteBuffer.wrap(truncated, 0, Frames.HEADER_LEN + 1));
        pipe.sink().close();

        Frames.Frame first = Frames.read(pipe.source());
        assertEquals(FrameKind.ERROR, first.kind());
        assertArrayEquals(payload, first.payload());
        Frames.Frame second = Frames.read(pipe.source());
        assertEquals(FrameKind.STOP_CAPTURE_ACK, second.kind());
        assertEquals(0, second.payload().length);
        WattchConnectionException eof =
                assertThrows(WattchConnectionException.class, () -> Frames.read(pipe.source()));
        assertEquals("daemon closed the connection", eof.getMessage());
        pipe.source().close();
    }
}
