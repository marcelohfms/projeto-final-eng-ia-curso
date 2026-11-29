-- Base de conhecimento do RAG por especialidade (tabela public.documents).
-- No Supabase a tabela e o pgvector já existem; os "if not exists" deixam a migração rodar
-- também num Postgres novo (CI).
-- Mesmo schema do Supabase (`extensions`), fora de `langgraph`/`clinica`, que os testes recriam.
create schema if not exists extensions;
create extension if not exists vector with schema extensions;

create table if not exists public.documents (
    id bigint generated always as identity primary key,
    content text,
    document text,
    embedding vector(1536)
);

-- metadata: {"especialidade": "<slug>", "titulo": ..., "secao": ..., "fonte": ...}
alter table public.documents add column if not exists metadata jsonb not null default '{}'::jsonb;

-- Busca por palavras-chave: título + texto, em português (stemming e stopwords).
alter table public.documents add column if not exists fts tsvector
    generated always as (to_tsvector('portuguese', coalesce(document, '') || ' ' || coalesce(content, ''))) stored;

create index if not exists documents_fts_idx on public.documents using gin (fts);
create index if not exists documents_embedding_idx on public.documents using hnsw (embedding vector_cosine_ops);
create index if not exists documents_especialidade_idx on public.documents ((metadata ->> 'especialidade'));

-- Sem policies: a API pública do Supabase (anon/authenticated) não lê a tabela; o app conecta como dono.
alter table public.documents enable row level security;
