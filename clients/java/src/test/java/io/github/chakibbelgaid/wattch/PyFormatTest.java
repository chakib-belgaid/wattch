package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

/** Expected strings come from CPython's format(x, ".nf") and repr(x). */
class PyFormatTest {

    @Test
    void fixedMatchesPythonRounding() {
        assertEquals("500.0", PyFormat.fixed(500.0, 1));
        assertEquals("1.250000", PyFormat.fixed(1.25, 6));
        assertEquals("2.67", PyFormat.fixed(2.675, 2)); // binary value is just below 2.675
        assertEquals("0.12", PyFormat.fixed(0.125, 2)); // exact tie rounds to even
        assertEquals("0.38", PyFormat.fixed(0.375, 2));
        assertEquals("0.1", PyFormat.fixed(0.05, 1)); // binary value is just above 0.05
        assertEquals("-0.0", PyFormat.fixed(-0.0, 1));
        assertEquals("-0.0", PyFormat.fixed(-0.04, 1));
        assertEquals("10000000000000000000000.0", PyFormat.fixed(1e22, 1));
        assertEquals("123.456789", PyFormat.fixed(123.456789012, 6));
        assertEquals("nan", PyFormat.fixed(Double.NaN, 2));
        assertEquals("-inf", PyFormat.fixed(Double.NEGATIVE_INFINITY, 2));
    }

    @Test
    void reprMatchesPython() {
        assertEquals("1.25", PyFormat.repr(1.25));
        assertEquals("0.1", PyFormat.repr(0.1));
        assertEquals("1e-05", PyFormat.repr(1e-05));
        assertEquals("1e+16", PyFormat.repr(1e16));
        assertEquals("1000000000000000.0", PyFormat.repr(1e15));
        assertEquals("100.0", PyFormat.repr(100.0));
        assertEquals("0.0001", PyFormat.repr(0.0001));
        assertEquals("1.5e-07", PyFormat.repr(1.5e-07));
        assertEquals("1.2345678901234568e+17", PyFormat.repr(123456789012345678.0));
        assertEquals("0.30000000000000004", PyFormat.repr(0.1 + 0.2));
        assertEquals("5e-324", PyFormat.repr(Double.MIN_VALUE));
        assertEquals("1.7976931348623157e+308", PyFormat.repr(Double.MAX_VALUE));
        assertEquals("-2.5", PyFormat.repr(-2.5));
        assertEquals("2.3283064365386963e-10", PyFormat.repr(0x1p-32));
        assertEquals("0.3333333333333333", PyFormat.repr(1.0 / 3));
        assertEquals("1.26", PyFormat.repr(0.42 * 3));
        assertEquals("2.5e-05", PyFormat.repr(2.5e-05));
        assertEquals("0.0", PyFormat.repr(0.0));
        assertEquals("-0.0", PyFormat.repr(-0.0));
        assertEquals("inf", PyFormat.repr(Double.POSITIVE_INFINITY));
    }
}
