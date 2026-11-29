-- Schema da clínica: contatos, pacientes, consultas e histórico de eventos.
-- O schema `clinica` e `clinica.schema_migrations` são criados pelo runner.
create schema if not exists langgraph;

create table clinica.contatos (
    id uuid primary key default gen_random_uuid(),
    chat_id text unique not null,
    telefone text not null,
    nome_whatsapp text,
    primeira_mensagem_em timestamptz not null default now(),
    ultima_mensagem_em timestamptz not null default now()
);

create table clinica.pacientes (
    id uuid primary key default gen_random_uuid(),
    contato_id uuid not null references clinica.contatos on delete cascade,
    nome text not null,
    nome_chave text not null,
    convenio text,
    email text,
    criado_em timestamptz not null default now(),
    atualizado_em timestamptz not null default now(),
    unique (contato_id, nome_chave)
);

create table clinica.consultas (
    id uuid primary key default gen_random_uuid(),
    evento_id text unique not null,
    contato_id uuid not null references clinica.contatos,
    paciente_id uuid not null references clinica.pacientes,
    especialidade text not null,
    convenio text not null,
    tipo text not null check (tipo in ('primeira consulta', 'retorno')),
    inicio timestamptz not null,
    fim timestamptz not null,
    status text not null check (status in ('agendada', 'cancelada')),
    reagendamentos int not null default 0,
    criado_em timestamptz not null default now(),
    atualizado_em timestamptz not null default now(),
    cancelado_em timestamptz
);

create table clinica.consulta_eventos (
    id bigint generated always as identity primary key,
    consulta_id uuid not null references clinica.consultas on delete cascade,
    tipo text not null check (tipo in ('agendada', 'reagendada', 'cancelada')),
    inicio_anterior timestamptz,
    inicio_novo timestamptz,
    ocorrido_em timestamptz not null default now()
);

create index consultas_inicio_idx on clinica.consultas (inicio);
create index consultas_paciente_id_idx on clinica.consultas (paciente_id);
create index consultas_contato_id_idx on clinica.consultas (contato_id);
create index pacientes_contato_id_idx on clinica.pacientes (contato_id);

-- RLS ligado e nenhuma policy: o app conecta como dono (ignora RLS), a API do Supabase não lê nada.
alter table clinica.contatos enable row level security;
alter table clinica.pacientes enable row level security;
alter table clinica.consultas enable row level security;
alter table clinica.consulta_eventos enable row level security;

do $$
declare r text;
begin
    foreach r in array array['anon', 'authenticated'] loop
        if exists (select 1 from pg_roles where rolname = r) then
            execute format('revoke all on all tables in schema clinica, langgraph from %I', r);
            execute format('revoke usage on schema clinica, langgraph from %I', r);
        end if;
    end loop;
end $$;
