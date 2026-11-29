"""Avalia a recuperação: para cada pergunta, em que posição volta o trecho que a originou?

Uso: uv run python -m evals.avaliar_retriever [--limite N] [--sem-rerank] [--sem-roteador] [--concorrencia 6]
Precisa de DATABASE_URL e OPENAI_API_KEY (.env) e de evals/dados/perguntas.jsonl (evals.gerar_perguntas).

Etapas medidas, sempre filtrando pela especialidade do trecho (como o grafo faz depois de rotear):
- semantica: top 20 por embedding (cosseno)
- palavras_chave: top 20 do full-text em português
- rrf: fusão das duas (k=60), top 10 candidatos
- rerank: os 10 candidatos reordenados pelo Claude Haiku, top 4 (o que entra no prompt)
- ponta_a_ponta: roteador escolhe a especialidade a partir da pergunta; se errar, conta como não encontrado

Grava evals/resultados/<data>.json (por pergunta) e evals/resultados/<data>.md (resumo).
"""

import argparse
import asyncio
import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage

from app.agent.llm import build_helper_model
from app.agent.prompts import DEFAULT_PROMPT_FILE, PromptFile
from app.db.pool import open_pool
from app.rag.factory import TOP_DOCUMENTS, build_embeddings
from app.rag.llm_steps import LLMReranker, SpecialtyRouter
from app.rag.retriever import RRF_K, HybridRetriever, rrf_fuse
from evals.metrics import rank_of, summarize

ROOT = Path(__file__).resolve().parents[1]
PERGUNTAS = ROOT / "evals" / "dados" / "perguntas.jsonl"
RESULTADOS = ROOT / "evals" / "resultados"
ETAPAS = ("semantica", "palavras_chave", "rrf", "rerank", "ponta_a_ponta")
DESCRICAO = {
    "semantica": "Semântica (top 20)",
    "palavras_chave": "Palavras-chave (top 20)",
    "rrf": "Híbrida RRF (top 10)",
    "rerank": "RRF + rerank (top 4)",
    "ponta_a_ponta": "Roteador + RRF + rerank (top 4)",
}


async def _ids_por_chave(pool) -> dict[str, int]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute("select id, metadata ->> 'fonte' as fonte, metadata ->> 'secao' as secao from public.documents")
        ).fetchall()
    return {f"{r['fonte']}#{r['secao']}": r["id"] for r in rows}


