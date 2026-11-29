"""Cliente mínimo da Google Calendar API v3 com OAuth (refresh token de usuário).

O refresh token vem do fluxo OAuth (/oauth/google/callback no app, ou `scripts/google_auth.py`);
aqui ele é trocado por access tokens de curta duração, renovados automaticamente.
"""

import time
from datetime import datetime
from urllib.parse import quote

import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/calendar/v3"
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


class CalendarNotConnected(RuntimeError):
    pass


class GoogleCalendarClient:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str | None = None,
        calendar_id: str = "primary",
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token or None
        self._calendar_path = f"/calendars/{quote(calendar_id, safe='')}"
        self._http = http or httpx.AsyncClient(timeout=20.0)
        self._access_token: str | None = None
        self._expires_at = 0.0

    @property
    def connected(self) -> bool:
        return bool(self._refresh_token)

    def set_refresh_token(self, refresh_token: str) -> None:
        self._refresh_token = refresh_token
        self._access_token = None
        self._expires_at = 0.0

    async def _token(self, *, force: bool = False) -> str:
        if not self._refresh_token:
            raise CalendarNotConnected("Agenda Google ainda não conectada (/oauth/google/start).")
        if force or not self._access_token or time.monotonic() > self._expires_at - 60:
            response = await self._http.post(
                TOKEN_URL,
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "refresh_token": self._refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            response.raise_for_status()
            payload = response.json()
            self._access_token = payload["access_token"]
            self._expires_at = time.monotonic() + int(payload.get("expires_in", 3600))
        return self._access_token

    async def _request(self, method: str, path: str, **kwargs) -> dict | None:
        url = API_BASE + self._calendar_path + path
        response = None
        for attempt in range(2):
            token = await self._token(force=attempt > 0)
            response = await self._http.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kwargs)
            if response.status_code != 401:
                break
        response.raise_for_status()
        return response.json() if response.content else None

    async def list_events(
        self, time_min: datetime, time_max: datetime, *, private_property: str | None = None
    ) -> list[dict]:
        params: dict = {
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 250,
        }
        if private_property:
            params["privateExtendedProperty"] = private_property
        events: list[dict] = []
        while True:
            page = await self._request("GET", "/events", params=params)
            events.extend(page.get("items", []))
            if not page.get("nextPageToken"):
                return events
            params["pageToken"] = page["nextPageToken"]

    async def get_event(self, event_id: str) -> dict:
        return await self._request("GET", f"/events/{quote(event_id, safe='')}")

    async def create_event(self, body: dict, *, send_updates: str) -> dict:
        return await self._request("POST", "/events", params={"sendUpdates": send_updates}, json=body)

    async def patch_event(self, event_id: str, body: dict, *, send_updates: str) -> dict:
        return await self._request(
            "PATCH", f"/events/{quote(event_id, safe='')}", params={"sendUpdates": send_updates}, json=body
        )

    async def delete_event(self, event_id: str, *, send_updates: str) -> None:
        await self._request("DELETE", f"/events/{quote(event_id, safe='')}", params={"sendUpdates": send_updates})

    async def aclose(self) -> None:
        await self._http.aclose()
