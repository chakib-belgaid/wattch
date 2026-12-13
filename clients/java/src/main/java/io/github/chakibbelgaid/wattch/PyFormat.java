package io.github.chakibbelgaid.wattch;

import java.math.BigDecimal;
import java.math.MathContext;
import java.math.RoundingMode;

/**
 * Float formatting that matches Python, so handler output is byte-identical
 * to pywattch: {@code format(x, ".nf")} and {@code repr(x)}.
 */
final class PyFormat {
    private PyFormat() {}

    /** Python {@code format(x, ".<digits>f")}: correctly rounded, ties to even. */
    static String fixed(double x, int digits) {
        if (Double.isNaN(x)) {
            return "nan";
        }
        if (Double.isInfinite(x)) {
            return x > 0 ? "inf" : "-inf";
        }
        String text = new BigDecimal(x).setScale(digits, RoundingMode.HALF_EVEN).toPlainString();
        boolean negative = Double.doubleToRawLongBits(x) < 0;
        if (negative && !text.startsWith("-")) {
            text = "-" + text;
        }
        return text;
    }

    /** Python {@code repr(x)}: the shortest digits that round-trip, in Python's layout. */
    static String repr(double x) {
        if (Double.isNaN(x)) {
            return "nan";
        }
        if (Double.isInfinite(x)) {
            return x > 0 ? "inf" : "-inf";
        }
        boolean negative = Double.doubleToRawLongBits(x) < 0;
        String sign = negative ? "-" : "";
        double magnitude = Math.abs(x);
        if (magnitude == 0.0) {
            return sign + "0.0";
        }
        BigDecimal exact = new BigDecimal(magnitude);
        BigDecimal shortest = exact;
        for (int precision = 1; precision <= 17; precision++) {
            BigDecimal candidate = exact.round(new MathContext(precision, RoundingMode.HALF_EVEN));
            if (candidate.doubleValue() == magnitude) {
                shortest = candidate;
                break;
            }
        }
        shortest = shortest.stripTrailingZeros();
        String digits = shortest.unscaledValue().toString();
        // value = 0.<digits> * 10^decimalPoint, as in CPython's float_repr.
        int decimalPoint = digits.length() - shortest.scale();
        StringBuilder out = new StringBuilder(sign);
        if (decimalPoint <= -4 || decimalPoint > 16) {
            out.append(digits.charAt(0));
            if (digits.length() > 1) {
                out.append('.').append(digits, 1, digits.length());
            }
            int exponent = decimalPoint - 1;
            out.append('e').append(exponent < 0 ? '-' : '+');
            String magnitudeDigits = Integer.toString(Math.abs(exponent));
            if (magnitudeDigits.length() < 2) {
                out.append('0');
            }
            out.append(magnitudeDigits);
        } else if (decimalPoint <= 0) {
            out.append("0.");
            out.append("0".repeat(-decimalPoint));
            out.append(digits);
        } else if (decimalPoint >= digits.length()) {
            out.append(digits);
            out.append("0".repeat(decimalPoint - digits.length()));
            out.append(".0");
        } else {
            out.append(digits, 0, decimalPoint).append('.').append(digits, decimalPoint, digits.length());
        }
        return out.toString();
    }
}
