-- Run after the graph-batch migration in a disposable/test database or controlled SQL test session.
DO $test$
DECLARE
  v jsonb;
  v_item jsonb;
BEGIN
  v := public.memory_graph_batch_v1(
    'GLACIEREQ-MEMGRAPH-V1',
    'GLACIEREQ-MEMGRAPH-V1-',
    NULL, 50, 500000, false
  );
  IF (v->>'item_count')::integer < 1 THEN
    RAISE EXCEPTION 'expected graph records';
  END IF;
  IF v->>'metadata_included' <> 'true' OR v->>'content_included' <> 'false' THEN
    RAISE EXCEPTION 'metadata-first contract violated';
  END IF;
  IF v->>'page_sha256' IS NULL OR length(v->>'page_sha256') <> 64 THEN
    RAISE EXCEPTION 'missing stable page digest';
  END IF;
  FOR v_item IN SELECT value FROM jsonb_array_elements(v->'items')
  LOOP
    IF v_item->>'graph_id' <> 'GLACIEREQ-MEMGRAPH-V1'
       OR left(v_item->>'source_id',length('GLACIEREQ-MEMGRAPH-V1-')) <> 'GLACIEREQ-MEMGRAPH-V1-'
       OR v_item->>'court_facing' <> 'false'
       OR v_item ? 'content'
       OR NOT (v_item ? 'node_key')
       OR NOT (v_item ? 'parent_key')
       OR NOT (v_item ? 'case_id') THEN
      RAISE EXCEPTION 'graph isolation or metadata contract violated';
    END IF;
  END LOOP;

  BEGIN
    PERFORM public.memory_graph_batch_v1(
      'GLACIEREQ-MEMGRAPH-V1','GLACIEREQ-MEMGRAPH-V1-',gen_random_uuid(),10,65536,false
    );
    RAISE EXCEPTION 'foreign cursor was accepted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'foreign cursor was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'memory_graph_cursor_scope_mismatch' THEN RAISE; END IF;
  END;

  BEGIN
    PERFORM public.memory_graph_batch_v1(
      'GLACIEREQ-MEMGRAPH-V1','OTHER-GRAPH-',NULL,10,65536,false
    );
    RAISE EXCEPTION 'invalid source prefix was accepted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'invalid source prefix was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'memory_graph_scope_invalid' THEN RAISE; END IF;
  END;
END;
$test$;
