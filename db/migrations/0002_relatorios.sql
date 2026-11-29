-- Views de relatório da clínica. security_invoker: respeitam as permissões e o RLS de quem consulta.

create or replace view clinica.relatorio_consultas with (security_invoker = true) as
select
    c.id as consulta_id,
    c.evento_id,
    p.nome as paciente,
    ct.telefone,
    c.especialidade,
    c.convenio,
    c.tipo,
    c.inicio at time zone 'America/Sao_Paulo' as inicio_local,
    extract(isodow from c.inicio at time zone 'America/Sao_Paulo')::int as dia_semana,
    case
        when extract(hour from c.inicio at time zone 'America/Sao_Paulo') < 12 then 'manha'
        else 'tarde'
    end as turno,
    c.status,
    c.reagendamentos,
    (extract(epoch from c.inicio - c.criado_em) / 86400)::numeric as antecedencia_dias,
    (
        c.status <> 'cancelada'
        and c.id = first_value(c.id) over (
            partition by c.paciente_id
            order by (c.status = 'cancelada'), c.inicio, c.id
        )
    ) as primeira_pelo_bot
from clinica.consultas c
join clinica.pacientes p on p.id = c.paciente_id
join clinica.contatos ct on ct.id = c.contato_id;

create or replace view clinica.relatorio_consultas_por_dia with (security_invoker = true) as
select
    (inicio at time zone 'America/Sao_Paulo')::date as dia,
    especialidade,
    count(*) filter (where status = 'agendada') as agendadas,
    count(*) filter (where status = 'cancelada') as canceladas,
    count(*) filter (where reagendamentos > 0) as remarcadas
from clinica.consultas
group by 1, 2;

create or replace view clinica.relatorio_movimentacoes_por_dia with (security_invoker = true) as
select
    (ocorrido_em at time zone 'America/Sao_Paulo')::date as dia,
    count(*) filter (where tipo = 'agendada') as marcacoes,
    count(*) filter (where tipo = 'reagendada') as remarcacoes,
    count(*) filter (where tipo = 'cancelada') as cancelamentos
from clinica.consulta_eventos
group by 1;

create or replace view clinica.relatorio_pacientes with (security_invoker = true) as
select
    p.id as paciente_id,
    p.nome as paciente,
    ct.telefone,
    min(c.inicio) filter (where c.status <> 'cancelada') as primeira_consulta,
    max(c.inicio) filter (where c.status <> 'cancelada') as ultima_consulta,
    count(c.id) filter (where c.status <> 'cancelada') as total_consultas,
    count(c.id) filter (where c.status = 'cancelada') as cancelamentos,
    string_agg(distinct c.especialidade, ', ') filter (where c.status <> 'cancelada') as especialidades
from clinica.pacientes p
join clinica.contatos ct on ct.id = p.contato_id
left join clinica.consultas c on c.paciente_id = p.id
group by p.id, p.nome, ct.telefone;

create or replace view clinica.relatorio_contatos with (security_invoker = true) as
select
    ct.id as contato_id,
    ct.telefone,
    ct.nome_whatsapp,
    ct.primeira_mensagem_em,
    ct.ultima_mensagem_em,
    (select count(*) from clinica.pacientes p where p.contato_id = ct.id) as pacientes,
    (select count(*) from clinica.consultas c where c.contato_id = ct.id) as consultas_marcadas
from clinica.contatos ct;
