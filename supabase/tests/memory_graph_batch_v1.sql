-- Run after the graph-batch migration in a disposable/test database or controlled SQL test session.
-- The graph intentionally contains provider-specific source namespaces (e.g. GLACIEREQ-CLOUD-V1).
BEGIN;

DO $index_check$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes
    WHERE schemaname='public'
      AND tablename='apex_memories'
      AND indexname='apex_memories_supersedes_idx'
  ) THEN
    RAISE EXCEPTION 'candidate successor lookup index missing';
  END IF;
END;
$index_check$;

-- Security contract: the RPC must remain SECURITY INVOKER so caller privileges
-- and RLS are not bypassed by the function itself. Keep the function STABLE and
-- pin search_path to trusted schemas; service_role's own RLS bypass is separate.
DO $security_contract$
DECLARE
  v_security_definer boolean;
  v_volatility "char";
  v_settings text[];
BEGIN
  SELECT p.prosecdef, p.provolatile, p.proconfig
  INTO v_security_definer, v_volatility, v_settings
  FROM pg_proc AS p
  WHERE p.oid = 'public.memory_graph_batch_v1(text,text,uuid,integer,integer,boolean)'::regprocedure;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'graph batch function missing from security contract';
  END IF;
  IF v_security_definer THEN
    RAISE EXCEPTION 'graph batch function must remain SECURITY INVOKER';
  END IF;
  IF v_volatility <> 's' THEN
    RAISE EXCEPTION 'graph batch function must remain STABLE';
  END IF;
  IF replace(coalesce(array_to_string(v_settings, ','), ''), ' ', '')
       NOT LIKE '%search_path=pg_catalog,public,extensions%' THEN
    RAISE EXCEPTION 'graph batch function search_path is not pinned to trusted schemas';
  END IF;
END;
$security_contract$;

-- Self-contained positive-path fixture. All rows are rolled back after assertions.
INSERT INTO public.apex_memories (
  user_id, case_id, memory_type, content, source, authority_status,
  source_id, source_type, verification_method, court_facing, metadata
)
SELECT
  'glaciereq-sql-contract-test',
  CASE WHEN g % 2 = 0 THEN 'GLACIEREQ-TEST-CASE' ELSE NULL END,
  'episodic',
  repeat('Disposable graph-batch contract fixture ' || g || ' ',20),
  'sql-contract-test',
  'operator_observation',
  CASE WHEN g = 1
    THEN 'GLACIEREQ-CLOUD-V1-TEST-' || gen_random_uuid()::text
    ELSE 'GLACIEREQ-MEMGRAPH-V1-TEST-' || gen_random_uuid()::text
  END,
  'test_fixture',
  'transactional_seed',
  false,
  jsonb_build_object(
    'graph_id','GLACIEREQ-MEMGRAPH-V1',
    'node_key','sql-contract-test-' || g,
    'parent_key','ROOT',
    'node_kind',CASE WHEN g = 1 THEN 'cloud_file' ELSE 'evidence' END,
    'fixture_padding',repeat('x',1200)
  )
FROM generate_series(1,51) AS g;

DO $test$
DECLARE
  v jsonb;
  v_item jsonb;
  v_after uuid := NULL;
  v_seen integer := 0;
  v_cloud_seen integer := 0;
  v_expected integer := 0;
  v_page integer := 0;
  v_byte_after uuid := NULL;
  v_byte_seen integer := 0;
  v_byte_page integer := 0;
  v_byte_result jsonb;
  v_null_source_cursor uuid;
  v_cross_graph_target uuid;
  v_valid_successor_target uuid;
  v_oversize_error boolean := false;
