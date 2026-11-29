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


class TerminalSender:
    async def send_text(self, number: str, text: str) -> None:
        print(f"\nbot: {text}\n")


async def main() -> None:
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
    tools = build_scheduling_tools(calendar, event_location=settings.calendar_event_location) if connected else []
    print(f"Tools de agendamento: {'ativas' if tools else 'desligadas (agenda Google não conectada)'}")
    graph = build_graph(
        model,
        TerminalSender(),
        prompt=prompt,
        tools=tools,
        history_limit=int(os.getenv("HISTORY_LIMIT", "20")),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": args.chat_id}, "recursion_limit": 20}

    print("Digite sua mensagem (Ctrl+C para sair).")
    while True:
        try:
            text = input("você: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text:
            await graph.ainvoke(
                {"chat_id": args.chat_id, "contact_name": args.nome, "messages": [HumanMessage(content=text)], "reply": ""},
                config,
            )


if __name__ == "__main__":
    load_dotenv(".env")
    asyncio.run(main())
