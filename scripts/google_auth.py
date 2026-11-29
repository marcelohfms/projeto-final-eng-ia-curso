"""Gera o refresh token do Google Calendar (OAuth) localmente e grava no .env.

Alternativa ao fluxo pelo app em produção (/oauth/google/start). Exige o redirect
http://localhost:8080/ cadastrado no cliente OAuth.

Pré-requisitos no Google Cloud Console:
1. Ative a "Google Calendar API" no projeto.
2. Em "Google Auth Platform", configure a tela de consentimento e adicione o escopo
   https://www.googleapis.com/auth/calendar.events. Publique o app ("Em produção"):
   em modo "Teste", o refresh token expira em 7 dias.
3. Crie um ID do cliente OAuth do tipo "Aplicativo da Web" com o URI de redirecionamento
   autorizado http://localhost:8080/ e baixe o JSON.

Uso: uv run python -m scripts.google_auth caminho/do/client_secret.json

Abre o navegador, você entra com a conta dona da agenda, e o script grava GOOGLE_OAUTH_CLIENT_ID,
GOOGLE_OAUTH_CLIENT_SECRET e GOOGLE_REFRESH_TOKEN no .env (sem mostrar os valores no terminal).
"""

import argparse
import json
from pathlib import Path

from dotenv import set_key
from google_auth_oauthlib.flow import InstalledAppFlow

from app.integrations.google.calendar import SCOPES

REDIRECT_PORT = 8080  # gera o redirect http://localhost:8080/


def main() -> None:
    parser = argparse.ArgumentParser(description="Autoriza o acesso ao Google Calendar e grava o token no .env")
    parser.add_argument("client_secret", help="JSON do cliente OAuth baixado do Google Cloud Console")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--port", type=int, default=REDIRECT_PORT)
    args = parser.parse_args()

    config = json.loads(Path(args.client_secret).read_text())
    client = config.get("web") or config.get("installed")
    if not client:
        raise SystemExit("JSON inválido: esperado um cliente OAuth do tipo 'web' ou 'installed'.")

    flow = InstalledAppFlow.from_client_config(config, SCOPES)
    print(f"Abrindo o navegador. Redirect usado: http://localhost:{args.port}/")
    # prompt=consent + access_type=offline: garante que o Google devolva um refresh token.
    credentials = flow.run_local_server(
        host="localhost", port=args.port, access_type="offline", prompt="consent", open_browser=True
    )
    if not credentials.refresh_token:
        raise SystemExit("O Google não devolveu refresh token. Revogue o acesso do app na conta e tente de novo.")

    env_file = Path(args.env_file)
    env_file.touch(exist_ok=True)
    set_key(env_file, "GOOGLE_OAUTH_CLIENT_ID", client["client_id"], quote_mode="never")
    set_key(env_file, "GOOGLE_OAUTH_CLIENT_SECRET", client["client_secret"], quote_mode="never")
    set_key(env_file, "GOOGLE_REFRESH_TOKEN", credentials.refresh_token, quote_mode="never")
    print(f"Credenciais gravadas em {env_file}. Copie GOOGLE_REFRESH_TOKEN para o Environment do Easypanel.")


if __name__ == "__main__":
    main()
