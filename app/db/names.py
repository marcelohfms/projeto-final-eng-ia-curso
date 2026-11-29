"""Normalização de nomes de pacientes."""

import unicodedata


def name_key(nome: str) -> str:
    """Chave de comparação: sem acentos, sem diferença de caixa e com espaços normalizados."""
    decomposto = unicodedata.normalize("NFKD", nome)
    sem_acento = "".join(c for c in decomposto if not unicodedata.combining(c))
    return " ".join(sem_acento.casefold().split())


def first_name(nome: str) -> str:
    """Primeira palavra do nome, como foi escrita."""
    partes = nome.split()
    return partes[0] if partes else ""
