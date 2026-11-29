"""Métricas de recuperação: em que posição o trecho certo aparece em cada ranking."""

from collections.abc import Sequence

KS = (1, 3, 4, 10)


def rank_of(target: int, ranking: Sequence[int]) -> int | None:
    """Posição (1 = primeiro) do trecho certo no ranking, ou None se ele não voltou."""
    try:
        return list(ranking).index(target) + 1
    except ValueError:
        return None


def summarize(ranks: Sequence[int | None], ks: Sequence[int] = KS) -> dict:
    """Hit@k (fração com o trecho certo entre os k primeiros), MRR e posição média quando encontrado."""
    n = len(ranks)
    if n == 0:
        return {"n": 0}
    found = [r for r in ranks if r is not None]
    summary = {"n": n}
    for k in ks:
        summary[f"hit@{k}"] = sum(1 for r in found if r <= k) / n
    summary["mrr"] = sum(1 / r for r in found) / n
    summary["encontrado"] = len(found) / n
    summary["posicao_media"] = sum(found) / len(found) if found else None
    return summary
