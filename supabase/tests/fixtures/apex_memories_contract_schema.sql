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
