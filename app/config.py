"""Configuração lida de variáveis de ambiente (arquivo .env em desenvolvimento).

Modelo, effort e texto do prompt vêm do arquivo .prompt (formato Dotprompt) em PROMPT_FILE.
"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

from app.agent.prompts import DEFAULT_PROMPT_FILE
from app.integrations.google.calendar import GoogleCalendarClient
from app.integrations.google.oauth import TokenStore

load_dotenv()


@dataclass(frozen=True)
class Settings:
    uazapi_base_url: str
    uazapi_token: str
    prompt_file: str
    history_limit: int
    reply_to_groups: bool
    debounce_seconds: float = 1.0
    # Postgres (Supabase, pooler em session mode). Vazio: o app roda com InMemorySaver e sem memória de paciente.
    database_url: str = ""
    database_open_timeout: float = 10.0  # espera máxima pela primeira conexão no startup
    openai_api_key: str = ""  # embeddings do RAG; sem ela (ou sem banco) o bot roda sem a base de conhecimento
    # Google Calendar (OAuth). Sem client id/secret, o bot roda sem as tools de agendamento.
    google_client_id: str = ""
    google_client_secret: str = ""
    google_refresh_token: str = ""  # opcional: alternativa ao token salvo pelo /oauth/google/callback
    google_token_file: str = ""  # onde o callback salva o refresh token (volume persistente)
    google_oauth_redirect_uri: str = ""  # vazio: deriva da URL pública do app
    oauth_admin_token: str = ""  # chave para iniciar /oauth/google/start
    google_calendar_id: str = "primary"
    calendar_event_location: str = ""

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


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
        prompt_file=os.getenv("PROMPT_FILE") or str(DEFAULT_PROMPT_FILE),
        history_limit=int(os.getenv("HISTORY_LIMIT", "20")),
        reply_to_groups=_bool(os.getenv("REPLY_TO_GROUPS"), default=False),
        # Espera após a última mensagem do contato antes de responder, para agrupar rajadas.
        debounce_seconds=float(os.getenv("DEBOUNCE_SECONDS", "1")),
        database_url=os.getenv("DATABASE_URL", ""),
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
        **_google_env(),
    )


def _google_env() -> dict:
    return {
        "google_client_id": os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
        "google_client_secret": os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", ""),
        "google_refresh_token": os.getenv("GOOGLE_REFRESH_TOKEN", ""),
        "google_token_file": os.getenv("GOOGLE_TOKEN_FILE", ""),
        "google_oauth_redirect_uri": os.getenv("GOOGLE_OAUTH_REDIRECT_URI", ""),
        "oauth_admin_token": os.getenv("OAUTH_ADMIN_TOKEN", ""),
        "google_calendar_id": os.getenv("GOOGLE_CALENDAR_ID") or "primary",
        "calendar_event_location": os.getenv("CALENDAR_EVENT_LOCATION", ""),
    }


def calendar_settings_from_env() -> Settings:
    """Settings só com o Google preenchido, para scripts locais que não usam a UAZAPI."""
    return Settings(uazapi_base_url="", uazapi_token="", prompt_file="", history_limit=0, reply_to_groups=False, **_google_env())


def build_calendar(settings: Settings) -> GoogleCalendarClient | None:
    """Cliente da agenda, se o OAuth estiver configurado. Pode começar desconectado (sem refresh token)."""
    if not settings.google_configured:
        return None
    return GoogleCalendarClient(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        refresh_token=settings.google_refresh_token or TokenStore(settings.google_token_file).load(),
        calendar_id=settings.google_calendar_id,
    )
