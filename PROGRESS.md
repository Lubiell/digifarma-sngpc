# PROGRESS — digifarma-sngpc
Atualizado: 2026-10-19 | Máquina: nuvem (Claude Code)

## Estado atual
App no ar em GitHub Pages. Agente reinstalado no servidor em 10/10 e
respondendo à fila em 16/10 (testes da API do SNGPC, abaixo); o "parado
desde 10/09" que estava aqui era de antes da reinstalação. Novo
`agente/ACESSO_REMOTO.bat` para entrar no servidor de longe, ainda não
executado no Windows.

Divisão do `agente_auto.py` (agente/PLANO_DIVISAO.md): etapa 2 feita em
19/10 — o `ATUALIZAR_AGENTE.bat` lê o `arquivos.json`. Falta rodá-lo uma
vez no servidor antes do primeiro módulo (`consultas.py`).

## Feito
- 16/10: Saldo com Digifarma = SNGPC acusado como errado. A diferença é
  contra foto + movimento desde a foto, e a tela não mostrava o movimento
  (PR #20: mostra movimento e esperado, nota própria, barra conta os
  jaNaAnvisa). Botão "Investigar este lote no servidor" no detalhe (PR #21):
  relatório `saldo` com `MS|LOTE` dá a conta, a fila do lote, um veredito
  (aviso falso / compensado por acaso / em aberto) e a busca nos XML.
  Testado no Chromium com dados de exemplo; falta ver com dado real.
- 16/10: a resposta da investigação não apareceu no celular: um "Sincronizar
  vendas" sobrescreveu/escondeu o pedido `saldo` (farmacia/comando guarda um
  pedido só). Agora: o app pergunta antes de substituir pedido pendente; a
  aba Servidor mostra o último relatório recebido; e o agente grava o
  veredito em cada lote a cada sincronização (`veredito`, `vereditoCorte`),
  que aparece no detalhe do Saldo sem pedir nada.
- 16/10: aceite automático pela API oficial do SNGPC, aprovado pela farmácia
  (spec em docs/specs/2026-10-16-aceite-pela-api-sngpc.md). Etapa 1 feita: o
  botão "Login SNGPC" testa o token e consulta o último envio com o login que
  o Digifarma guarda (nada de segredo na saída). Endereços vêm de fórum, não da
  doc oficial; a nuvem leva 403 da Cloudflare, então só o servidor confirma.
  Etapa 2 (marcar sozinho e usar a data de validação no Saldo) espera essa
  resposta.
- 16/10: etapa 1 confirmou a API no servidor (token ok; resposta é JSON
  dentro de texto, com datas de transmissão/validação; HASH_ULT_ENVIO parado
  no envio de 07/10). Etapa 2 feita: de hora em hora o agente consulta os
  envios (o último do Digifarma e os arquivados, se a fórmula do hash for
  achada), guarda em api_sngpc_cache.json e publica em apiSngpc; a aba Aceites
  mostra "Validado sem erro pela ANVISA"; envio validado depois da foto entra
  na correção do Saldo (fotoAntesDaValidacao). Falta: ver no servidor se a
  fórmula do hash bate e se o lote 508023 deixa de divergir.
- 16/10: o servidor mostrou que a fórmula do hash não bate com o XML e que a
  API tem só 3 endereços (GetToken, Consulta, Enviar): não há listagem de
  envios. O Login SNGPC agora procura colunas HASH em todas as tabelas do
  Digifarma (só contagens) para achar um histórico dos hashes.
- 16/10: o lote 508023 deixou de divergir com a foto de 16/10 (era a foto).
  Atualização automática: o agente confere o GitHub a cada 10 min (GET com
  If-None-Match, 304 sem corpo) e troca sozinho quando o arquivo muda; a
  aba Servidor mostra "Última atualização" com data, origem e motivo da
  falha. Vale depois que o servidor receber esta versão uma vez (botão ou a
  troca diária de 20 h).
