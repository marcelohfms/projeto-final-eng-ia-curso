"""Gera, para cada trecho da base de conhecimento, uma pergunta de paciente que aquele trecho responde.

Uso: uv run python -m evals.gerar_perguntas [--limite N] [--concorrencia 8]
Lê os trechos de docs/rag (os mesmos carregados em public.documents) e grava evals/dados/perguntas.jsonl.
Trechos que já têm pergunta no arquivo são pulados (dá para retomar).
"""

import argparse
import asyncio
import json
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.agent.llm import build_helper_model
from app.agent.prompts import DEFAULT_PROMPT_FILE, PromptFile
from app.rag.ingest import DocChunk, load_chunks
from app.rag.specialties import ESPECIALIDADES

ROOT = Path(__file__).resolve().parents[1]
SAIDA = ROOT / "evals" / "dados" / "perguntas.jsonl"

SISTEMA = """Você cria perguntas para avaliar a busca de uma base de conhecimento de clínica.

Recebe um trecho de documento e escreve UMA pergunta que um paciente mandaria pelo WhatsApp e que esse trecho responde.
- Português do Brasil, tom natural de paciente, uma ou duas frases curtas.
- A pergunta deve ser respondida principalmente por este trecho, não por qualquer texto genérico da clínica: mire no detalhe específico dele.
- Não copie frases do trecho e evite repetir os termos exatos dele quando houver um jeito comum de o paciente dizer a mesma coisa com outras palavras (ex.: "pinta" em vez de "lesão pigmentada").
- Não cite o nome do documento nem da seção. Pode citar a especialidade ou o profissional se o paciente naturalmente faria isso."""


class _Pergunta(BaseModel):
    pergunta: str = Field(description="A pergunta do paciente.")


def chave(chunk: DocChunk) -> str:
    return f"{chunk.metadata['fonte']}#{chunk.metadata['secao']}"


def _ja_feitas() -> set[str]:
    if not SAIDA.exists():
        return set()
    return {json.loads(line)["chave"] for line in SAIDA.read_text(encoding="utf-8").splitlines() if line.strip()}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limite", type=int, default=0, help="gera só para os N primeiros trechos (0 = todos)")
    parser.add_argument("--concorrencia", type=int, default=8)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")

    chunks = load_chunks()
    chaves = [chave(c) for c in chunks]
    repetidas = {k for k in chaves if chaves.count(k) > 1}
    if repetidas:
        raise SystemExit(f"Seções repetidas no mesmo documento (chave ambígua): {sorted(repetidas)}")
    feitas = _ja_feitas()
    pendentes = [c for c in chunks if chave(c) not in feitas]
    if args.limite:
        pendentes = pendentes[: args.limite]
    print(f"{len(chunks)} trechos; {len(feitas)} já com pergunta; gerando {len(pendentes)}.")

    model = build_helper_model(model=PromptFile.load(DEFAULT_PROMPT_FILE).model, max_tokens=300)
    model = model.with_structured_output(_Pergunta)
    semaforo = asyncio.Semaphore(args.concorrencia)
    SAIDA.parent.mkdir(parents=True, exist_ok=True)
    lock = asyncio.Lock()

    async def gerar(chunk: DocChunk) -> None:
        especialidade = ESPECIALIDADES[chunk.metadata["especialidade"]]
        texto = f"Especialidade: {especialidade}\nDocumento: {chunk.document}\n\n{chunk.content}"
        async with semaforo:
            resultado = await model.ainvoke([SystemMessage(SISTEMA), HumanMessage(texto)])
        linha = {
            "chave": chave(chunk),
            "especialidade": chunk.metadata["especialidade"],
            "documento": chunk.document,
            "secao": chunk.metadata["secao"],
            "pergunta": resultado.pergunta.strip(),
        }
        async with lock:
            with SAIDA.open("a", encoding="utf-8") as f:
                f.write(json.dumps(linha, ensure_ascii=False) + "\n")

    resultados = await asyncio.gather(*(gerar(c) for c in pendentes), return_exceptions=True)
    falhas = [r for r in resultados if isinstance(r, Exception)]
    print(f"Perguntas em {SAIDA} ({len(pendentes) - len(falhas)} novas, {len(falhas)} falhas).")
    if falhas:
        print("Primeira falha:", repr(falhas[0]))


if __name__ == "__main__":
    asyncio.run(main())
