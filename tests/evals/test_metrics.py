from evals.metrics import rank_of, summarize


def test_rank_of_is_one_based_and_none_when_missing():
    assert rank_of(7, [3, 7, 9]) == 2
    assert rank_of(1, [3, 7]) is None


def test_summarize_hits_mrr_and_mean_position():
    s = summarize([1, 2, None, 5], ks=(1, 4))
    assert s["n"] == 4
    assert s["hit@1"] == 0.25 and s["hit@4"] == 0.5
    assert s["mrr"] == (1 + 0.5 + 0.2) / 4
    assert s["encontrado"] == 0.75 and s["posicao_media"] == 8 / 3


def test_summarize_empty():
    assert summarize([]) == {"n": 0}
