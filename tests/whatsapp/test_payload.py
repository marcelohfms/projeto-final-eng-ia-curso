
import pytest

from app.whatsapp.payload import IncomingMessage, parse_incoming
from tests.fakes import (
    payload,
)


def test_parse_text_message():
    msg = parse_incoming(payload())
    assert msg == IncomingMessage(
        chat_id="5511888888888@s.whatsapp.net", message_id="MSG1", text="Olá, preciso de ajuda.", sender_name="Ana"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"fromMe": True},
        {"wasSentByApi": True},
        {"isGroup": True, "chatid": "123@g.us"},
        {"text": "   "},
        {"chatid": "status@broadcast"},
        {"chatid": "120363@newsletter"},
    ],
)
def test_parse_ignores(overrides):
    assert parse_incoming(payload(**overrides)) is None


def test_parse_ignores_other_events():
    assert parse_incoming({**payload(), "EventType": "messages_update"}) is None


def test_parse_groups_when_enabled():
    assert parse_incoming(payload(isGroup=True, chatid="123@g.us"), reply_to_groups=True) is not None
