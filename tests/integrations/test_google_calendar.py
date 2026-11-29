from datetime import timedelta

import httpx

from app.integrations.google.calendar import GoogleCalendarClient
from tests.fakes import (
    NOW,
)


async def test_google_client_refreshes_token_paginates_and_quotes_ids():
    requests: list[httpx.Request] = []
    pages = iter([{"items": [{"id": "1"}], "nextPageToken": "p2"}, {"items": [{"id": "2"}]}])

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(200, json=next(pages))

    client = GoogleCalendarClient(
        client_id="id", client_secret="secret", refresh_token="refresh", calendar_id="clinica@group.calendar.google.com",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )  # fmt: skip
    events = await client.list_events(NOW, NOW + timedelta(days=1), private_property="whatsapp_chat_id=c1")

    assert [e["id"] for e in events] == ["1", "2"]
    token_request, first_page, second_page = requests
    assert b"grant_type=refresh_token" in token_request.content
    assert first_page.url.raw_path.split(b"?")[0] == b"/calendar/v3/calendars/clinica%40group.calendar.google.com/events"
    assert first_page.headers["Authorization"] == "Bearer tok"
    assert first_page.url.params["privateExtendedProperty"] == "whatsapp_chat_id=c1"
    assert first_page.url.params["singleEvents"] == "true"
    assert second_page.url.params["pageToken"] == "p2"


async def test_google_client_retries_once_on_401():
    calls = {"token": 0, "api": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            calls["token"] += 1
            return httpx.Response(200, json={"access_token": f"tok{calls['token']}", "expires_in": 3600})
        calls["api"] += 1
        if request.headers["Authorization"] == "Bearer tok1":
            return httpx.Response(401)
        return httpx.Response(200, json={"id": "ev"})

    client = GoogleCalendarClient(client_id="i", client_secret="s", refresh_token="r",
                                  http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))  # fmt: skip
    assert (await client.get_event("ev"))["id"] == "ev"
    assert calls == {"token": 2, "api": 2}


async def test_calendar_not_connected_until_token_set():
    calendar = GoogleCalendarClient(client_id="c", client_secret="s")
    assert not calendar.connected
    calendar.set_refresh_token("r")
    assert calendar.connected