- 17/10: os envios saem de três computadores (servidor, caixa, farmacêutico),
  e o XML fica no disco de quem enviou. Spec aprovada
  (docs/specs/2026-10-16-xml-dos-outros-computadores.md): o
  agente/COMPARTILHAR_XML.bat, rodado uma vez em cada computador, compartilha
  a pasta do SNGPC.XML como SNGPC_XML$, somente leitura, para o usuário
  leitor_sngpc e só para o IP do servidor; no app, "XML de outro computador"
  cadastra nome e senha; o agente traz o XML para enviados\ do servidor
  (sngpc_AAAA-MM-DD_<PC>.xml). O PowerShell do .bat não foi executado aqui
  (sem Windows): o primeiro uso é o teste.
- 17/10: decisão da farmácia: os envios ao SNGPC passam a sair SÓ do servidor.
  O COMPARTILHAR_XML.bat não será rodado; o código de rede fica parado (sem
  computador em pastas_xml_rede não faz nada). Teste pendente: depois do
  próximo envio pelo servidor, rodar Login SNGPC — se HASH_ULT_ENVIO mudar,
  os envios do balcão eram a causa do hash parado desde 08/10 e o aceite
  passa a vir sozinho pela API; se não mudar, mandar o chamado ao Digifarma.
- 17/10: Login SNGPC mostrou que o Digifarma só guarda o hash do último envio
  (nenhuma outra tabela com HASH). O Relatório Status de Transmissão do site
  mostra o de todos: na aba Aceites, "Colar relatório da ANVISA" manda os
  hashes ao agente, que consulta cada um na API; sem marcação manual, o selo
  mostra o que a ANVISA respondeu. O relatório de 17/10 mostrou o envio de
  14/10 (movimento de 13/10) RECUSADO: Escitalopram 1.0525.0045.003-8, lote
  BQ37M006, venda maior que o estoque; o de 15/10 ainda sem validação.
- 17/10: "Buscar nos XML" com um lote traz no fim a ficha do lote lida do
  banco do Digifarma (entradas, vendas, perdas e transferências desde o
  início, saldo linha a linha, se passou do ponteiro) e compara cada período
  de XML guardado com o Digifarma, apontando onde diferem e o que caiu em
  dias sem XML. Para achar a diferença de 2 do BQ37M006 antes de 13/10.
  Resultado: o lote fecha em 0 no Digifarma (36 entram, 18 perda, 18
  vendas); a "diferença" era XML faltando. O 13/10 foi aceito no envio de
  15/10 (período 13–14/10). Lote regularizado.
- 17/10: relatório "Log do agente (7 dias)" na aba Servidor: por dia, as
  horas sem nenhuma linha (agente parado) e as mensagens, com e-mail, senha,
  token, hash, CPF e CNPJ mascarados. O agente passa a registrar "XML de
  envio arquivado" — para saber por que os XML de 14 e 15/10 não estão no
  servidor.
  Resultado: o agente rodou toda hora; os XML de 14 e 15/10 foram gerados
  em outro computador.
- 17/10: o envio de 17/10 (vendas de 16/10) foi aceito, mas o Digifarma não
  o registrou: ponteiro de venda parado em 48513 e último envio 16/10. O
  relatório Pendentes não listava as vendas (procurava a chave 'saidas',
  que é 'vendas') e dizia "nada atrasado"; agora lista e aponta a venda que
  o último XML já levou, com o dia em que o próximo envio tem de começar.
  Envio de 19/10 (17 e 18/10): conferir que o período começa em 17/10.
- 04/11: aceites que a API já tinha marcado voltavam a "Pendente": o cache
  do agente só guardava os hashes ainda consultáveis (o último do Digifarma,
  os colados e os 20 XML/zip mais novos); quando o hash mudava, o envio de
  antes saía do cache e do apiSngpc. Agora o envio já consultado fica (até
  60 fora dos alvos). Os que sumiram antes disto voltam colando de novo o
  Relatório Status de Transmissão na aba Aceites.
- 16/10: aviso no celular quando um envio é marcado como aceito/recusado no
  app (fila compara farmacia/aceites com farmacia/avisado/aceites pelo
  carimbo "em") e quando o arquivo de retorno traz resposta de verdade
  (hash + mensagem + data que não é 30/12/1899; identidade = hash + data do
  conteúdo, em farmacia/avisado/retorno). Regra nova `avisado` nas regras
  do Firebase (só o agente lê/escreve), publicada pelo próprio agente ao
  se atualizar. Na 1ª volta o que já existe entra como avisado, calado.
