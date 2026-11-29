from datetime import datetime

import pytest

from app.agent.prompts import DEFAULT_PROMPT_FILE, PROMPTS_DIR, PromptFile, today_pt_br


def make(header: str, body: str = '{{role "system"}}\nolá') -> str:
    return f"---\n{header}\n---\n{body}\n"


def test_header_defines_model_effort_and_max_tokens():
    p = PromptFile.from_source(make("model: anthropic/claude-haiku-5-5\nconfig:\n  effort: medium\n  maxOutputTokens: 2048"))
    assert (p.model, p.effort, p.max_tokens) == ("claude-haiku-5-5", "medium", 2048)


def test_effort_is_optional():
    p = PromptFile.from_source(make("model: claude-haiku-5-5"))
    assert (p.model, p.effort, p.max_tokens) == ("claude-haiku-5-5", None, 16000)


@pytest.mark.parametrize(
    "header",
    [
        "config:\n  effort: low",  # sem model
        "model: openai/gpt-x",  # outro provedor
        "model: anthropic/claude-haiku-5-5\nconfig:\n  effort: turbo",  # effort inválido
    ],
)
def test_invalid_headers(header):
    with pytest.raises(ValueError):
        PromptFile.from_source(make(header))


async def test_render_roles_and_variables():
    body = '{{role "system"}}\nsistema {{x}}\n{{role "user"}}\nexemplo\n{{role "model"}}\nresposta'
    p = PromptFile.from_source(make("model: claude-haiku-5-5", body))
    msgs = await p.render({"x": "42"})
    assert [(m.type, m.content) for m in msgs] == [("system", "sistema 42"), ("human", "exemplo"), ("ai", "resposta")]


def test_today_pt_br():
    assert today_pt_br(datetime(2026, 11, 29)) == "domingo, 29 de novembro de 2026"
    assert today_pt_br(datetime(2026, 3, 2)) == "segunda-feira, 2 de março de 2026"


@pytest.mark.parametrize("path", sorted(PROMPTS_DIR.glob("*.prompt")), ids=lambda p: p.name)
async def test_repo_prompts_are_valid(path):
    p = PromptFile.load(path)
    assert p.model == "claude-haiku-5-5"
    assert p.effort == "low"
    msgs = await p.render({"today": "domingo, 29 de novembro de 2026", "contact_name": "Ana"})
    assert msgs[0].type == "system"
    assert "domingo, 29 de novembro de 2026" in msgs[0].content
    assert "Ana" in msgs[0].content
    assert "{{" not in msgs[0].content


async def test_clinic_prompt_without_contact_name():
    msgs = await PromptFile.load(DEFAULT_PROMPT_FILE).render({"today": "hoje"})
    assert "nome do contato" not in msgs[0].content


async def test_clinic_prompt_switches_on_scheduling_flag():
    from app.agent.prompts import DEFAULT_PROMPT_FILE

    prompt = PromptFile.load(DEFAULT_PROMPT_FILE)
    on = (await prompt.render({"today": "hoje", "scheduling_enabled": True}))[0].content
    off = (await prompt.render({"today": "hoje", "scheduling_enabled": False}))[0].content
    assert "buscar_horarios" in on and "não tem acesso à agenda" not in on
    assert "buscar_horarios" not in off and "não tem acesso à agenda" in off


async def test_clinic_prompt_lists_known_patients_and_mentions_dados_paciente():
    prompt = PromptFile.load(DEFAULT_PROMPT_FILE)
    msgs = await prompt.render({"today": "x", "scheduling_enabled": True, "known_patients": ["Ana", "Júlia"]})
    text = msgs[0].text
    assert "Ana" in text and "Júlia" in text and "dados_paciente" in text


async def test_clinic_prompt_without_known_patients_has_no_block():
    prompt = PromptFile.load(DEFAULT_PROMPT_FILE)
    for variables in (
        {"today": "x", "scheduling_enabled": True},
        {"today": "x", "scheduling_enabled": True, "known_patients": []},
        {"today": "x", "known_patients": ["Ana"]},  # sem agenda, dados_paciente não existe
    ):
        text = (await prompt.render(variables))[0].text
        assert "dados_paciente" not in text
        assert "já atendidos por este número" not in text


async def test_clinic_prompt_known_patients_confirm_instead_of_asking():
    prompt = PromptFile.load(DEFAULT_PROMPT_FILE)
    text = (await prompt.render({"today": "x", "scheduling_enabled": True, "known_patients": ["Ana"]}))[0].text
    assert "antes do item 1" in text and "confirme em vez de perguntar" in text
