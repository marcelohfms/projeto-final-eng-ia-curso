"""Passos do RAG que usam o Claude: roteamento por especialidade e reranking dos candidatos.

Usam um modelo auxiliar sem thinking (saída estruturada por tool forçada não combina com thinking)
e com poucos tokens: são chamadas curtas, antes da resposta ao paciente.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.observability import mark
from app.rag.retriever import Chunk
from app.rag.specialties import ESPECIALIDADES

logger = logging.getLogger(__name__)

ROUTER_HISTORY = 6  # mensagens recentes que o roteador enxerga (para perguntas de seguimento)

_PROFISSIONAIS = (
    "clinica_geral: Dra. Helena Prado; cardiologia: Dr. Rafael Moura; dermatologia: Dra. Camila Torres; "
    "ginecologia: Dra. Beatriz Lins; ortopedia: Dr. André Siqueira; pediatria: Dr. Lucas Ferraz; "
    "nutricao: Marina Couto; psicologia: Paulo Reis"
)

_ROUTER_SYSTEM = (
    "Você classifica mensagens de pacientes de uma clínica para buscar documentos da especialidade certa. "
    "Decida a qual especialidade se refere a ÚLTIMA mensagem do paciente. "
    "Use as mensagens anteriores só para entender a que a última se refere (ex.: 'e quanto custa?').\n"
    "- Se a mensagem cita uma especialidade, um profissional ou um exame/procedimento típico de uma especialidade, "
    "escolha essa especialidade, mesmo que a pergunta seja sobre valores, convênio, retorno, horários, "
    "atestado, receita, documentos ou como funciona a consulta: cada especialidade tem documentos sobre isso.\n"
    "- Responda 'nenhuma' só quando nada na mensagem (nem no assunto que ela retoma) aponta para uma "
    "especialidade: saudações, agradecimentos, endereço ou estacionamento sem citar especialidade, "
    "escolha de horário, envio de dados pessoais.\n"
    "- Se a mensagem cita duas especialidades, escolha a que a pergunta quer saber.\n"
    "Quando houver especialidade, reescreva também a última mensagem como uma pergunta autossuficiente, "
    "trazendo das mensagens anteriores o assunto a que ela se refere (ex.: 'e quanto custa?' depois de falar "
    "de biópsia vira 'Quanto custa a biópsia de pele na dermatologia?').\n"
    "Especialidades: " + ", ".join(f"{slug} ({nome})" for slug, nome in ESPECIALIDADES.items()) + ".\n"
    "Profissionais: " + _PROFISSIONAIS + "."
)

_RERANK_SYSTEM = (
    "Você ordena trechos de uma base de conhecimento por utilidade para responder a pergunta do "
    "paciente. Coloque primeiro os trechos que respondem diretamente; trechos irrelevantes por último."
)


class _Route(BaseModel):
    especialidade: Literal[(*ESPECIALIDADES, "nenhuma")] = Field(  # type: ignore[valid-type]
        description="Slug da especialidade da última mensagem, ou 'nenhuma'."
    )
    consulta: str = Field(
        default="", description="A última mensagem reescrita como pergunta autossuficiente (vazio se 'nenhuma')."
    )


@dataclass(frozen=True)
class Rota:
    especialidade: str | None
    consulta: str  # pergunta autossuficiente para a busca (cai na última mensagem se vier vazia)


class _Ranking(BaseModel):
    ordem: list[int] = Field(description="Números dos trechos, do mais útil para o menos útil.")


def _transcript(messages: Sequence[AnyMessage]) -> str:
    # Filtra antes de cortar: mensagens de tool e pedidos de tool sem texto não ocupam a janela.
    useful = [m for m in messages if m.type in ("human", "ai") and m.text.strip()][-ROUTER_HISTORY:]
    lines = [f"{'Paciente' if m.type == 'human' else 'Assistente'}: {m.text.strip()}" for m in useful]
    return "\n".join(lines)


def _last_human(messages: Sequence[AnyMessage]) -> str:
    return next((m.text.strip() for m in reversed(messages) if m.type == "human" and m.text.strip()), "")


class SpecialtyRouter:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model.with_structured_output(_Route)

    async def route(self, messages: Sequence[AnyMessage]) -> Rota:
        transcript, last = _transcript(messages), _last_human(messages)
        if not transcript:
            return Rota(None, last)
        result = await self._model.ainvoke([SystemMessage(_ROUTER_SYSTEM), HumanMessage(transcript)])
        if result.especialidade == "nenhuma":
            return Rota(None, last)
        return Rota(result.especialidade, result.consulta.strip() or last)


class LLMReranker:
    def __init__(self, model: BaseChatModel, *, top_n: int = 4) -> None:
        self._model = model.with_structured_output(_Ranking)
        self._top_n = top_n

    async def rerank(self, query: str, chunks: Sequence[Chunk]) -> list[Chunk]:
        """Os `top_n` trechos mais úteis. Se o modelo falhar ou devolver lixo, mantém a ordem do RRF."""
        if len(chunks) <= self._top_n:
            return list(chunks)  # nada a cortar: a ordem do RRF basta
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
            mark("falha_rerank")
            order = []
        seen: list[int] = []
        for n in order:
            if 1 <= n <= len(chunks) and n not in seen:
                seen.append(n)
        seen += [n for n in range(1, len(chunks) + 1) if n not in seen]
        return [chunks[n - 1] for n in seen[: self._top_n]]
