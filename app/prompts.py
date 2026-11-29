"""Carrega prompts no formato Dotprompt (arquivos .prompt) e renderiza as mensagens.

O cabeçalho YAML define o modelo e a configuração de geração:

    ---
    model: anthropic/claude-haiku-5-5
    config:
      effort: low
      maxOutputTokens: 16000
    ---
    {{role "system"}}
    Texto do prompt com variáveis Handlebars, ex.: Hoje é {{today}}.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotpromptz import DataArgument, Dotprompt, Role
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
DEFAULT_PROMPT_FILE = PROMPTS_DIR / "clinica.prompt"
DEFAULT_MAX_TOKENS = 16000
VALID_EFFORTS = {"low", "medium", "high", "xhigh", "max"}

_dotprompt = Dotprompt()

_ROLE_TO_MESSAGE = {
    Role.SYSTEM: SystemMessage,
    Role.USER: HumanMessage,
    Role.MODEL: AIMessage,
}

_WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
_MONTHS = [
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
]  # fmt: skip


def today_pt_br(now: datetime | None = None) -> str:
    """Ex.: 'domingo, 29 de novembro de 2026'. Sem depender de locale instalado no sistema."""
    now = now or datetime.now(ZoneInfo("America/Sao_Paulo"))
    return f"{_WEEKDAYS[now.weekday()]}, {now.day} de {_MONTHS[now.month - 1]} de {now.year}"


@dataclass(frozen=True)
class PromptFile:
    source: str
    name: str
    model: str
    effort: str | None
    max_tokens: int

    @classmethod
    def load(cls, path: str | Path) -> "PromptFile":
        path = Path(path)
        return cls.from_source(path.read_text(encoding="utf-8"), name=path.name)

    @classmethod
    def from_source(cls, source: str, *, name: str = "<inline>") -> "PromptFile":
        parsed = _dotprompt.parse(source, source_name=name)
        if not parsed.model:
            raise ValueError(f"{name}: o cabeçalho precisa definir 'model'")

        provider, _, model = parsed.model.rpartition("/")
        if provider not in ("", "anthropic"):
            raise ValueError(f"{name}: só modelos 'anthropic/...' são suportados (recebido '{parsed.model}')")

        config = parsed.config or {}
        effort = config.get("effort")
        if effort is not None and effort not in VALID_EFFORTS:
            raise ValueError(f"{name}: effort inválido '{effort}' (use {', '.join(sorted(VALID_EFFORTS))})")

        return cls(
            source=source,
            name=name,
            model=model,
            effort=effort,
            max_tokens=int(config.get("maxOutputTokens", DEFAULT_MAX_TOKENS)),
        )

    async def render(self, variables: dict) -> list[BaseMessage]:
        """Renderiza o template e converte as mensagens para o formato do LangChain."""
        rendered = await _dotprompt.render(self.source, DataArgument(input=variables))
        messages: list[BaseMessage] = []
        for message in rendered.messages:
            text = "".join(getattr(part, "text", "") or "" for part in message.content).strip()
            if not text:
                continue
            message_cls = _ROLE_TO_MESSAGE.get(message.role)
            if message_cls is None:
                raise ValueError(f"{self.name}: papel não suportado no template: {message.role}")
            messages.append(message_cls(content=text))
        return messages
