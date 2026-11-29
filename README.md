# Chatbot de atendimento no WhatsApp: UAZAPI + LangGraph + Claude Haiku 5.5

Este bot recebe mensagens do WhatsApp pelo webhook da [UAZAPI](https://docs.uazapi.com/). Cada mensagem passa por um grafo LangGraph, que chama o Claude Haiku 5.5 pela API da Anthropic e envia a resposta de volta pela UAZAPI.

## Fluxo

```
WhatsApp ──► UAZAPI ──POST /webhook──► FastAPI
                                          │ responde 200 na hora
                                          ▼ (tarefa em background)
                                  Bot: deduplica, lock por chat, "digitando…"
                                          ▼
                     LangGraph: START → generate_reply → send_reply → END
                                          │                 │
                              Claude Haiku 5.5      UAZAPI POST /send/text
```

- O histórico de cada conversa fica no checkpointer do LangGraph, com `thread_id = chatid`. O modelo recebe as últimas `HISTORY_LIMIT` mensagens.
- Não respondemos a mensagens `fromMe`, `wasSentByApi`, grupos (desligados por padrão), status, canais e mensagens sem texto. Isso evita que o bot responda a si mesmo.
- O webhook só aceita payloads que trazem o `token` da nossa instância.

## Estrutura

| Arquivo | Função |
|---|---|
| `app/main.py` | FastAPI: `POST /webhook` e `GET /health` |
| `app/webhook.py` | Lê o payload do evento `messages` e aplica os filtros |
| `app/bot.py` | Deduplicação, lock por conversa, presença "digitando" e mensagem de erro |
| `app/graph.py` | Grafo LangGraph (estado, nós e arestas) |
| `app/llm.py` | Chamada ao Claude com o SDK oficial `anthropic` |
| `app/uazapi.py` | Cliente da UAZAPI (`/send/text`, `/message/presence`, `/webhook`) |
| `app/config.py` | Variáveis de ambiente e prompt de sistema padrão |
| `scripts/chat_local.py` | Conversa com o bot no terminal, sem WhatsApp |
| `scripts/configure_webhook.py` | Configura o webhook da instância na UAZAPI |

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
| `SYSTEM_PROMPT` | prompt em `app/config.py` | Instruções do atendente |

## Limitações atuais

- O histórico fica em memória (`InMemorySaver`) e se perde quando o servidor reinicia.
- A deduplicação e os locks também ficam em memória, o que pressupõe um único processo.
- O bot só entende texto. Áudio, imagem e documentos sem legenda são ignorados.
