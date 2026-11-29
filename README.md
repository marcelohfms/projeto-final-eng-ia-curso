# Chatbot de atendimento no WhatsApp: UAZAPI + LangGraph + Claude Haiku 5.5

Este bot recebe mensagens do WhatsApp pelo webhook da [UAZAPI](https://docs.uazapi.com/). Cada mensagem passa por um grafo LangGraph, que chama o Claude Haiku 5.5 pela API da Anthropic e envia a resposta de volta pela UAZAPI.

## Fluxo

```
WhatsApp ──► UAZAPI ──POST /webhook──► FastAPI
                                          │ responde 200 na hora
                                          ▼ (tarefa em background)
                     Bot: deduplica, debounce (agrupa rajadas), "digitando…"
                                          ▼
                     LangGraph: START → generate_reply → send_reply → END
                                          │                 │
                              Claude Haiku 5.5      UAZAPI POST /send/text
```

- O estado do grafo é um `MessagesState`. O histórico de cada conversa fica no checkpointer do LangGraph, com `thread_id = chatid`, e é podado com `RemoveMessage` para guardar só as últimas `HISTORY_LIMIT` mensagens.
- O Claude é chamado pelo `ChatAnthropic` (`langchain-anthropic`). O histórico guarda só o texto das respostas, sem os blocos de thinking: no Haiku 5.5, reenviar thinking depois de editar mensagens antigas retorna erro, e a janela deslizante edita o histórico.
- Não respondemos a mensagens `fromMe`, `wasSentByApi`, grupos (desligados por padrão), status, canais e mensagens sem texto. Isso evita que o bot responda a si mesmo.
- O webhook só aceita payloads que trazem o `token` da nossa instância.
- **Debounce:** quando o contato manda várias mensagens seguidas, o bot espera `DEBOUNCE_SECONDS` sem mensagem nova e responde uma vez só, juntando os textos em um único turno. Mensagens que chegam enquanto o Claude ainda está respondendo entram no ciclo seguinte.

## Estrutura

| Arquivo | Função |
|---|---|
| `app/main.py` | FastAPI: `POST /webhook` e `GET /health` |
| `app/webhook.py` | Lê o payload do evento `messages` e aplica os filtros |
| `app/bot.py` | Deduplicação, debounce, lock por conversa, presença "digitando" e mensagem de erro |
| `app/graph.py` | Grafo LangGraph (estado, nós e arestas) |
| `app/llm.py` | Configuração do `ChatAnthropic` e normalização da resposta (texto, recusa) |
| `app/uazapi.py` | Cliente da UAZAPI (`/send/text`, `/message/presence`, `/webhook`) |
| `app/config.py` | Variáveis de ambiente e prompt de sistema padrão |
| `scripts/chat_local.py` | Conversa com o bot no terminal, sem WhatsApp |
| `scripts/configure_webhook.py` | Configura o webhook da instância na UAZAPI |
| `Dockerfile` | Imagem de produção (uv, Python 3.13, usuário sem root) |
| `.github/workflows/deploy.yml` | Roda os testes e dispara o deploy no Easypanel a cada push na `main` |

## Como rodar

Requer [uv](https://docs.astral.sh/uv/) e Python 3.13+.

```bash
uv sync
cp .env.example .env   # preencha ANTHROPIC_API_KEY, UAZAPI_BASE_URL e UAZAPI_TOKEN
```

**1. Testar só o modelo, no terminal** (precisa apenas de `ANTHROPIC_API_KEY`):

```bash
uv run python -m scripts.chat_local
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

## Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `ANTHROPIC_API_KEY` | (obrigatória) | Chave da API da Anthropic |
| `ANTHROPIC_MODEL` | `claude-haiku-5-5` | Modelo usado |
| `ANTHROPIC_EFFORT` | `low` | Nível de esforço (`low`…`max`) |
| `UAZAPI_BASE_URL` | (obrigatória) | Server URL do seu servidor UAZAPI |
| `UAZAPI_TOKEN` | (obrigatória) | Token da instância |
| `HISTORY_LIMIT` | `20` | Quantas mensagens do histórico vão para o modelo |
| `REPLY_TO_GROUPS` | `false` | Se o bot responde em grupos |
| `DEBOUNCE_SECONDS` | `1` | Espera após a última mensagem antes de responder |
| `SYSTEM_PROMPT` | prompt em `app/config.py` | Instruções do atendente |

## Limitações atuais

- O histórico fica em memória (`InMemorySaver`) e se perde quando o servidor reinicia.
- A deduplicação e os locks também ficam em memória, o que pressupõe um único processo.
- O bot só entende texto. Áudio, imagem e documentos sem legenda são ignorados.
