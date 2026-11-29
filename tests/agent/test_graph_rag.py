"""Roteamento por especialidade e contexto do RAG no grafo."""

from tests.fakes import SYSTEM, FakeCalendar, FakeKnowledge, FakeModel, FakeWhatsApp, ScriptedModel, graph_for, run, tools_for
from langchain_core.messages import AIMessage

TRECHOS = [
    {"titulo": "Dermatologia — Exames", "secao": "Biópsia", "conteudo": "A biópsia..."},
    {"titulo": "Dermatologia — Valores", "secao": "Consulta", "conteudo": "R$ 350"},
]


async def test_specialty_question_routes_to_search_and_context_reaches_prompt():
    knowledge = FakeKnowledge("dermatologia", TRECHOS)
    model = FakeModel(["A biópsia é feita no consultório."])
    graph = graph_for(model, FakeWhatsApp(), knowledge=knowledge)

    await run(graph, "a", "como funciona a biópsia de pele?")

    assert knowledge.lookups == [("como funciona a biópsia de pele?", "dermatologia")]
    system = model.calls[0][0].content
    assert system == f"{SYSTEM} | rag Dermatologia: Dermatologia — Exames;Dermatologia — Valores;"


async def test_general_question_skips_search():
    knowledge = FakeKnowledge(None)
    model = FakeModel(["Ficamos na Rua das Acácias, 250."])
    graph = graph_for(model, FakeWhatsApp(), knowledge=knowledge)

    await run(graph, "a", "qual o endereço?")

    assert knowledge.routed and knowledge.lookups == []
    assert model.calls[0][0].content == SYSTEM


async def test_context_is_stable_inside_tool_loop_and_follows_the_conversation():
    knowledge = FakeKnowledge("dermatologia", TRECHOS)
    call = AIMessage(content="", tool_calls=[{"name": "buscar_horarios", "id": "t1", "args": {}}])
    model = ScriptedModel([call, AIMessage(content="Pronto!"), AIMessage(content="Rua das Acácias"), AIMessage(content="Ok")])
    graph = graph_for(model, FakeWhatsApp(), knowledge=knowledge, tools=list(tools_for(FakeCalendar()).values()))

    await run(graph, "a", "quero marcar dermatologia")
    first, second = model.calls[0][0].content, model.calls[1][0].content
    assert first == second and "rag Dermatologia" in first  # mesmo system nas duas chamadas do turno
    assert len(knowledge.lookups) == 1

    # Pergunta geral: sem busca nova, mas os trechos já usados continuam no prompt.
    knowledge.especialidade = None
    await run(graph, "a", "qual o endereço?")
    assert len(knowledge.lookups) == 1 and "rag Dermatologia" in model.calls[2][0].content

    # Nova pergunta de outra especialidade: troca os trechos.
    knowledge.especialidade, knowledge.trechos = "pediatria", [{"titulo": "Pediatria — FAQ", "secao": "Idade", "conteudo": "0 a 14"}]
    await run(graph, "a", "e o pediatra atende até que idade?")
    assert model.calls[3][0].content.endswith("| rag Pediatria: Pediatria — FAQ;")


async def test_routing_or_search_failure_does_not_break_the_turn():
    model, wa = FakeModel(["Oi!"]), FakeWhatsApp()
    graph = graph_for(model, wa, knowledge=FakeKnowledge(error=RuntimeError("api fora")))
    await run(graph, "a", "oi")
    assert wa.sent == [("a", "Oi!")] and model.calls[0][0].content == SYSTEM


async def test_search_uses_the_rewritten_standalone_query():
    knowledge = FakeKnowledge("dermatologia", TRECHOS, consulta="Quanto custa a biópsia de pele?")
    graph = graph_for(FakeModel(["R$ 380"]), FakeWhatsApp(), knowledge=knowledge)
    await run(graph, "a", "e quanto custa?")
    assert knowledge.lookups == [("Quanto custa a biópsia de pele?", "dermatologia")]


async def test_search_failure_keeps_previous_context():
    knowledge = FakeKnowledge("dermatologia", TRECHOS)
    model = FakeModel(["a", "b"])
    graph = graph_for(model, FakeWhatsApp(), knowledge=knowledge)
    await run(graph, "a", "biópsia?")
    knowledge.lookup_error = RuntimeError("openai fora")
    await run(graph, "a", "e a crioterapia?")
    assert "rag Dermatologia" in model.calls[1][0].content


async def test_context_expires_when_its_question_leaves_the_history_window():
    knowledge = FakeKnowledge("dermatologia", TRECHOS)
    model = FakeModel(["r1", "r2", "r3"])
    graph = graph_for(model, FakeWhatsApp(), knowledge=knowledge, history_limit=2)
    await run(graph, "a", "biópsia?")
    knowledge.especialidade = None
    await run(graph, "a", "obrigado")  # janela de 2: a pergunta da biópsia sai ao fim deste turno
    assert "rag" in model.calls[1][0].content
    await run(graph, "a", "tchau")
    assert model.calls[2][0].content == SYSTEM


async def test_graph_without_knowledge_has_no_rag_nodes():
    graph = graph_for(FakeModel(), FakeWhatsApp())
    assert "rotear_especialidade" not in graph.get_graph().nodes
    graph = graph_for(FakeModel(), FakeWhatsApp(), knowledge=FakeKnowledge())
    assert {"rotear_especialidade", "buscar_documentos"} <= set(graph.get_graph().nodes)
