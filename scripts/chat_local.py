"""Conversa com o bot no terminal, usando o mesmo grafo e o Claude de verdade, sem WhatsApp.

Uso: uv run python -m scripts.chat_local [arquivo.prompt] [--nome "Nome do contato"]
(precisa só de ANTHROPIC_API_KEY; sem arquivo, usa PROMPT_FILE ou prompts/clinica.prompt)
"""

import argparse
import asyncio
import os

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.graph import build_graph
from app.agent.llm import build_chat_model
from app.agent.prompts import DEFAULT_PROMPT_FILE, PromptFile
from app.agent.tools.scheduling import build_scheduling_tools
from app.config import build_calendar, calendar_settings_from_env
from app.db.clinic import PostgresClinicRepository
from app.db.migrations import apply_migrations
from app.db.pool import build_checkpointer, open_pool
from app.observability import enabled as langfuse_enabled
from app.observability import flush as langfuse_flush
from app.observability import trace_turn
from app.rag.factory import build_knowledge_base


class TerminalSender:
    async def send_text(self, number: str, text: str) -> None:
        print(f"\nbot: {text}\n")


async def main() -> None:
    database_url = os.getenv("DATABASE_URL", "")
    if not database_url:
        await run_chat(None)
        return
    pool = await open_pool(database_url)
    try:
        await run_chat(pool)
    finally:
        await pool.close()


async def run_chat(pool) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("prompt_file", nargs="?", default=os.getenv("PROMPT_FILE") or str(DEFAULT_PROMPT_FILE))
    parser.add_argument("--nome", default="", help="nome do contato, como viria do WhatsApp")
    parser.add_argument("--chat-id", default="terminal@local", help="identificador do contato (dono dos agendamentos)")
    args = parser.parse_args()

    prompt = PromptFile.load(args.prompt_file)
    print(f"Prompt {prompt.name}: modelo={prompt.model} effort={prompt.effort}")
    model = build_chat_model(model=prompt.model, effort=prompt.effort, max_tokens=prompt.max_tokens)
    # Com GOOGLE_* no .env, as tools usam a agenda de verdade (cuidado: cria eventos reais).
    settings = calendar_settings_from_env()
    calendar = build_calendar(settings)
    connected = calendar is not None and calendar.connected
    checkpointer, clinic, prune = InMemorySaver(), None, None
    if pool is not None:
        await apply_migrations(pool)
        saver = await build_checkpointer(pool)
        checkpointer, clinic = saver, PostgresClinicRepository(pool)
        prune = lambda chat_id: saver.aprune([chat_id], strategy="keep_latest")  # noqa: E731
        print("Banco conectado: histórico e cadastro no Postgres")
    else:
        print("DATABASE_URL não configurado: histórico em memória e sem cadastro de pacientes")
    tools = (
        build_scheduling_tools(calendar, clinic=clinic, event_location=settings.calendar_event_location)
        if connected
        else []
    )
    print(f"Tools de agendamento: {'ativas' if tools else 'desligadas (agenda Google não conectada)'}")
    knowledge = None
    if pool is not None and os.getenv("OPENAI_API_KEY"):
        knowledge = build_knowledge_base(pool, openai_api_key=os.environ["OPENAI_API_KEY"], model=prompt.model)
    print(f"Base de conhecimento (RAG): {'ligada' if knowledge else 'desligada (precisa de DATABASE_URL e OPENAI_API_KEY)'}")
    graph = build_graph(
        model,
        TerminalSender(),
        prompt=prompt,
        tools=tools,
        history_limit=int(os.getenv("HISTORY_LIMIT", "20")),
        checkpointer=checkpointer,
        clinic=clinic,
        knowledge=knowledge,
    )
    print(f"Langfuse: {'ligado (cada turno vira um trace)' if langfuse_enabled() else 'desligado (precisa de LANGFUSE_*)'}")

    print("Digite sua mensagem (Ctrl+C para sair).")
    while True:
        try:
            text = input("você: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text:
            with trace_turn(args.chat_id, text, contact_name=args.nome) as turn:
                result = await graph.ainvoke(
                    {"chat_id": args.chat_id, "contact_name": args.nome, "messages": [HumanMessage(content=text)], "reply": ""},
                    {"configurable": {"thread_id": args.chat_id}, "recursion_limit": 25, "callbacks": turn.callbacks},
                )
                turn.output = result.get("reply") or None
            if prune:
                await prune(args.chat_id)
    langfuse_flush()


if __name__ == "__main__":
    load_dotenv(".env")
    asyncio.run(main())
