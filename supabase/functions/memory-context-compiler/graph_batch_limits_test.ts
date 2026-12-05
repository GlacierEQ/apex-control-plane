import { parseGraphBatchLimits } from "./graph_batch_limits.ts";

function equal(actual: unknown, expected: unknown, label: string): void {
  if (JSON.stringify(actual) !== JSON.stringify(expected)) {
    throw new Error(`${label}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

Deno.test("graph limits default only when fields are absent", () => {
  equal(parseGraphBatchLimits({}), { maxRecords: 250, maxBytes: 750000 }, "defaults");
});

Deno.test("graph limits accept exact numeric boundaries", () => {
  equal(parseGraphBatchLimits({ max_records: 1, max_bytes: 65536 }),
    { maxRecords: 1, maxBytes: 65536 }, "minimums");
  equal(parseGraphBatchLimits({ max_records: 500, max_bytes: 1000000 }),
    { maxRecords: 500, maxBytes: 1000000 }, "maximums");
});

Deno.test("graph limits reject coercible strings, booleans and null", () => {
  for (const value of ["250", true, null]) {
    equal(parseGraphBatchLimits({ max_records: value }), null, "record type");
    equal(parseGraphBatchLimits({ max_bytes: value }), null, "byte type");
  }
});

Deno.test("graph limits reject fractions, non-finite and out-of-range numbers", () => {
  for (const value of [1.5, NaN, Infinity, -Infinity, 0, 501, Number.MAX_SAFE_INTEGER + 1]) {
    equal(parseGraphBatchLimits({ max_records: value }), null, "record range");
  }
  for (const value of [65535, 1000001, 65536.5, NaN, Infinity, -Infinity]) {
    equal(parseGraphBatchLimits({ max_bytes: value }), null, "byte range");
  }
});

Deno.test("explicit null does not silently select a default", () => {
  equal(parseGraphBatchLimits({ max_records: null }), null, "null records");
  equal(parseGraphBatchLimits({ max_bytes: null }), null, "null bytes");
});
