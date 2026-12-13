package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class JsonTest {

    @Test
    void parsesObjectsArraysAndLiteralsInOrder() {
        Object value = Json.parse(" {\"b\": [1, 2.5, true, false, null], \"a\": {\"x\": \"y\"}, \"c\": []} ");
        assertTrue(value instanceof Map);
        Map<?, ?> object = (Map<?, ?>) value;
        assertEquals(List.of("b", "a", "c"), new ArrayList<>(object.keySet()));
        assertEquals(Arrays.asList(1L, 2.5, true, false, null), object.get("b"));
        assertEquals(Map.of("x", "y"), object.get("a"));
        assertEquals(List.of(), object.get("c"));
        assertEquals(Map.of(), Json.parse("{}"));
    }

    @Test
    void parsedContainersAreUnmodifiable() {
        Map<?, ?> object = (Map<?, ?>) Json.parse("{\"a\":[1]}");
        assertThrows(UnsupportedOperationException.class, () -> object.clear());
        assertThrows(UnsupportedOperationException.class, () -> ((List<?>) object.get("a")).clear());
    }

    @Test
    void parsesIntegersExactly() {
        assertEquals(9007199254740993L, Json.parse("9007199254740993")); // 2^53 + 1, not representable as double
        assertEquals(Long.MAX_VALUE, Json.parse("9223372036854775807"));
        assertEquals(Long.MIN_VALUE, Json.parse("-9223372036854775808"));
        assertEquals(new BigInteger("18446744073709551615"), Json.parse("18446744073709551615"));
        assertEquals(0L, Json.parse("-0"));
        assertEquals(-0.0, Json.parse("-0.0"));
        assertEquals(1000.0, Json.parse("1e3")); // an exponent makes it a double, as serde_json
        assertEquals(1.5e-7, Json.parse("1.5E-7"));
        assertEquals(0.0, Json.parse("1e-400")); // underflow is a finite value
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "01", "-", "+1", ".5", "1.", "1e", "1e+", "-a", "NaN", "Infinity", "-Infinity", "1e400",
        "0x10", "1.0.0"
    })
    void rejectsInvalidNumbers(String text) {
        assertThrows(Json.JsonException.class, () -> Json.parse(text));
    }

    @Test
    void decodesEscapesAndSurrogatePairs() {
        assertEquals("\"\\/\b\f\n\r\t", Json.parse("\"\\\"\\\\\\/\\b\\f\\n\\r\\t\""));
        assertEquals("\u00e9\u4e2d", Json.parse("\"\\u00e9\\u4E2D\""));
        assertEquals("\uD83D\uDE00", Json.parse("\"\\ud83d\\ude00\""));
        assertEquals("\uD83D\uDE00", Json.parse("\"\uD83D\uDE00\"".getBytes(StandardCharsets.UTF_8)));
        assertEquals("\u0000", Json.parse("\"\\u0000\""));
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "\"\\ud83d\"",          // lone high surrogate
        "\"\\ude00\"",          // lone low surrogate
        "\"\\ud83d\\u0041\"",   // high surrogate followed by a non-surrogate
        "\"\\ud83dx\"",         // high surrogate followed by a raw character
        "\"\\x\"",              // unknown escape
        "\"\\u12g4\"",          // bad hex digit
        "\"\\u12\"",            // truncated escape
        "\"abc",                // unterminated string
        "\"a\u0001b\"",         // raw control character
        "\"a\nb\""              // raw newline
    })
    void rejectsInvalidStrings(String text) {
        assertThrows(Json.JsonException.class, () -> Json.parse(text));
    }

    @ParameterizedTest
    @ValueSource(strings = {
        "", "   ", "tru", "nul", "{", "[", "[1,]", "[1 2]", "{\"a\"}", "{\"a\":1,}", "{a:1}",
        "{\"a\":1 \"b\":2}", "1 2", "{} x", "\uFEFF{}", "'a'", "[1]]"
    })
    void rejectsMalformedDocuments(String text) {
        assertThrows(Json.JsonException.class, () -> Json.parse(text));
    }

    @Test
    void rejectsDuplicateKeys() {
        Json.JsonException e = assertThrows(Json.JsonException.class, () -> Json.parse("{\"a\":1,\"a\":2}"));
        assertTrue(e.getMessage().contains("duplicate object key"), e.getMessage());
    }

    @Test
    void boundsNestingDepth() {
        String ok = "[".repeat(Json.MAX_DEPTH) + "]".repeat(Json.MAX_DEPTH);
        Json.parse(ok);
        String tooDeep = "[".repeat(Json.MAX_DEPTH + 1) + "]".repeat(Json.MAX_DEPTH + 1);
        assertThrows(Json.JsonException.class, () -> Json.parse(tooDeep));
        String hostile = "{\"a\":".repeat(100_000);
        assertThrows(Json.JsonException.class, () -> Json.parse(hostile));
    }

    @Test
    void rejectsInvalidUtf8() {
        byte[] invalid = {'"', (byte) 0xC3, '"'};
        Json.JsonException e = assertThrows(Json.JsonException.class, () -> Json.parse(invalid));
        assertEquals("payload is not valid UTF-8", e.getMessage());
        byte[] encodedSurrogate = {'"', (byte) 0xED, (byte) 0xA0, (byte) 0x80, '"'};
        assertThrows(Json.JsonException.class, () -> Json.parse(encodedSurrogate));
    }

    @Test
    void writesCompactJsonThatRoundTrips() {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("s", "q\"b\\n\n\t\u0001\u007f\u00e9\uD83D\uDE00");
        value.put("i", 9007199254740993L);
        value.put("d", 0.1);
        value.put("tiny", 1e-05);
        value.put("b", true);
        value.put("n", null);
        value.put("a", Arrays.asList(1L, "x", List.of()));
        String text = Json.write(value);
        assertEquals("{\"s\":\"q\\\"b\\\\n\\n\\t\\u0001\\u007f\u00e9\uD83D\uDE00\",\"i\":9007199254740993,"
                + "\"d\":0.1,\"tiny\":1e-05,\"b\":true,\"n\":null,\"a\":[1,\"x\",[]]}", text);
        assertEquals(value, Json.parse(text));
    }

    @Test
    void writerEscapesLoneSurrogatesAndRejectsNonFinite() {
        assertEquals("\"\\ud800x\"", Json.write("\uD800x"));
        assertThrows(IllegalArgumentException.class, () -> Json.write(Double.NaN));
        assertThrows(IllegalArgumentException.class, () -> Json.write(List.of(Double.POSITIVE_INFINITY)));
        assertThrows(IllegalArgumentException.class, () -> Json.write(new Object()));
    }

    @Test
    void literalNullIsJavaNull() {
        assertNull(Json.parse("null"));
        Map<?, ?> object = (Map<?, ?>) Json.parse("{\"k\":null}");
        assertTrue(object.containsKey("k"));
        assertNull(object.get("k"));
    }
}