def _tabela(resumo: dict, ks=("hit@1", "hit@3", "hit@4", "hit@10", "mrr", "encontrado")) -> str:
    linhas = ["| Etapa | " + " | ".join(ks) + " | posição média |", "|---" * (len(ks) + 2) + "|"]
    for etapa in ETAPAS:
        s = resumo.get(etapa)
        if not s or not s.get("n"):
            continue
        pos = f"{s['posicao_media']:.2f}" if s["posicao_media"] else "—"
        linhas.append(f"| {DESCRICAO[etapa]} | " + " | ".join(f"{s[k]:.1%}" if k != "mrr" else f"{s[k]:.3f}" for k in ks) + f" | {pos} |")
    return "\n".join(linhas)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limite", type=int, default=0)
    parser.add_argument("--sem-rerank", action="store_true", help="não chama o Haiku para reordenar")
    parser.add_argument("--sem-roteador", action="store_true", help="não mede o roteamento ponta a ponta")
    parser.add_argument("--concorrencia", type=int, default=6)
    parser.add_argument("--max-df", type=float, default=None,
                        help="corte de frequência no corpus para a busca por palavras-chave (padrão do app; 0 desliga)")
    parser.add_argument("--sem-stopwords-conversa", action="store_true", help="não remove as palavras de conversa")
    parser.add_argument("--rotulo", default="", help="nome da variação no relatório")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")

    perguntas = [json.loads(l) for l in PERGUNTAS.read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limite:
        perguntas = perguntas[: args.limite]

    pool = await open_pool(os.environ["DATABASE_URL"], max_size=args.concorrencia)
    helper = build_helper_model(model=PromptFile.load(DEFAULT_PROMPT_FILE).model)
    opcoes = {}
    if args.max_df is not None:
        opcoes["max_doc_freq"] = args.max_df or None
    if args.sem_stopwords_conversa:
        opcoes["chat_stopwords"] = frozenset()
    retriever = HybridRetriever(pool, build_embeddings(os.environ["OPENAI_API_KEY"]), **opcoes)
    reranker = LLMReranker(helper, top_n=TOP_DOCUMENTS)
    router = SpecialtyRouter(helper)
    ids = await _ids_por_chave(pool)
    semaforo = asyncio.Semaphore(args.concorrencia)

    async def ranking_final(pergunta: str, fused: list[int]) -> list[int]:
        if args.sem_rerank:
            return fused[:TOP_DOCUMENTS]
        candidatos = await retriever._load(fused)
        return [c.id for c in await reranker.rerank(pergunta, candidatos)]

    async def avaliar(item: dict) -> dict:
        alvo = ids.get(item["chave"])
        if alvo is None:
            return {**item, "erro": "trecho não está em public.documents (rode scripts.ingest_documents)"}
        q, esp = item["pergunta"], item["especialidade"]
        async with semaforo:
            emb = await retriever._embedder.aembed_query(q)
            sem = await retriever.semantic_ids(emb, esp)
            kw = await retriever.keyword_ids(q, esp)
            fused = rrf_fuse([sem, kw], k=RRF_K)[:10]
            final = await ranking_final(q, fused)
            rota = None
            if not args.sem_roteador:
                rota = (await router.route([HumanMessage(q)])).especialidade
        posicoes = {
            "semantica": rank_of(alvo, sem),
            "palavras_chave": rank_of(alvo, kw),
            "rrf": rank_of(alvo, fused),
            "rerank": rank_of(alvo, final),
        }
        if not args.sem_roteador:
            posicoes["ponta_a_ponta"] = posicoes["rerank"] if rota == esp else None
        return {**item, "id": alvo, "rota": rota, "posicoes": posicoes}

    inicio = datetime.now()
    resultados = await asyncio.gather(*(avaliar(p) for p in perguntas))
    await pool.close()
    validos = [r for r in resultados if "posicoes" in r]
    erros = [r for r in resultados if "erro" in r]

    resumo = {etapa: summarize([r["posicoes"][etapa] for r in validos if etapa in r["posicoes"]]) for etapa in ETAPAS}
    por_especialidade = defaultdict(list)
    for r in validos:
        por_especialidade[r["especialidade"]].append(r["posicoes"]["rerank"])
    resumo_esp = {esp: summarize(ranks) for esp, ranks in sorted(por_especialidade.items())}
    roteador = None
    if not args.sem_roteador:
        acertos = sum(1 for r in validos if r["rota"] == r["especialidade"])
        roteador = {"acuracia": acertos / len(validos) if validos else None, "n": len(validos),
                    "erros": [{"pergunta": r["pergunta"], "esperado": r["especialidade"], "rota": r["rota"]}
                              for r in validos if r["rota"] != r["especialidade"]]}

    RESULTADOS.mkdir(parents=True, exist_ok=True)
    stamp = inicio.strftime("%Y%m%d-%H%M%S")
    (RESULTADOS / f"{stamp}.json").write_text(json.dumps(
        {"data": inicio.isoformat(timespec="seconds"), "resumo": resumo, "por_especialidade": resumo_esp,
         "roteador": roteador, "erros": erros, "itens": validos}, ensure_ascii=False, indent=1), encoding="utf-8")

    piores = sorted((r for r in validos if (r["posicoes"]["rerank"] or 99) > 1), key=lambda r: r["posicoes"]["rerank"] or 99)
    titulo = f"# Avaliação do retriever — {inicio:%d/%m/%Y %H:%M}" + (f" ({args.rotulo})" if args.rotulo else "")
    md = [titulo, "",
          f"{len(validos)} perguntas sintéticas (uma por trecho), cada uma buscada na especialidade do trecho de origem.", "",
          "## Métricas por etapa", "", _tabela(resumo), ""]
    if roteador:
        md += ["## Roteador", "", f"Acurácia: **{roteador['acuracia']:.1%}** ({len(roteador['erros'])} erros em {roteador['n']}).", ""]
        md += [f"- \"{e['pergunta']}\" → esperado `{e['esperado']}`, roteado `{e['rota']}`" for e in roteador["erros"][:15]]
        md += [""]
    md += ["## RRF + rerank por especialidade", "", "| Especialidade | n | hit@1 | hit@4 | MRR |", "|---|---|---|---|---|"]
    md += [f"| {esp} | {s['n']} | {s['hit@1']:.1%} | {s['hit@4']:.1%} | {s['mrr']:.3f} |" for esp, s in resumo_esp.items()]
    md += ["", "## Exemplos em que o trecho certo não ficou em 1º (após rerank)", ""]
    for r in piores[:12]:
        p = r["posicoes"]
        md.append(f"- \"{r['pergunta']}\" — `{r['chave']}` (sem {p['semantica']}, kw {p['palavras_chave']}, rrf {p['rrf']}, rerank {p['rerank']})")
    if erros:
        md += ["", f"{len(erros)} perguntas sem trecho correspondente no banco."]
    (RESULTADOS / f"{stamp}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    if not args.limite and not args.rotulo:
        (RESULTADOS / "ultimo.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(_tabela(resumo))
    if roteador:
        print(f"\nRoteador: {roteador['acuracia']:.1%} de acerto")
    print(f"\nResultados em {RESULTADOS / (stamp + '.md')} (duração {datetime.now() - inicio})")


if __name__ == "__main__":
    asyncio.run(main())