BEGIN
  INSERT INTO public.apex_memories (
    user_id, case_id, memory_type, content, source, authority_status,
    source_id, source_type, verification_method, court_facing, metadata
  ) VALUES (
    'glaciereq-sql-contract-test', NULL, 'episodic', 'invalid cursor fixture',
    'sql-contract-test', 'synthetic_fixture', NULL, 'test_fixture',
    'transactional_seed', false,
    jsonb_build_object('graph_id','GLACIEREQ-MEMGRAPH-V1','node_key','null-source-cursor','parent_key','ROOT','node_kind','evidence')
  ) RETURNING id INTO v_null_source_cursor;

  SELECT id INTO v_cross_graph_target
  FROM public.apex_memories
  WHERE metadata->>'graph_id' = 'GLACIEREQ-MEMGRAPH-V1'
    AND source_id LIKE 'GLACIEREQ-MEMGRAPH-V1-TEST-%'
    AND court_facing = false
  ORDER BY id
  LIMIT 1;

  SELECT id INTO v_valid_successor_target
  FROM public.apex_memories
  WHERE metadata->>'graph_id' = 'GLACIEREQ-MEMGRAPH-V1'
    AND source_id LIKE 'GLACIEREQ-MEMGRAPH-V1-TEST-%'
    AND court_facing = false
    AND id <> v_cross_graph_target
  ORDER BY id
  LIMIT 1;

  IF v_cross_graph_target IS NULL OR v_valid_successor_target IS NULL THEN
    RAISE EXCEPTION 'successor fixture targets missing';
  END IF;

  INSERT INTO public.apex_memories (
    user_id, case_id, memory_type, content, source, authority_status,
    source_id, source_type, verification_method, court_facing, supersedes, metadata
  ) VALUES (
    'glaciereq-sql-contract-test', NULL, 'episodic', 'foreign graph successor fixture',
    'sql-contract-test', 'synthetic_fixture',
    'GLACIEREQ-OTHER-GRAPH-TEST-' || gen_random_uuid()::text,
    'test_fixture', 'transactional_seed', false, v_cross_graph_target,
    jsonb_build_object('graph_id','GLACIEREQ-OTHER-GRAPH','node_key','foreign-successor','parent_key','ROOT','node_kind','evidence')
  );

  INSERT INTO public.apex_memories (
    user_id, case_id, memory_type, content, source, authority_status,
    source_id, source_type, verification_method, court_facing, supersedes, metadata
  ) VALUES (
    'glaciereq-sql-contract-test', NULL, 'episodic', 'unsourced successor fixture',
    'sql-contract-test', 'synthetic_fixture',
    NULL, 'test_fixture', 'transactional_seed', false, v_cross_graph_target,
    jsonb_build_object('graph_id','GLACIEREQ-MEMGRAPH-V1','node_key','unsourced-successor','parent_key','ROOT','node_kind','evidence')
  );

  INSERT INTO public.apex_memories (
    user_id, case_id, memory_type, content, source, authority_status,
    source_id, source_type, verification_method, court_facing, supersedes, metadata
  ) VALUES (
    'glaciereq-sql-contract-test', NULL, 'episodic', 'valid graph successor fixture',
    'sql-contract-test', 'synthetic_fixture',
    'GLACIEREQ-MEMGRAPH-V1-TEST-' || gen_random_uuid()::text,
    'test_fixture', 'transactional_seed', false, v_valid_successor_target,
    jsonb_build_object('graph_id','GLACIEREQ-MEMGRAPH-V1','node_key','valid-successor','parent_key','ROOT','node_kind','evidence')
  );

  SELECT count(*)::integer INTO v_expected
  FROM public.apex_memories
  WHERE metadata->>'graph_id' = 'GLACIEREQ-MEMGRAPH-V1'
    AND source_id IS NOT NULL
    AND court_facing = false;

  LOOP
    v := public.memory_graph_batch_v1(
      'GLACIEREQ-MEMGRAPH-V1',
      'GLACIEREQ-MEMGRAPH-V1-',
      v_after, 50, 500000, false
    );
    v_page := v_page + 1;

    IF (v->>'item_count')::integer = 0 AND (v->>'has_more')::boolean THEN
      RAISE EXCEPTION 'empty page returned with continuation';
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
         OR v_item->>'court_facing' <> 'false'
         OR v_item ? 'content'
         OR NOT (v_item ? 'node_key')
         OR NOT (v_item ? 'parent_key')
         OR NOT (v_item ? 'case_id') THEN
        RAISE EXCEPTION 'graph isolation or metadata contract violated';
      END IF;
      IF v_item->>'source_id' LIKE 'GLACIEREQ-CLOUD-V1-%'
         AND v_item->>'node_kind' = 'cloud_file' THEN
        v_cloud_seen := v_cloud_seen + 1;
      END IF;
      IF (v_item->>'memory_id')::uuid = v_cross_graph_target
         AND (v_item->>'has_successor')::boolean THEN
        RAISE EXCEPTION 'out-of-scope successor leaked into graph result';
      END IF;
      IF (v_item->>'memory_id')::uuid = v_valid_successor_target
         AND NOT (v_item->>'has_successor')::boolean THEN
        RAISE EXCEPTION 'valid in-graph successor was not detected';
      END IF;
    END LOOP;

    v_seen := v_seen + (v->>'item_count')::integer;
    v_after := NULLIF(v->>'after_id','')::uuid;
    EXIT WHEN (v->>'has_more')::boolean = false;
    IF v_after IS NULL THEN
      RAISE EXCEPTION 'continuation missing after non-final page';
    END IF;
  END LOOP;

  IF v_seen <> v_expected THEN
    RAISE EXCEPTION 'graph completeness mismatch: seen %, expected %', v_seen, v_expected;
  END IF;
  LOOP
    v_byte_result := public.memory_graph_batch_v1(
      'GLACIEREQ-MEMGRAPH-V1',
      'GLACIEREQ-MEMGRAPH-V1-',
      v_byte_after, 500, 65536, false
    );
    v_byte_page := v_byte_page + 1;
    v_byte_seen := v_byte_seen + (v_byte_result->>'item_count')::integer;
    IF (v_byte_result->>'has_more')::boolean = false THEN
      EXIT;
    END IF;
    v_byte_after := NULLIF(v_byte_result->>'after_id','')::uuid;
    IF v_byte_after IS NULL THEN
      RAISE EXCEPTION 'byte-truncated page omitted continuation cursor';
    END IF;
  END LOOP;
  IF v_byte_seen <> v_expected OR v_byte_page < 2 THEN
    RAISE EXCEPTION 'byte-budget pagination mismatch: seen %, expected %, pages %',
      v_byte_seen, v_expected, v_byte_page;
  END IF;

  IF v_cloud_seen < 1 THEN
    RAISE EXCEPTION 'provider-namespaced cloud-file nodes were excluded';
  END IF;
  IF v_page < 2 THEN
    RAISE EXCEPTION 'expected bounded pagination across the full graph';
  END IF;

  BEGIN
    INSERT INTO public.apex_memories (
      user_id, case_id, memory_type, content, source, authority_status,
      source_id, source_type, verification_method, court_facing, metadata
    ) VALUES (
      'glaciereq-sql-contract-test', NULL, 'episodic', 'oversized metadata fixture',
      'sql-contract-test', 'synthetic_fixture',
      'GLACIEREQ-OVERSIZE-V1-' || gen_random_uuid()::text,
      'test_fixture', 'transactional_seed', false,
      jsonb_build_object('graph_id','GLACIEREQ-OVERSIZE-V1','node_key','oversized','parent_key','ROOT','node_kind','evidence','padding',repeat('x',70000))
    );
    PERFORM public.memory_graph_batch_v1(
      'GLACIEREQ-OVERSIZE-V1','GLACIEREQ-OVERSIZE-V1-',NULL,10,65536,false
    );
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'memory_graph_record_exceeds_page_budget' THEN
      v_oversize_error := true;
    ELSE
      RAISE;
    END IF;
  END;
  IF NOT v_oversize_error THEN
    RAISE EXCEPTION 'oversized first record silently returned an empty page';
  END IF;

  BEGIN
    PERFORM public.memory_graph_batch_v1(
      'GLACIEREQ-MEMGRAPH-V1','GLACIEREQ-MEMGRAPH-V1-',v_null_source_cursor,10,65536,false
    );
    RAISE EXCEPTION 'null-source cursor was accepted';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM = 'null-source cursor was accepted' THEN RAISE; END IF;
    IF SQLERRM <> 'memory_graph_cursor_scope_mismatch' THEN RAISE; END IF;
  END;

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


