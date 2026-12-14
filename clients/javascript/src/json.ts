/**
 * Lossless JSON for protocol payloads.
 *
 * `JSON.parse` turns every number into a binary64 `number`, which silently
 * rounds integers above 2^53 (a daemon's `monotonic_ns` passes 2^53 after
 * about 104 days of uptime). Protocol payloads are therefore parsed with a
 * reviver that reads the source text of each number (Node >= 22): an integer
 * literal (no fraction, no exponent) becomes a `bigint`, every other number
 * stays a `number`. This is the same split Python's `json` module makes
 * between `int` and `float`.
 */

export type JsonValue =
  | null
  | boolean
  | number
  | bigint
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };

const INTEGER_LITERAL = /^-?\d+$/;

type SourceReviver = (key: string, value: unknown, context?: { source?: string }) => unknown;

const losslessReviver: SourceReviver = (_key, value, context) => {
  if (
    typeof value === "number" &&
    context?.source !== undefined &&
    INTEGER_LITERAL.test(context.source)
  ) {
    return BigInt(context.source);
  }
  return value;
};

/** Parse JSON text; integer literals become `bigint`, other numbers `number`. */
export function parseJson(text: string): JsonValue {
  return JSON.parse(text, losslessReviver as (key: string, value: unknown) => unknown) as JsonValue;
}

const rawJSON = (JSON as unknown as { rawJSON(text: string): unknown }).rawJSON.bind(JSON);

/**
 * `JSON.stringify` that writes every `bigint` as an exact JSON integer.
 *
 * Plain `JSON.stringify` throws on `bigint`; use this to log or persist
 * decoded protocol objects, whose u64 fields are `bigint`.
 */
export function stringifyJson(value: unknown, space?: string | number): string {
  return JSON.stringify(
    value,
    (_key, item: unknown) => (typeof item === "bigint" ? rawJSON(item.toString()) : item),
    space,
  );
}
