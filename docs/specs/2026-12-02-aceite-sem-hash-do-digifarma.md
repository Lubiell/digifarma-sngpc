# Spec: aceite automático sem depender do hash do Digifarma
Data: 2026-12-02 · Situação: **etapa 1 do caminho B aprovada pela farmácia em 02/12**; caminho A e etapa 2 de B ainda sem decisão

## Problema
A API do SNGPC só responde quando recebe o hash do envio e não tem endereço que
liste os envios. O agente só conhece três tipos de hash:
- o `HASH_ULT_ENVIO` do Digifarma, um só, o do último envio;
- os que a farmácia cola do Relatório Status de Transmissão;
- o calculado a partir do XML arquivado. Essa conta nunca bateu: a ANVISA não
  usa MD5, SHA-1 nem SHA-256 do XML ou do zip.

Quando o Digifarma para de atualizar o `HASH_ULT_ENVIO`, nenhum envio novo é
conferido. Já aconteceu duas vezes: parado no envio de 08/10 e de novo no de
26/11. Por isso 27/11 e 01/12 ficaram PENDENTES no app, aceitos no site. O
PR do aviso de hash parado faz o app avisar, mas não marca nada sozinho.

## Caminhos

### A. Descobrir por que o hash para, e corrigir na origem (recomendado, primeiro)
Antes de qualquer código, responder:
1. Como saíram os envios de 27/11 (recebido às 09:05) e de 01/12? Pelo botão
   do Digifarma no servidor, de outro computador, ou subidos à mão no site?
2. O relatório **Login SNGPC** do app: a consulta do hash do Digifarma mostra
   o período de 25/11? Se sim, o hash parou mesmo.
3. Chamado ao suporte do Digifarma: "o `HASH_ULT_ENVIO` da tabela SNGPC não
   muda desde o envio de 26/11, embora os envios seguintes tenham sido
   aceitos pela ANVISA".

Se a causa for envio fora do servidor ou upload à mão, a correção é de
processo e não precisa de código. Custo: uma conversa e um chamado.

### B. O agente lê o Relatório Status de Transmissão no navegador já logado
O site exige login pelo gov.br, que tem captcha e confirmação em duas etapas.
O `Anvisa.exe` para nessa tela por desenho da ANVISA (spec de 16/10). O
agente **não** faria o login. Depois que alguém entra pelo `AnvisaSNGPC_Login`
diário, o agente leria a página do relatório nessa sessão aberta, pegaria só
os códigos de Hash Identificação e seguiria pelo caminho que já existe para
os hashes colados.

- Riscos: depende do navegador que o `Anvisa.exe` usa aceitar ser controlado
  de fora (não verificado). A página pode mudar sem aviso. Sessão expirada
  significa nenhum dado até o próximo login.
- Precisa ser testado no servidor antes de virar código definitivo. Etapa 1
  seria só um relatório de leitura: o agente consegue ver a página? Quantos
  hashes ela mostra?
- Custo: uma tarde para a etapa 1 e mais uma para ligar no automático, se a
  etapa 1 funcionar.

### C. O agente faz o login no gov.br sozinho
**Descartado.** Contornar captcha e confirmação em duas etapas do gov.br vai
contra a regra da ANVISA e arrisca bloquear a conta da farmácia.

## Fora de escopo
- Enviar arquivo à ANVISA. Continua só consulta.
- Guardar senha, cookie de sessão ou hash fora do servidor. O hash fica no
  `api_sngpc_cache.json`, como hoje; nada disso sobe ao Firebase.
- Mudar as regras do Firebase ou o formato de `farmacia/aceites`.

## Arquivos afetados (só se B for aprovado)
`agente/agente_auto.py`, `agente/teste_agente.py`, `PROGRESS.md`.
Talvez `app.js` e `teste-fumaca.js`, para um botão de relatório.

## Como saber que deu certo
- A: depois da correção, o próximo envio aparece como ACEITO no app sem
  ninguém colar nada, e o aviso de hash parado some.
- B: com o login do dia feito, o envio de ontem aparece como ACEITO no app
  sem colar nada. Com a sessão expirada, o app diz isso, em vez de ficar
  calado.

## Decisão pedida à farmácia
1. Responder às perguntas de A (como saíram 27/11 e 01/12).
2. Aprovar ou não a etapa 1 de B (relatório só de leitura, no servidor).
