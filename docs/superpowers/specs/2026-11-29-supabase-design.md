# Supabase: histórico das conversas e dados da clínica

Data: 2026-11-29

## Intenção

Hoje o bot não tem banco. O histórico de cada conversa fica na memória do processo
(`InMemorySaver`) e some a cada deploy. As consultas existem só como eventos no Google
Calendar, e nenhum dado do paciente é guardado: quem volta precisa informar nome, convênio
e e-mail de novo.

O dono do projeto quer as duas coisas no Postgres do Supabase:

1. **O bot lembrar do paciente.** Ao voltar a falar, o bot já sabe quem foi atendido por
   aquele número e não pede de novo o que já sabe; só confirma.
2. **Consultar, fazer relatórios e painéis** sobre pacientes e consultas.

## Objetivos

- O histórico das conversas sobrevive a deploys e reinícios.
- Cada número de WhatsApp (contato) pode ter vários pacientes (ex.: uma mãe que marca para
  ela e para as filhas). O bot recebe a lista de pacientes já atendidos por aquele número e
  pergunta para quem é a consulta, reaproveitando os dados já cadastrados.
- Toda marcação, remarcação e cancelamento feito pelo bot fica registrado no banco, com
  status e histórico de mudanças (inclusive cancelamentos, que hoje somem da agenda).
- Views SQL prontas para relatório, que qualquer ferramenta de painel lê direto.

## Não objetivos

- Construir o painel em si (Metabase, Looker Studio ou o próprio Supabase leem as views).
- Tirar do Google Calendar a decisão de disponibilidade.
- Refletir no banco alterações feitas à mão na agenda pela equipe (reconciliação fica para depois).
- Importar eventos que já existem na agenda antes desta mudança.
- Guardar o texto das mensagens em tabela própria para relatório (o histórico fica só no
  checkpointer).

## Anti-objetivos (seria falha mesmo funcionando)

- Dados de pacientes acessíveis pela API pública do Supabase (anon/authenticated). É dado de
  saúde (LGPD).
- O paciente não receber a confirmação de uma consulta já marcada na agenda porque uma
  gravação nas tabelas do negócio falhou. (Vale para as tabelas de `clinica`. Se o
  checkpointer falhar no meio do turno, o `graph.ainvoke` lança exceção e o paciente recebe o
  `ERROR_FALLBACK`. É aceito como raro, porque o banco fora do ar também derruba o histórico.
  *Chamada minha.*)
- O checkpointer guardar para sempre versões antigas das conversas: o histórico podado
  (`history_limit`) continuaria no banco nos checkpoints anteriores.

## Restrições

- Python 3.13, uv, LangGraph 1.2, langgraph-checkpoint 4.3, deploy no Easypanel (um worker).
- Haiku 5.5 retorna 400 se os blocos de thinking forem reenviados com um prefixo diferente.
  O prompt do sistema não pode mudar entre as chamadas do modelo dentro de um mesmo turno
  (loop de tools), então os dados do paciente são carregados **uma vez por turno**.
- O Easypanel provavelmente não tem IPv6: usar o pooler do Supabase (Supavisor) em
  **session mode** (porta 5432), não a conexão direta.
- Sem `DATABASE_URL`, o app continua funcionando como hoje (InMemorySaver, sem memória de
  paciente), para desenvolvimento local e testes.

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
|---|---|---|
| **A. Postgres direto com psycopg 3 + SQL próprio** | Uma `DATABASE_URL` para checkpointer e negócio; transações; views SQL para relatório. SQL escrito à mão (poucas tabelas). | **Escolhida pelo dono** |
| B. `supabase-py` (REST/PostgREST) | Precisa da service key além da connection string do checkpointer; sem transação entre paciente e consulta. Só compensa com frontend falando com o Supabase. | Descartada |
| C. SQLAlchemy + Alembic | ORM e migrações automáticas; peso desnecessário para 4 tabelas. | Descartada |

Para os pacientes, o dono escolheu **separar contato e pacientes** (1 número → N pacientes),
em vez de um paciente por número.

Para a disponibilidade, ficou o **Calendar como fonte da verdade** e o banco como registro:
uma edição manual na agenda continua sendo respeitada.

## Design

### Conexão e dependências

- Novas dependências: `langgraph-checkpoint-postgres>=3.2,<4` (traz `psycopg` e `psycopg-pool`) e
  `psycopg[binary]`.
- Nova variável `DATABASE_URL`: connection string do pooler do Supabase em session mode
  (`postgresql://postgres.<ref>:<senha>@aws-0-<região>.pooler.supabase.com:5432/postgres`).