- `agente/ACESSO_REMOTO.bat`: testa admin, placa, OpenVPN, edição do Windows,
  OpenSSH, portas 22/3389, AnyDesk/TeamViewer e as 3 tarefas; liga SSH
  (PowerShell como shell), firewall da 22 só para rede local + VPN, RDP se
  for Pro; imprime o comando do Termux e grava `acesso_remoto_*.txt`.
  Opção `R` no FARMACIA.bat e no menu.ps1.

- 02/12: envios de 27/11 e 01/12 PENDENTES no app, aceitos no site: o
  HASH_ULT_ENVIO parou no envio de 26/11 (de novo, como em 08/10). PR #82: a
  aba Aceites avisa quando o hash fica para trás dos XML arquivados. Spec
  docs/specs/2026-12-02-aceite-sem-hash-do-digifarma.md: a farmácia aprovou a
  etapa 1 do caminho B. O relatório Login SNGPC ganhou "Sessão do site do
  SNGPC" (só leitura): acha o Chrome do Anvisa.exe pela porta de depuração
  local, lê a aba logada e abre o Relatório Status de Transmissão por fetch,
  mostrando só quantos hashes e a data mais recente. Testado contra Chromium
  real no container; no servidor ainda não. Falta: rodar o Login SNGPC com o
  Anvisa.exe aberto e logado e ver o resultado.

- 02/12 (tarde): o Login SNGPC mostrou a consulta da API vindo como
  {"sucess": true, "result": {3 itens}} — formato novo. O agente procurava
  as datas no nível de cima e jogava a resposta fora em silêncio: é a causa
  provável dos aceites parados desde 26/11 (o hash pode nem ter parado).
  Agora: o formato antigo segue igual; no novo o agente lê só as datas e
  marca "situação desconhecida" (nunca aceito/recusado por palpite: duas
  revisões acharam falso aceite nas regras por palpite); resposta que a
  ANVISA achou e o agente não lê vira erro na tela; o Login SNGPC mostra os
  nomes dos campos de dentro de "result" e, sem porta do Chrome, quais
  navegadores/drivers rodam. Falta: rodar Login SNGPC de novo e, com os
  nomes reais, escrever o leitor exato do formato novo.

- 02/12 (fim da tarde): o Login SNGPC mostrou (1) o formato novo exato:
  {"sucess": true, "result": {"message", "statusCode": 200, "retorno": {os
  6 campos de antes}}} — o agente agora lê o "retorno" com a regra antiga;
  (2) o HASH_ULT_ENVIO aponta para o envio de 08/10 (período 07/10): o hash
  do Digifarma está parado desde 08/10, e os aceites que vieram "pela API"
  depois disso vieram dos hashes colados. Chamado ao Digifarma pendente.
  (3) Sessão do site: Anvisa.exe aberto, mas sem chromedriver e sem Chrome
  com porta de depuração; o diagnóstico passa a listar CefSharp e WebView2.

- 23/12: a recusa de 14/10 voltou a aparecer como "sem resposta da ANVISA" no
  app. Causa: a tela lista 60 envios, mas o agente só publicava 30 respostas
  da API e 20 períodos; passado esse número, o envio conferido voltava a
  "Pendente". Agora são 60 nas três listas. O aviso de hash parado lista só o
  que falta conferir e some quando tudo tem resposta; arquivo de retorno
  vazio e velho sai do topo; dá para colar 80 hashes (eram 40).
- 15/12: chromedriver do servidor atualizado de 155 para 159 (Chrome 159). Em
  23/12 o HASH_ULT_ENVIO continuava em 08/10: a troca não resolveu ou nenhum
  envio saiu pelo Anvisa.exe desde então. Chamado ao Digifarma pendente.

- 23/12: a farmácia confirmou que envia pelo Digifarma, então o hash parado é
  defeito dele (chamado com o suporte). O relatório Login SNGPC agora procura
  os hashes já conhecidos nos arquivos da pasta Digifarma (só leitura, até
  40 s, sem imprimir hash nem nome de paciente) e testa mais contas para a
  fórmula. Falta a farmácia colar o relatório da ANVISA e rodar.
