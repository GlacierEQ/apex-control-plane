export type GraphBatchLimits = { maxRecords: number; maxBytes: number };

/**
 * Validate caller-supplied graph limits without JavaScript numeric coercion.
 * Defaults apply only when a field is absent; null, strings, booleans,
 * fractional values, non-finite numbers and out-of-range integers are denied.
 */
export function parseGraphBatchLimits(body: Record<string, unknown>): GraphBatchLimits | null {
  const maxRecords = body.max_records === undefined ? 250 : body.max_records;
  const maxBytes = body.max_bytes === undefined ? 750000 : body.max_bytes;

  if (typeof maxRecords !== "number" || !Number.isSafeInteger(maxRecords)
      || maxRecords < 1 || maxRecords > 500) return null;
  if (typeof maxBytes !== "number" || !Number.isSafeInteger(maxBytes)
      || maxBytes < 65536 || maxBytes > 1000000) return null;

  return { maxRecords, maxBytes };
}
