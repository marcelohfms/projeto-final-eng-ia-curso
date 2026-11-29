"""Observabilidade com Langfuse: um trace por turno, agrupado por conversa, com marcas de problema.

Cada turno do WhatsApp vira um trace "turno" no Langfuse:
- session_id = user_id = chat_id: a conversa inteira aparece em Sessions, turno a turno;
- o grafo LangGraph entra pelo CallbackHandler: nós, chamadas ao Claude (tokens e custo), tools;
- o retriever entra pelo `observe` daqui: embedding e cada consulta SQL, com o SQL e os parâmetros;
- problemas viram tags do trace (`mark`), para filtrar as conversas que deram errado.

Sem LANGFUSE_PUBLIC_KEY e LANGFUSE_SECRET_KEY (ou com LANGFUSE_TRACING_ENABLED=false), tudo aqui
vira no-op: o app roda igual e nenhum cliente do Langfuse é criado. O endereço do servidor vem de
LANGFUSE_BASE_URL (o SDK lê direto do ambiente).
"""

import functools
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Tags de problema do turno em andamento. A lista é compartilhada com as tasks do LangGraph
# (que copiam o contexto), então uma marca feita dentro de um nó chega até o fim do turno.
_turn_marks: ContextVar[list[str] | None] = ContextVar("langfuse_turn_marks", default=None)

ERROR_TAG = "erro"


def enabled() -> bool:
    if os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() == "false":
        return False
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


def mark(tag: str) -> None:
    """Marca o turno atual com um problema (vira tag do trace). Fora de um turno, não faz nada."""
    marks = _turn_marks.get()
    if marks is not None and tag not in marks:
        marks.append(tag)


@dataclass
class Turn:
    """O turno em andamento: callbacks para o grafo e a resposta enviada (saída do trace)."""

    callbacks: list = field(default_factory=list)
    output: str | None = None
    marks: list[str] = field(default_factory=list)


@contextmanager
def trace_turn(chat_id: str, text: str, *, contact_name: str = "") -> Iterator[Turn]:
    """Abre o trace de um turno. Ao sair, grava a saída, as tags de problema e o nível."""
    marks: list[str] = []
    token = _turn_marks.set(marks)
    try:
        if not enabled():
            yield Turn(marks=marks)
            return

        from langfuse import get_client, propagate_attributes
        from langfuse.langchain import CallbackHandler

        client = get_client()
        with (
            client.start_as_current_observation(as_type="span", name="turno", input=text) as span,
            propagate_attributes(
                session_id=chat_id,
                user_id=chat_id,
                trace_name="turno",
                metadata={"contact_name": contact_name} if contact_name else None,
            ),
        ):
            turn = Turn(callbacks=[_inline_handler(CallbackHandler)], marks=marks)
            try:
                yield turn
            except BaseException:
                mark(ERROR_TAG)
                raise
            finally:
                _finish(span, turn, propagate_attributes)
    finally:
        _turn_marks.reset(token)


def _inline_handler(handler_class):
    """CallbackHandler que roda na mesma coroutine do nó, e não numa thread à parte.

    O LangChain executa handlers síncronos numa thread com cópia do contexto; assim, o span que o
    handler abre para cada nó não vira o span atual dentro do nó, e os spans do `observe` (SQL do
    retriever) ficariam pendurados na raiz do trace em vez de dentro de `buscar_documentos`.
    """

    class InlineCallbackHandler(handler_class):
        run_inline = True

    return InlineCallbackHandler()


def _finish(span, turn: Turn, propagate_attributes) -> None:
    try:
        if turn.marks:
            # propagate_attributes grava as tags no span atual. Ao fim do grafo, o atual pode ser o
            # último nó (o handler inline deixa o contexto dele para trás), então reativamos a raiz.
            from opentelemetry import trace as otel_trace

            with otel_trace.use_span(span._otel_span, end_on_exit=False), propagate_attributes(tags=list(turn.marks)):
                pass
        level = "ERROR" if ERROR_TAG in turn.marks else "WARNING" if turn.marks else None
        span.update(
            output=turn.output,
            **({"level": level, "status_message": ", ".join(turn.marks)} if level else {}),
        )
    except Exception:
        logger.warning("Falha ao finalizar o trace do turno no Langfuse", exc_info=True)


def observe(**kwargs: Any) -> Callable:
    """O `@observe` do Langfuse, ligado só quando o Langfuse está configurado.

    Sem configuração, chama a função original direto (o `observe` do SDK criaria um cliente
    desligado e registraria um aviso a cada chamada).
    """

    def decorator(func: Callable) -> Callable:
        from langfuse import observe as langfuse_observe

        observed = langfuse_observe(**kwargs)(func)

        @functools.wraps(func)
        async def wrapper(*args: Any, **kw: Any) -> Any:
            if enabled():
                return await observed(*args, **kw)
            return await func(*args, **kw)

        return wrapper

    return decorator


def record_sql(sql: str, params: dict[str, Any]) -> None:
    """Grava o SQL e os parâmetros como entrada do span atual (criado por `observe`)."""
    if not enabled():
        return
    from langfuse import get_client

    get_client().update_current_span(input={"sql": " ".join(sql.split()), "params": params})


def record_embedding(model: str, text: str) -> None:
    """Modelo e texto da observação de embedding atual: o Langfuse estima tokens e custo pelo modelo."""
    if not enabled():
        return
    from langfuse import get_client

    get_client().update_current_generation(model=model or None, input=text)


def flush() -> None:
    """Envia o que ficou no buffer (no desligamento do app ou ao fim de um script)."""
    if not enabled():
        return
    from langfuse import get_client

    try:
        get_client().flush()
    except Exception:
        logger.warning("Falha ao enviar os traces pendentes ao Langfuse", exc_info=True)
