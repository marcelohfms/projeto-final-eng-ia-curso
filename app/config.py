"""Configuração lida de variáveis de ambiente (arquivo .env em desenvolvimento)."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

DEFAULT_SYSTEM_PROMPT = """\
Você é o assistente virtual de atendimento de uma empresa, conversando com clientes pelo WhatsApp.

Como responder:
- Escreva em português do Brasil, com tom cordial e direto.
- Seja breve: mensagens de WhatsApp curtas, de 1 a 4 frases. Divida em parágrafos curtos se precisar de mais.
- Use apenas a formatação do WhatsApp quando ajudar (*negrito*, _itálico_, listas com "-"). Não use títulos Markdown, tabelas nem blocos de código.
- Se não souber uma informação sobre a empresa, diga que não tem essa informação e ofereça encaminhar para um atendente humano. Não invente preços, prazos ou políticas.
"""


@dataclass(frozen=True)
class Settings:
    uazapi_base_url: str
    uazapi_token: str
    anthropic_model: str
    anthropic_effort: str
    system_prompt: str
    history_limit: int
    reply_to_groups: bool
    debounce_seconds: float = 1.0


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "sim", "on"}


def get_settings() -> Settings:
    base_url = os.getenv("UAZAPI_BASE_URL", "").rstrip("/")
    token = os.getenv("UAZAPI_TOKEN", "")
    missing = [name for name, value in [("UAZAPI_BASE_URL", base_url), ("UAZAPI_TOKEN", token)] if not value]
    if missing:
        raise RuntimeError(f"Variáveis de ambiente obrigatórias ausentes: {', '.join(missing)}")

    return Settings(
        uazapi_base_url=base_url,
        uazapi_token=token,
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"),
        # Haiku 5.5 usa "medium" por padrão; para chat de atendimento "low" costuma bastar e responde mais rápido.
        anthropic_effort=os.getenv("ANTHROPIC_EFFORT", "low"),
        system_prompt=os.getenv("SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT,
        history_limit=int(os.getenv("HISTORY_LIMIT", "20")),
        reply_to_groups=_bool(os.getenv("REPLY_TO_GROUPS"), default=False),
        # Espera após a última mensagem do contato antes de responder, para agrupar rajadas.
        debounce_seconds=float(os.getenv("DEBOUNCE_SECONDS", "1")),
    )
