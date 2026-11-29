"""Conversa com o bot no terminal, usando o mesmo grafo e o Claude de verdade, sem WhatsApp.

Uso: uv run python -m scripts.chat_local   (precisa só de ANTHROPIC_API_KEY)
"""

import asyncio
import os

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.config import DEFAULT_SYSTEM_PROMPT
from app.graph import build_graph
from app.llm import build_chat_model


class TerminalSender:
    async def send_text(self, number: str, text: str) -> None:
        print(f"\nbot: {text}\n")


async def main() -> None:
    model = build_chat_model(
        model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"),
        effort=os.getenv("ANTHROPIC_EFFORT", "low"),
    )
    graph = build_graph(
        model,
        TerminalSender(),
        system_prompt=os.getenv("SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT,
        history_limit=int(os.getenv("HISTORY_LIMIT", "20")),
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "terminal"}}

    print("Digite sua mensagem (Ctrl+C para sair).")
    while True:
        try:
            text = input("você: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text:
            await graph.ainvoke({"chat_id": "terminal", "messages": [HumanMessage(content=text)], "reply": ""}, config)


if __name__ == "__main__":
    load_dotenv(".env")
    asyncio.run(main())
