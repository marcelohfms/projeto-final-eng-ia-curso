"""Interpretação do payload do webhook da UAZAPI (evento `messages`)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IncomingMessage:
    chat_id: str
    message_id: str
    text: str
    sender_name: str


def parse_incoming(payload: dict, *, reply_to_groups: bool = False) -> IncomingMessage | None:
    """Retorna a mensagem a ser respondida, ou None quando o evento deve ser ignorado.

    Ignora: outros eventos, mensagens da própria conta (fromMe) ou enviadas pela API
    (evita loop do bot respondendo a si mesmo), grupos (salvo se habilitado), status,
    canais e mensagens sem texto (mídia sem legenda, reações etc.).
    """
    if payload.get("EventType") != "messages":
        return None

    message = payload.get("message")
    if not isinstance(message, dict):
        return None

    if message.get("fromMe") or message.get("wasSentByApi"):
        return None

    if message.get("isGroup") and not reply_to_groups:
        return None

    chat_id = message.get("chatid") or ""
    if not chat_id or chat_id == "status@broadcast" or chat_id.endswith("@newsletter"):
        return None

    text = (message.get("text") or "").strip()
    if not text:
        return None

    return IncomingMessage(
        chat_id=chat_id,
        message_id=str(message.get("messageid") or message.get("id") or ""),
        text=text,
        sender_name=message.get("senderName") or "",
    )


def phone_from_chat_id(chat_id: str) -> str:
    """'5511999999999@s.whatsapp.net' -> '5511999999999'."""
    return chat_id.split("@", 1)[0]