-- Exercise the authenticated/RLS call path using a disposable mirror of the
-- production operator_singleton_full_access policy. Invoke as authenticated,
-- not as the postgres fixture owner or service_role.
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000002',true);
DO $rls_non_operator$
DECLARE
  v jsonb;
BEGIN
  v := public.memory_graph_batch_v1(
    'GLACIEREQ-MEMGRAPH-V1','GLACIEREQ-MEMGRAPH-V1-',NULL,50,500000,false
  );
  IF (v->>'item_count')::integer <> 0
     OR (v->>'has_more')::boolean THEN
    RAISE EXCEPTION 'non-operator authenticated caller bypassed apex_memories RLS';
  END IF;
END;
$rls_non_operator$;
RESET ROLE;

-- The first non-deleted auth.users row is the singleton operator in this fixture.
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claim.sub','00000000-0000-4000-8000-000000000001',true);
DO $rls_operator$
DECLARE
  v jsonb;
  v_item jsonb;
BEGIN
  v := public.memory_graph_batch_v1(
    'GLACIEREQ-MEMGRAPH-V1','GLACIEREQ-MEMGRAPH-V1-',NULL,50,500000,false
  );
  IF (v->>'item_count')::integer < 1
     OR (v->>'content_included')::boolean
     OR (v->>'metadata_included')::boolean IS NOT TRUE THEN
    RAISE EXCEPTION 'singleton operator could not read metadata-first graph page';
  END IF;
  SELECT value INTO v_item FROM jsonb_array_elements(v->'items') LIMIT 1;
  IF v_item->>'graph_id' <> 'GLACIEREQ-MEMGRAPH-V1'
     OR v_item ? 'content'
     OR v_item->>'court_facing' <> 'false' THEN
    RAISE EXCEPTION 'authenticated operator graph response violated metadata-only scope';
  END IF;
END;
$rls_operator$;
RESET ROLE;

ROLLBACK;
