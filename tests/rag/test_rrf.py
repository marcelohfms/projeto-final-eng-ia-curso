from app.rag.retriever import rrf_fuse


def test_rrf_rewards_documents_in_both_rankings():
    semantic = [1, 2, 3]
    keyword = [3, 4, 1]
    # 1: 1/61 + 1/63; 3: 1/63 + 1/61 (empate, desempata pelo melhor rank: ambos 1) -> menor id
    assert rrf_fuse([semantic, keyword]) == [1, 3, 2, 4]


def test_rrf_single_list_keeps_order_and_handles_empty():
    assert rrf_fuse([[5, 2, 9], []]) == [5, 2, 9]
    assert rrf_fuse([[], []]) == []


def test_rrf_document_only_in_one_list_loses_to_one_in_both():
    assert rrf_fuse([[10, 20], [30, 20]])[0] == 20
