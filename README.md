# Chatbot de atendimento no WhatsApp: UAZAPI + LangGraph + Claude Haiku 5.5

Este bot recebe mensagens do WhatsApp pelo webhook da [UAZAPI](https://docs.uazapi.com/). Cada mensagem passa por um grafo LangGraph, que chama o Claude Haiku 5.5 pela API da Anthropic e envia a resposta de volta pela UAZAPI.

## Fluxo

```
WhatsApp ──► UAZAPI ──POST /webhook──► FastAPI
                                          │ responde 200 na hora
                                          ▼ (tarefa em background)
                     Bot: deduplica, debounce (agrupa rajadas), "digitando…"
                                          ▼
             LangGraph: START → load_context → rotear_especialidade → [buscar_documentos]
                        → agent ⇄ tools (Google Calendar) → send_reply → END
                                  │                                  │
                          Claude Haiku 5.5                  UAZAPI POST /send/text
```

![Grafo](docs/grafo.png)

O PNG é gerado por `uv run python -m scripts.draw_graph`.

- O estado do grafo é um `MessagesState`. O histórico de cada conversa fica no checkpointer do LangGraph, com `thread_id = chatid`, e é podado com `RemoveMessage` para guardar só as últimas `HISTORY_LIMIT` mensagens.
- O prompt fica em um arquivo `.prompt` no formato [Dotprompt](https://google.github.io/dotprompt/). O cabeçalho YAML define o modelo e o effort, e o corpo é um template Handlebars renderizado a cada turno com a data de hoje (`today`) e o nome do contato no WhatsApp (`contact_name`).
- O Claude é chamado pelo `ChatAnthropic` (`langchain-anthropic`). O histórico guarda só o texto das respostas, sem os blocos de thinking: no Haiku 5.5, reenviar thinking depois de editar mensagens antigas retorna erro, e a janela deslizante edita o histórico.
- Não respondemos a mensagens `fromMe`, `wasSentByApi`, grupos (desligados por padrão), status, canais e mensagens sem texto. Isso evita que o bot responda a si mesmo.
- O webhook só aceita payloads que trazem o `token` da nossa instância.
- **Debounce:** quando o contato manda várias mensagens seguidas, o bot espera `DEBOUNCE_SECONDS` sem mensagem nova e responde uma vez só, juntando os textos em um único turno. Mensagens que chegam enquanto o Claude ainda está respondendo entram no ciclo seguinte.

## Tools de agendamento

| Tool | O que faz |
|---|---|
| `buscar_horarios` | Sorteia 3 horários livres. Com turno (`manha` ou `tarde`), os 3 são do turno; sem preferência, 2 de manhã e 1 à tarde ou o contrário. Aceita um dia específico (`AAAA-MM-DD`); sem dia, busca nos próximos 5 dias úteis. |
| `agendar_consulta` | Cria o evento na agenda. Se o paciente informar e-mail, ele recebe o convite. |
| `consultar_agendamentos` | Lista as próximas consultas do contato. É usada para achar o evento antes de remarcar ou cancelar. |
| `reagendar_consulta` | Muda o horário de um evento existente e avisa os convidados. |
| `cancelar_consulta` | Remove o evento e avisa os convidados. |
| `dados_paciente` | Devolve o cadastro (convênio, e-mail e consultas) de um paciente já atendido pelo número do contato. Só existe junto com as tools de agenda e exige o banco. |

Regras da agenda, em [app/scheduling/rules.py](app/scheduling/rules.py):
- Atendimento de segunda a sexta, das 9h às 18h, em blocos de 1 hora (o último começa às 17h).
- A manhã vai até as 12h.
- É preciso marcar com pelo menos 1 hora de antecedência.
- Um horário só fica livre se nenhum evento ocupado da agenda se sobrepõe a ele.

O `chat_id` da conversa é injetado nas tools pelo estado do grafo (`InjectedState`) e não aparece no schema que o modelo vê. Cada evento guarda o `chat_id` em `extendedProperties.private`, então um contato só consulta, remarca ou cancela os próprios agendamentos. Marcações e remarcações rodam sob um lock e conferem a disponibilidade de novo, logo antes de gravar.

Todas as especialidades usam uma única agenda: um horário ocupado vale para a clínica inteira.

### Configurar o Google Calendar (OAuth)

**No Google Cloud Console**
1. Ative a **Google Calendar API** no projeto.
2. Em **Google Auth Platform**, configure a tela de consentimento (público **Externo**) com o escopo `https://www.googleapis.com/auth/calendar.events`. Depois **publique o app** ("Em produção"): em modo de teste, o refresh token expira em 7 dias. Como o app não é verificado, o Google mostra um aviso no login; clique em "Avançado" e continue.
3. Crie um cliente OAuth **Aplicativo da Web** com o URI de redirecionamento autorizado `https://eng-ia-curso-projeto-final.zpriuq.easypanel.host/oauth/google/callback`. Para usar também o script local, cadastre `http://localhost:8080/`.

**No Easypanel**
1. Em **Mounts**, crie um volume montado em `/data`.
2. Em **Environment**, cadastre:
   - `GOOGLE_OAUTH_CLIENT_ID` e `GOOGLE_OAUTH_CLIENT_SECRET`;
   - `OAUTH_ADMIN_TOKEN`, uma chave longa e aleatória que protege a página de conexão;
   - `GOOGLE_TOKEN_FILE=/data/google_token.json`;
   - `GOOGLE_OAUTH_REDIRECT_URI`, com exatamente o URI cadastrado no Google.
3. Faça o deploy, abra `https://SEU-DOMINIO/oauth/google/start`, digite a chave e entre com a conta dona da agenda.

O callback salva o refresh token no volume e liga as tools na hora, sem precisar de redeploy. O `GET /health` mostra `calendar_connected`. Sem `GOOGLE_TOKEN_FILE`, a página mostra o token uma única vez, para você salvar em `GOOGLE_REFRESH_TOKEN`.

Segurança:
- A página de conexão só existe quando `OAUTH_ADMIN_TOKEN` está definido.
- A chave vai no corpo do formulário, e não na URL, para não aparecer nos logs.
- O callback só aceita o `state` emitido pelo próprio app (uso único, válido por 10 minutos) e usa PKCE.

**Alternativa local:** `uv run python -m scripts.google_auth client_secret.json` faz o mesmo fluxo com o redirect `http://localhost:8080/` e grava o token no `.env`.

## Banco de dados (Supabase)

Com `DATABASE_URL` definida, o histórico das conversas vai para o Postgres (checkpointer do LangGraph, schema `langgraph`) e o bot lembra dos pacientes de cada número (schema `clinica`). Sem ela, o app roda como antes, com `InMemorySaver` e sem memória de paciente. Com ela definida e o banco inacessível, o app não sobe.

1. No painel do Supabase, abra o projeto → **Connect** → **Session pooler** e copie a connection string, na porta 5432: `postgresql://postgres.<ref>:<senha>@aws-0-<região>.pooler.supabase.com:5432/postgres`.
2. No Easypanel, em **Environment**, cadastre `DATABASE_URL` com essa string e faça o **Deploy**.
3. As migrações de `db/migrations/` rodam sozinhas na subida do app.

O prompt recebe só os primeiros nomes dos pacientes do número. Convênio, e-mail, especialidade e datas só chegam ao modelo pela tool `dados_paciente`.

Views de relatório, no schema `clinica` (para consultar no SQL Editor ou em uma ferramenta de BI):
- `relatorio_consultas`
- `relatorio_consultas_por_dia`
- `relatorio_movimentacoes_por_dia`
- `relatorio_pacientes`
- `relatorio_contatos`

Para rodar os testes de banco (`tests/db`) localmente, suba um Postgres com Docker:

```bash
docker run -d --name pg-teste -e POSTGRES_PASSWORD=postgres -p 5433:5432 pgvector/pgvector:pg17
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/postgres uv run pytest tests/db
```

## RAG por especialidade

Perguntas sobre uma especialidade (o que ela atende, exames, procedimentos, preparo, valores, retorno, dúvidas comuns) recebem contexto da base de conhecimento da clínica, na tabela `public.documents` do Supabase.

1. **Roteamento:** o nó `rotear_especialidade` pede ao Claude Haiku (saída estruturada, sem thinking) a especialidade da última mensagem, usando as anteriores para entender perguntas de seguimento. Assuntos gerais vão direto ao `agent`.
2. **Busca híbrida** (`app/rag/retriever.py`), filtrada por `metadata->>'especialidade'`:
   - semântica: 20 trechos mais próximos pelo embedding (`text-embedding-3-small`, distância de cosseno, índice HNSW);
   - palavras-chave: 20 primeiros do full-text search em português (`fts`, índice GIN; termos combinados com OU e ordenados por `ts_rank_cd`). Além das stopwords do Postgres, saem as palavras de conversa ("oi", "queria", "pra"...) e os termos presentes em mais de 25% dos trechos (ver `evals/resultados/comparacao-stopwords.md`);
   - fusão com **RRF** (k=60) → 10 candidatos.
3. **Reranking:** o Claude Haiku ordena os 10 candidatos pela utilidade para a pergunta; os **4 melhores** entram no prompt do sistema. Se o reranking falhar, vale a ordem do RRF.

A busca roda uma vez por turno, antes do `agent`, com a pergunta reescrita pelo roteador para ser autossuficiente ("e quanto custa?" vira "quanto custa a biópsia de pele?"). Os trechos ficam no prompt nos turnos seguintes, até uma nova pergunta de especialidade trazer outros ou até a mensagem que os trouxe sair da janela do histórico; assim o modelo não perde a base das respostas que já deu. Roteamento e busca têm teto de tempo: se travarem, o turno segue sem RAG. Sem `DATABASE_URL` ou sem `OPENAI_API_KEY`, o RAG fica desligado e o grafo pula esses nós.

Os documentos ficam em `docs/rag/<especialidade>/*.md` (cabeçalho com `titulo` e `especialidade`; cada seção `## ` vira um trecho). Para recarregar a base:

```bash
uv run python -m scripts.ingest_documents --dry-run   # só confere a divisão em trechos
uv run python -m scripts.ingest_documents             # backup em backups/ e substitui toda a tabela
```

## Avaliação do retriever (`evals/`)

Para cada trecho da base, o Haiku gera uma pergunta de paciente que aquele trecho responde (`evals/dados/perguntas.jsonl`). A avaliação faz essas perguntas ao pipeline e mede em que posição o trecho de origem volta em cada etapa: busca semântica, palavras-chave, RRF, RRF + rerank e o fluxo completo com o roteador.

```bash
uv run python -m evals.gerar_perguntas          # gera as perguntas que faltam (retoma de onde parou)
uv run python -m evals.avaliar_retriever        # métricas em evals/resultados/ (último resumo: ultimo.md)
```

Métricas: hit@k (fração em que o trecho certo está entre os k primeiros), MRR (média de 1/posição) e acurácia do roteador. Usa a API da OpenAI (embeddings) e do Claude (roteador e rerank); a avaliação completa leva cerca de 2 minutos.

## Estrutura

```
app/
├── main.py                  # monta o FastAPI: cria as dependências e registra as rotas
├── config.py                # variáveis de ambiente
├── observability.py         # Langfuse: trace por turno, tags de problema, @observe do retriever
├── api/                     # rotas HTTP (finas: validam e delegam)
│   ├── webhook.py           # POST /webhook da UAZAPI
│   └── oauth.py             # /oauth/google/start e /oauth/google/callback
├── whatsapp/                # canal WhatsApp (UAZAPI)
│   ├── client.py            # cliente da UAZAPI (/send/text, /message/presence, /webhook)
│   ├── payload.py           # lê o evento `messages` e aplica os filtros
│   └── inbox.py             # deduplicação, debounce, lock por conversa, "digitando…"
├── agent/                   # LangGraph + Claude
│   ├── graph.py             # grafo (agent ⇄ tools → send_reply), poda do histórico
│   ├── llm.py               # ChatAnthropic e normalização da resposta (texto, recusa)
│   ├── prompts.py           # carrega e renderiza arquivos .prompt (Dotprompt)
│   └── tools/
│       └── scheduling.py    # as tools de agendamento e `dados_paciente`
├── db/                      # Postgres (Supabase): pool, repositório de pacientes, painel e migrações
├── rag/                     # RAG: roteamento, busca híbrida + RRF, reranking e carga dos documentos
├── scheduling/
│   └── rules.py             # regras da agenda, sem I/O: horários, turnos, sorteio
└── integrations/google/
    ├── calendar.py          # cliente da Google Calendar API (refresh token)
    └── oauth.py             # fluxo OAuth (PKCE) e armazenamento do token

db/migrations/               # SQL das tabelas (clinica, documents) e das views de relatório
docs/rag/                    # documentos da base de conhecimento, por especialidade
docs/grafo.png               # desenho do grafo
infra/langfuse/              # compose do Langfuse self-hosted para o Easypanel e gerador do .env
evals/                       # avaliação do retriever: perguntas sintéticas, métricas e resultados
prompts/                     # clinica.prompt (padrão, clínica fictícia) e atendimento.prompt
scripts/                     # chat_local, configure_webhook, google_auth, ingest_documents, draw_graph
tests/                       # espelha app/; fakes compartilhados em tests/fakes.py
Dockerfile                   # imagem de produção (uv, Python 3.13, sem root, volume /data)
.github/workflows/deploy.yml # testes + deploy no Easypanel a cada push na main
```

## Como rodar

Requer [uv](https://docs.astral.sh/uv/) e Python 3.13+.

```bash
uv sync
cp .env.example .env   # preencha ANTHROPIC_API_KEY, UAZAPI_BASE_URL e UAZAPI_TOKEN
```

**1. Testar só o modelo, no terminal** (precisa apenas de `ANTHROPIC_API_KEY`):

```bash
uv run python -m scripts.chat_local                       # usa prompts/clinica.prompt
uv run python -m scripts.chat_local prompts/atendimento.prompt --nome "Ana Souza"
```

**2. Subir o servidor:**

```bash
uv run uvicorn app.main:app --reload --port 8000
```

**3. Expor uma URL pública** (por exemplo com `ngrok http 8000`) e apontar o webhook da instância para ela:

```bash
uv run python -m scripts.configure_webhook https://SUA-URL-PUBLICA/webhook
```

O script assina o evento `messages` com `excludeMessages: ["wasSentByApi", "fromMeYes"]`.

**4. Testes:**

```bash
uv run pytest
```

## Deploy no Easypanel

1. Crie um serviço **App** com origem **GitHub** apontando para este repositório, branch `main`. Em **Build**, escolha **Dockerfile**.
2. Em **Environment**, cadastre as variáveis da tabela abaixo. O `.env` não vai para a imagem.
3. Em **Domains**, aponte o domínio para a porta **8000**.
4. Desligue o **Auto Deploy**. Quem dispara o deploy é a GitHub Action, depois que os testes passam.
5. Copie a **Deployment Trigger URL** da aba **Deployments** e salve como secret do repositório:

   ```bash
   gh secret set EASYPANEL_DEPLOY_URL --repo marcelohfms/projeto-final-eng-ia-curso
   ```

6. O webhook da UAZAPI deve apontar para `https://SEU-DOMINIO/webhook`.

Rode com uma réplica só: o debounce, a deduplicação e o histórico ficam na memória do processo.

## Observabilidade (Langfuse)

Com `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` e `LANGFUSE_BASE_URL` definidas, cada turno vira um trace no Langfuse self-hosted. Sem elas, nada muda e nenhum dado sai do app. O código fica em [app/observability.py](app/observability.py). O SDK é o `langfuse` 5.x, que exige **servidor Langfuse 4.59 ou mais novo**. Para subir o servidor no Easypanel, use o compose de [infra/langfuse/](infra/langfuse/) (ver abaixo).

- **Conversa = sessão.** `session_id` e `user_id` são o `chat_id`. Em **Sessions**, a conversa aparece turno a turno.
- **Trace `turno`.** A entrada é o texto do paciente (já agrupado pelo debounce) e a saída é a resposta enviada. Dentro dele ficam:
  - os nós do grafo (`load_context`, `rotear_especialidade`, `buscar_documentos`, `agent`, `tools`, `send_reply`), pelo `CallbackHandler` do LangChain;
  - cada chamada ao Claude (resposta, roteador e reranking), com prompt, tokens, cache e custo;
  - as tools de agenda, com argumentos e resultado;
  - dentro de `buscar_documentos`, o span `busca_hibrida`, criado com `@observe`. Ele tem filhos: `embedding`, `sql_busca_semantica`, `sql_lexemas`, `sql_termos_frequentes` (só na primeira busca do processo), `sql_busca_palavras_chave`, `rrf` e `sql_carregar_trechos`. Cada span de SQL guarda o texto da consulta e os parâmetros (o vetor do embedding aparece só como `<vetor de N dimensões>`).
- **Tags de problema.** Servem para filtrar as conversas que deram errado. Turnos com tag ficam com nível `WARNING`, ou `ERROR` no caso de `erro`.

| Tag | Quando |
|---|---|
| `erro` | O grafo quebrou e o paciente recebeu a mensagem de erro |
| `erro_tool` | Uma tool falhou (ex.: API do Google fora) e o erro voltou ao modelo |
| `recusa` | O Claude recusou responder (`stop_reason = refusal`) |
| `max_tokens` | A resposta foi cortada |
| `sem_resposta` | O turno terminou sem resposta para o paciente |
| `falha_rag` | O roteamento ou a busca falhou ou estourou o tempo, e o turno seguiu sem RAG |
| `falha_rerank` | O reranking falhou e valeu a ordem do RRF |
| `falha_banco` | Não foi possível carregar o cadastro do contato |
| `turno_anterior_interrompido` | O turno anterior morreu no meio do loop de tools e foi convertido em registro |

**Custo.** O Langfuse calcula o custo pelos tokens que o `ChatAnthropic` informa e pela tabela de preços da versão instalada. Se um modelo aparecer sem custo, cadastre o preço em **Project Settings > Models**. O embedding é enviado sem contagem de tokens (o `OpenAIEmbeddings` não informa), então fica sem custo: a `text-embedding-3-small` custa centavos por milhão de tokens.

**Dados sensíveis.** Os traces levam o conteúdo das conversas: nomes, telefone (`chat_id`), e-mail, convênio e queixas de saúde. Por isso o Langfuse deve ser self-hosted, com o cadastro público desligado (`AUTH_DISABLE_SIGNUP=true` no `langfuse-web`).

**Servidor no Easypanel (Compose).** [infra/langfuse/docker-compose.yml](infra/langfuse/docker-compose.yml) é o compose oficial do Langfuse v4, adaptado para um serviço **Compose** do Easypanel. Ele sobe tudo num serviço só: web, worker, Postgres, ClickHouse, Redis e MinIO. Só o `langfuse-web` fica público, e o resto só é acessível pela rede interna. A VPS precisa de pelo menos 4 vCPU e 16 GiB de RAM.

1. Gere as variáveis com senhas aleatórias: `infra/langfuse/gerar-env.sh https://langfuse.seu-dominio.com`. Gere só uma vez: o Postgres grava a senha no volume no primeiro deploy, e trocar o `POSTGRES_PASSWORD` depois dá `password authentication failed`. Se isso acontecer, rode `ALTER USER postgres WITH PASSWORD '...'` com `psql` dentro do container `langfuse-postgres`.
2. No Easypanel, crie um serviço **Compose**. Use como origem este repositório com build path `/infra/langfuse`, ou cole o arquivo inline.
3. Em **Environment**, cole a saída do passo 1 e ligue **Create .env file**.
4. Em **Domains**, crie o domínio com destino **Personalizado** e a URL `http://<projeto>_<serviço>-langfuse-web-1:3000`, que é o nome do container (ex.: `http://rabbitmq_langfuse-langfuse-web-1:3000`). Com o destino "Serviço", o Easypanel aponta para `<projeto>_<serviço>_langfuse-web`, um nome que não existe na rede, e o domínio responde "Service is not reachable". O compose já coloca o `langfuse-web` na rede `easypanel`. Faça o deploy: a primeira subida roda as migrações e leva alguns minutos.
5. Abra o domínio, crie o seu usuário em **Sign up**, crie organização e projeto e gere as chaves em **Settings > API Keys**.
6. Mude `AUTH_DISABLE_SIGNUP=true` e faça o redeploy.
7. No serviço do bot, cadastre `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` e `LANGFUSE_BASE_URL` (o domínio do passo 4).

O MinIO não é exposto. Traces de texto funcionam, mas upload de mídia nos traces e exportação em lote para S3 não.

**Local.** O `scripts.chat_local` também manda traces quando as variáveis estão no `.env`. Use `LANGFUSE_TRACING_ENVIRONMENT=local` para separar esses traces dos de produção. Os testes nunca mandam traces: o `tests/conftest.py` força `LANGFUSE_TRACING_ENABLED=false`.

## Prompts (Dotprompt)

```
---
model: anthropic/claude-haiku-5-5
config:
  effort: low            # low | medium | high | xhigh | max
  maxOutputTokens: 16000
input:
  schema:
    today: string, data de hoje por extenso
    contact_name?: string, nome do contato no WhatsApp
---
{{role "system"}}
Você é a Lia, assistente virtual da Clínica Aurora...
Hoje é {{today}}.
{{#if contact_name}}O nome do contato é {{contact_name}}.{{/if}}
```

- Só são aceitos modelos `anthropic/...`. Os testes validam todos os arquivos de `prompts/`.
- O template pode ter mensagens `{{role "user"}}` e `{{role "model"}}` como exemplos (few-shot). Elas são enviadas antes do histórico.
- Para trocar de prompt, defina `PROMPT_FILE`.

A **Clínica Aurora** é fictícia. Nomes, endereço, valores, convênios e regras foram inventados para o projeto. Os números de emergência citados no prompt, SAMU (192) e CVV (188), são os reais do Brasil.

## Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `ANTHROPIC_API_KEY` | (obrigatória) | Chave da API da Anthropic |
| `UAZAPI_BASE_URL` | (obrigatória) | Server URL do seu servidor UAZAPI |
| `UAZAPI_TOKEN` | (obrigatória) | Token da instância |
| `HISTORY_LIMIT` | `20` | Quantas mensagens do histórico vão para o modelo |
| `REPLY_TO_GROUPS` | `false` | Se o bot responde em grupos |
| `DEBOUNCE_SECONDS` | `1` | Espera após a última mensagem antes de responder |
| `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` | (vazio) | Cliente OAuth do Google. Sem eles, as tools ficam desligadas |
| `OAUTH_ADMIN_TOKEN` | (vazio) | Chave da página `/oauth/google/start`. Sem ela, a página não existe |
| `GOOGLE_TOKEN_FILE` | (vazio) | Arquivo, em volume persistente, onde o refresh token é salvo |
| `GOOGLE_OAUTH_REDIRECT_URI` | derivado da requisição | URI de callback cadastrado no Google |
| `GOOGLE_REFRESH_TOKEN` | (vazio) | Alternativa ao arquivo: refresh token fixo |
| `GOOGLE_CALENDAR_ID` | `primary` | Agenda onde os eventos são criados |
| `CALENDAR_EVENT_LOCATION` | (vazio) | Campo "local" dos eventos |
| `DATABASE_URL` | (vazio) | Connection string do Session pooler do Supabase (porta 5432). Sem ela, o bot roda sem banco |
| `OPENAI_API_KEY` | (vazio) | Embeddings do RAG (`text-embedding-3-small`). Sem ela, o RAG fica desligado |
| `PROMPT_FILE` | `prompts/clinica.prompt` | Arquivo `.prompt` usado (define modelo, effort e instruções) |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | (vazio) | Chaves do projeto no Langfuse. Sem elas, o bot roda sem traces |
| `LANGFUSE_BASE_URL` | (vazio) | Raiz do Langfuse self-hosted (ex.: `https://langfuse.seu-dominio`), sem `/api` |
| `LANGFUSE_TRACING_ENVIRONMENT` | (vazio) | Ambiente dos traces (ex.: `producao`, `local`) |

## Limitações atuais

- Sem `DATABASE_URL`, o histórico fica em memória (`InMemorySaver`) e se perde quando o servidor reinicia.
- A deduplicação e os locks também ficam em memória, o que pressupõe um único processo.
- Uma única agenda para todas as especialidades.
- O bot só entende texto. Áudio, imagem e documentos sem legenda são ignorados.