- Um único `AsyncConnectionPool` (psycopg_pool), aberto no lifespan e fechado no desligamento,
  com `kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}` (o que o
  `AsyncPostgresSaver` exige). Tamanho pequeno (ex.: `min_size=1, max_size=5`): o plano
  gratuito do pooler tem limite de conexões. *Chamada minha.*
- As tabelas do LangGraph ficam no schema `langgraph`, e as do negócio no schema `clinica`.
  Nenhum dos dois é exposto pela API do Supabase, que por padrão só expõe `public`. O pool
  define `search_path = langgraph, public` em cada conexão (callback `configure`), porque o
  checkpointer usa nomes de tabela sem schema. As queries do negócio sempre qualificam
  `clinica.`. *Chamada minha.*

### Histórico das conversas (checkpointer)

- `InMemorySaver` é trocado por `AsyncPostgresSaver(pool)` quando há `DATABASE_URL`. Chamar
  `await checkpointer.setup()` no startup (é idempotente).
- Ao fim de cada turno, o `Inbox` chama `await checkpointer.aprune([chat_id], strategy="keep_latest")`
  para manter só o checkpoint mais recente da conversa (anti-objetivo 3). Falha no prune só
  gera log de aviso.
- `thread_id = chat_id`, como hoje.

### Modelo de dados (schema `clinica`)

```
contatos 1───N pacientes 1───N consultas 1───N consulta_eventos
    └───────────────────────────────N┘ (consultas.contato_id)
```

**`clinica.contatos`**: um por número de WhatsApp.
- `id uuid pk default gen_random_uuid()`
- `chat_id text unique not null`: o chatid da UAZAPI, ex.: `5511999999999@s.whatsapp.net`
- `telefone text not null`: `phone_from_chat_id(chat_id)`
- `nome_whatsapp text`: último `senderName` recebido
- `primeira_mensagem_em timestamptz not null default now()`
- `ultima_mensagem_em timestamptz not null default now()`

**`clinica.pacientes`**: pessoas atendidas, ligadas a um contato.
- `id uuid pk default gen_random_uuid()`
- `contato_id uuid not null references clinica.contatos on delete cascade`
- `nome text not null`: como o paciente informou
- `nome_chave text not null`: nome normalizado (sem acento, minúsculas, espaços únicos),
  calculado no Python. `unique (contato_id, nome_chave)` faz "Júlia Mendes" e "julia  mendes"
  serem a mesma pessoa no mesmo número. *Chamada minha.*
- `convenio text`, `email text`
- `criado_em timestamptz not null default now()`, `atualizado_em timestamptz not null default now()`

**`clinica.consultas`**: uma por evento criado pelo bot.
- `id uuid pk default gen_random_uuid()`
- `evento_id text unique not null`: id do evento no Google Calendar
- `contato_id uuid not null references clinica.contatos`
- `paciente_id uuid not null references clinica.pacientes`
- `especialidade text not null`, `convenio text not null` (cópia do momento da marcação),
  `tipo text not null check (tipo in ('primeira consulta', 'retorno'))`
- `inicio timestamptz not null`, `fim timestamptz not null`
- `status text not null check (status in ('agendada', 'cancelada'))`
- `reagendamentos int not null default 0`
- `criado_em`, `atualizado_em timestamptz not null default now()`, `cancelado_em timestamptz`

**`clinica.consulta_eventos`**: histórico de cada mudança.
- `id bigint generated always as identity pk`
- `consulta_id uuid not null references clinica.consultas on delete cascade`
- `tipo text not null check (tipo in ('agendada', 'reagendada', 'cancelada'))`
- `inicio_anterior timestamptz`, `inicio_novo timestamptz`
- `ocorrido_em timestamptz not null default now()`

Índices: `consultas (inicio)`, `consultas (paciente_id)`, `consultas (contato_id)`,
`pacientes (contato_id)`.

**Segurança:** RLS ligado em todas as tabelas e views de `clinica` e `langgraph`, sem
policies; `revoke all ... from anon, authenticated` nos dois schemas. O app conecta como
`postgres` (dono), que ignora RLS. Views criadas com `security_invoker = true`.

### Views de relatório (schema `clinica`)

