
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.fakes import (
    TOKEN,
    FakeModel,
    FakeWhatsApp,
    make_inbox,
    payload,
)


def make_client() -> tuple[TestClient, FakeWhatsApp]:
    bot, wa = make_inbox(FakeModel(["resposta"]), debounce=0)
    settings = Settings(
        uazapi_base_url="http://x",
        uazapi_token=TOKEN,
        prompt_file="prompts/clinica.prompt",
        history_limit=20,
        reply_to_groups=False,
        debounce_seconds=0,
    )
    return TestClient(create_app(settings=settings, inbox=bot)), wa


def test_webhook_accepts_and_replies():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json=payload())
    assert r.status_code == 200 and r.json() == {"status": "accepted"}
    assert wa.sent == [("5511888888888@s.whatsapp.net", "resposta")]


def test_webhook_rejects_wrong_token():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json={**payload(), "token": "outro"})
    assert r.status_code == 403
    assert wa.sent == []


def test_webhook_ignores_own_messages():
    client, wa = make_client()
    with client:
        r = client.post("/webhook", json=payload(fromMe=True))
    assert r.json() == {"status": "ignored"}
    assert wa.sent == []