- 23/12: FÓRMULA ACHADA no servidor: hash = MD5 do sngpc.zip em base64 (bateu
  com sngpc_2026-10-08.zip). Mas nenhum zip mais novo bateu, e o de 08/10 é o
  dia em que o HASH_ULT_ENVIO parou: ao que parece o Digifarma também parou de
  gravar o sngpc.zip. O relatório agora mostra a data de cada arquivo e procura
  um zip novo na pasta Digifarma. Sem zip novo, segue o relatório colado.

## Em andamento
- 06/11: a ponte da cotação ficou sem sinal desde 02:51 — o servidor
  reiniciou de madrugada e parou na tela de entrada do Windows. Novo
  `agente/SEMPRE_LIGADO.bat` (opção `S` do menu, administrador): sem
  suspender/hibernar, Update sem reiniciar com a conta aberta, login
  automático, vigia `PonteCotacao_Vigia` que religa a ponte em até 5 min,
  gatilho de boot no AgenteSNGPC/Fila e Firebird automático. Falta: rodar
  no servidor; na BIOS, "Restore on AC Power Loss" = Power On.
- 06/11: rodado no servidor (conta DrogariaHumanae, sem senha): energia,
  Update, login automático e tarefas do agente OK; o vigia ficou para trás
  (a ponte apareceu duas vezes, mesmo `ponte_digifarma.ps1`). Ninguém volta
  ao servidor: o agente agora cria o vigia sozinho (`garantir_vigia_ponte`,
  uma vez por dia, `SEMPRE_LIGADO.bat /vigia`). Conferir no log do agente a
  linha "Vigia da ponte:". BIOS continua pendente: só no teclado.
- 10/10: LIGAR_FIREWALL.bat ligou o firewall (estava desligado nos 3 perfis)
  com a rede local 192.168.100.0/24 e as duas placas TAP liberadas; o PC é
  cliente da VPN (faixa 12.4.29.0/24). Em seguida o ACESSO_REMOTO.bat ligou
  SSH (22, PowerShell) e RDP (3389, NLA), presos à rede local e à placa da
  VPN. Falta: confirmar Digifarma nos terminais; a conta precisa de senha
  para o login remoto; testar de fora pela VPN (o celular precisa alcançar
  12.4.29.2 pelo túnel); reservar o IP 192.168.100.8 no roteador (DHCP).

## Pendências no servidor
- 10/10: chave nova do Firebase (código 4107a7…) instalada; INSTALAR_AGENTE
  testou Firebird e Firebase, sincronizou e recriou AgenteSNGPC (hora em
  hora) e AgenteSNGPC_Fila (5 min). Chaves sem uso excluídas no console
  (b111d4f8… em FARMACIA/estoque-remedios-7b785, 7376ea2a2a… em
  estoque-remedios); só a 4107a7… está ativa. Falta: conferir a fila pelo
  app; apagar a cópia estoque-remedios-7b785-firebase-adminsdk-*.json que
  sobrou na pasta do agente.
- A senha do SNGPC apareceu na tela do --teste (corrigido neste PR) e foi
  copiada para a conversa: trocar a senha do SNGPC/ANVISA.
- Acesso de fora: a VPN (15.228.76.94, AWS) é de fornecedor; SSH só na
  loja, por chave (conta continua sem senha). Fora da loja: app + fila.
- Mover a pasta do Desktop para C:\FARMACIA-SNGPC (conferir antes o
  caminho da chave no agente_config.json).
- Anvisa.exe: AnvisaSNGPC_Login rodou com sucesso em 10/10 07:00.

## Tentado e não deu certo
- Lógica de rede/firewall em CMD puro: frágil demais. O ACESSO_REMOTO.bat
  usa um bloco PowerShell no próprio arquivo.

## Como rodar / publicar
- Testes: `python3 teste_bat.py`, `cd agente && python3 teste_agente.py`,
  `node teste-fumaca.js`.
- O menu baixa as ferramentas da branch `main`: opção nova só chega ao
  servidor depois do merge.
