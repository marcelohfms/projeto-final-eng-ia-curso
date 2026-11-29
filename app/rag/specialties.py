"""Especialidades da Clínica Aurora: o slug vai em documents.metadata->>'especialidade'."""

from typing import Literal

Especialidade = Literal[
    "clinica_geral", "cardiologia", "dermatologia", "ginecologia", "ortopedia", "pediatria", "nutricao", "psicologia"
]

ESPECIALIDADES: dict[str, str] = {
    "clinica_geral": "Clínica geral",
    "cardiologia": "Cardiologia",
    "dermatologia": "Dermatologia",
    "ginecologia": "Ginecologia",
    "ortopedia": "Ortopedia",
    "pediatria": "Pediatria",
    "nutricao": "Nutrição",
    "psicologia": "Psicologia",
}
