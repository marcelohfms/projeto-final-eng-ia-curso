from app.db.names import first_name, name_key


def test_name_key_ignores_accents_case_and_spaces():
    assert name_key("  JÚLIA   Mendes ") == name_key("julia mendes") == "julia mendes"


def test_first_name():
    assert first_name("Ana  Souza") == "Ana"