- `relatorio_consultas`: uma linha por consulta, já com nome do paciente, telefone,
  especialidade, convênio, tipo, início (no fuso de São Paulo), dia da semana, turno
  (manhã ou tarde), status, reagendamentos e antecedência da marcação em dias. "Primeira
  consulta" é o campo `tipo`, como o paciente informou, porque os eventos antigos não serão
  importados. Uma coluna à parte, `primeira_pelo_bot`, marca a primeira consulta não
  cancelada daquele paciente no banco. *Chamada minha.*
  É a base para qualquer painel.
- `relatorio_consultas_por_dia`: por **dia da consulta** (`inicio`) e especialidade, quantas
  estão agendadas, quantas foram canceladas e quantas foram remarcadas. Responde "como está a
  agenda de cada dia".
- `relatorio_movimentacoes_por_dia`: por **dia em que aconteceu** (`consulta_eventos.ocorrido_em`),
  quantas marcações, remarcações e cancelamentos houve. Responde "quanto o bot trabalhou em
  cada dia". *Chamada minha.*
- `relatorio_pacientes`: por paciente, a primeira e a última consulta, o total de consultas e
  de cancelamentos, e as especialidades.
- `relatorio_contatos`: por contato, quando falou pela primeira e pela última vez, quantos
  pacientes tem e quantas consultas foram marcadas. Mostra quem conversou e não marcou.

### Migrações

- Arquivos SQL numerados em `db/migrations/` (ex.: `0001_clinica.sql`).
- O app aplica os pendentes no startup, cada um numa transação, sob
  `pg_advisory_xact_lock`, e registra em `clinica.schema_migrations (versao, aplicado_em)`.
  Assim não há passo manual no deploy. *Chamada minha.*
- O `checkpointer.setup()` roda depois das migrações; a migração `0001` cria o schema
  `langgraph`. RLS e revoke nas tabelas do LangGraph rodam no startup, depois do `setup()`,
  como um passo idempotente (`alter table ... enable row level security`), porque essas
  tabelas são criadas pelo próprio LangGraph.

### Repositório (código)

Novo pacote `app/db/`:
- `pool.py`: cria e abre o pool, define o `search_path`, roda as migrações.
- `migrations.py`: aplica os arquivos de `db/migrations/`.
- `clinic.py`: `ClinicRepository` (Protocol) e `PostgresClinicRepository`, com:
  - `touch_contact(chat_id, nome_whatsapp)`: upsert do contato e atualização de `ultima_mensagem_em`.
  - `known_patients(chat_id) -> list[str]`: os primeiros nomes dos pacientes do contato,
    ordenados pela consulta mais recente.
  - `patient_details(chat_id, nome) -> PatientDetails | None`: nome completo, convênio,
    e-mail e a última consulta (especialidade e data) do paciente daquele contato. Casa
    `nome` pelo `nome_chave`: se for igual ao nome completo, é esse paciente. Se não for, mas
    for igual ao primeiro nome de **um único** paciente, é ele. Nos outros casos, devolve
    `None` e a tool pede o nome completo.
  - `record_booking(...)`: numa transação, faz upsert do contato e do paciente (atualiza
    convênio; e-mail só se vier preenchido), insere a consulta e o evento `agendada`.
  - `record_reschedule(evento_id, novo_inicio, novo_fim)`: atualiza a consulta, incrementa
    `reagendamentos` e grava o evento `reagendada`. Se a consulta não existir no banco (por
    ex., marcada antes desta mudança), não faz nada e registra um log.
  - `record_cancellation(evento_id)`: muda o status para `cancelada`, preenche
    `cancelado_em` e grava o evento `cancelada`.
- `NullClinicRepository`: não faz nada e devolve listas vazias. Usado sem `DATABASE_URL`.

### Grafo e prompt

- Novo nó `load_context` entre `START` e `agent`. Ele chama `touch_contact` e
  `known_patients` e guarda a lista em `ChatState.known_patients` (sobrescrita a cada turno).
  Como roda uma vez por turno, o prompt do sistema não muda durante o loop de tools.
  Se o banco falhar, o nó registra um log e segue com a lista vazia.
- O `agent` passa ao prompt **só os primeiros nomes** dos pacientes, como a variável
  `known_patients`. Convênio, e-mail e última consulta não entram no prompt do sistema.
  *Escolha do dono (opção A)*: um número reciclado ou um celular compartilhado expõe no
  máximo o primeiro nome.
