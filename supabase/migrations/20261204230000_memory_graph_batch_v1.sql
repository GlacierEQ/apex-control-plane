-- Additive, metadata-first graph recovery. Existing organized-batch RPC remains unchanged.
-- No SECURITY DEFINER: caller privileges and apex_memories RLS continue to apply.
-- Supports the candidate-scoped successor EXISTS probe below without scanning the full memory table.
CREATE INDEX IF NOT EXISTS apex_memories_supersedes_idx
  ON public.apex_memories (supersedes)
  WHERE supersedes IS NOT NULL;
CREATE OR REPLACE FUNCTION public.memory_graph_batch_v1(
  p_graph_id text,
  p_source_id_prefix text,
  p_after_id uuid DEFAULT NULL,
  p_max_records integer DEFAULT 250,
  p_max_bytes integer DEFAULT 750000,
  p_include_content boolean DEFAULT false
) RETURNS jsonb
LANGUAGE plpgsql
STABLE
SET search_path TO 'pg_catalog', 'public', 'extensions'
AS $function$
DECLARE
  v_graph text := btrim(coalesce(p_graph_id,''));
  v_prefix text := btrim(coalesce(p_source_id_prefix,''));
  v_limit integer := least(greatest(coalesce(p_max_records,250),1),500);
  v_bytes integer := least(greatest(coalesce(p_max_bytes,750000),65536),1000000);
  v_result jsonb;
BEGIN
  IF v_graph !~ '^[A-Z0-9][A-Z0-9._:-]{2,127}$'
     OR v_prefix <> v_graph || '-' THEN
    RAISE EXCEPTION 'memory_graph_scope_invalid';
  END IF;

  IF p_after_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM public.apex_memories AS cursor_row
    WHERE cursor_row.id = p_after_id
      AND cursor_row.metadata->>'graph_id' = v_graph
      AND cursor_row.source_id IS NOT NULL
      AND cursor_row.court_facing = false
  ) THEN
    RAISE EXCEPTION 'memory_graph_cursor_scope_mismatch';
  END IF;

  WITH candidates AS MATERIALIZED (
    SELECT a.id,a.case_id,a.memory_type,a.content,a.source,
      a.source_id,a.source_uri,a.source_hash,a.source_type,
      a.authority_status,a.verification_method,a.created_at,a.observed_at,
      a.importance_score,a.supersedes,a.court_facing,a.contradiction_links,a.metadata
    FROM public.apex_memories AS a
    WHERE (p_after_id IS NULL OR a.id > p_after_id)
      AND a.source_id IS NOT NULL
      AND a.metadata->>'graph_id' = v_graph
      AND a.court_facing = false
    ORDER BY a.id
    LIMIT v_limit + 1
  ),
  successors AS MATERIALIZED (
    -- A successor is meaningful only inside the same sourced, non-court-facing graph.
    -- Probe only candidate IDs; the supersedes index can satisfy each bounded lookup.
    SELECT c.id
    FROM candidates AS c
    WHERE EXISTS (
      SELECT 1
      FROM public.apex_memories AS newer
      WHERE newer.supersedes = c.id
        AND newer.metadata->>'graph_id' = v_graph
        AND newer.source_id IS NOT NULL
        AND newer.court_facing = false
    )
  ),
  serialized AS (
    SELECT c.id,
      jsonb_build_object(
        'memory_id',c.id,'case_id',c.case_id,
        'memory_type',c.memory_type,'source',c.source,
        'source_id',c.source_id,'source_uri',c.source_uri,
        'source_hash',c.source_hash,'source_type',c.source_type,
        'authority_status',c.authority_status,
        'verification_method',c.verification_method,
        'created_at',c.created_at,'observed_at',c.observed_at,
        'importance_score',c.importance_score,
        'supersedes',c.supersedes,'has_successor',(s.id IS NOT NULL),
        'contradiction_links',c.contradiction_links,
        'court_facing',c.court_facing,
        'graph_id',c.metadata->>'graph_id',
        'node_key',c.metadata->>'node_key',
        'parent_key',c.metadata->>'parent_key',
        'node_kind',c.metadata->>'node_kind',
        'metadata',c.metadata
      ) || CASE WHEN coalesce(p_include_content,false)
        THEN jsonb_build_object('content',c.content) ELSE '{}'::jsonb END AS item
    FROM candidates c LEFT JOIN successors s ON s.id=c.id
  ),
  measured AS (
    SELECT id,item,octet_length(item::text)+1 AS item_bytes,
      sum(octet_length(item::text)+1) OVER (ORDER BY id) AS total_bytes,
      row_number() OVER (ORDER BY id) AS sequence_no
    FROM serialized
  ),
  page_rows AS MATERIALIZED (
    SELECT id,item,item_bytes FROM measured
    WHERE total_bytes<=v_bytes AND sequence_no<=v_limit
  ),
  page AS (
    SELECT count(*) AS item_count,
      (SELECT id FROM page_rows ORDER BY id DESC LIMIT 1) AS next_after_id,
      coalesce(sum(item_bytes),0) AS item_bytes,
      coalesce(jsonb_agg(item ORDER BY id),'[]'::jsonb) AS items
    FROM page_rows
  )
  SELECT jsonb_build_object(
    'schema','glaciereq.memory_graph_batch.v1',
    'graph_id',v_graph,'source_id_prefix',v_prefix,
    'content_included',coalesce(p_include_content,false),
    'metadata_included',true,'case_ids_preserved',true,
    'max_records',v_limit,'max_bytes',v_bytes,
    'item_count',p.item_count,'item_bytes',p.item_bytes,
    'after_id',p.next_after_id,
    -- If no row fits the byte budget, next_after_id is NULL. Preserve the fact
    -- that candidates exist so the zero-row guard below raises instead of
    -- returning an empty terminal page that silently loses the oversized row.
    'has_more',EXISTS (
      SELECT 1 FROM candidates AS remaining
      WHERE p.next_after_id IS NULL OR remaining.id > p.next_after_id
    ),
    'page_sha256',encode(extensions.digest(p.items::text,'sha256'),'hex'),
    'items',p.items
  ) INTO v_result
  FROM page p;

  IF (v_result->>'item_count')::integer = 0
     AND (v_result->>'has_more')::boolean THEN
    RAISE EXCEPTION 'memory_graph_record_exceeds_page_budget';
  END IF;
  RETURN v_result;
END;
$function$;
