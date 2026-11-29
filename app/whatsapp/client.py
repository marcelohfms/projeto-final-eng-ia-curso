"""Cliente mínimo da UAZAPI (https://docs.uazapi.com/)."""

import httpx


class UazapiClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"token": token},
            timeout=timeout,
        )

    async def send_text(self, number: str, text: str) -> dict:
        """POST /send/text. `number` aceita telefone internacional ou JID (…@s.whatsapp.net, …@lid, …@g.us)."""
        response = await self._http.post("/send/text", json={"number": number, "text": text})
        response.raise_for_status()
        return response.json()

    async def send_presence(self, number: str, presence: str = "composing", delay_ms: int | None = None) -> None:
        """POST /message/presence. A presença é cancelada automaticamente quando uma mensagem é enviada ao chat."""
        body: dict = {"number": number, "presence": presence}
        if delay_ms is not None:
            body["delay"] = delay_ms
        response = await self._http.post("/message/presence", json=body)
        response.raise_for_status()

    async def configure_webhook(self, url: str, *, events: list[str], exclude_messages: list[str]) -> dict:
        """POST /webhook (modo simples, webhook principal da instância)."""
        response = await self._http.post(
            "/webhook",
            json={
                "enabled": True,
                "url": url,
                "events": events,
                "excludeMessages": exclude_messages,
                "addUrlEvents": False,
                "addUrlTypesMessages": False,
            },
        )
        response.raise_for_status()
        return response.json()

    async def get_webhook(self) -> dict | list:
        response = await self._http.get("/webhook")
        response.raise_for_status()
        return response.json()

    async def aclose(self) -> None:
        await self._http.aclose()
