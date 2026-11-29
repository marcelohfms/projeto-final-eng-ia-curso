import pytest

from app.rag.ingest import parse_document

DOC = """---
titulo: Dermatologia — Exames
especialidade: dermatologia
---
# Dermatologia — Exames

Texto de abertura.

## Biópsia de pele
A biópsia é feita no consultório.

## Crioterapia
Remoção de verrugas.

## Vazia
"""


def test_parse_document_splits_by_section_with_metadata():
    chunks = parse_document(DOC, source="dermatologia/03-exames.md")
    assert [c.metadata["secao"] for c in chunks] == ["Introdução", "Biópsia de pele", "Crioterapia"]
    biopsia = chunks[1]
    assert biopsia.document == "Dermatologia — Exames"
    assert biopsia.content == "## Biópsia de pele\n\nA biópsia é feita no consultório."
    assert biopsia.metadata == {
        "especialidade": "dermatologia", "titulo": "Dermatologia — Exames", "secao": "Biópsia de pele",
        "fonte": "dermatologia/03-exames.md",
    }


def test_parse_document_rejects_unknown_specialty_and_missing_header():
    with pytest.raises(ValueError):
        parse_document(DOC.replace("especialidade: dermatologia", "especialidade: astrologia"))
    with pytest.raises(ValueError):
        parse_document("# sem cabeçalho")
