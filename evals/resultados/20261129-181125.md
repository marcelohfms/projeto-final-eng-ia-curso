# Avaliação do retriever — 29/11/2026 18:11

421 perguntas sintéticas (uma por trecho), cada uma buscada na especialidade do trecho de origem.

## Métricas por etapa

| Etapa | hit@1 | hit@3 | hit@4 | hit@10 | mrr | encontrado | posição média |
|---|---|---|---|---|---|---|---|
| Semântica (top 20) | 63.2% | 86.7% | 90.5% | 97.6% | 0.759 | 99.8% | 2.14 |
| Palavras-chave (top 20) | 15.4% | 41.3% | 51.1% | 81.7% | 0.342 | 94.1% | 5.47 |
| Híbrida RRF (top 10) | 39.9% | 75.5% | 81.7% | 94.1% | 0.592 | 94.1% | 2.37 |
| RRF + rerank (top 4) | 67.5% | 90.3% | 93.6% | 93.6% | 0.787 | 93.6% | 1.41 |
| Roteador + RRF + rerank (top 4) | 65.3% | 86.9% | 90.3% | 90.3% | 0.760 | 90.3% | 1.41 |

## Roteador

Acurácia: **96.4%** (15 erros em 421).

- "Oi, tudo bem? Eu não sei se o que eu tenho é coisa de cardiologia ou se primeiro preciso passar com clínico geral. Dá pra me orientar qual especialidade procurar? Quem decide o diagnóstico mesmo é o médico na consulta, né?" → esperado `cardiologia`, roteado `clinica_geral`
- "Oi, meu filho tem 12 anos. Vocês atendem ele na clínica geral ou tem que ser na pediatria? E ele precisa ir com alguém?" → esperado `clinica_geral`, roteado `pediatria`
- "Meu filho tem 10 anos, preciso marcar consulta com o clínico geral pra ele? Ou tem que ser outro médico?" → esperado `clinica_geral`, roteado `pediatria`
- "Oi, tudo bem? Preciso de um especialista mas não sei se tenho que passar primeiro pelo clínico geral. Dá para eu marcar direto com o cardiologista ou dermatologista, ou a Dra. Helena precisa me encaminhar antes?" → esperado `clinica_geral`, roteado `None`
- "Oi, fiz uns exames aí na clínica semana passada. Até que horas dá pra perguntar pela equipe sobre o resultado, e vocês respondem no fim de semana?" → esperado `clinica_geral`, roteado `None`
- "Oi, consigo mandar uma mensagem pelo WhatsApp de madrugada ou só durante o dia? E se eu quiser marcar consulta, quem me atende?" → esperado `clinica_geral`, roteado `None`
- "Oi, queria saber se consigo tirar dúvida pelo WhatsApp de madrugada ou se só funciona no horário comercial. E se eu tiver que reclamar ou pedir reembolso, com quem falo?" → esperado `dermatologia`, roteado `None`
- "Oi, preciso fazer uma coleta de sangue aí na clínica. Precisa marcar horário antes ou posso ir direto? E até que horas dá pra chegar?" → esperado `ginecologia`, roteado `clinica_geral`
- "Oi, queria saber se consigo marcar um exame de madrugada pelo WhatsApp mesmo ou se tenho que esperar a equipe abrir no horário comercial?" → esperado `ginecologia`, roteado `None`
- "Oi, meu filho de 6 anos só aceita uma meia dúzia de comidas e fica enrolando na hora do almoço. Vocês atendem esse tipo de caso com a Marina ou com o Dr. Lucas Ferraz?" → esperado `nutricao`, roteado `pediatria`
- "Oi, meu filho tem 10 anos e está mancando do pé há uns dias. Ele pode marcar direto com o ortopedista de vocês ou tem que ser pela pediatria?" → esperado `ortopedia`, roteado `pediatria`
- "Oi, preciso fazer exame de sangue. Precisa marcar horário antes ou posso ir direto? E até que horas dá pra coletar?" → esperado `ortopedia`, roteado `clinica_geral`
- "Oi, queria saber se consigo tirar dúvidas pelo WhatsApp de madrugada ou se só tem atendimento em horário comercial. E a parte de nota fiscal e reembolso, quem resolve?" → esperado `ortopedia`, roteado `None`
- "Oi, vocês atendem pela Vitalis Saúde? E se meu plano não for esse, consigo pelo menos pedir recibo pra reembolso?" → esperado `pediatria`, roteado `None`
- "Oi, queria saber se consigo tirar dúvidas pelo WhatsApp da clínica a qualquer hora, tipo de madrugada, ou se tem que esperar alguém da equipe responder?" → esperado `pediatria`, roteado `None`

