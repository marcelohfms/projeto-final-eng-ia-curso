"""Modelo de chat (Claude via langchain-anthropic) e normalização da resposta."""

import logging

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage

from app.observability import mark

logger = logging.getLogger(__name__)

REFUSAL_FALLBACK = (
    "Desculpe, não consigo ajudar com esse pedido por aqui. "
    "Se quiser, posso encaminhar você para um atendente humano."
)


def build_chat_model(*, model: str, effort: str | None = None, max_tokens: int = 16000) -> ChatAnthropic:
    """Cria o ChatAnthropic. Os valores vêm do cabeçalho do arquivo .prompt."""
    # Sem api_key explícita: lê ANTHROPIC_API_KEY do ambiente.
    return ChatAnthropic(
        model=model,
        max_tokens=max_tokens,
        # Thinking adaptativo explícito: sem isso, definir `effort` liga o modo "summarized",
        # que gera um resumo do raciocínio que não usamos.
        thinking={"type": "adaptive"},
        effort=effort,
        # Cache automático do prefixo (system + histórico): barateia conversas longas.
        model_kwargs={"cache_control": {"type": "ephemeral"}},
    )


def build_helper_model(*, model: str, max_tokens: int = 1024, timeout: float = 15.0) -> ChatAnthropic:
    """Modelo auxiliar para passos curtos com saída estruturada (roteamento, reranking): sem thinking.

    Timeout curto e um só retry: é um passo opcional antes da resposta; se travar, o turno segue sem ele.
    """
    return ChatAnthropic(model=model, max_tokens=max_tokens, timeout=timeout, max_retries=1)


def to_reply_message(response: AIMessage) -> AIMessage:
    """Converte a resposta do modelo na mensagem que vai para o histórico e para o WhatsApp.

    Guarda só o texto. Os blocos de thinking ficam de fora de propósito: no Haiku 5.5,
    reenviar um bloco de thinking depois que mensagens anteriores mudaram retorna 400,
    e o histórico aqui é uma janela deslizante (mensagens antigas são removidas).
    """
    stop_reason = response.response_metadata.get("stop_reason")
    if stop_reason == "refusal":
        logger.warning("Claude recusou a mensagem (stop_details=%s)", response.response_metadata.get("stop_details"))
        mark("recusa")
        return AIMessage(content=REFUSAL_FALLBACK)
    if stop_reason == "max_tokens":
        logger.warning("Resposta cortada por max_tokens")
        mark("max_tokens")
    return AIMessage(content=response.text.strip())
