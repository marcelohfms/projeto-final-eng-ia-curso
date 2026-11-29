"""Gera docs/grafo.png com o grafo completo (RAG + tools), sem chamar modelo nem banco.

Uso: uv run python -m scripts.draw_graph
O desenho usa o serviço mermaid.ink (só a estrutura dos nós é enviada).
"""

from pathlib import Path

from app.agent.graph import build_graph
from app.agent.prompts import DEFAULT_PROMPT_FILE, PromptFile
from app.agent.tools.scheduling import build_scheduling_tools
from app.rag.knowledge import KnowledgeBase

OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "grafo.png"


class _Placeholder:
    """Só para montar o grafo: nada aqui é chamado ao desenhar."""

    def bind_tools(self, tools):
        return self


def main() -> None:
    graph = build_graph(
        _Placeholder(),
        _Placeholder(),
        prompt=PromptFile.load(DEFAULT_PROMPT_FILE),
        tools=build_scheduling_tools(_Placeholder(), clinic=_Placeholder()),
        knowledge=KnowledgeBase(_Placeholder(), _Placeholder(), _Placeholder()),
    )
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(graph.get_graph().draw_mermaid_png())
    print(f"Grafo salvo em {OUTPUT}")
    print(graph.get_graph().draw_mermaid())


if __name__ == "__main__":
    main()
