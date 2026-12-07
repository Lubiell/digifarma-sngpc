# Falso aceite na leitura da API do SNGPC (07/12/2026)

Status: aguardando o ok da farmácia (PR em rascunho, sem merge).

## Problema
A revisão do projeto em 07/12 achou dois casos em que o agente marcaria um
envio como **validado** sem a ANVISA ter validado. Os dois foram reproduzidos
com a resposta no formato real (`result.retorno`):

1. **Data vazia do .NET.** A API da ANVISA é .NET; lá uma data vazia costuma
   sair como `01/01/0001`. O agente lia isso como data de validação, e
   validação sem mensagem é "validado".
2. **Só o primeiro campo de mensagem.** Com `MensagemValidacao` vazia e outro
   campo de mensagem preenchido (`MensagemErro`, `Mensagem`), o agente lia só
   o primeiro e dava "validado" a um arquivo recusado.

E um terceiro, de fila:

3. Envio com situação **desconhecida** (formato que o leitor não decide) era
   consultado de novo a cada hora, ocupando as 25 consultas da rodada; um
   envio novo atrás deles podia ficar sem consulta.

## O que muda
- `data_da_api`: ano antes de 2000 vale como "sem data". Sem data de
  validação o envio fica "processando", nunca "validado".
- `envio_formato_antigo`: junta **todos** os campos cujo nome contém
  "mensagem"; qualquer texto vira "com_erro".
- `atualizar_api_sngpc`: "desconhecida" vai para o fim da fila e espera
  24 h para ser consultada de novo (a mesma espera de hash sem resposta).
  Ao trocar a versão do leitor (`API_LEITOR_VERSAO`) a espera é zerada.

## O que não muda
- Nada é enviado à ANVISA; só a leitura da consulta.
- O formato do XML, o envio e as regras do Firebase ficam iguais.
- Resposta já validada no cache não é reconsultada: um envio que tenha sido
  marcado errado antes desta correção continua no cache até ele ser limpo.
  [Provável] nenhum foi, porque as respostas reais vistas trazem só
  `MensagemValidacao` e datas de 2026.

## Risco
Mais conservador que antes: no pior caso um aceite verdadeiro aparece como
"processando" (se a ANVISA mandar data de validação antes de 2000, o que
não faz sentido) — nunca o contrário.

## Testes
`agente/teste_agente.py`: data 01/01/0001 (dois formatos) e 01/01/1900;
`MensagemErro` preenchido; `MensagemValidacao` nula com `Mensagem`
preenchida; "desconhecida" não reconsultada em 2 h e reconsultada em 25 h.
Os quatro falham no código anterior e passam no novo.
