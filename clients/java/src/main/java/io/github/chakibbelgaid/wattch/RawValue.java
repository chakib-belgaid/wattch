package io.github.chakibbelgaid.wattch;

import java.util.Arrays;

/** The untouched raw value of one sample: {@code f64}, {@code i64}, or {@code bytes}. */
public sealed interface RawValue permits RawValue.F64, RawValue.I64, RawValue.Bytes {

    /**
     * The value as a double (an {@code i64} beyond 2^53 loses precision, as in pywattch).
     *
     * @throws WattchProtocolException for a {@code bytes} value
     */
    double numericValue();

    /** A JSON {@code {"type":"f64","value":...}} value. */
    record F64(double value) implements RawValue {
        @Override
        public double numericValue() {
            return value;
        }
    }

    /** A JSON {@code {"type":"i64","value":...}} value. */
    record I64(long value) implements RawValue {
        @Override
        public double numericValue() {
            return value;
        }
    }

    /** A JSON {@code {"type":"bytes","value":[...]}} value. The array is copied in and out. */
    record Bytes(byte[] value) implements RawValue {
        public Bytes {
            value = value.clone();
        }

        @Override
        public byte[] value() {
            return value.clone();
        }

        @Override
        public double numericValue() {
            throw new WattchProtocolException("bytes sample has no numeric value");
        }

        @Override
        public boolean equals(Object other) {
            return other instanceof Bytes && Arrays.equals(value, ((Bytes) other).value);
        }

        @Override
        public int hashCode() {
            return Arrays.hashCode(value);
        }

        @Override
        public String toString() {
            return "Bytes[value=" + Arrays.toString(value) + "]";
        }
    }
}
