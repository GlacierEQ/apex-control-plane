-- Disposable CI contract fixture for memory_graph_batch_v1.
-- Mirrors the production apex_memories columns used by the migration and contract test.
-- Deliberately omits unrelated production columns (for example embeddings/RLS policies).
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA extensions;

CREATE TABLE public.apex_memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id text,
  case_id text,
  memory_type text DEFAULT 'episodic',
  content text NOT NULL,
  source text,
  supermemory_id text,
  mem0_id text,
  importance_score double precision DEFAULT 0.5,
  metadata jsonb DEFAULT '{}'::jsonb,
  created_at timestamptz DEFAULT now(),
  authority_status text NOT NULL DEFAULT 'unresolved',
  source_id text,
  source_uri text,
  source_hash text,
  source_type text,
  verification_method text,
  observed_at timestamptz,
  court_facing boolean NOT NULL DEFAULT false,
  contradiction_links jsonb NOT NULL DEFAULT '[]'::jsonb,
  supersedes uuid
);

-- Minimal disposable mirror of the production authenticated operator RLS path.
-- This intentionally models only the SELECT path used by memory_graph_batch_v1.
CREATE ROLE authenticated NOLOGIN;
CREATE SCHEMA auth;
CREATE SCHEMA private;
CREATE TABLE auth.users (
  id uuid PRIMARY KEY,
  created_at timestamptz NOT NULL,
  deleted_at timestamptz
);
INSERT INTO auth.users (id, created_at, deleted_at) VALUES
  ('00000000-0000-4000-8000-000000000001', '2020-01-01T00:00:00Z', NULL),
  ('00000000-0000-4000-8000-000000000002', '2021-01-01T00:00:00Z', NULL);

CREATE FUNCTION auth.uid()
RETURNS uuid
LANGUAGE sql
STABLE
AS $function$
  SELECT coalesce(
    nullif(current_setting('request.jwt.claim.sub', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')
  )::uuid
$function$;

CREATE FUNCTION private.is_operator()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'auth'
AS $function$
  SELECT auth.uid() IS NOT NULL
     AND auth.uid() = (
       SELECT u.id
       FROM auth.users AS u
       WHERE u.deleted_at IS NULL
       ORDER BY u.created_at ASC, u.id ASC
       LIMIT 1
     )
$function$;

ALTER TABLE public.apex_memories ENABLE ROW LEVEL SECURITY;
CREATE POLICY operator_singleton_full_access
  ON public.apex_memories
  FOR ALL
  TO authenticated
  USING (private.is_operator())
  WITH CHECK (private.is_operator());

GRANT USAGE ON SCHEMA public, auth, private, extensions TO authenticated;
GRANT SELECT ON public.apex_memories TO authenticated;
GRANT EXECUTE ON FUNCTION auth.uid() TO authenticated;
GRANT EXECUTE ON FUNCTION private.is_operator() TO authenticated;
