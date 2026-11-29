"""Passos do RAG que usam o Claude: roteamento por especialidade e reranking dos candidatos.

Usam um modelo auxiliar sem thinking (saída estruturada por tool forçada não combina com thinking)
e com poucos tokens: são chamadas curtas, antes da resposta ao paciente.
"""

import logging
from collections.abc import Sequence
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.rag.retriever import Chunk
from app.rag.specialties import ESPECIALIDADES

logger = logging.getLogger(__name__)

ROUTER_HISTORY = 6  # mensagens recentes que o roteador enxerga (para perguntas de seguimento)

_ROUTER_SYSTEM = (
    "Você classifica mensagens de pacientes de uma clínica. Decida se a ÚLTIMA mensagem do paciente "
    "é uma pergunta ou pedido sobre uma especialidade específica (o que ela atende, profissional, "
    "consulta, exames, procedimentos, preparo, valores, convênio, retorno, teleconsulta, dúvidas comuns). "
    "Use as mensagens anteriores só para entender a que a última se refere (ex.: 'e quanto custa?'). "
    "Responda 'nenhuma' para assuntos gerais da clínica (endereço, horário, estacionamento), "
    "saudações, agradecimentos, escolha de horário ou dados pessoais sem relação com uma especialidade.\n"
    "Especialidades: " + ", ".join(f"{slug} ({nome})" for slug, nome in ESPECIALIDADES.items())
)

_RERANK_SYSTEM = (
    "Você ordena trechos de uma base de conhecimento por utilidade para responder a pergunta do "
    "paciente. Coloque primeiro os trechos que respondem diretamente; trechos irrelevantes por último."
)


class _Route(BaseModel):
    especialidade: Literal[
        "clinica_geral", "cardiologia", "dermatologia", "ginecologia", "ortopedia", "pediatria", "nutricao",
        "psicologia", "nenhuma",
    ] = Field(description="Slug da especialidade da última mensagem, ou 'nenhuma'.")


class _Ranking(BaseModel):
    ordem: list[int] = Field(description="Números dos trechos, do mais útil para o menos útil.")


def _transcript(messages: Sequence[AnyMessage]) -> str:
    lines = []
    for m in messages[-ROUTER_HISTORY:]:
        if m.type not in ("human", "ai") or not m.text.strip():
            continue
        who = "Paciente" if m.type == "human" else "Assistente"
        lines.append(f"{who}: {m.text.strip()}")
    return "\n".join(lines)


class SpecialtyRouter:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model.with_structured_output(_Route)

    async def route(self, messages: Sequence[AnyMessage]) -> str | None:
        transcript = _transcript(messages)
        if not transcript:
            return None
        result = await self._model.ainvoke([SystemMessage(_ROUTER_SYSTEM), HumanMessage(transcript)])
        return None if result.especialidade == "nenhuma" else result.especialidade


class LLMReranker:
    def __init__(self, model: BaseChatModel, *, top_n: int = 4) -> None:
        self._model = model.with_structured_output(_Ranking)
        self._top_n = top_n

    async def rerank(self, query: str, chunks: Sequence[Chunk]) -> list[Chunk]:
        """Os `top_n` trechos mais úteis. Se o modelo falhar ou devolver lixo, mantém a ordem do RRF."""
        if len(chunks) <= 1:
            return list(chunks)[: self._top_n]
        passages = "\n\n".join(
            f"[{i}] {c.titulo}{' — ' + c.secao if c.secao else ''}\n{c.content}" for i, c in enumerate(chunks, 1)
        )
        try:
            result = await self._model.ainvoke(
                [SystemMessage(_RERANK_SYSTEM), HumanMessage(f"Pergunta: {query}\n\nTrechos:\n\n{passages}")]
            )
            order = result.ordem
        except Exception:
            logger.exception("Reranking falhou; usando a ordem do RRF")
            order = []
        seen: list[int] = []
        for n in order:
            if 1 <= n <= len(chunks) and n not in seen:
                seen.append(n)
        seen += [n for n in range(1, len(chunks) + 1) if n not in seen]
        return [chunks[n - 1] for n in seen[: self._top_n]]
