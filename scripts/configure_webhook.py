"""Aponta o webhook da instância UAZAPI para este servidor.

Uso: uv run python -m scripts.configure_webhook https://sua-url-publica.example/webhook
"""

import argparse
import asyncio
import json

from app.config import get_settings
from app.whatsapp.client import UazapiClient


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="URL pública que recebe o POST do webhook (ex.: https://xxxx.ngrok.app/webhook)")
    args = parser.parse_args()

    settings = get_settings()
    client = UazapiClient(settings.uazapi_base_url, settings.uazapi_token)
    try:
        result = await client.configure_webhook(
            args.url,
            events=["messages"],
            # Não entrega mensagens enviadas pela API nem pela própria conta: evita o bot responder a si mesmo.
            exclude_messages=["wasSentByApi", "fromMeYes"],
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
