# Avaliação do retriever — 29/11/2026 18:20

421 perguntas sintéticas (uma por trecho), cada uma buscada na especialidade do trecho de origem.

## Métricas por etapa

| Etapa | hit@1 | hit@3 | hit@4 | hit@10 | mrr | encontrado | posição média |
|---|---|---|---|---|---|---|---|
| Semântica (top 20) | 63.2% | 86.7% | 90.5% | 97.6% | 0.759 | 99.8% | 2.14 |
| Palavras-chave (top 20) | 23.5% | 51.1% | 64.4% | 87.9% | 0.428 | 97.4% | 4.52 |
| Híbrida RRF (top 10) | 48.9% | 80.8% | 87.6% | 97.1% | 0.665 | 97.1% | 2.14 |
| RRF + rerank (top 4) | 69.8% | 91.7% | 96.2% | 96.2% | 0.810 | 96.2% | 1.42 |
| Roteador + RRF + rerank (top 4) | 67.2% | 88.4% | 92.9% | 92.9% | 0.780 | 92.9% | 1.43 |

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
| cardiologia | 53 | 77.4% | 100.0% | 0.865 |
| clinica_geral | 52 | 67.3% | 94.2% | 0.790 |
| dermatologia | 52 | 73.1% | 96.2% | 0.822 |
| ginecologia | 52 | 65.4% | 98.1% | 0.800 |
| nutricao | 53 | 75.5% | 96.2% | 0.843 |
| ortopedia | 53 | 73.6% | 94.3% | 0.827 |
| pediatria | 53 | 62.3% | 94.3% | 0.761 |
| psicologia | 53 | 64.2% | 96.2% | 0.770 |

## Exemplos em que o trecho certo não ficou em 1º (após rerank)

- "Oi, queria saber se a consulta de cardiologia com o Dr. Rafael pode ser parcelada no cartão. E se meu plano não for um dos aceitos, vocês emitem recibo pra eu pedir reembolso?" — `cardiologia/01-atendimento-e-profissional.md#Valor e convênios` (sem 4, kw 3, rrf 2, rerank 2)
- "Oi, tenho consulta de cardiologia com o Dr. Rafael Moura. Se eu me atrasar uns 20 minutinhos, ainda consigo ser atendido ou perco a vez?" — `cardiologia/02-primeira-consulta-e-retorno.md#Atrasos, cancelamento e acompanhante` (sem 1, kw 8, rrf 2, rerank 2)
- "Oi, fiz uma consulta com o Dr. Rafael há uns 20 dias e agora preciso voltar pra ele mostrar os exames. Se eu marcar essa semana, tem algum custo ou sai de graça?" — `cardiologia/02-primeira-consulta-e-retorno.md#Retorno em Cardiologia` (sem 2, kw 3, rrf 1, rerank 2)
- "Oi, queria saber se o Dr. Rafael Moura faz o exame de Holter ou o MAPA aí na clínica mesmo, ou eu tenho que procurar outro lugar?" — `cardiologia/04-perguntas-frequentes.md#Consulta, acompanhante e atendimento` (sem 2, kw 1, rrf 2, rerank 2)
- "Oi, queria saber se consigo marcar minha consulta de cardiologia pelo WhatsApp mesmo, ou se tenho que ligar? E se for de madrugada, alguém responde?" — `cardiologia/08-acompanhamento-e-contato.md#Canais de contato` (sem 1, kw 9, rrf 3, rerank 2)
- "Oi, eu tenho plano Porto Claro Saúde. Vocês atendem pela Cardiologia com esse convênio ou preciso pagar particular e pedir reembolso?" — `cardiologia/07-valores-convenios-e-documentos.md#Convênios aceitos` (sem 1, kw 3, rrf 2, rerank 2)
- "Oi, queria saber se a consulta de clínica geral com a Dra. Helena sai pelo meu plano ou se vou ter que pagar particular. Se pagar do bolso, dá pra pedir reembolso depois?" — `clinica_geral/01-atendimento-e-profissional.md#Valores e convênios da Clínica Geral` (sem 2, kw 3, rrf 2, rerank 2)
- "Oi, tudo bem? Tenho consulta com a Dra. Helena na clínica geral. Até que horas posso chegar depois do horário marcado sem perder a consulta?" — `clinica_geral/02-primeira-consulta-e-retorno.md#Chegada, atraso e tolerância` (sem 2, kw 14, rrf 7, rerank 2)
- "Oi, fiz uma consulta com a Dra. Helena há uns 20 dias e preciso voltar para ver os resultados dos exames. Preciso pagar de novo ou sai de graça?" — `clinica_geral/02-primeira-consulta-e-retorno.md#Retorno em Clínica Geral` (sem 2, kw 2, rrf 1, rerank 2)
- "Oi, tudo bem? Preciso de uma receita ou atestado, mas a Dra. Helena pode mandar pelo WhatsApp sem eu ir na consulta?" — `clinica_geral/02-primeira-consulta-e-retorno.md#Receitas e atestados` (sem 2, kw 3, rrf 2, rerank 2)
- "Doutora, eu tenho pressão alta e diabetes há anos. De quanto em quanto tempo eu preciso voltar na clínica para revisar e fazer os exames de controle?" — `clinica_geral/05-motivos-de-consulta-comuns.md#Acompanhamento de condições crônicas` (sem 1, kw 5, rrf 2, rerank 2)
- "Oi, tenho consulta de clínica geral com a Dra. Helena e queria saber se preciso fazer alguma coisa antes, tipo jejum ou algum preparo especial? Vou também tirar uns exames de sangue no mesmo dia." — `clinica_geral/06-preparo-documentos-e-acessibilidade.md#Como se preparar` (sem 1, kw 2, rrf 1, rerank 2)