- `prompts/clinica.prompt` ganha um bloco `{{#if known_patients}}` com os primeiros nomes,
  que instrui o bot a:
  - perguntar para quem é a consulta, oferecendo os primeiros nomes ("É para a Ana ou para a
    Júlia?", ou "É para a Ana de novo?" se houver um só) ou um paciente novo;
  - depois que a pessoa indicar o paciente, chamar `dados_paciente` e confirmar o que já
    está cadastrado ("Ainda é pelo Vitalis?"), em vez de perguntar de novo;
  - nunca citar convênio, e-mail, especialidade ou datas de consultas antes dessa indicação.

  Também atualizar o `input.schema` do arquivo `.prompt`.

### Tools

- `build_scheduling_tools` recebe o `ClinicRepository` (o padrão é `NullClinicRepository`).
- `agendar_consulta`: depois de `create_event` funcionar, chama `record_booking` com o
  `chat_id` injetado, o `contact_name` do estado, os dados do paciente e da consulta, e o
  `evento_id`.
- `reagendar_consulta`: depois de `patch_event`, chama `record_reschedule`.
- `cancelar_consulta`: depois de `delete_event`, chama `record_cancellation`.
- A agenda é gravada primeiro e o banco depois. Qualquer exceção do banco é capturada,
  registrada no log com `evento_id` e `chat_id`, e **não muda o texto devolvido ao modelo**
  (anti-objetivo 2).
- `buscar_horarios` e `consultar_agendamentos` continuam lendo só o Calendar.
- Nova tool `dados_paciente(nome, chat_id[injetado])`, que chama `patient_details`. Só
  procura entre os pacientes do próprio contato, porque o `chat_id` vem do estado e o modelo
  não o controla. Devolve os dados cadastrados ou "Paciente não encontrado para este número;
  confirme o nome completo ou trate como paciente novo". Ela entra junto com as tools de
  agenda (com `scheduling_enabled`), porque só serve para agendar. *Chamada minha.*
- O resultado de uma tool é uma mensagem nova, então chamar `dados_paciente` no meio do
  turno não muda o prompt do sistema (restrição do thinking).

### Composição (`app/main.py`, `app/config.py`)

- `Settings.database_url` vem de `DATABASE_URL`.
- No lifespan, com `DATABASE_URL`:
  1. abrir o pool;
  2. rodar as migrações;
  3. criar `AsyncPostgresSaver(pool)` e rodar o `setup()`;
  4. aplicar RLS nas tabelas do LangGraph;
  5. criar o `PostgresClinicRepository(pool)`.

  Sem `DATABASE_URL`, usar `InMemorySaver` e `NullClinicRepository` e registrar um aviso no log.
- Com `DATABASE_URL` definida e o banco inacessível no startup, o app **falha ao subir**: tenta
  algumas vezes com timeout curto (ex.: pool `open(wait=True, timeout=10)`) e então aborta com
  um log claro. Subir em silêncio sem banco perderia o histórico e a memória dos pacientes sem
  ninguém perceber. O Easypanel mostra o serviço com erro. *Chamada minha.*
- O pool usa timeouts curtos (`timeout` de checkout de ~5s), para que uma queda do banco
  durante o uso vire erro rápido e não trave o turno.
- `/health` ganha `"database": "connected" | "disabled"`.
- `scripts/chat_local.py` usa o banco se `DATABASE_URL` estiver no `.env`.

### Testes

- Unitários com um `FakeClinicRepository` em `tests/fakes.py`. Cobrem:
  - o nó `load_context` e a renderização do prompt com `known_patients`;
  - as tools chamando o repositório, incluindo `dados_paciente` (com nome completo, primeiro
    nome único, primeiro nome ambíguo e paciente de outro contato);
  - o prompt sem convênio, e-mail nem consultas;
  - uma falha do banco que não muda a resposta da tool;
  - o prune chamado pelo `Inbox`;
  - a normalização de `nome_chave`.
- Integração contra um Postgres real (`tests/db/`), que só roda com `TEST_DATABASE_URL`.
  Cobre:
  - as migrações aplicadas duas vezes, para provar que são idempotentes;
  - o upsert de contato e paciente;
  - o ciclo agendar → reagendar → cancelar;
  - as views;
  - o checkpointer com prune.
- O job de testes do GitHub Actions ganha um serviço `postgres:17` e define `TEST_DATABASE_URL`.

### Documentação

- `README.md`: como pegar a connection string do pooler (session mode) no Supabase,
  cadastrar `DATABASE_URL` no Easypanel e quais views existem.
- `.env.example`: incluir `DATABASE_URL`.

## Fica a cargo de quem implementar

- O texto exato das instruções novas no prompt.
- O SQL exato das views, seguindo as colunas listadas.
- A organização interna de `app/db/` e os nomes dos dataclasses.
- Os parâmetros do pool, dentro do limite do plano gratuito.