## RRF + rerank por especialidade

| Especialidade | n | hit@1 | hit@4 | MRR |
|---|---|---|---|---|
| cardiologia | 53 | 73.6% | 96.2% | 0.838 |
| clinica_geral | 52 | 61.5% | 88.5% | 0.737 |
| dermatologia | 52 | 67.3% | 92.3% | 0.782 |
| ginecologia | 52 | 63.5% | 96.2% | 0.777 |
| nutricao | 53 | 66.0% | 90.6% | 0.770 |
| ortopedia | 53 | 67.9% | 98.1% | 0.803 |
| pediatria | 53 | 66.0% | 92.5% | 0.778 |
| psicologia | 53 | 73.6% | 94.3% | 0.811 |

## Exemplos em que o trecho certo não ficou em 1º (após rerank)

- "Oi, queria saber se o Dr. Rafael costuma olhar também o histórico da família e como é a rotina de sono e de exercício, ou se é só pressão e eletrocardiograma mesmo?" — `cardiologia/01-atendimento-e-profissional.md#Abordagem do consultório` (sem 1, kw 3, rrf 2, rerank 2)
- "Oi, queria saber se o Dr. Rafael Moura já passa a receita e o atestado na própria consulta de cardiologia ou se tenho que voltar outro dia para pegar?" — `cardiologia/02-primeira-consulta-e-retorno.md#Dinâmica da consulta` (sem 8, kw 10, rrf 8, rerank 2)
- "Oi, tenho consulta de cardiologia com o Dr. Rafael Moura. Se eu me atrasar uns 20 minutinhos, ainda consigo ser atendido ou perco a vez?" — `cardiologia/02-primeira-consulta-e-retorno.md#Atrasos, cancelamento e acompanhante` (sem 1, kw 10, rrf 3, rerank 2)
- "Oi, queria saber se o Dr. Rafael Moura faz o exame de Holter ou o MAPA aí na clínica mesmo, ou eu tenho que procurar outro lugar?" — `cardiologia/04-perguntas-frequentes.md#Consulta, acompanhante e atendimento` (sem 2, kw 1, rrf 1, rerank 2)
- "Oi, tudo bem? Até que horas dá pra cancelar a consulta de cardiologia sem pagar nada? Não sei se consigo ir." — `cardiologia/04-perguntas-frequentes.md#Documentos, atestado, atrasos e cancelamento` (sem 1, kw 3, rrf 1, rerank 2)
- "Oi, tenho consulta de cardiologia na Vila Aurora. Vou de carro, o estacionamento do lado tem alguma tarifa ou dá pra ficar um tempo de graça?" — `cardiologia/06-preparo-documentos-e-acessibilidade.md#Chegada e estacionamento` (sem 1, kw 6, rrf 2, rerank 2)
- "Oi, fiz consulta com o Dr. Rafael Moura há pouco tempo. Se eu voltar pra ele por causa da mesma queixa, precisa pagar de novo ou é sem custo?" — `cardiologia/07-valores-convenios-e-documentos.md#Retorno sem custo` (sem 1, kw 14, rrf 6, rerank 2)
- "Oi, queria saber se o plano cobre o exame de MAPA e o Holter que o cardiologista pediu. Quanto fica particular caso não cubra?" — `cardiologia/07-valores-convenios-e-documentos.md#Exames: valores e cobertura` (sem 1, kw 3, rrf 1, rerank 2)
- "Oi, tenho consulta de cardiologia com o Dr. Rafael Moura. Se eu precisar cancelar ou remarcar, até quanto tempo antes não é cobrado? Se avisar em cima da hora, o que acontece?" — `cardiologia/08-acompanhamento-e-contato.md#Sinais de alerta` (sem 2, kw 3, rrf 3, rerank 2)
- "Oi, queria saber se a Dra. Helena consegue passar o remédio da pressão e do diabetes de uso contínuo, ou se preciso marcar consulta toda vez que acabar?" — `clinica_geral/01-atendimento-e-profissional.md#O que a Clínica Geral acompanha` (sem 4, kw 2, rrf 2, rerank 2)
- "Oi, não sei qual especialista procurar. Estou com umas queixas variadas e queria saber se a clínica geral resolve isso ou se preciso já marcar com outro médico." — `clinica_geral/01-atendimento-e-profissional.md#Quando procurar a Clínica Geral` (sem 1, kw 2, rrf 1, rerank 2)
- "Oi, meu filho tem 12 anos. Vocês atendem ele na clínica geral ou tem que ser na pediatria? E ele precisa ir com alguém?" — `clinica_geral/01-atendimento-e-profissional.md#Público atendido` (sem 3, kw 3, rrf 2, rerank 2)
