"""Chamada ao Claude (Anthropic SDK) para gerar a resposta do atendimento."""

import logging

import anthropic
from anthropic.types import MessageParam

logger = logging.getLogger(__name__)

REFUSAL_FALLBACK = (
    "Desculpe, não consigo ajudar com esse pedido por aqui. "
    "Se quiser, posso encaminhar você para um atendente humano."
)


class ClaudeChat:
    def __init__(
        self,
        *,
        model: str,
        system_prompt: str,
        effort: str = "low",
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        # Sem api_key explícita: o SDK lê ANTHROPIC_API_KEY (ou outro credencial configurado) do ambiente.
        self._client = client or anthropic.AsyncAnthropic()
        self._model = model
        self._system_prompt = system_prompt
        self._effort = effort

    async def reply(self, messages: list[MessageParam]) -> str:
        response = await self._client.messages.create(
            model=self._model,
            max_tokens=16000,
            system=self._system_prompt,
            output_config={"effort": self._effort},
            # Cache automático do prefixo (system + histórico): barateia conversas longas.
            cache_control={"type": "ephemeral"},
            messages=messages,
        )

        if response.stop_reason == "refusal":
            logger.warning("Claude recusou a mensagem (stop_details=%s)", response.stop_details)
            return REFUSAL_FALLBACK

        if response.stop_reason == "max_tokens":
            logger.warning("Resposta cortada por max_tokens")

        # A resposta pode trazer blocos de thinking antes do texto; enviamos só o texto.
        return "".join(block.text for block in response.content if block.type == "text").strip()
