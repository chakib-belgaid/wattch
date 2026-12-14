package io.github.chakibbelgaid.wattch;

/** Text rules shared by the control-plane bounds of protocol v0.4. */
final class ProtocolText {
    private ProtocolText() {}

    /**
     * UTF-8 byte length of {@code value}.
     *
     * @throws WattchProtocolException naming {@code field} if the string holds a lone surrogate
     */
    static int utf8Length(String value, String field) {
        int length = 0;
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c < 0x80) {
                length += 1;
            } else if (c < 0x800) {
                length += 2;
            } else if (Character.isHighSurrogate(c)
                    && i + 1 < value.length()
                    && Character.isLowSurrogate(value.charAt(i + 1))) {
                length += 4;
                i++;
            } else if (Character.isSurrogate(c)) {
                throw new WattchProtocolException(field + " must be valid UTF-8");
            } else {
                length += 3;
            }
        }
        return length;
    }

    /** True if any code point is a Unicode control character (category Cc), as Rust's {@code char::is_control}. */
    static boolean containsControl(String value) {
        return value.codePoints().anyMatch(cp -> Character.getType(cp) == Character.CONTROL);
    }

    /** True if the string is empty or only Unicode white space, as Rust's {@code str::trim}. */
    static boolean isBlank(String value) {
        return value.codePoints().allMatch(cp ->
                Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0x85);
    }
}
