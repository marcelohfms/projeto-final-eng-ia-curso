# Busca por palavras-chave: efeito de remover stopwords (29/11/2026)

421 perguntas sintéticas, busca e RRF sem reranking (o reranking e o roteador não mudam entre as variações).
A configuração `portuguese` do Postgres já remove as stopwords clássicas; aqui testamos duas camadas a mais:
palavras de conversa de WhatsApp ("oi", "queria", "saber", "pra"...) e termos presentes em mais que X% dos trechos.

| Variação | Palavras-chave hit@1 | Palavras-chave hit@10 | RRF hit@1 | RRF hit@10 (teto do rerank) | RRF MRR |
|---|---|---|---|---|---|
| Antes (só stopwords do Postgres) | 15,0% | 81,7% | 39,9% | 94,1% | 0,592 |
| + palavras de conversa | 16,2% | 83,1% | 40,9% | 94,5% | 0,600 |
| + conversa + corte em 15% | 27,3% | 86,0% | 51,8% | 96,4% | 0,677 |
| **+ conversa + corte em 25% (escolhido)** | 23,5% | 87,9% | 48,9% | 97,1% | 0,665 |
| + conversa + corte em 35% | 22,1% | 86,9% | 45,8% | 97,9% | 0,640 |

Pipeline completo, antes → depois (corte em 25%):

| Etapa | hit@1 | hit@4 | MRR |
|---|---|---|---|
| RRF + rerank (top 4) | 67,5% → 69,8% | 93,6% → 96,2% | 0,787 → 0,810 |
| Roteador + RRF + rerank (top 4) | 65,3% → 67,2% | 90,3% → 92,9% | 0,760 → 0,780 |

Antes: `20261129-181125.md`. Depois: `20261129-182032.md`.
