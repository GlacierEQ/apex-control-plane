import { assertEquals } from "jsr:@std/assert";
import { parseGraphBatchLimits } from "./graph_batch_limits.ts";

Deno.test("graph limits default only when fields are absent", () => {
  assertEquals(parseGraphBatchLimits({}), { maxRecords: 250, maxBytes: 750000 });
});

Deno.test("graph limits accept exact numeric boundaries", () => {
  assertEquals(parseGraphBatchLimits({ max_records: 1, max_bytes: 65536 }), {
    maxRecords: 1, maxBytes: 65536,
  });
  assertEquals(parseGraphBatchLimits({ max_records: 500, max_bytes: 1000000 }), {
    maxRecords: 500, maxBytes: 1000000,
  });
});

Deno.test("graph limits reject coercible strings, booleans and null", () => {
  for (const value of ["250", true, null]) {
    assertEquals(parseGraphBatchLimits({ max_records: value }), null);
    assertEquals(parseGraphBatchLimits({ max_bytes: value }), null);
  }
});

Deno.test("graph limits reject fractions, non-finite and out-of-range numbers", () => {
  for (const value of [1.5, NaN, Infinity, -Infinity, 0, 501, Number.MAX_SAFE_INTEGER + 1]) {
    assertEquals(parseGraphBatchLimits({ max_records: value }), null);
  }
  for (const value of [65535, 1000001, 65536.5, NaN, Infinity, -Infinity]) {
    assertEquals(parseGraphBatchLimits({ max_bytes: value }), null);
  }
});

Deno.test("explicit null does not silently select a default", () => {
  assertEquals(parseGraphBatchLimits({ max_records: null }), null);
  assertEquals(parseGraphBatchLimits({ max_bytes: null }), null);
});
