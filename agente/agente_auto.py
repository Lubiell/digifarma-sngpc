# -*- coding: utf-8 -*-
"""
agente_auto.py — roda no SERVIDOR da farmácia.

Lê o Digifarma (Firebird, C:\\Digifarma\\Dados\\Digifarma6.fdb), cruza com o
XML da última transmissão ao SNGPC e publica o resultado em
farmacia/inventario no Firebase. O app só LÊ; o Digifarma é a verdade e
NUNCA é escrito por aqui — todas as consultas são SELECT.

Modos:
    python agente_auto.py --auto            sincronização completa (de hora em hora)
    python agente_auto.py --fila            atende os botões do app (de 5 em 5 min)
    python agente_auto.py --envio           usa o inventário vigente no último envio
    python agente_auto.py 31/07/2026        usa o inventário daquela data
    python agente_auto.py --schema          confere se as tabelas/campos existem
    python agente_auto.py --saldo TEXTO     como o saldo de um lote foi apurado e por que diverge
    python agente_auto.py --linhas LOTE     despeja todas as colunas de LOTES de um lote
    python agente_auto.py --resumo          separa divergência real de lote escrito diferente
    python agente_auto.py --inventario      mostra o que entra e o que sai do inventário SNGPC
    python agente_auto.py --tarefas         três listas de trabalho, na ordem de resolver
    python agente_auto.py --negativos       abre cada lote negativo e aponta a causa provável
    python agente_auto.py --comparacao      folha de conferência em HTML, para imprimir
    python agente_auto.py --teste           testa conexão com Firebird e Firebase

Não gera .exe. Atualizar o agente = trocar este arquivo.
"""

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import traceback

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQUIVO_CONFIG = os.path.join(PASTA, 'agente_config.json')
ARQUIVO_LOG = os.path.join(PASTA, 'agente.log')

CONFIG_PADRAO = {
    "banco": r"C:\Digifarma\Dados\Digifarma6.fdb",
    "usuario": "SYSDBA",
    "senha": "masterkey",
    "charset": "WIN1252",
    "pasta_xml": r"C:\Digifarma\Aplicativos\VerificaXML",
    # etapa 2 da docs/specs/2026-10-16-aceite-pela-api-sngpc.md: false desliga
    # a consulta automática à API do SNGPC (o relatório Login SNGPC continua)
    "consultar_api_sngpc": True,
    "chave_firebase": os.path.join(PASTA, "chave-firebase.json"),
    "url_banco": "https://estoque-remedios-7b785-default-rtdb.firebaseio.com",
    "uid_agente": "agente-sngpc",
    # Saldo por lote. Em branco, o agente descobre sozinho (veja
    # detectar_coluna_saldo). Se a instalação tiver uma coluna com nome
    # diferente, ou se o agente escolher a errada, fixe aqui:
    #   "coluna_saldo": "QUANTIDADE"
    #   "modo_saldo":   "saldo"      a coluna JÁ é o saldo do lote
    #                   "movimento"  a coluna é a quantidade de cada movimento,
    #                                e o saldo é apurado descontando as baixas
    #                   "auto"       decide pelo nome da coluna
    "coluna_saldo": "",
    "modo_saldo": "auto",
    # ESCRITA no Digifarma, pedida pelo app. Vem desligada: ligar é um ato
    # deliberado, feito no servidor, por quem responde pela farmácia. Sem
    # isto o agente é somente leitura, como sempre foi.
    "permitir_ajuste_estoque": False,
    # Envio feito por OUTRA máquina: a ANVISA recebeu, mas o ponteiro deste
    # Digifarma não avançou e ele continua oferecendo as mesmas vendas como
    # pendentes — o agente desconta duas vezes e infla a divergência.
    # Ponha aqui o número da ÚLTIMA VENDA transmitida e o agente passa a
    # tratar tudo até ela como enviado. Só vale para cima: nunca esconde
    # venda que o próprio Digifarma ainda considera pendente.
    # Volte para 0 quando o ponteiro do Digifarma for acertado.
    "transmitido_ate_venda": 0
}


# ============================================================
# CONSULTAS AO DIGIFARMA
# ============================================================
# Os nomes abaixo saíram dos .sql do próprio VerificaXML
# (pasta sqls\), então são os reais — não são chute:
#   CAB_VENDAS, ITEM_VENDAS, ITEM_VENDAS_LOTES, VENDAS_PSICOTROPICOS,
#   CAB_NOTAS, ITEM_NOTAS, LOTES, PERDAS_PSICOTROPICOS,
#   PRODUTOS, FORNECEDORES, VENDEDORES, SNGPC, CONFIG.
#
# Controlado = PRODUTOS.PSICOTROPICO='S' OU PRODUTOS.ANTIMICROBIANO='S'.
# Venda válida = (VENDA_RECEBIDO + SUBSIDIO + SUBSIDIO_ASSEFAZ) > 0
# e item não cancelado. Entradas ignoram CFOP 1411 e 1202.
# Transferência = saída com CFOP 5150/5151/5152/5155/5409/6409.
#
# INVENTARIO_SNGPC é a tabela que o Anvisa.exe apaga e regrava com o
# inventário lido do site da ANVISA. É o lado "ANVISA" da comparação.
# ============================================================
# O QUE É "A RECEITA FOI LANÇADA"
# ============================================================
# Por muito tempo o projeto testou "existe linha em VENDAS_PSICOTROPICOS".
# A farmácia derrubou isso em 18/08/2026: o app dizia que todas as receitas
# do dia estavam lançadas, e ela sabia que não tinha lançado. O Digifarma
# cria a linha JUNTO COM A VENDA e recebe os dados da receita depois — nas
# 46 vendas medidas, nenhuma estava sem linha. O teste nunca acusava nada,
# e o "0 vendas com problema" de todo log era falso.
#
# O --receitas mediu coluna por coluna, e o desenho apareceu limpo. Nas duas
# vendas que a farmácia ainda não tinha lançado (as duas últimas do dia,
# 19:03 e 18:09) estavam vazias exatamente seis colunas:
#
#   PRESCRITOR, COMPRADOR, COMPRADOR_DOCUMENTO,
#   RECEITUARIO_NUMERO, CONSELHO_NUMERO, PACIENTE_ID
#
# As seis servem igual. Ficou PRESCRITOR por um motivo prático: é
# certamente coluna de texto, então TRIM() e comparação com '' são seguros.
# RECEITUARIO_NUMERO poderia ser numérica, e aí o mesmo teste quebraria.
#
# O que NÃO serve, e por pouco:
#   PACIENTE e PACIENTE_IDADE  vazias em 4 de 46 — duas delas em vendas
#                              que a farmácia LANÇOU. Acusariam receita
#                              boa como faltante;
#   PACIENTE_SEXO              preenchida até nas duas não lançadas;
#   RECEITUARIO_TIPO,          esparsas: 25 e 1 de 46. São campos
#   USO_MEDICAMENTO            opcionais, não marca de lançamento.
SQL_RECEITA_LANCADA = (
    "(VP.VENDA_NOTA_ID IS NOT NULL AND COALESCE(TRIM(VP.PRESCRITOR), '') <> '')")

# --- os pedaços que TODA consulta de venda repete -----------------------
#
# "É controlado?" estava escrito à mão em 15 consultas; "a venda foi paga?",
# em 8. São as duas regras que decidem o que entra em cada número da tela, e
# mudar uma delas queria dizer acertar quinze lugares sem esquecer nenhum —
# esquecer um não dá erro, dá dois números diferentes para a mesma pergunta.
#
# Ficam aqui, uma vez, e entram por substituição no carregamento do módulo,
# igual ao {RECEITA} que já existia. Há teste conferindo que nenhuma
# consulta volta a escrever isso à mão.
SQL_CONTROLADO = "((P.PSICOTROPICO = 'S') OR (P.ANTIMICROBIANO = 'S'))"

# venda com dinheiro recebido: cupom cancelado e orçamento ficam de fora
SQL_VENDA_PAGA = ("(C.VENDA_RECEBIDO + C.SUBSIDIO + "
                  "COALESCE(C.SUBSIDIO_ASSEFAZ, 0)) > 0")

SQL_DE_VENDA = """\
FROM CAB_VENDAS C
          JOIN ITEM_VENDAS I ON (I.VENDA_NOTA_ID = C.VENDA_NOTA_ID)
                            AND ((I.CANCELADO = 'N') OR (I.CANCELADO IS NULL))
          JOIN PRODUTOS P ON (P.PRODUTO_ID = I.PRODUTO_ID)"""

# o lote sai daqui, e é ele que o SNGPC cobra: uma linha por lote vendido
SQL_LOTE_DA_VENDA = """\
JOIN ITEM_VENDAS_LOTES IVL ON (IVL.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
                                    AND (IVL.ITEM_VENDA_ID = I.ITEM_VENDA_ID)
                                    AND (IVL.PRODUTO_ID = I.PRODUTO_ID)"""

# onde mora a receita escriturada — LEFT porque a ausência é o que interessa
SQL_JOIN_RECEITA = """\
LEFT JOIN VENDAS_PSICOTROPICOS VP ON (VP.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
                                           AND (VP.ITEM_VENDA_ID = I.ITEM_VENDA_ID)"""

CONSULTAS = {

    # ponteiros do último envio + CNPJ da farmácia + flag de envio por API
    "ponteiros": """
        SELECT S.*, C.CNPJ
          FROM SNGPC S
         CROSS JOIN (SELECT FIRST 1 CNPJ FROM CONFIG) C
    """,

    # --- entradas recentes, para saber de qual nota veio cada lote ---
    # Mesma consulta das entradas pendentes, cortando por data em vez de
    # ponteiro. Pendente costuma ser zero — uma tela que fica vazia não
    # responde "de qual nota veio este lote?", que é a pergunta de quem
    # confere a prateleira contra a escrituração.
    #
    # {FORNECEDOR} sai vazio quando a instalação não tem a coluna: mostrar
    # a nota sem a distribuidora ainda serve, inventar o nome não. O mesmo
    # vale para {CHAVE_NFE}, de onde sai o CNPJ do emitente quando o
    # cadastro não dá o nome.
    "entradas_recentes": """
        SELECT FIRST 400
               C.CAB_NOTA_ID, C.NOTA_FISCAL, C.DATA_RECEBIMENTO,
               {FORNECEDOR},
               {CHAVE_NFE},
               P.PRODUTO, P.REGISTRO_MS,
               L.NUM_LOTE, L.QUANTIDADE_COMPRA AS QUANTIDADE
          FROM CAB_NOTAS C
          JOIN ITEM_NOTAS I ON (I.CAB_NOTA_ID = C.CAB_NOTA_ID)
          JOIN PRODUTOS P ON (P.PRODUTO_ID = I.PRODUTO_ID)
          LEFT JOIN LOTES L ON ((L.PRODUTO_ID = I.PRODUTO_ID)
                            AND (L.ENTRADA_SAIDA = 'E')
                            AND (L.CAB_NOTA_ID = C.CAB_NOTA_ID)
                            AND ((L.ITEM_NOTA_ID = I.ITEM_NOTA_ID) OR (L.ITEM_NOTA_ID IS NULL)))
         WHERE CAST(C.DATA_RECEBIMENTO AS DATE) >= ?
           AND C.ENTRADA_SAIDA = 'E'
           AND {CONTROLADO}
           AND C.CFOP NOT IN ('1411', '1202')
         ORDER BY C.CAB_NOTA_ID DESC
    """,

    # --- o retorno da ANVISA, achado em 26/08 -------------------------
    #
    # O Digifarma puxa sozinho o resultado da transmissão e mostra onde deu
    # erro. Onde ele guarda isso era a pergunta que ficou semanas sem
    # resposta, porque ninguém podia olhar o banco. A resposta é esta
    # tabela, e o nome dela diz tudo: um erro por TIPO de movimento, mais o
    # período e a hora.
    #
    # Estava com zero linhas no dia em que foi encontrada. Isso não invalida
    # nada — quer dizer que o Digifarma ainda não gravou conferência
    # nenhuma, e é isso que a tela vai dizer, em vez de ficar em branco.
    "retorno_sngpc": """
        SELECT FIRST 30
               S.STATUS_ID, S.DATA_HORA, S.PERIODO,
               S.ERRO_ENTRADA, S.ERRO_PERDAS,
               S.ERRO_TRANSFERENCIA, S.ERRO_VENDA
          FROM STATUS_CONFERENCIA_SNGPC S
         ORDER BY S.STATUS_ID DESC
    """,

    # --- pendentes de transmissão, pelos PONTEIROS (não por data) ---
    "saidas_pendentes": """
        SELECT C.VENDA_NOTA_ID,
               CAST(C.VENDA_DATA_HORA AS DATE) AS DATA,
               C.VENDA_DATA_HORA AS DATA_HORA,
               P.PRODUTO, {MS_DA_VENDA}, P.COD_BARRAS,
               IVL.NUM_LOTE, IVL.QUANTIDADE
          {DE_VENDA}
          {LOTE_DA_VENDA}
         WHERE C.VENDA_NOTA_ID > ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
         ORDER BY C.VENDA_NOTA_ID
    """,

    "entradas_pendentes": """
        SELECT C.CAB_NOTA_ID, C.NOTA_FISCAL, C.DATA_RECEBIMENTO,
               P.PRODUTO, P.REGISTRO_MS, P.COD_BARRAS,
               L.NUM_LOTE, L.QUANTIDADE_COMPRA AS QUANTIDADE
          FROM CAB_NOTAS C
          JOIN ITEM_NOTAS I ON (I.CAB_NOTA_ID = C.CAB_NOTA_ID)
          JOIN PRODUTOS P ON (P.PRODUTO_ID = I.PRODUTO_ID)
          LEFT JOIN LOTES L ON ((L.PRODUTO_ID = I.PRODUTO_ID)
                            AND (L.ENTRADA_SAIDA = 'E')
                            AND (L.CAB_NOTA_ID = C.CAB_NOTA_ID)
                            AND ((L.ITEM_NOTA_ID = I.ITEM_NOTA_ID) OR (L.ITEM_NOTA_ID IS NULL)))
         WHERE C.CAB_NOTA_ID > ?
           AND C.ENTRADA_SAIDA = 'E'
           AND {CONTROLADO}
           AND C.CFOP NOT IN ('1411', '1202')
         ORDER BY C.CAB_NOTA_ID
    """,

    # o ponteiro de perda fica sempre em 0, então aqui o corte é por DATA
    # o LEFT JOIN e o "OR P.PRODUTO_ID IS NULL" são de propósito: perda cujo
    # produto sumiu do cadastro continua sendo perda de controlado, e some
    # da tela se a gente exigir a marcação
    "perdas_pendentes": """
        SELECT PP.PERDA_ID, PP.DATA, PP.LOTE AS NUM_LOTE, PP.QUANTIDADE,
               P.PRODUTO, P.REGISTRO_MS
          FROM PERDAS_PSICOTROPICOS PP
          LEFT JOIN PRODUTOS P ON (P.PRODUTO_ID = PP.PRODUTO_ID)
         WHERE PP.DATA >= ? AND PP.PERDA_ID > ?
           AND ((P.PSICOTROPICO = 'S') OR (P.ANTIMICROBIANO = 'S')
                OR (P.PRODUTO_ID IS NULL))
         ORDER BY PP.PERDA_ID
    """,

    # transferências também ficam com ponteiro em 0
    "transferencias_pendentes": """
        SELECT C.CAB_NOTA_ID, C.DATA_EMISSAO, P.PRODUTO,
               IL.REGISTRO_MS, IL.NUM_LOTE, IL.QUANTIDADE
          FROM CAB_NOTAS C
          LEFT JOIN ITEM_NOTAS I ON (I.CAB_NOTA_ID = C.CAB_NOTA_ID)
          LEFT JOIN PRODUTOS P ON (P.PRODUTO_ID = I.PRODUTO_ID)
          LEFT JOIN ITEM_VENDAS_LOTES IL ON (IL.CAB_NOTA_ID = I.CAB_NOTA_ID)
                                        AND (IL.ITEM_NOTA_ID = I.ITEM_NOTA_ID)
         WHERE C.CAB_NOTA_ID > ?
           AND C.DATA_EMISSAO >= ?
           AND C.ENTRADA_SAIDA = 'S'
           AND (C.CANCELAMENTO <> 'S')
           AND C.CFOP IN ('5150', '5151', '5152', '5155', '5409', '6409')
           AND {CONTROLADO}
         ORDER BY C.CAB_NOTA_ID
    """,

    # --- saídas do período do XML, para o cruzamento ---
    "saidas_periodo": """
        SELECT C.VENDA_NOTA_ID AS VENDA,
               CAST(C.VENDA_DATA_HORA AS DATE) AS DATA,
               P.PRODUTO, {MS_DA_VENDA},
               IVL.NUM_LOTE, IVL.QUANTIDADE
          {DE_VENDA}
          {LOTE_DA_VENDA}
         WHERE CAST(C.VENDA_DATA_HORA AS DATE) BETWEEN ? AND ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
    """,

    # --- últimas vendas de controlado, para o acompanhamento ao vivo ---
    # Uma linha por LOTE vendido: a mesma venda pode sair de dois lotes, e
    # é o lote que interessa para o SNGPC.
    # O LEFT JOIN em VENDAS_PSICOTROPICOS é o que responde "essa venda já
    # foi preenchida no Digifarma?": é lá que mora a receita escriturada.
    # Sem isso a lista de vendas mostrava o que saiu, mas não o que falta
    # fazer — e é a receita que falta, quase sempre.
    "vendas_recentes": """
        SELECT FIRST 300
               C.VENDA_NOTA_ID AS VENDA,
               C.VENDA_DATA_HORA AS QUANDO,
               P.PRODUTO, P.REGISTRO_MS,
               IVL.NUM_LOTE, IVL.QUANTIDADE,
               {VENDEDOR},
               CASE WHEN {RECEITA} THEN 1 ELSE 0 END AS RECEITA
          {DE_VENDA}
          {JOIN_RECEITA}
          {LOTE_DA_VENDA}
         WHERE CAST(C.VENDA_DATA_HORA AS DATE) >= ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
         ORDER BY C.VENDA_NOTA_ID DESC
    """,

    # --- venda AINDA NÃO TRANSMITIDA que vai travar o próximo envio ---
    # Corta pelo ponteiro, não por data: o que interessa é o que ainda vai
    # subir. Venda de controlado sem receita escriturada é a causa clássica
    # de recusa, e depois de transmitida o conserto é bem mais caro.
    "vendas_sem_receita_pendentes": """
        SELECT C.VENDA_NOTA_ID AS VENDA,
               C.VENDA_DATA_HORA AS QUANDO,
               P.PRODUTO, P.REGISTRO_MS,
               IVL.NUM_LOTE, I.ITEMVEND_QUANT AS QUANTIDADE
          {DE_VENDA}
          {JOIN_RECEITA}
          LEFT JOIN ITEM_VENDAS_LOTES IVL ON (IVL.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
                                         AND (IVL.ITEM_VENDA_ID = I.ITEM_VENDA_ID)
                                         AND (IVL.PRODUTO_ID = I.PRODUTO_ID)
         WHERE C.VENDA_NOTA_ID > ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
           AND NOT ({RECEITA})
         ORDER BY C.VENDA_NOTA_ID
    """,

    # --- vendas somadas por lote, para explicar cada divergência ---
    # A pergunta que a farmácia faz na frente de uma divergência é sempre a
    # mesma: "esse remédio saiu?". Ir buscar venda a venda e somar no Python
    # custa caro e sobe um monte de linha que ninguém lê — então a soma sai
    # pronta do banco, uma linha por lote. SEM_RECEITA conta as vendas em
    # que NÃO existe linha em VENDAS_PSICOTROPICOS: é o único lado desse
    # teste em que dá para confiar (veja o --receitas).
    "vendas_recentes_por_lote": """
        SELECT P.REGISTRO_MS AS REGISTRO_MS,
               IVL.NUM_LOTE AS NUM_LOTE,
               SUM(IVL.QUANTIDADE) AS QUANTIDADE,
               COUNT(*) AS LINHAS,
               MAX(C.VENDA_DATA_HORA) AS ULTIMA,
               MAX(C.VENDA_NOTA_ID) AS ULTIMA_VENDA,
               SUM(CASE WHEN {RECEITA} THEN 0 ELSE 1 END) AS SEM_RECEITA
          {DE_VENDA}
          {LOTE_DA_VENDA}
          {JOIN_RECEITA}
         WHERE CAST(C.VENDA_DATA_HORA AS DATE) >= ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
         GROUP BY P.REGISTRO_MS, IVL.NUM_LOTE
    """,

    # --- diagnóstico: o que VENDAS_PSICOTROPICOS tem preenchido ---
    # A farmácia flagrou que "existe linha em VENDAS_PSICOTROPICOS" não é o
    # mesmo que "a receita foi lançada": o Digifarma parece criar a linha
    # junto com a venda e receber os dados da receita depois. Esta consulta
    # existe para achar QUAL coluna separa uma coisa da outra — as colunas
    # entram por {COLUNAS}, apelidadas C1..Cn (nome de campo do Firebird
    # estoura o limite de 31 caracteres se for prefixado).
    "receitas_diagnostico": """
        SELECT FIRST 400
               C.VENDA_NOTA_ID AS VENDA,
               C.VENDA_DATA_HORA AS QUANDO,
               P.PRODUTO,
               {COLUNAS}
          {DE_VENDA}
          {JOIN_RECEITA}
         WHERE CAST(C.VENDA_DATA_HORA AS DATE) >= ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
         ORDER BY C.VENDA_NOTA_ID DESC
    """,

    # --- venda de controlado sem receita escriturada ou sem lote ---
    "vendas_problema": """
        SELECT C.VENDA_NOTA_ID AS VENDA,
               CAST(C.VENDA_DATA_HORA AS DATE) AS DATA,
               P.PRODUTO, P.REGISTRO_MS,
               I.ITEMVEND_QUANT AS QUANTIDADE,
               IVL.NUM_LOTE,
               CASE WHEN {RECEITA} THEN 1 ELSE 0 END AS RECEITA
          {DE_VENDA}
          {JOIN_RECEITA}
          LEFT JOIN ITEM_VENDAS_LOTES IVL ON (IVL.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
                                         AND (IVL.ITEM_VENDA_ID = I.ITEM_VENDA_ID)
                                         AND (IVL.PRODUTO_ID = I.PRODUTO_ID)
         WHERE CAST(C.VENDA_DATA_HORA AS DATE) >= ?
           AND {VENDA_PAGA}
           AND {CONTROLADO}
           AND (NOT ({RECEITA})
                OR IVL.NUM_LOTE IS NULL OR IVL.NUM_LOTE = ''
                OR P.REGISTRO_MS IS NULL OR P.REGISTRO_MS = '')
         ORDER BY C.VENDA_NOTA_ID
    """,

    # --- inventário lido do site da ANVISA pelo Anvisa.exe ---
    # Lido inteiro de propósito: os nomes das colunas variam entre versões e
    # são descobertos em tempo de execução. O filtro de controlado é aplicado
    # depois, em Python, por PRODUTO_ID — veja ler_inventario_anvisa().
    "inventario_sngpc": "SELECT * FROM INVENTARIO_SNGPC",

    # --- PRODUTOS.PROD_SALDO x soma dos lotes (--totais) ---
    # O Digifarma guarda DOIS saldos: o total do produto, em
    # PRODUTOS.PROD_SALDO, e o de cada lote, em LOTES. A tela do balcao le o
    # primeiro; a comparacao com o SNGPC usa o segundo. Quando os dois
    # discordam, um dos lados esta mentindo — e e preciso saber qual antes
    # de escrever em qualquer um deles.
    "totais_produto": """
        SELECT P.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, P.PROD_SALDO,
               (SELECT SUM(L.{COLUNA}) FROM LOTES L
                 WHERE L.PRODUTO_ID = P.PRODUTO_ID) AS SOMA_LOTES
          FROM PRODUTOS P
         WHERE {CONTROLADO}
           AND ((P.PROD_ATIVO = 'S') OR (P.PROD_ATIVO IS NULL))
    """,

    # --- todo controlado do cadastro, com o saldo (aba Controlados) ---
    # A aba Saldo só mostra quem DIVERGE da ANVISA. Esta lista é o cadastro
    # inteiro: serve para achar o que foi marcado por engano, que nunca
    # aparece como divergência justamente por não ter movimento nenhum.
    #
    # Dois saldos, como em totais_produto: PROD_SALDO é o que a tela do
    # balcão lê, SOMA_LOTES é o que a comparação com o SNGPC usa. Mostrar
    # os dois evita decidir desmarcar olhando o número errado.
    "controlados_em_estoque": """
        SELECT P.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, P.COD_BARRAS,
               P.PSICOTROPICO, P.ANTIMICROBIANO, P.PROD_SALDO, P.PROD_ATIVO,
               (SELECT SUM({EXPRESSAO}) FROM LOTES L
                 WHERE L.PRODUTO_ID = P.PRODUTO_ID) AS SOMA_LOTES
          FROM PRODUTOS P
         WHERE {CONTROLADO}
         ORDER BY P.PRODUTO
    """,

    # --- cadastro de um produto, pelo nome (--produto) ---
    # O CAST é o mesmo cuidado das outras: sem ele o fdb reclama que o
    # parâmetro é maior que a coluna e a busca morre antes de rodar.
    "produtos_por_nome": """
        SELECT P.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, P.COD_BARRAS,
               P.PSICOTROPICO, P.ANTIMICROBIANO
          FROM PRODUTOS P
         WHERE UPPER(CAST(P.PRODUTO AS VARCHAR(500))) LIKE ?
         ORDER BY P.PRODUTO
    """,

    # quem é controlado, para filtrar o inventário do SNGPC pelo mesmo
    # critério das vendas: PSICOTROPICO='S' OU ANTIMICROBIANO='S'
    "produtos_controlados": """
        SELECT PRODUTO_ID, PRODUTO, REGISTRO_MS, COD_BARRAS, PSICOTROPICO, ANTIMICROBIANO
          FROM PRODUTOS
    """,

    # --- saldo por lote no Digifarma ---
    # A coluna e a EXPRESSÃO são montadas em tempo de execução; veja
    # detectar_coluna_saldo() e montar_expressao_saldo(). {EXPRESSAO} e
    # {FILTROS} são trocados antes de executar.
    #
    # LOTES é tabela de MOVIMENTO: cada entrada de nota gera uma linha, e
    # ENTRADA_SAIDA diz se aquela linha soma ou subtrai (a consulta
    # entradas_pendentes, acima, já filtra por 'E'). Somar a coluna crua,
    # sem sinal, devolvia o total comprado na vida do lote em vez do saldo —
    # era daí que saíam 200 comprimidos num lote vencido em 2024.
    "saldo_digifarma": """
        SELECT P.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, P.COD_BARRAS,
               L.NUM_LOTE, L.LOTE_VENCIMENTO,
               SUM({EXPRESSAO}) AS SALDO
          FROM LOTES L
          JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID)
         WHERE {CONTROLADO}
               {FILTROS}
         GROUP BY P.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, P.COD_BARRAS,
                  L.NUM_LOTE, L.LOTE_VENCIMENTO
    """,

    # --- baixas por lote, para o modo "movimento" ---
    # A venda de controlado NÃO passa por LOTES: ela fica em
    # ITEM_VENDAS_LOTES. Sem descontar isto, o lote nunca baixa.
    "vendas_por_lote": """
        SELECT P.REGISTRO_MS, IVL.NUM_LOTE, SUM(IVL.QUANTIDADE) AS QUANTIDADE
          FROM ITEM_VENDAS_LOTES IVL
          JOIN ITEM_VENDAS I ON (I.VENDA_NOTA_ID = IVL.VENDA_NOTA_ID)
                            AND (I.ITEM_VENDA_ID = IVL.ITEM_VENDA_ID)
                            AND (I.PRODUTO_ID = IVL.PRODUTO_ID)
                            AND ((I.CANCELADO = 'N') OR (I.CANCELADO IS NULL))
          JOIN CAB_VENDAS C ON (C.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
          JOIN PRODUTOS P ON (P.PRODUTO_ID = I.PRODUTO_ID)
         WHERE {VENDA_PAGA}
           AND {CONTROLADO}
         GROUP BY P.REGISTRO_MS, IVL.NUM_LOTE
    """,

    "perdas_por_lote": """
        SELECT P.REGISTRO_MS, PP.LOTE AS NUM_LOTE, SUM(PP.QUANTIDADE) AS QUANTIDADE
          FROM PERDAS_PSICOTROPICOS PP
          JOIN PRODUTOS P ON (P.PRODUTO_ID = PP.PRODUTO_ID)
         WHERE {CONTROLADO}
         GROUP BY P.REGISTRO_MS, PP.LOTE
    """,

    # --- quando cada lote entrou, e por qual nota ---
    # Comparar a nota com ULT_ENTRADA_CAB_NOTA_ID diz se aquela entrada já
    # foi transmitida. Um lote que o SNGPC não tem mas cuja nota já passou
    # pelo ponteiro não é pendência de escrituração: ou o envio daquele
    # período foi recusado, ou o inventário da ANVISA não veio inteiro.
    "entradas_por_lote": """
        SELECT P.REGISTRO_MS, L.NUM_LOTE,
               MAX(C.CAB_NOTA_ID) AS CAB_NOTA_ID,
               MAX(C.DATA_RECEBIMENTO) AS DATA
          FROM LOTES L
          JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID)
          JOIN CAB_NOTAS C ON (C.CAB_NOTA_ID = L.CAB_NOTA_ID)
         WHERE {CONTROLADO}
           AND C.ENTRADA_SAIDA = 'E'
         GROUP BY P.REGISTRO_MS, L.NUM_LOTE
    """,

    # --- diagnóstico: TUDO que existe sobre um lote (--linhas) ---
    # SELECT * sem join: aqui o que interessa são as colunas de LOTES como
    # elas são, inclusive as que o agente ainda não conhece.
    "linhas_do_lote": """
        SELECT * FROM LOTES L
         WHERE UPPER(CAST(L.NUM_LOTE AS VARCHAR(500))) = ?
    """,

    "vendas_do_lote": """
        SELECT C.VENDA_NOTA_ID,
               CAST(C.VENDA_DATA_HORA AS DATE) AS DATA,
               IVL.QUANTIDADE, I.CANCELADO,
               (C.VENDA_RECEBIDO + C.SUBSIDIO + COALESCE(C.SUBSIDIO_ASSEFAZ, 0)) AS RECEBIDO
          FROM ITEM_VENDAS_LOTES IVL
          JOIN ITEM_VENDAS I ON (I.VENDA_NOTA_ID = IVL.VENDA_NOTA_ID)
                            AND (I.ITEM_VENDA_ID = IVL.ITEM_VENDA_ID)
                            AND (I.PRODUTO_ID = IVL.PRODUTO_ID)
          JOIN CAB_VENDAS C ON (C.VENDA_NOTA_ID = I.VENDA_NOTA_ID)
         WHERE UPPER(CAST(IVL.NUM_LOTE AS VARCHAR(500))) = ?
         ORDER BY C.VENDA_NOTA_ID
    """,

    # --- entradas de um lote, com a nota e a data (--negativos) ---
    # LEFT JOIN em CAB_NOTAS: lote cuja nota sumiu do banco continua sendo
    # entrada, e é justamente o caso que interessa investigar.
    "entradas_do_lote": """
        SELECT P.REGISTRO_MS, C.CAB_NOTA_ID, C.NOTA_FISCAL, C.DATA_RECEBIMENTO,
               {COLUNAS}
          FROM LOTES L
          JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID)
          LEFT JOIN CAB_NOTAS C ON (C.CAB_NOTA_ID = L.CAB_NOTA_ID)
         WHERE UPPER(CAST(L.NUM_LOTE AS VARCHAR(500))) = ?
    """,

    # --- diagnóstico: linhas cruas de LOTES de um produto (--saldo) ---
    # {COLUNAS} é montado com as colunas que existem na LOTES desta
    # instalação; um SELECT * traria junto as de PRODUTOS, e uma coluna de
    # mesmo nome nas duas tabelas estragaria a conta.
    # O CAST não é enfeite: o fdb dimensiona o parâmetro do LIKE pelo
    # tamanho declarado da coluna, e REGISTRO_MS é VARCHAR(13) — procurar
    # "ESCITALOPRAM" (14 com os %) estourava antes de chegar ao banco.
    "lotes_detalhe": """
        SELECT P.PRODUTO, P.REGISTRO_MS, {COLUNAS}
          FROM LOTES L
          JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID)
         WHERE UPPER(CAST(P.PRODUTO AS VARCHAR(500))) LIKE ?
            OR CAST(P.REGISTRO_MS AS VARCHAR(500)) LIKE ?
            OR UPPER(CAST(L.NUM_LOTE AS VARCHAR(500))) LIKE ?
    """,
}

# candidatas a coluna de saldo por lote, em ordem de preferência.
# COLUNAS_SALDO já é o saldo remanescente do lote: soma direto.
# COLUNAS_MOVIMENTO é a quantidade de CADA movimento: o saldo só sai
# depois de descontar vendas, perdas e saídas.
#
# LOTE_QUANTIDADE encabeça a lista porque é o nome real no Digifarma6.fdb,
# confirmado com --colunas LOTES na Drogaria Humanae. Ela é o saldo que o
# Digifarma mostra na tela, já com as baixas que não passam por venda nem
# por perda — o vencido que sai do estoque, por exemplo. Reconstruir isso
# a partir das compras dá números inventados: o lote 3G4313 tem 63
# comprados, 3 vendidos e LOTE_QUANTIDADE = 0.
# O critério de receita entra nas consultas por aqui, num lugar só. Escrever
# a mesma condição em três SELECTs foi exatamente como o critério errado
# sobreviveu tanto tempo: consertar um e esquecer os outros dois é fácil
# demais quando o texto está repetido.
#
# A ordem importa: {DE_VENDA} e os JOINs entram antes, e só depois as
# condições — senão um pedaço trocado poderia trazer outro marcador junto e
# ficar sem substituir.
# O M.S. que vai para a ANVISA numa venda é o da LINHA DE LOTE
# (ITEM_VENDAS_LOTES.REGISTRO_MS, a coluna "Registro MS" da grade de lotes do
# Verificador SNGPC), não o do cadastro do produto. Em 20/10 a OLANZAPINA do
# cadastro da Aché saiu com o lote 2508169 no M.S. da Biosintética, e o
# agente pôs o -2 na Aché: as duas linhas viraram divergência, sendo que
# depois do envio tudo fecha. Começa no M.S. do produto (o que sempre foi) e
# passa ao da linha só quando a coluna existe: usar_ms_do_lote_da_venda().
SQL_MS_DA_VENDA = 'P.REGISTRO_MS AS REGISTRO_MS /* ms da venda */'
SQL_MS_DA_VENDA_LOTE = ("COALESCE(NULLIF(TRIM(IVL.REGISTRO_MS), ''), P.REGISTRO_MS) "
                        "AS REGISTRO_MS /* ms da venda */")

PEDACOS_SQL = (
    ('{MS_DA_VENDA}', SQL_MS_DA_VENDA),
    ('{DE_VENDA}', SQL_DE_VENDA),
    ('{LOTE_DA_VENDA}', SQL_LOTE_DA_VENDA),
    ('{JOIN_RECEITA}', SQL_JOIN_RECEITA),
    ('{RECEITA}', SQL_RECEITA_LANCADA),
    ('{VENDA_PAGA}', SQL_VENDA_PAGA),
    ('{CONTROLADO}', SQL_CONTROLADO),
)

for _nome, _sql in list(CONSULTAS.items()):
    for _marca, _texto in PEDACOS_SQL:
        if _marca in _sql:
            _sql = _sql.replace(_marca, _texto)
    CONSULTAS[_nome] = _sql

COLUNAS_SALDO = ('LOTE_QUANTIDADE', 'QUANTIDADE_LOTE', 'SALDO', 'SALDO_LOTE',
                 'SALDO_ATUAL', 'ESTOQUE', 'ESTOQUE_ATUAL', 'QUANTIDADE_ATUAL',
                 'QTD_ATUAL', 'QUANTIDADE_ESTOQUE', 'QUANTIDADE_ATU', 'QTD_SALDO')
COLUNAS_MOVIMENTO = ('QUANTIDADE', 'QUANTIDADE_COMPRA', 'QTDE', 'QTD',
                     'QUANTIDADE_ENTRADA')

TABELAS_ESPERADAS = [
    'SNGPC', 'CONFIG', 'PRODUTOS', 'CAB_VENDAS', 'ITEM_VENDAS',
    'ITEM_VENDAS_LOTES', 'VENDAS_PSICOTROPICOS', 'CAB_NOTAS',
    'ITEM_NOTAS', 'LOTES', 'PERDAS_PSICOTROPICOS', 'VENDEDORES',
    'FORNECEDORES', 'INVENTARIO_SNGPC',
]


# ============================================================
# INFRAESTRUTURA
# ============================================================
def registrar(texto):
    carimbo = datetime.datetime.now().strftime('%d/%m/%Y %H:%M:%S')
    linha = '[%s] %s' % (carimbo, texto)
    print(linha)
    try:
        with open(ARQUIVO_LOG, 'a', encoding='utf-8') as f:
            f.write(linha + '\n')
    except Exception:
        pass


def carregar_config():
    config = dict(CONFIG_PADRAO)
    if os.path.exists(ARQUIVO_CONFIG):
        with open(ARQUIVO_CONFIG, encoding='utf-8') as f:
            config.update(json.load(f))
        # chave_firebase sempre mora ao lado deste arquivo; se a pasta
        # tiver sido movida/renomeada desde a última instalação, o
        # caminho absoluto salvo no agente_config.json fica obsoleto.
        if not os.path.exists(config['chave_firebase']):
            padrao = os.path.join(PASTA, 'chave-firebase.json')
            if os.path.exists(padrao):
                config['chave_firebase'] = padrao
    else:
        with open(ARQUIVO_CONFIG, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        registrar('Criei %s com os valores padrão. Confira antes de agendar.' % ARQUIVO_CONFIG)
    return config


def ponteiro_de_venda(ponteiros, config, avisar=True):
    """O ponteiro da última venda transmitida, com o remendo do config.

    Envio feito por OUTRA máquina não avança o ponteiro daqui: o Digifarma
    continua oferecendo as mesmas vendas como pendentes, o agente desconta
    de novo o que a ANVISA já descontou, e a divergência incha. O config
    transmitido_ate_venda cobre esse buraco enquanto o ponteiro não é
    acertado — só para CIMA, para nunca esconder venda que o Digifarma
    ainda considera pendente, e sempre dito no log: ponteiro remendado à
    mão é coisa que precisa aparecer."""
    do_banco = int(numero(ponteiros.get('ULT_SAIDA_VENDA_NOTA_ID')))
    forcado = int(numero((config or {}).get('transmitido_ate_venda')))
    if forcado > do_banco:
        if avisar:
            registrar('Config transmitido_ate_venda=%d: tratando como enviado tudo '
                      'até a venda %d (o Digifarma ainda diz %d). Volte para 0 '
                      'quando o ponteiro do Digifarma for acertado.'
                      % (forcado, forcado, do_banco))
        return forcado, True
    return do_banco, False


def conectar_firebird(config):
    try:
        import fdb
    except ImportError:
        raise SystemExit('Falta a biblioteca fdb. Rode: pip install fdb')
    conexao = fdb.connect(
        dsn=config['banco'],
        user=config['usuario'],
        password=config['senha'],
        charset=config['charset'],
    )
    usar_ms_do_lote_da_venda(conexao)
    return conexao


def usar_ms_do_lote_da_venda(conexao):
    """Troca o M.S. das vendas que vão para a ANVISA pelo da linha de lote,
    se ITEM_VENDAS_LOTES tiver REGISTRO_MS. Sem a coluna (ou sem conseguir
    perguntar), fica o do produto: consulta que quebra apagaria a fila."""
    try:
        tem = 'REGISTRO_MS' in colunas_da_tabela(conexao, 'ITEM_VENDAS_LOTES')
    except Exception as e:
        registrar('Não consegui ver as colunas de ITEM_VENDAS_LOTES: %s' % e)
        tem = False
    if not tem and SQL_MS_DA_VENDA_LOTE not in CONSULTAS['saidas_pendentes']:
        registrar('ITEM_VENDAS_LOTES sem REGISTRO_MS: a venda conta no M.S. do '
                  'cadastro do produto, não no da linha de lote.')
    de, para = ((SQL_MS_DA_VENDA, SQL_MS_DA_VENDA_LOTE) if tem
                else (SQL_MS_DA_VENDA_LOTE, SQL_MS_DA_VENDA))
    for nome in ('saidas_pendentes', 'saidas_periodo'):
        CONSULTAS[nome] = CONSULTAS[nome].replace(de, para)
    return tem


def conectar_firebase(config):
    try:
        import firebase_admin
        from firebase_admin import credentials, db
    except ImportError:
        raise SystemExit('Falta a biblioteca firebase-admin. Rode: pip install firebase-admin')

    if not os.path.exists(config['chave_firebase']):
        raise SystemExit(
            'Não achei %s.\n'
            'Console do Firebase > Configurações do projeto > Contas de serviço >\n'
            'Gerar nova chave privada. Salve o arquivo com esse nome nesta pasta.\n'
            'Ele NUNCA vai para o GitHub.' % config['chave_firebase'])

    if not firebase_admin._apps:
        firebase_admin.initialize_app(
            credentials.Certificate(config['chave_firebase']),
            {
                'databaseURL': config['url_banco'],
                # o agente escreve como este UID; ele precisa estar
                # em farmacia/agentes para as regras deixarem passar
                'databaseAuthVariableOverride': {'uid': config['uid_agente']},
            })
    return db


def consultar(conexao, sql, parametros=()):
    cursor = conexao.cursor()
    try:
        cursor.execute(sql, parametros)
        colunas = [d[0].strip().upper() for d in cursor.description]
        return [dict(zip(colunas, linha)) for linha in cursor.fetchall()]
    finally:
        # sem isto o cursor da consulta que falhou fica pendurado na
        # transação, e o erro de verdade morre escondido atrás de um
        # "attempt to reclose a closed cursor" na hora de fechar
        try:
            cursor.close()
        except Exception:
            pass


def executar(conexao, sql, parametros=()):
    """A ÚNICA função deste arquivo que escreve no Digifarma.

    Está sozinha de propósito: quem for auditar o que este agente altera no
    banco da farmácia lê esta função e as poucas chamadas dela, não o
    arquivo inteiro. Devolve quantas linhas foram afetadas."""
    cursor = conexao.cursor()
    try:
        cursor.execute(sql, parametros)
        afetadas = cursor.rowcount
        conexao.commit()
        return afetadas
    except Exception:
        conexao.rollback()
        raise
    finally:
        try:
            cursor.close()
        except Exception:
            pass


def fechar(conexao):
    """Fechar conexão não pode estourar por cima do erro que interessa."""
    try:
        conexao.close()
    except Exception as e:
        registrar('Aviso ao fechar a conexão com o Firebird: %s' % e)


def texto(valor):
    if valor is None:
        return ''
    if isinstance(valor, (datetime.date, datetime.datetime)):
        return valor.strftime('%Y-%m-%d')
    return str(valor).strip()


def texto_hora(valor):
    """Como texto(), mas guarda a HORA. O texto() corta tudo em AAAA-MM-DD,
    e a hora da venda é justamente o que se quer ver no acompanhamento."""
    if valor is None:
        return ''
    if isinstance(valor, datetime.datetime):
        return valor.isoformat(timespec='seconds')
    if isinstance(valor, datetime.date):
        return valor.isoformat()
    return str(valor).strip()


def numero(valor):
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return 0.0


# ============================================================
# XML
# ============================================================
XML_DE_ENVIO = ('SNGPC.XML', 'MOVIMENTACAO.XML', 'sngpc.zip')


def arquivar_xml(config):
    """Copia o XML da última transmissão para enviados\\sngpc_AAAA-MM-DD.xml.

    O Digifarma sobrescreve SNGPC.XML a cada envio, então sem essa cópia
    o histórico se perde. Devolve o caminho do arquivo arquivado."""
    pasta = config['pasta_xml']
    if not os.path.isdir(pasta):
        registrar('Pasta do XML não encontrada: %s' % pasta)
        return None
    destino = arquivar_de(pasta, os.path.join(pasta, 'enviados'))
    if destino is False:
        registrar('Nenhum XML de envio em %s' % pasta)
        return None
    return destino


def arquivar_de(pasta, destino_pasta, sufixo=''):
    """O XML de envio de `pasta` vira destino_pasta\\sngpc_AAAA-MM-DD<sufixo>.xml.
    False quando não há XML de envio; None quando o .zip não tem XML.

    O sufixo é o nome do computador que enviou: os envios do caixa e do
    farmacêutico caem no mesmo enviados\\ do servidor sem sobrescrever o
    envio do mesmo dia feito no servidor, e quem lê pela data (os 10
    caracteres depois de "sngpc_") não muda nada."""
    origem = None
    for nome in XML_DE_ENVIO:
        caminho = os.path.join(pasta, nome)
        if os.path.exists(caminho):
            origem = caminho
            break
    if not origem:
        return False

    hora = os.path.getmtime(origem)
    data = datetime.datetime.fromtimestamp(hora).strftime('%Y-%m-%d')
    os.makedirs(destino_pasta, exist_ok=True)
    destino = os.path.join(destino_pasta, 'sngpc_%s%s.xml' % (data, sufixo))
    novo = not os.path.exists(destino) or hora > os.path.getmtime(destino)

    if origem.lower().endswith('.zip'):
        import zipfile
        with zipfile.ZipFile(origem) as z:
            nomes = [n for n in z.namelist() if n.lower().endswith('.xml')]
            if not nomes:
                return None
            with z.open(nomes[0]) as f, open(destino, 'wb') as saida:
                shutil.copyfileobj(f, saida)
        # a hora do envio, não a da cópia: é por ela que se acha o mais novo
        os.utime(destino, (hora, hora))
    elif novo:
        shutil.copy2(origem, destino)

    if novo:
        # sem esta linha, o log não diz se o envio do dia chegou ao servidor
        registrar('XML de envio arquivado: %s (gerado em %s).' % (
            os.path.basename(destino),
            datetime.datetime.fromtimestamp(hora).strftime('%d/%m/%Y %H:%M')))
    arquivar_zip(pasta, destino_pasta, sufixo)
    return destino


def arquivar_zip(pasta, destino_pasta, sufixo=''):
    """Guarda o sngpc.zip do envio como enviados\\sngpc_AAAA-MM-DD<sufixo>.zip.

    É o arquivo que vai para a API da ANVISA, e o hash de identificação pode
    ser dele e não do XML: sem guardar os bytes do zip, essa conta nunca
    poderia ser testada. Só copia; falhar aqui não atrapalha o XML."""
    origem = os.path.join(pasta, 'sngpc.zip')
    try:
        if not os.path.exists(origem):
            return None
        hora = os.path.getmtime(origem)
        data = datetime.datetime.fromtimestamp(hora).strftime('%Y-%m-%d')
        destino = os.path.join(destino_pasta, 'sngpc_%s%s.zip' % (data, sufixo))
        if not os.path.exists(destino) or hora > os.path.getmtime(destino):
            shutil.copy2(origem, destino)
        return destino
    except OSError as e:
        registrar('Não consegui guardar o sngpc.zip: %s' % e)
        return None


# ------------------------------------------------------------
# XML dos outros computadores (spec 2026-10-16-xml-dos-outros-computadores)
# ------------------------------------------------------------
# O caixa e o computador do farmacêutico também transmitem, e o Digifarma
# grava o SNGPC.XML no disco de quem enviou. O COMPARTILHAR_XML.bat, rodado
# uma vez em cada um, compartilha essa pasta SOMENTE LEITURA, só para o IP
# do servidor, para um usuário próprio. Aqui o agente só lê.
PASTA_REDE_XML = 'SNGPC_XML$'
USUARIO_REDE_XML = 'leitor_sngpc'
COMPUTADORES_REDE_MAX = 5
NET_SEGUNDOS = 20  # computador desligado não pode segurar a sincronização
# Só o nome: /user:IP\\leitor_sngpc não autentica conta local, o domínio
# tem de ser o nome do computador (é o que o .bat mostra).
NOME_DE_COMPUTADOR = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,14}$')


def rodar_net(argumentos, segredos=(), rodar=None):
    """(código, saída) do `net`, com os segredos tirados da saída."""
    import subprocess
    rodar = rodar or subprocess.run
    try:
        r = rodar(['net'] + list(argumentos), capture_output=True, timeout=NET_SEGUNDOS,
                  stdin=subprocess.DEVNULL,
                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        # o texto do TimeoutExpired traz a linha de comando, com a senha:
        # nem ele nem o encadeamento (from None) podem chegar ao log
        raise RuntimeError('o computador não respondeu em %d s' % NET_SEGUNDOS) from None
    except OSError as e:
        raise RuntimeError('não consegui rodar o net (%s)' % type(e).__name__) from None
    # o net escreve na página de código do console (OEM), não na do Windows
    codificacao = 'oem' if sys.platform == 'win32' else 'utf-8'
    def ler(b):
        return b.decode(codificacao, errors='replace') if isinstance(b, bytes) else (b or '')
    r.stdout, r.stderr = ler(r.stdout), ler(r.stderr)
    saida = ' '.join(((r.stdout or '') + ' ' + (r.stderr or '')).split())
    for segredo in segredos:
        if segredo:
            saida = saida.replace(segredo, '***')
    return r.returncode, saida[:200]


def xml_de_um_computador(computador, senha, destino_pasta, rodar=None):
    """Conecta em \\\\COMPUTADOR\\SNGPC_XML$, arquiva o XML de envio de lá
    e desconecta. Sem gravar credencial no Windows (/persistent:no)."""
    if not NOME_DE_COMPUTADOR.match(computador or ''):
        raise RuntimeError('nome de computador inválido: use o nome que o '
                           'COMPARTILHAR_XML.bat mostrou')
    unc = '\\\\%s\\%s' % (computador, PASTA_REDE_XML)
    rodar_net(['use', unc, '/delete', '/y'], rodar=rodar)
    codigo, saida = rodar_net(
        ['use', unc, senha, '/user:%s\\%s' % (computador, USUARIO_REDE_XML),
         '/persistent:no'], [senha], rodar)
    if codigo != 0:
        raise RuntimeError('não conectei em %s (%s)' % (computador, saida or 'sem mensagem'))
    try:
        caminho = arquivar_de(unc, destino_pasta, '_' + computador.upper().replace('.', '-'))
    finally:
        rodar_net(['use', unc, '/delete', '/y'], rodar=rodar)
    return caminho or None


def copiar_xml_da_rede(config, rodar=None):
    """Traz o XML de envio de cada computador cadastrado. Devolve
    ([arquivos trazidos], [situação por computador, sem senha])."""
    itens = [i for i in (config.get('pastas_xml_rede') or []) if isinstance(i, dict)]
    if not itens:
        return [], []
    destino = os.path.join(config.get('pasta_xml') or PASTA, 'enviados')
    trazidos, situacao = [], []
    for item in itens[:COMPUTADORES_REDE_MAX]:
        computador = texto(item.get('computador')).strip().upper()
        senha = texto(item.get('senha'))
        linha = {'computador': computador,
                 'em': datetime.datetime.now().isoformat(timespec='seconds')}
        try:
            caminho = xml_de_um_computador(computador, senha, destino, rodar)
            linha.update(ok=True, arquivo=os.path.basename(caminho) if caminho else None)
            if caminho:
                trazidos.append(caminho)
        except Exception as e:
            erro = texto(e).replace(senha, '***') if senha else texto(e)
            registrar('XML de %s: %s' % (computador, erro))
            linha.update(ok=False, erro=erro[:200])
        situacao.append(linha)
    return trazidos, situacao


def guardar_pasta_rede(config, computador, senha, testar=None):
    """O botão do app: cadastra (com senha) ou tira (senha vazia) um
    computador. Só cadastra depois de conseguir ler o XML de lá."""
    testar = testar or xml_de_um_computador
    computador = texto(computador).strip().upper()
    if not NOME_DE_COMPUTADOR.match(computador):
        raise RuntimeError('nome de computador inválido: "%s"' % computador[:20])
    atual = {}
    if os.path.exists(ARQUIVO_CONFIG):
        with open(ARQUIVO_CONFIG, encoding='utf-8') as f:
            atual = json.load(f)
    lista = [i for i in (atual.get('pastas_xml_rede') or [])
             if isinstance(i, dict) and texto(i.get('computador')).upper() != computador]
    if senha:
        if len(lista) >= COMPUTADORES_REDE_MAX:
            raise RuntimeError('já há %d computadores cadastrados' % COMPUTADORES_REDE_MAX)
        try:
            caminho = testar(computador, senha,
                             os.path.join(config.get('pasta_xml') or PASTA, 'enviados'))
        except Exception as e:
            raise RuntimeError(texto(e).replace(senha, '***')) from None
        lista.append({'computador': computador, 'senha': senha})
        recado = ('%s cadastrado: o agente traz o XML de lá a cada sincronização. %s'
                  % (computador, 'Último envio de lá: %s.' % os.path.basename(caminho)
                     if caminho else 'Ainda não há XML de envio na pasta de lá.'))
    else:
        recado = '%s tirado da lista: o agente não lê mais o XML de lá.' % computador
    atual['pastas_xml_rede'] = lista
    with open(ARQUIVO_CONFIG + '.novo', 'w', encoding='utf-8') as f:
        json.dump(atual, f, indent=2, ensure_ascii=False)
    os.replace(ARQUIVO_CONFIG + '.novo', ARQUIVO_CONFIG)
    config['pastas_xml_rede'] = lista
    return recado


# ============================================================
# COLETA
# ============================================================
def colunas_da_tabela(conexao, tabela):
    linhas = consultar(conexao, """
        SELECT TRIM(RF.RDB$FIELD_NAME) AS CAMPO
          FROM RDB$RELATION_FIELDS RF
         WHERE RF.RDB$RELATION_NAME = ?
         ORDER BY RF.RDB$FIELD_POSITION
    """, (tabela.upper(),))
    return [str(l['CAMPO']).strip().upper() for l in linhas]


# Como se chama o vendedor na CAB_VENDAS e a distribuidora na CAB_NOTAS
# muda de instalação para instalação do Digifarma. O projeto já aprendeu a
# não escrever esse nome à mão quando foi atrás do saldo da LOTES: errar o
# nome não dá erro, dá coluna que não existe e consulta que nunca roda.
COLUNAS_VENDEDOR = ('VENDEDOR_ID', 'VENDEDOR', 'FUNCIONARIO_ID',
                    'OPERADOR_ID', 'USUARIO_ID', 'OPERADOR', 'USUARIO')
COLUNAS_FORNECEDOR = ('FORNECEDOR_ID', 'FORNECEDOR', 'EMITENTE_ID',
                      'EMITENTE', 'DISTRIBUIDOR_ID')

# Quando nenhuma candidata casa, é por aqui que o agente ainda tenta: as
# colunas da tabela com cara de pessoa ou de empresa. A lista de nomes
# exatos acima existe para acertar em cheio; esta existe para não deixar a
# tela em branco quando a instalação chamou o campo de outra coisa.
#
# Radical inteiro, não prefixo curto: 'VEND' casaria com VENDA_NOTA_ID e
# VENDA_DATA_HORA dentro da própria CAB_VENDAS, e a tela mostraria o número
# da venda como se fosse o nome de quem atendeu. Um teste pegou isso antes
# de sair daqui. 'TRANSPORT' ficou de fora pelo mesmo cuidado: a
# transportadora não é a distribuidora.
PISTAS_VENDEDOR = ('VENDEDOR', 'FUNCIONARIO', 'OPERADOR', 'USUARIO',
                   'ATENDENTE', 'COLABORADOR', 'BALCONISTA', 'CAIXA')
PISTAS_FORNECEDOR = ('FORNECEDOR', 'FORNEC', 'EMITENTE', 'DISTRIBUIDOR')
PARECEM_GENTE = PISTAS_VENDEDOR + PISTAS_FORNECEDOR

# o campo que serve de nome na tabela de apoio, em ordem de preferência:
# quem atende reconhece "Distrimed" antes de "DISTRIMED COM. DE MEDIC. LTDA"
COLUNAS_NOME = ('NOME_FANTASIA', 'FANTASIA', 'APELIDO', 'NOME',
                'RAZAO_SOCIAL', 'DESCRICAO')


def colunas_de_nome(raiz):
    """Os nomes de coluna que podem guardar o nome, em ordem de preferência.

    A última é a RAIZ do próprio campo, e é ela que resolveu o caso real: o
    Digifarma nomeia a coluna de nome com o singular da tabela, e a prova
    estava à vista o tempo todo — toda consulta deste agente lê
    PRODUTOS.PRODUTO, não PRODUTOS.NOME. Então FORNECEDORES guarda o nome em
    FORNECEDOR, e VENDEDORES em VENDEDOR.

    Fica por último porque, onde as duas existem, NOME_FANTASIA é o que a
    farmácia reconhece: "Distrimed" antes de "DISTRIMED COM. DE MEDIC.
    LTDA"."""
    return COLUNAS_NOME + (raiz,)


def campos_por_tabela(conexao):
    """{TABELA: {CAMPOS}} de tudo que não é do sistema, numa consulta só."""
    mapa = {}
    linhas = consultar(conexao, """
        SELECT TRIM(RF.RDB$RELATION_NAME) AS TABELA,
               TRIM(RF.RDB$FIELD_NAME) AS CAMPO
          FROM RDB$RELATION_FIELDS RF
          JOIN RDB$RELATIONS R ON (R.RDB$RELATION_NAME = RF.RDB$RELATION_NAME)
         WHERE COALESCE(R.RDB$SYSTEM_FLAG, 0) = 0
    """)
    for l in linhas:
        mapa.setdefault(str(l['TABELA']).strip().upper(), set()).add(
            str(l['CAMPO']).strip().upper())
    return mapa


# Como se chama a chave de acesso da NF-e na CAB_NOTAS.
#
# NFE_ID_NOTA veio da CAB_NOTAS real, lida em 26/08: na NF-e o atributo Id
# do infNFe é a palavra "NFe" seguida da chave de 44 dígitos, e o
# cnpj_da_chave já ignora o que não é dígito. NFE_CHAVE_NFE_REF fica de
# fora de propósito: é chave de nota REFERENCIADA, de outra nota.
COLUNAS_CHAVE_NFE = ('CHAVE_NFE', 'CHAVE_ACESSO', 'NFE_CHAVE', 'CHAVE',
                     'CHAVE_DANFE', 'NFE_CHAVE_ACESSO', 'DANFE_CHAVE',
                     'NFE_ID_NOTA')


def cnpj_da_chave(chave):
    """O CNPJ do emitente sai da PRÓPRIA chave, sem consultar nada.

    A farmácia pediu para buscar o fornecedor no portal da NF-e. Não dá: a
    consulta pública de lá exige captcha, que existe justamente para
    impedir automação — e não é preciso. A chave de acesso tem 44 dígitos
    com layout fixo, e do 7º ao 20º está o CNPJ de quem emitiu. Isso é
    aritmética, não rede: funciona offline e não depende de site nenhum.

    Devolve '' quando não são 44 dígitos, em vez de recortar lixo."""
    digitos = re.sub(r'\D', '', texto(chave))
    if len(digitos) != 44:
        return ''
    return digitos[6:20]


def cnpj_bonito(cnpj):
    d = re.sub(r'\D', '', texto(cnpj))
    if len(d) != 14:
        return texto(cnpj)
    return '%s.%s.%s/%s-%s' % (d[:2], d[2:5], d[5:8], d[8:12], d[12:])


def nome_no_xml_da_nfe(pasta, chave):
    """O nome do emitente lido do XML da própria nota, quando ele está no
    servidor. É o dado de verdade — o CNPJ identifica, o xNome nomeia.

    O arquivo costuma se chamar pela chave. Procura por isso e lê a tag
    xNome de dentro do bloco emit; sem o bloco, o primeiro xNome seria o do
    destinatário, que é a própria farmácia."""
    digitos = re.sub(r'\D', '', texto(chave))
    if len(digitos) != 44 or not pasta or not os.path.isdir(pasta):
        return ''
    for raiz, _, arquivos in os.walk(pasta):
        for nome in arquivos:
            if digitos not in nome or not nome.lower().endswith('.xml'):
                continue
            try:
                with open(os.path.join(raiz, nome), encoding='utf-8',
                          errors='replace') as f:
                    bruto = f.read()
            except OSError:
                continue
            emit = re.search(r'<emit\b.*?</emit>', bruto, re.S)
            achado = re.search(r'<xNome>(.*?)</xNome>',
                               emit.group(0) if emit else '', re.S)
            if achado:
                return achado.group(1).strip()
    return ''


def chaves_estrangeiras(conexao):
    """{(TABELA, CAMPO): (TABELA_ALVO, CAMPO_ALVO)} declaradas no banco.

    O palpite pelo nome levou até aqui e parou: VENDEDOR_ID e FORNECEDOR_ID
    existem e estão preenchidos, e mesmo assim a tela mostra o código —
    porque o cadastro que dá o nome não se chama do jeito que eu supus.

    A chave estrangeira é o próprio banco dizendo para onde aquele código
    aponta. Onde ela existe, não há o que adivinhar. Onde não existe (banco
    legado costuma não declarar), a busca por nome continua valendo."""
    try:
        linhas = consultar(conexao, """
            SELECT TRIM(RC.RDB$RELATION_NAME) AS TABELA,
                   TRIM(SG.RDB$FIELD_NAME) AS CAMPO,
                   TRIM(RC2.RDB$RELATION_NAME) AS ALVO,
                   TRIM(SG2.RDB$FIELD_NAME) AS CAMPO_ALVO
              FROM RDB$RELATION_CONSTRAINTS RC
              JOIN RDB$REF_CONSTRAINTS REF
                ON (REF.RDB$CONSTRAINT_NAME = RC.RDB$CONSTRAINT_NAME)
              JOIN RDB$RELATION_CONSTRAINTS RC2
                ON (RC2.RDB$CONSTRAINT_NAME = REF.RDB$CONST_NAME_UQ)
              JOIN RDB$INDEX_SEGMENTS SG
                ON (SG.RDB$INDEX_NAME = RC.RDB$INDEX_NAME)
              JOIN RDB$INDEX_SEGMENTS SG2
                ON (SG2.RDB$INDEX_NAME = RC2.RDB$INDEX_NAME)
               AND (SG2.RDB$FIELD_POSITION = SG.RDB$FIELD_POSITION)
             WHERE RC.RDB$CONSTRAINT_TYPE = 'FOREIGN KEY'
        """)
    except Exception as e:
        registrar('Não consegui ler as chaves estrangeiras: %s' % e)
        return {}
    return {(texto(l.get('TABELA')).upper(), texto(l.get('CAMPO')).upper()):
            (texto(l.get('ALVO')).upper(), texto(l.get('CAMPO_ALVO')).upper())
            for l in linhas}


def apoios_tentados(mapa, coluna, pistas=()):
    """Que tabelas foram consideradas e o que faltou em cada uma.

    Sai no diagnóstico quando a tradução não acontece. "Não achei" manda
    abrir o banco; "olhei a FORNECEDORES e ela não tem coluna de nome"
    resolve na hora seguinte."""
    raiz = coluna[:-3] if coluna.endswith('_ID') else coluna
    exatas = [raiz, raiz + 'S', raiz + 'ES']
    soltas = sorted((t for t in mapa
                     if t not in exatas and any(p in t for p in pistas)),
                    key=lambda t: (len(t), t))

    tentadas = []
    for nome_tabela in exatas + soltas:
        apoio = mapa.get(nome_tabela)
        if not apoio:
            continue
        if not any(c in apoio for c in colunas_de_nome(raiz)):
            # QUAIS colunas ela tem. Sem isto o diagnóstico dizia "sem
            # coluna de nome" e a correção seguinte era mais um palpite —
            # foi o que aconteceu com a FORNECEDORES, que guarda o nome em
            # FORNECEDOR e nem por isso deixou de ser recusada.
            tentadas.append('%s (sem coluna de nome; tem %s)'
                            % (nome_tabela, ', '.join(sorted(apoio)[:12])))
        elif not (coluna in apoio
                  or any(c in apoio for c in (raiz + '_ID',) + COLUNAS_CODIGO)):
            tentadas.append('%s (sem chave que case)' % nome_tabela)
    return tentadas


def descobrir_quem(mapa, tabela, candidatas, pistas=(), fks=None):
    """Que coluna guarda a pessoa/empresa, e onde está o nome dela.

    Devolve (coluna, tabela_de_apoio, coluna_do_nome, chave_de_apoio) —
    as três últimas None quando o código não tem para onde ser traduzido, e
    aí o próprio código vai para a tela. Código na tela é feio; nome
    inventado é pior.

    A tabela de apoio sai da RAIZ do campo (FORNECEDOR_ID -> FORNECEDOR,
    FORNECEDORES), não de uma lista de nomes chutados: o banco é quem
    responde, e a resposta vale para qualquer instalação.

    Nenhum nome exato casando, ainda tenta pelas PISTAS. A lista exata
    existe para acertar em cheio; esta segunda volta existe porque a
    farmácia abriu a tela e a distribuidora estava em branco — e "não achei
    a coluna" não é resposta melhor que um CNPJ na tela. Entre as parecidas,
    ganha a que já guarda um nome legível; depois a que é código; por
    último qualquer uma."""
    campos = mapa.get(tabela.upper(), set())
    coluna = next((c for c in candidatas if c in campos), None)
    if not coluna and pistas:
        parecidas = sorted(c for c in campos if any(p in c for p in pistas))
        coluna = (next((c for c in parecidas
                        if any(n in c for n in COLUNAS_NOME)), None)
                  or next((c for c in parecidas if c.endswith('_ID')), None)
                  or (parecidas[0] if parecidas else None))
    if not coluna:
        return None, None, None, None

    # A chave estrangeira ganha de qualquer palpite: é o banco dizendo para
    # onde o código aponta, e não eu supondo pelo nome.
    alvo = (fks or {}).get((tabela.upper(), coluna))
    if alvo:
        nome_tabela, chave = alvo
        rotulo = next((c for c in COLUNAS_NOME if c in mapa.get(nome_tabela, ())),
                      None)
        if rotulo:
            return coluna, nome_tabela, rotulo, chave

    return (coluna,) + tabela_de_apoio(mapa, coluna, pistas)


# Como a tabela de apoio se identifica quando não repete o nome do campo.
COLUNAS_CODIGO = ('ID', 'CODIGO', 'COD')


def tabela_de_apoio(mapa, coluna, pistas=()):
    """Onde mora o nome que traduz o código. Devolve (tabela, nome, chave).

    A farmácia abriu a aba e leu "302" no lugar da distribuidora. O código
    estava certo — a tradução é que não acontecia, porque a busca exigia
    que a tabela de apoio se identificasse pela MESMA coluna da nota. No
    Digifarma real ela se identifica por outra, e o nome ficou lá parado.

    Agora a chave pode ser a mesma coluna, a raiz + _ID, ou um ID/CODIGO
    solto. E a tabela pode ser encontrada pela raiz do campo ou pela pista,
    nessa ordem: nome exato primeiro, e entre os soltos o mais curto —
    FORNECEDORES vem antes de FORNECEDOR_CONTATOS, que traria o nome do
    contato como se fosse o da empresa."""
    raiz = coluna[:-3] if coluna.endswith('_ID') else coluna
    exatas = [raiz, raiz + 'S', raiz + 'ES']
    soltas = sorted((t for t in mapa
                     if t not in exatas and any(p in t for p in pistas)),
                    key=lambda t: (len(t), t))

    for nome_tabela in exatas + soltas:
        apoio = mapa.get(nome_tabela)
        if not apoio:
            continue
        rotulo = next((c for c in colunas_de_nome(raiz) if c in apoio), None)
        if not rotulo:
            continue
        chave = (coluna if coluna in apoio
                 else next((c for c in ((raiz + '_ID',) + COLUNAS_CODIGO)
                            if c in apoio), None))
        if chave:
            return nome_tabela, rotulo, chave
    return None, None, None


def nomes_de_apoio(conexao, tabela, chave, rotulo):
    """{codigo: nome} lido da tabela de apoio. Cadastro de vendedor e de
    fornecedor é curto; cabe inteiro na memória e evita um JOIN montado com
    nome de coluna descoberto em tempo de execução."""
    linhas = consultar(conexao, 'SELECT %s AS CODIGO, %s AS NOME FROM %s'
                                % (chave, rotulo, tabela))
    return {texto(l.get('CODIGO')): texto(l.get('NOME')).strip()
            for l in linhas if texto(l.get('CODIGO'))}


def detectar_coluna_saldo(conexao, config=None):
    """Descobre como se chama o saldo por lote na tabela LOTES e, o que é
    tão importante quanto, o que aquela coluna significa.

    Devolve {'coluna', 'modo', 'campos'}. 'modo' é:
      'saldo'      a coluna já é o que resta do lote — soma direto;
      'movimento'  a coluna é a quantidade de cada movimento — o saldo é
                   apurado descontando vendas, perdas e saídas.

    O agente antigo só procurava o nome e somava. Quando a base não tinha
    coluna de saldo, ele caía em QUANTIDADE/QUANTIDADE_COMPRA e publicava o
    total comprado como se fosse estoque."""
    config = config or {}
    campos = colunas_da_tabela(conexao, 'LOTES')

    escolhida = str(config.get('coluna_saldo') or '').strip().upper()
    if escolhida:
        if escolhida not in campos:
            raise RuntimeError(
                'coluna_saldo do agente_config.json é "%s", que não existe em '
                'LOTES. Campos existentes: %s.' % (escolhida, ', '.join(campos)))
    else:
        escolhida = next((c for c in COLUNAS_SALDO if c in campos), None) \
            or next((c for c in COLUNAS_MOVIMENTO if c in campos), None)

    if not escolhida:
        raise RuntimeError(
            'Não achei a coluna de saldo em LOTES. Campos existentes: %s.\n'
            'Acrescente o nome certo em COLUNAS_SALDO, no topo do agente_auto.py,\n'
            'ou fixe "coluna_saldo" no agente_config.json.' % ', '.join(campos))

    modo = str(config.get('modo_saldo') or 'auto').strip().lower()
    if modo not in ('saldo', 'movimento'):
        modo = 'saldo' if escolhida in COLUNAS_SALDO else 'movimento'

    return {'coluna': escolhida, 'modo': modo, 'campos': campos}


def montar_expressao_saldo(info):
    """A expressão que vai dentro do SUM(). LOTES guarda movimento: sem o
    sinal de ENTRADA_SAIDA, uma devolução ao fornecedor SOMA ao estoque."""
    coluna = 'COALESCE(L.%s, 0)' % info['coluna']
    if 'ENTRADA_SAIDA' not in info['campos']:
        return coluna
    if info['modo'] == 'saldo':
        # o que resta do lote mora na linha da entrada; linha de saída não é saldo
        return "CASE WHEN L.ENTRADA_SAIDA = 'S' THEN 0 ELSE %s END" % coluna
    return "CASE WHEN L.ENTRADA_SAIDA = 'S' THEN -%s ELSE %s END" % (coluna, coluna)


def montar_filtros_lotes(info):
    filtros = []
    if 'CANCELADO' in info['campos']:
        filtros.append("AND ((L.CANCELADO = 'N') OR (L.CANCELADO IS NULL))")
    return '\n               '.join(filtros)


def baixas_por_lote(conexao):
    """Saídas que NÃO passam por LOTES: venda de controlado
    (ITEM_VENDAS_LOTES) e perda (PERDAS_PSICOTROPICOS)."""
    baixas = {}
    for nome in ('vendas_por_lote', 'perdas_por_lote'):
        try:
            linhas = consultar(conexao, CONSULTAS[nome])
        except Exception as e:
            registrar('Não consegui somar %s: %s' % (nome, e))
            continue
        for linha in linhas:
            chave = (so_digitos(linha.get('REGISTRO_MS')),
                     texto(linha.get('NUM_LOTE')).upper())
            baixas[chave] = baixas.get(chave, 0.0) + numero(linha.get('QUANTIDADE'))
    return baixas


def total_por_lote(conexao, info):
    """Soma qualquer coluna de LOTES pela chave da comparação. Serve para
    pôr a compra ao lado do saldo sem repetir o SQL."""
    sql = (CONSULTAS['saldo_digifarma']
           .replace('{EXPRESSAO}', montar_expressao_saldo(info))
           .replace('{FILTROS}', montar_filtros_lotes(info)))
    total = {}
    for linha in consultar(conexao, sql):
        chave = (so_digitos(linha.get('REGISTRO_MS')),
                 texto(linha.get('NUM_LOTE')).upper())
        total[chave] = total.get(chave, 0.0) + numero(linha.get('SALDO'))
    return total


def saldo_por_lote(conexao, config):
    """Saldo do Digifarma por M.S. + lote — a chave da comparação com a ANVISA.

    O SQL agrupa por PRODUTO_ID e LOTE_VENCIMENTO também, mas a comparação
    com a ANVISA é só por M.S. + lote. Dois cadastros com o mesmo registro,
    ou o mesmo lote gravado com validades diferentes, viravam DUAS linhas com
    a mesma chave: a primeira levava todo o saldo do SNGPC e a segunda ficava
    com zero, inventando divergência dos dois lados. Somamos pela chave da
    comparação antes de comparar."""
    info = detectar_coluna_saldo(conexao, config)
    sql = (CONSULTAS['saldo_digifarma']
           .replace('{EXPRESSAO}', montar_expressao_saldo(info))
           .replace('{FILTROS}', montar_filtros_lotes(info)))

    por_chave = {}
    for linha in consultar(conexao, sql):
        chave = (so_digitos(linha.get('REGISTRO_MS')),
                 texto(linha.get('NUM_LOTE')).upper())
        registro = por_chave.get(chave)
        if registro is None:
            registro = por_chave[chave] = {
                'codigo': texto(linha.get('PRODUTO_ID')),
                'descricao': texto(linha.get('PRODUTO')),
                'ms': chave[0],
                'ean': texto(linha.get('COD_BARRAS')),
                'lote': chave[1],
                'validade': texto(linha.get('LOTE_VENCIMENTO')),
                'saldoDigifarma': 0.0,
            }
            if registro['descricao'] and chave[0] not in DESCRICOES_POR_MS:
                DESCRICOES_POR_MS[chave[0]] = registro['descricao']
        registro['saldoDigifarma'] += numero(linha.get('SALDO'))

    if info['modo'] == 'movimento':
        baixas = baixas_por_lote(conexao)
        for chave, registro in por_chave.items():
            baixado = baixas.get(chave, 0.0)
            registro['entradas'] = round(registro['saldoDigifarma'], 3)
            registro['baixas'] = round(baixado, 3)
            registro['saldoDigifarma'] -= baixado

    for registro in por_chave.values():
        registro['saldoDigifarma'] = round(registro['saldoDigifarma'], 3)

    return por_chave, info


# colunas de INVENTARIO_SNGPC, que mudam de nome entre versões.
# 'exatos' vale mais que 'pedacos': procurar só o pedaço 'LOTE' devolvia
# LOTE_VENCIMENTO quando ela vinha antes de NUM_LOTE na tabela — a chave
# virava uma data, nada casava com o Digifarma e TODO item aparecia como
# sobra, com o saldo do SNGPC zerado.
CAMPOS_INVENTARIO = {
    'ms': {
        'exatos': ('REGISTRO_MS', 'REGISTROMS', 'NUM_REGISTRO_MS', 'REGISTRO_ANVISA',
                   'NUM_REGISTRO', 'REGISTRO', 'MS'),
        'pedacos': ('REGISTRO_MS', 'REGISTRO'),
        'proibidas': ('DATA', 'NOME', 'DESCRICAO'),
    },
    'lote': {
        'exatos': ('NUM_LOTE', 'NUMERO_LOTE', 'LOTE', 'LOTE_MEDICAMENTO',
                   'NUM_LOTE_MEDICAMENTO'),
        'pedacos': ('NUM_LOTE', 'LOTE'),
        'proibidas': ('VENC', 'VALID', 'DATA', 'QUANT', 'SALDO'),
    },
    'quantidade': {
        # SALDO_LOTE é o nome na base da Drogaria Humanae. Não dá para
        # barrar 'LOTE' aqui: a coluna do saldo carrega o nome do lote.
        'exatos': ('SALDO_LOTE', 'QUANTIDADE', 'QUANTIDADE_ESTOQUE',
                   'QUANTIDADE_INVENTARIO', 'QUANTIDADE_ATUAL', 'QUANTIDADE_LOTE',
                   'SALDO', 'SALDO_ATUAL', 'ESTOQUE', 'QTD_LOTE', 'QTDE', 'QTD'),
        'pedacos': ('SALDO', 'QUANT', 'ESTOQUE'),
        'proibidas': ('DATA', 'VENC', 'VALID'),
    },
    'descricao': {
        # '_ID' fora: sem isso o pedaço 'PRODUTO' casava com PRODUTO_ID e a
        # descrição do item virava um número
        'exatos': ('MEDICAMENTO', 'DESCRICAO', 'PRODUTO', 'NOME_MEDICAMENTO',
                   'DESCRICAO_MEDICAMENTO', 'NOME'),
        'pedacos': ('MEDICAMENTO', 'PRODUTO', 'DESCRICAO', 'NOME'),
        'proibidas': ('REGISTRO', 'CODIGO', 'LOTE', 'DATA', '_ID'),
    },
    'data': {
        'exatos': ('DATA_ATUALIZACAO', 'DATA_INVENTARIO', 'DATA_SALDO',
                   'ATUALIZADO_EM', 'DATA'),
        'pedacos': ('ATUALIZ', 'DATA'),
        'proibidas': ('VALID', 'VENC', 'FABRIC'),
    },
}


def escolher_campo(campos, regras):
    """Casa o nome da coluna por igualdade primeiro e só depois por pedaço do
    nome — e, no pedaço, o nome mais curto ganha. Sem isso quem decidia era a
    ORDEM das colunas na tabela, que ninguém controla."""
    mapa = {}
    for campo in campos:
        mapa.setdefault(str(campo).strip().upper(), campo)

    for nome in regras['exatos']:
        if nome in mapa:
            return mapa[nome]
    for pedaco in regras.get('pedacos', ()):
        for nome in sorted(mapa, key=lambda n: (len(n), n)):
            if pedaco in nome and not any(p in nome for p in regras.get('proibidas', ())):
                return mapa[nome]
    return None


def classes_dos_produtos(conexao, barras=None):
    """Quem é controlado, pelo mesmo critério das vendas.

    Devolve (controlados, conhecidos, por_ms). O segundo conjunto existe para
    separar "produto marcado como não controlado" de "produto que não está no
    cadastro" — descartar os dois é diferente, e só o primeiro é seguro. O
    terceiro acha o produto pelo M.S. quando o inventário vem sem PRODUTO_ID.
    Recebendo o dicionário barras, preenche com o código de barras de cada um."""
    controlados, conhecidos, nomes, por_ms = set(), set(), {}, {}
    for linha in consultar(conexao, CONSULTAS['produtos_controlados']):
        produto = texto(linha.get('PRODUTO_ID'))
        if not produto:
            continue
        conhecidos.add(produto)
        nomes[produto] = texto(linha.get('PRODUTO'))
        if barras is not None:
            barras[produto] = texto(linha.get('COD_BARRAS'))
        controlado = (texto(linha.get('PSICOTROPICO')).upper() == 'S'
                      or texto(linha.get('ANTIMICROBIANO')).upper() == 'S')
        if controlado:
            controlados.add(produto)
        # pelo M.S. inteiro e pelos 9 primeiros dígitos (empresa + produto,
        # sem a apresentação): o cadastro guarda uma caixa e o SNGPC traz
        # outra do mesmo remédio. Havendo dois, vale o controlado.
        ms = so_digitos(linha.get('REGISTRO_MS'))
        for chave in {ms, ms[:9]} if len(ms) >= 9 else ():
            if controlado or chave not in por_ms:
                por_ms[chave] = produto
    return controlados, conhecidos, por_ms, nomes


def produto_da_linha(linha, campo_produto, campo_ms, por_ms):
    """PRODUTO_ID da linha do inventário; vindo vazio, o do cadastro pelo M.S.
    O Anvisa.exe regrava a INVENTARIO_SNGPC e pode deixar o PRODUTO_ID em
    branco — em 29/10 as 372 linhas vieram sem, e todas caíam em "sem
    produto no cadastro", inclusive os controlados que o cadastro tem."""
    produto = texto(linha.get(campo_produto)) if campo_produto else ''
    if produto or not campo_ms:
        return produto
    ms = so_digitos(linha.get(campo_ms))
    return (por_ms.get(ms) or por_ms.get(ms[:9]) or '') if ms else ''


CLASSES = ('psicotropico', 'antimicrobiano')
NOME_CLASSE = {
    'psicotropico': 'Psicotrópicos e entorpecentes',
    'antimicrobiano': 'Antimicrobianos',
    '': 'Sem marcação de classe no cadastro',
}


def classes_por_medicamento(conexao):
    """De que lista é cada medicamento: psicotrópico ou antimicrobiano.

    São duas escriturações diferentes na farmácia — a receita de psicotrópico
    fica retida e a de antimicrobiano não —, e quem confere prateleira confere
    uma lista de cada vez. Por isso a folha sai separada.

    Cadastro marcado como os dois entra em psicotrópico: é a lista mais
    rígida, e conferir por lá não deixa nada de fora.

    Devolve (por_produto, por_ms). O segundo é o desempate para o lote que
    só existe no inventário da ANVISA, que chega sem PRODUTO_ID."""
    por_produto, por_ms = {}, {}
    for linha in consultar(conexao, CONSULTAS['produtos_controlados']):
        psico = texto(linha.get('PSICOTROPICO')).upper() == 'S'
        anti = texto(linha.get('ANTIMICROBIANO')).upper() == 'S'
        if not psico and not anti:
            continue
        classe = 'psicotropico' if psico else 'antimicrobiano'
        produto = texto(linha.get('PRODUTO_ID'))
        if produto:
            por_produto[produto] = classe
        ms = so_digitos(linha.get('REGISTRO_MS'))
        # dois cadastros com o mesmo registro e marcações diferentes: fica o
        # psicotrópico, para não sumir da lista que exige receita retida
        if ms and (classe == 'psicotropico' or ms not in por_ms):
            por_ms[ms] = classe
    return por_produto, por_ms


# Onde o PRODUTOS guarda o laboratório. Como o vendedor e a distribuidora,
# o nome da coluna não foi visto no banco real: quem decide é o esquema, lido
# em tempo de execução. 'FABRIC' sozinho ficou de fora das pistas porque
# casaria com uma data de fabricação, e a tela mostraria uma data no lugar
# do laboratório.
COLUNAS_LABORATORIO = ('LABORATORIO_ID', 'LABORATORIO', 'FABRICANTE_ID',
                       'FABRICANTE', 'LAB_ID')
PISTAS_LABORATORIO = ('LABORAT', 'FABRICANTE')


def coluna_de_laboratorio(mapa, fks=None):
    """(coluna, tabela_de_apoio, coluna_do_nome, chave) do laboratório na
    PRODUTOS — os três últimos None quando não há cadastro que traduza.

    No Digifarma as colunas da PRODUTOS costumam vir com PROD_ na frente
    (PROD_SALDO, PROD_ATIVO). A coluna sai pela pista mesmo assim, mas o
    cadastro de apoio era procurado pela raiz PROD_LABORATORIO, que não é
    nome de tabela nenhuma. Sem o prefixo, a raiz volta a ser LABORATORIO."""
    coluna, apoio, rotulo, chave = descobrir_quem(mapa, 'PRODUTOS',
                                                  COLUNAS_LABORATORIO,
                                                  PISTAS_LABORATORIO, fks)
    if coluna and not apoio:
        sem_prefixo = re.sub(r'^(PROD_|COD_|CODIGO_)', '', coluna)
        if sem_prefixo != coluna:
            apoio, rotulo, chave = tabela_de_apoio(mapa, sem_prefixo,
                                                   PISTAS_LABORATORIO)
            # a chave da tabela de apoio casa com o valor da coluna da
            # PRODUTOS; o nome dela não precisa ser o mesmo
    return coluna, apoio, rotulo, chave


def laboratorios_por_medicamento(conexao):
    """O laboratório de cada medicamento controlado, pelo cadastro.

    Quem confere a caixa na prateleira lê o laboratório antes do M.S. — e é
    ele que separa dois fabricantes que usam o mesmo número de lote.

    Devolve (por_produto, por_ms), como classes_por_medicamento. Vazios
    quando esta instalação não guarda o laboratório: a tela segue sem ele,
    sem inventar nome."""
    mapa = campos_por_tabela(conexao)
    coluna, apoio, rotulo, chave = coluna_de_laboratorio(
        mapa, chaves_estrangeiras(conexao))
    if not coluna:
        return {}, {}
    nomes = nomes_de_apoio(conexao, apoio, chave, rotulo) if apoio else {}
    por_produto, por_ms = {}, {}
    for linha in consultar(conexao,
                           'SELECT P.PRODUTO_ID, P.REGISTRO_MS, P.%s AS LABORATORIO '
                           'FROM PRODUTOS P WHERE %s' % (coluna, SQL_CONTROLADO)):
        codigo = texto(linha.get('LABORATORIO')).strip()
        # o nome do cadastro; sem ele, o próprio valor da coluna — que já é
        # o nome quando a instalação guarda o laboratório por extenso
        nome = nomes.get(codigo) or codigo
        if not nome:
            continue
        produto = texto(linha.get('PRODUTO_ID'))
        if produto:
            por_produto[produto] = nome
        ms = so_digitos(linha.get('REGISTRO_MS'))
        if ms and ms not in por_ms:
            por_ms[ms] = nome
    return por_produto, por_ms


def anotar_laboratorio(itens, por_produto, por_ms, chave_produto='codigo'):
    """Pendura o laboratório em cada item que o cadastro conhece."""
    for i in itens or ():
        nome = (por_produto.get(texto(i.get(chave_produto)))
                or por_ms.get(so_digitos(i.get('ms'))))
        if nome:
            i['laboratorio'] = nome


def descrever_pelo_cadastro(conexao, itens):
    """Põe o nome do medicamento no item que chegou sem nome.

    O XML do SNGPC traz só M.S., lote e quantidade. Quando a venda do XML
    não é achada no banco ("está no XML e não achei no banco"), o nome não
    vinha de lugar nenhum e a tela mostrava só o número do registro. O nome
    vem do cadastro pelo M.S. — sem filtro de controlado, porque produto
    desmarcado depois do envio é justamente um dos casos dessa divergência —
    e, se o cadastro não tiver, do inventário da ANVISA."""
    faltando = {so_digitos(i.get('ms')) for i in itens or ()
                if not texto(i.get('descricao')).strip() and so_digitos(i.get('ms'))}
    if not faltando:
        return
    nomes = {}
    try:
        for linha in consultar(conexao, 'SELECT P.REGISTRO_MS, P.PRODUTO FROM PRODUTOS P '
                                        'WHERE P.REGISTRO_MS IS NOT NULL'):
            ms = so_digitos(linha.get('REGISTRO_MS'))
            nome = texto(linha.get('PRODUTO')).strip()
            if ms in faltando and nome and ms not in nomes:
                nomes[ms] = nome
    except Exception as e:
        registrar('Não consegui ler o nome dos produtos pelo M.S.: %s' % e)
    for (ms, _lote), nome in DESCRICOES.items():
        if ms in faltando and ms not in nomes and texto(nome).strip():
            nomes[ms] = texto(nome).strip()
    for i in itens:
        if not texto(i.get('descricao')).strip():
            nome = nomes.get(so_digitos(i.get('ms')))
            if nome:
                i['descricao'] = nome


def ler_inventario_anvisa(conexao):
    """Lê INVENTARIO_SNGPC — a tabela que o Anvisa.exe regrava com o
    inventário do site da ANVISA.

    Só entram os medicamentos marcados como PSICOTROPICO ou ANTIMICROBIANO,
    o mesmo critério das vendas e do estoque. Sem isso, item não controlado
    que estivesse na tabela virava divergência "só na ANVISA" — comparando
    lados que não se comparam.

    Devolve (saldo, data, colunas usadas, descartados)."""
    try:
        linhas = consultar(conexao, CONSULTAS['inventario_sngpc'])
    except Exception as e:
        registrar('Não consegui ler INVENTARIO_SNGPC: %s' % e)
        return {}, None, {}, 0
    if not linhas:
        registrar('INVENTARIO_SNGPC está vazia — sem o lado ANVISA, todo lote do '
                  'Digifarma vira "sobra". Rode o Anvisa.exe e faça o login no site.')
        return {}, None, {}, 0

    campos = list(linhas[0])

    # filtro de controlado, por PRODUTO_ID. Linha que não casa com o cadastro
    # fica: pode ser produto que o SNGPC tem e a farmácia não, que é
    # divergência de verdade e precisa aparecer.
    campo_produto = next((c for c in campos if c.strip().upper() == 'PRODUTO_ID'), None)
    usados = {chave: escolher_campo(campos, regras)
              for chave, regras in CAMPOS_INVENTARIO.items()}
    descartados = 0
    if campo_produto:
        try:
            controlados, conhecidos, por_ms, _ = classes_dos_produtos(conexao)
        except Exception as e:
            registrar('Não consegui ler as marcações de controlado: %s' % e)
            controlados, conhecidos, por_ms = set(), set(), {}
        if conhecidos:
            mantidas = []
            for linha in linhas:
                produto = produto_da_linha(linha, campo_produto, usados['ms'], por_ms)
                if produto in conhecidos and produto not in controlados:
                    descartados += 1
                    continue
                mantidas.append(linha)
            linhas = mantidas
            if descartados:
                registrar('INVENTARIO_SNGPC: %d linha(s) de produto não marcado como '
                          'psicotrópico nem antimicrobiano ficaram de fora.' % descartados)
    else:
        registrar('INVENTARIO_SNGPC não tem PRODUTO_ID: não dá para filtrar por '
                  'controlado, o inventário entra inteiro.')
    campo_ms, campo_lote = usados['ms'], usados['lote']
    campo_qtd, campo_desc, campo_data = usados['quantidade'], usados['descricao'], usados['data']

    if not (campo_ms and campo_qtd):
        registrar('INVENTARIO_SNGPC tem colunas inesperadas: %s' % ', '.join(campos))
        return {}, None, {'colunas': campos}, descartados

    saldo = {}
    atualizado = None
    for linha in linhas:
        chave = (so_digitos(texto(linha.get(campo_ms))),
                 texto(linha.get(campo_lote)).upper() if campo_lote else '')
        saldo[chave] = saldo.get(chave, 0.0) + numero(linha.get(campo_qtd))
        if campo_desc and chave not in DESCRICOES:
            DESCRICOES[chave] = texto(linha.get(campo_desc))
        if campo_data and linha.get(campo_data):
            valor = texto(linha.get(campo_data))
            atualizado = max(atualizado, valor) if atualizado else valor
    return saldo, atualizado, usados, descartados


DESCRICOES = {}        # (ms, lote) -> descrição, vinda do inventário da ANVISA
DESCRICOES_POR_MS = {}  # ms -> descrição, vinda do cadastro do Digifarma


def so_digitos(valor):
    return ''.join(c for c in str(valor or '') if c.isdigit())


def normalizar_texto(valor):
    """Para busca no terminal: sem acento e em maiúsculas, como o app faz."""
    import unicodedata
    sem_acento = unicodedata.normalize('NFD', str(valor or ''))
    return ''.join(c for c in sem_acento if unicodedata.category(c) != 'Mn').upper()


def formatar_ms(valor):
    """1052500180189 -> 1.0525.0018.018-9, que é como o registro aparece no
    site da ANVISA e na bula. A comparação interna é só de dígitos; isto é
    para quem vai conferir com o site aberto do lado."""
    d = so_digitos(valor)
    if len(d) != 13:
        return d or '(sem M.S.)'
    return '%s.%s.%s.%s-%s' % (d[0], d[1:5], d[5:9], d[9:12], d[12])


# Hoje e ontem: é o que o balcão confere contra o relatório do Digifarma.
# Eram 7 dias, e a farmácia pediu só os dois (22/10).
DIAS_VENDAS_RECENTES = 1


TIPOS_DE_ERRO = (
    ('ERRO_VENDA', 'vendas'),
    ('ERRO_ENTRADA', 'entradas'),
    ('ERRO_PERDAS', 'perdas'),
    ('ERRO_TRANSFERENCIA', 'transferências'),
)


def retorno_sngpc(conexao):
    """O que a ANVISA respondeu, lido de onde o Digifarma guarda.

    Uma linha por conferência, com o erro separado por tipo de movimento —
    que é o que decide onde ir consertar. Sem linha nenhuma, devolve lista
    vazia, e a tela diz que o Digifarma ainda não gravou conferência: é
    diferente de "não deu erro", e a diferença importa.

    A tabela pode não existir em instalação mais antiga. Nesse caso não há
    o que ler, e o agente não trata isso como falha."""
    try:
        linhas = consultar(conexao, CONSULTAS['retorno_sngpc'])
    except Exception as e:
        registrar('Não consegui ler o retorno da ANVISA: %s' % e)
        return None

    saida = []
    for l in linhas:
        erros = [{'tipo': rotulo, 'erro': texto(l.get(coluna)).strip()}
                 for coluna, rotulo in TIPOS_DE_ERRO
                 if texto(l.get(coluna)).strip()]
        saida.append({
            'id': l.get('STATUS_ID'),
            'quando': texto_hora(l.get('DATA_HORA')),
            'periodo': texto(l.get('PERIODO')),
            # sem erro em nenhum dos quatro tipos é o que a farmácia chama
            # de aceito. Com erro, o texto diz onde e o quê.
            'aceito': not erros,
            'erros': erros,
        })
    return saida


# O retorno que o Digifarma grava em ARQUIVO, na pasta do VerificaXML
# (retorno_sngpc\retorno_anvisa_AAAA_MM_DD_NN.txt). Por muito tempo a pasta
# esteve vazia e a tabela STATUS_CONFERENCIA_SNGPC também; o primeiro arquivo
# apareceu em 14/10, depois que o envio passou a ser pela API (ENVIO_API=S).
# O formato do conteúdo ainda não foi visto: por isso ele sobe como texto,
# para a farmácia ler na aba Aceites, e nada é marcado sozinho a partir dele.
NOME_RETORNO = re.compile(r'^retorno.*\.(txt|xml|json|log)$', re.IGNORECASE)
RETORNOS_PUBLICADOS = 15
MAX_TEXTO_RETORNO = 3000
PALAVRAS_DE_ERRO = ('ERRO', 'RECUS', 'REJEIT', 'INVALID', 'INVÁLID', 'INCONSIST',
                    'FALHA', 'NAO ACEIT', 'NÃO ACEIT')


def mascarar_retorno(texto_cru):
    """Tira do texto o que identifica pessoa: CPF, e-mail e qualquer linha
    que fale de senha. O resto — período, hash, mensagem da ANVISA — é o que
    a farmácia precisa ler, e fica."""
    linhas = [l for l in texto_cru.splitlines() if 'SENHA' not in l.upper()]
    t = '\n'.join(linhas)
    t = re.sub(r'\b\d{3}\.\d{3}\.\d{3}-\d{2}\b', '***.***.***-**', t)
    t = re.sub(r'(?<!\d)\d{11}(?!\d)', '***********', t)
    t = re.sub(r'[\w.+-]+@[\w-]+\.[\w.-]+', '(e-mail)', t)
    return t


def ler_arquivo_de_retorno(caminho):
    with open(caminho, 'rb') as f:
        bruto = f.read(MAX_TEXTO_RETORNO * 4)
    for codificacao in ('utf-8-sig', 'cp1252'):
        try:
            return bruto.decode(codificacao)
        except UnicodeDecodeError:
            continue
    return bruto.decode('latin-1')


def retornos_em_arquivo(config, limite=RETORNOS_PUBLICADOS):
    """Os últimos arquivos de retorno da ANVISA, do mais novo ao mais velho,
    com o texto (mascarado) e as linhas que falam de erro."""
    pasta = (config or {}).get('pasta_xml') or ''
    if not pasta or not os.path.isdir(pasta):
        return []
    achados = []
    for raiz, pastas, arquivos in os.walk(pasta):
        # o arquivo morto dos XMLs não tem retorno e é a pasta mais cheia
        pastas[:] = [p for p in pastas if p.lower() != 'enviados']
        for nome in arquivos:
            if NOME_RETORNO.match(nome):
                caminho = os.path.join(raiz, nome)
                try:
                    achados.append((os.path.getmtime(caminho), caminho))
                except OSError:
                    continue
    saida = []
    for quando, caminho in sorted(achados, reverse=True)[:limite]:
        try:
            texto_arquivo = mascarar_retorno(ler_arquivo_de_retorno(caminho))
        except OSError as e:
            registrar('Não consegui ler o retorno %s: %s' % (caminho, e))
            continue
        cortado = len(texto_arquivo) > MAX_TEXTO_RETORNO
        saida.append({
            'arquivo': os.path.basename(caminho),
            'pasta': os.path.relpath(os.path.dirname(caminho), pasta),
            'em': datetime.datetime.fromtimestamp(quando).isoformat(timespec='seconds'),
            'texto': texto_arquivo[:MAX_TEXTO_RETORNO],
            'cortado': cortado,
            'linhasDeErro': [l.strip() for l in texto_arquivo.splitlines()
                             if any(p in normalizar_texto(l) or p in l.upper()
                                    for p in PALAVRAS_DE_ERRO)][:5],
        })
    return saida


def vendas_recentes(conexao, dias=DIAS_VENDAS_RECENTES):
    """As últimas vendas de controlado, uma linha por lote vendido.

    É o que o balcão precisa ver sem abrir o Digifarma: número da venda,
    hora, produto, lote, quantidade e quem atendeu. Sai pela mesma tarefa de
    5 minutos que já atende os botões do app."""
    corte = (datetime.date.today() - datetime.timedelta(days=dias)).isoformat()

    mapa = campos_por_tabela(conexao)
    coluna, apoio, rotulo, chave = descobrir_quem(mapa, 'CAB_VENDAS',
                                                  COLUNAS_VENDEDOR,
                                                  PISTAS_VENDEDOR,
                                                  chaves_estrangeiras(conexao))
    sql = CONSULTAS['vendas_recentes'].replace(
        '{VENDEDOR}',
        'C.%s AS VENDEDOR' % coluna if coluna
        else "CAST(NULL AS VARCHAR(60)) AS VENDEDOR")
    nomes = nomes_de_apoio(conexao, apoio, chave, rotulo) if apoio else {}

    linhas = consultar(conexao, sql, (corte,))
    vendas = [{
        'venda': l.get('VENDA'),
        'quando': texto_hora(l.get('QUANDO')),
        'descricao': texto(l.get('PRODUTO')),
        'ms': so_digitos(l.get('REGISTRO_MS')),
        'lote': texto(l.get('NUM_LOTE')),
        'quantidade': numero(l.get('QUANTIDADE')),
        # já preenchida no Digifarma? É a receita escriturada que decide
        'receita': bool(l.get('RECEITA')),
        # quem atendeu. Fica vazio quando esta instalação não guarda —
        # o app mostra a venda do mesmo jeito, sem inventar um nome
        'vendedor': nomes.get(texto(l.get('VENDEDOR'))) or texto(l.get('VENDEDOR')),
    } for l in linhas]
    # sem laboratório a venda aparece do mesmo jeito: falhar aqui não pode
    # derrubar a lista do balcão
    try:
        anotar_laboratorio(vendas, *laboratorios_por_medicamento(conexao))
    except Exception as e:
        registrar('Não consegui levantar o laboratório das vendas: %s' % e)
    return vendas


DIAS_ENTRADAS_RECENTES = 90


def entradas_recentes(conexao, ptr_entrada=0, dias=DIAS_ENTRADAS_RECENTES,
                      config=None):
    """As entradas de controlado agrupadas por nota fiscal.

    A tela dizia quais produtos entraram e calava de onde vieram. Quem
    confere a prateleira contra a escrituração pergunta o contrário: "de
    qual nota veio este lote, e de qual distribuidora?" — e o Digifarma só
    responde isso abrindo nota por nota.

    Uma nota por linha, os produtos dentro dela. 90 dias porque nota de
    controlado é rara: 45, como nas vendas, deixaria a tela vazia em mês de
    pouca compra."""
    corte = (datetime.date.today() - datetime.timedelta(days=dias)).isoformat()

    mapa = campos_por_tabela(conexao)
    coluna, apoio, rotulo, chave = descobrir_quem(mapa, 'CAB_NOTAS',
                                                  COLUNAS_FORNECEDOR,
                                                  PISTAS_FORNECEDOR,
                                                  chaves_estrangeiras(conexao))
    campos_nota = mapa.get('CAB_NOTAS', set())
    coluna_chave = next((c for c in COLUNAS_CHAVE_NFE if c in campos_nota), None)
    sql = CONSULTAS['entradas_recentes'].replace(
        '{FORNECEDOR}',
        'C.%s AS FORNECEDOR' % coluna if coluna
        else "CAST(NULL AS VARCHAR(60)) AS FORNECEDOR").replace(
        '{CHAVE_NFE}',
        'C.%s AS CHAVE_NFE' % coluna_chave if coluna_chave
        else "CAST(NULL AS VARCHAR(44)) AS CHAVE_NFE")
    nomes = nomes_de_apoio(conexao, apoio, chave, rotulo) if apoio else {}
    pasta_notas = config.get('pasta_xml') if config else None

    notas = {}
    for l in consultar(conexao, sql, (corte,)):
        chave = l.get('CAB_NOTA_ID')
        nota = notas.get(chave)
        if nota is None:
            codigo = texto(l.get('FORNECEDOR'))
            chave_nfe = texto(l.get('CHAVE_NFE'))
            cnpj = cnpj_da_chave(chave_nfe)
            # o melhor nome disponível, nesta ordem: o que o XML da própria
            # nota diz, o cadastro do Digifarma, o CNPJ que sai da chave, e
            # por último o código — que não nomeia nada, mas não mente
            nota = notas[chave] = {
                'id': chave,
                'nota': texto(l.get('NOTA_FISCAL')),
                'data': texto(l.get('DATA_RECEBIMENTO'))[:10],
                'cnpj': cnpj_bonito(cnpj) if cnpj else '',
                'fornecedor': (nome_no_xml_da_nfe(pasta_notas, chave_nfe)
                               or nomes.get(codigo)
                               or (cnpj_bonito(cnpj) if cnpj else '')
                               or codigo),
                # pelo ponteiro, do mesmo jeito que as pendências são
                # contadas — data não decide isso (veja "Aguardando
                # transmissão" no README)
                'transmitida': numero(chave) <= numero(ptr_entrada),
                'itens': [],
            }
        nota['itens'].append({
            'descricao': texto(l.get('PRODUTO')),
            'ms': so_digitos(l.get('REGISTRO_MS')),
            'lote': texto(l.get('NUM_LOTE')),
            'quantidade': numero(l.get('QUANTIDADE')),
        })

    return sorted(notas.values(), key=lambda n: numero(n['id']), reverse=True)


# quanto tempo para trás a divergência olha as vendas. 45 dias cobre o
# inventário mais velho que a farmácia já teve na tela e ainda cabe numa
# consulta agregada; venda mais antiga que isso não explica divergência de
# hoje, só empurra número para a tela.
DIAS_VENDAS_DIVERGENCIA = 45


def vendas_recentes_por_lote(conexao, dias=DIAS_VENDAS_DIVERGENCIA):
    """Quanto saiu de cada lote, somado no banco.

    Serve à pergunta que a farmácia faz na frente de cada divergência:
    "esse remédio saiu?". Sem isso a tela mostra a diferença e cala sobre a
    causa mais comum dela — e a pessoa vai conferir na prateleira um lote
    que simplesmente foi vendido.

    Devolve {(ms, LOTE): {...}} com a chave já normalizada do mesmo jeito
    que a comparação (só dígitos do M.S., lote em maiúsculas), senão o
    cruzamento erra justamente nos cadastros de grafia diferente."""
    corte = (datetime.date.today() - datetime.timedelta(days=dias)).isoformat()
    por_lote = {}
    for l in consultar(conexao, CONSULTAS['vendas_recentes_por_lote'], (corte,)):
        chave = (so_digitos(l.get('REGISTRO_MS')), texto(l.get('NUM_LOTE')).upper())
        if not chave[0] and not chave[1]:
            continue
        # o mesmo M.S. + lote pode vir de cadastros repetidos: soma tudo,
        # como a comparação de saldo já faz
        alvo = por_lote.setdefault(chave, {
            'quantidade': 0.0, 'linhas': 0, 'semReceita': 0,
            'ultima': '', 'ultimaVenda': None, 'dias': dias,
        })
        alvo['quantidade'] += numero(l.get('QUANTIDADE'))
        alvo['linhas'] += int(numero(l.get('LINHAS')))
        alvo['semReceita'] += int(numero(l.get('SEM_RECEITA')))
        quando = texto_hora(l.get('ULTIMA'))
        if quando > alvo['ultima']:
            alvo['ultima'] = quando
            alvo['ultimaVenda'] = l.get('ULTIMA_VENDA')
    for alvo in por_lote.values():
        alvo['quantidade'] = round(alvo['quantidade'], 3)
    return por_lote


def vendas_sem_receita_pendentes(conexao, config=None):
    """Vendas de controlado que ainda vão subir e estão sem receita
    escriturada. É a lista para corrigir ANTES do próximo envio — depois de
    transmitido, o conserto é bem mais caro."""
    linhas = consultar(conexao, CONSULTAS['ponteiros'])
    ptr_venda = ponteiro_de_venda(linhas[0] if linhas else {}, config, avisar=False)[0]
    return [{
        'venda': l.get('VENDA'),
        'quando': texto_hora(l.get('QUANDO')),
        'descricao': texto(l.get('PRODUTO')),
        'ms': so_digitos(l.get('REGISTRO_MS')),
        'lote': texto(l.get('NUM_LOTE')),
        'quantidade': numero(l.get('QUANTIDADE')),
    } for l in consultar(conexao, CONSULTAS['vendas_sem_receita_pendentes'], (ptr_venda,))]


# As mesmas consultas do que está pendente, com UM predicado trocado: em vez
# de "id maior que o ponteiro", "data depois da foto do inventário".
#
# Nada mais muda — mesmos JOIN, mesmos filtros de controlado, mesmos CFOP.
# Foi de propósito: quem mexe em SQL de escrituração e reescreve os JOIN de
# cabeça introduz defeito onde não havia. Aqui o único risco novo é o
# predicado, que é uma linha e está à vista.
DESDE_A_FOTO = {
    'vendas': ('saidas_pendentes',
               'WHERE C.VENDA_NOTA_ID > ?',
               'WHERE CAST(C.VENDA_DATA_HORA AS DATE) > ?'),
    'entradas': ('entradas_pendentes',
                 'WHERE C.CAB_NOTA_ID > ?',
                 'WHERE C.DATA_RECEBIMENTO > ?'),
    'perdas': ('perdas_pendentes',
               'WHERE PP.DATA >= ? AND PP.PERDA_ID > ?',
               'WHERE PP.DATA > ?'),
    'transferencias': ('transferencias_pendentes',
                       'WHERE C.CAB_NOTA_ID > ?\n           AND C.DATA_EMISSAO >= ?',
                       'WHERE C.DATA_EMISSAO > ?'),
}


def movimento_desde_a_foto(conexao, desde):
    """Tudo que se moveu depois da foto do inventário — transmitido ou não.

    ESTE É O BURACO QUE A FARMÁCIA VINHA VENDO NA TELA.

    A conta era: foto da ANVISA + o que está NA FILA = saldo do Digifarma. E
    a fila começa no PONTEIRO, não na foto. Quando a foto é de 05/08 e o
    ponteiro está em 25/08, três semanas de venda e de entrada ficam:

      - fora da foto, porque aconteceram depois dela;
      - fora da fila, porque já passaram do ponteiro.

    Contadas em lugar nenhum. Todo lote que se moveu nesse intervalo aparece
    como divergência, e não é.

    A conta certa não precisa do ponteiro para nada:

        saldo do Digifarma hoje = foto da ANVISA + tudo que se moveu desde ela

    É conservação de estoque. Não importa se o movimento foi transmitido ou
    não — ele saiu ou entrou da prateleira do mesmo jeito. E, por não
    depender do ponteiro, ela continua certa mesmo com o ponteiro errado —
    que é exatamente a situação desta farmácia.

    O corte é `> desde`: a foto é do fim do dia que ela carimba. Movimento do
    próprio dia da foto conta como já refletido nela.

    Devolve {(ms, lote): quantidade líquida}. Entrada soma, o resto subtrai.
    """
    if not desde:
        return {}
    movimento = {}
    for tipo, (base, antes, depois) in DESDE_A_FOTO.items():
        sql = CONSULTAS[base]
        if antes not in sql:
            registrar('Não consegui montar a consulta de %s desde a foto: o '
                      'WHERE mudou de forma. A conta do saldo vai ficar sem '
                      'esse movimento.' % tipo)
            continue
        sql = sql.replace(antes, depois)
        try:
            linhas = consultar(conexao, sql, (desde,))
        except Exception as e:
            registrar('Falha ao ler %s desde a foto: %s' % (tipo, e))
            continue
        sinal = 1 if tipo == 'entradas' else -1
        for l in linhas:
            chave = (so_digitos(l.get('REGISTRO_MS')),
                     texto(l.get('NUM_LOTE')).upper())
            if not chave[1]:
                continue
            movimento[chave] = (movimento.get(chave, 0.0)
                                + sinal * numero(l.get('QUANTIDADE')))
    return movimento


def hora_no_log(linha):
    """A hora no começo de uma linha do anvisa.log ("10/10/2026 07:18:40 - ..."),
    ou None."""
    try:
        return datetime.datetime.strptime(texto_hora(linha)[:19], '%d/%m/%Y %H:%M:%S')
    except ValueError:
        return None


def ler_log_anvisa(caminho):
    """As linhas do anvisa.log. O Anvisa.exe grava em Latin-1: lido como
    UTF-8, "sincronização" vira "sincroniza��o" e nenhuma busca por frase
    acha nada - foi assim que o Log do Anvisa disse "parou no login" de uma
    execução que tinha baixado o inventário."""
    with open(caminho, encoding='latin-1', errors='replace') as f:
        return f.read().splitlines()


def ultima_execucao_anvisa(linhas):
    """As linhas da última execução do Anvisa.exe, do último "Aplicação
    iniciada" até o fim. Toda execução que dá certo também passa por
    "aguardando login"; o que diz se ela terminou é o fim, não o meio."""
    inicio = 0
    for i, linha in enumerate(linhas):
        if 'Aplicação iniciada' in linha:
            inicio = i
    return linhas[inicio:]


def hora_da_foto(config):
    """Quando o Anvisa.exe gravou o inventário da ANVISA no banco: a hora do
    último "Processo de sincronização finalizado". A tabela INVENTARIO_SNGPC
    só guarda a DATA da foto, e a hora é o que decide se o envio da manhã
    entrou nela."""
    caminho = achar_log_anvisa(config)
    if not caminho:
        return None
    try:
        linhas = ler_log_anvisa(caminho)
    except Exception as e:
        registrar('Não consegui ler o anvisa.log: %s' % e)
        return None
    for linha in reversed(linhas):
        if 'sincronização finalizado' in linha:
            return hora_no_log(linha)
    return None


def inicio_do_xml(dados_xml):
    """O primeiro dia do período de um XML: o dataInicio do cabeçalho, e só
    na falta dele a menor data de movimento - uma entrada lançada com data
    atrasada puxaria o início para trás e faria contar de novo dias que já
    estão na foto."""
    dados_xml = dados_xml or {}
    inicio = texto((dados_xml.get('cabecalho') or {}).get('dataInicio'))[:10]
    if not inicio:
        datas = sorted(d for d in dados_xml.get('datas') or [] if d)
        inicio = texto(datas[0])[:10] if datas else ''
    try:
        return datetime.date.fromisoformat(inicio) if inicio else None
    except ValueError:
        registrar('Data de início do XML fora do formato AAAA-MM-DD: %r' % inicio)
        return None


def xml_depois_da_foto(config, foto_hora):
    """Os XML de envio gerados DEPOIS da foto: o SNGPC.XML corrente e os
    arquivados em enviados\\ (o copy2 preserva a data do arquivo).

    Não basta o último. Se o Anvisa.exe não roda num dia, a foto continua
    a de ontem e o SNGPC.XML já foi sobrescrito pelo envio de hoje: olhando
    só ele, o período de ontem - que também subiu depois da foto - ficaria
    contado em lugar nenhum.

    A data do arquivo diz quando o XML foi GERADO, não transmitido. Um XML
    regerado depois da foto para um período que já está nela contaria esse
    período duas vezes; é raro, e a data do arquivo é o que existe.

    Devolve [(hora do arquivo, dados do XML)]."""
    if not foto_hora:
        return []
    import mapa_xml
    pasta = config.get('pasta_xml') or ''
    caminhos = [os.path.join(pasta, n) for n in XML_DE_ENVIO]
    enviados = os.path.join(pasta, 'enviados')
    if os.path.isdir(enviados):
        nomes = sorted(n for n in os.listdir(enviados)
                       if n.lower().startswith('sngpc_') and n.lower().endswith('.xml'))
        caminhos += [os.path.join(enviados, n) for n in nomes[-15:]]
    achados = []
    for caminho in caminhos:
        try:
            hora = datetime.datetime.fromtimestamp(os.path.getmtime(caminho))
        except OSError:
            continue
        if hora <= foto_hora:
            continue
        try:
            achados.append((hora, mapa_xml.ler(caminho)))
        except Exception as e:
            registrar('Não consegui ler %s: %s' % (caminho, e))
    return achados


def foto_sem_o_ultimo_envio(inventario_em, foto_hora, depois_da_foto):
    """Se houve envio DEPOIS da foto, a data a partir da qual o movimento
    não está nela. None quando não dá para afirmar.

    Em 10/10 o Anvisa.exe gravou a foto às 07:18:40 e o envio do dia 09/10
    subiu às 07:21. As duas datas diziam "foto de 10/10, envio de 09/10", a
    conta concluiu que a foto já tinha o 09/10 e usou só a fila - que não
    tinha as entradas de 09/10, porque o ponteiro de entrada já tinha
    andado. Haldol e os dois lotes do ZAP viraram divergência sem ter erro
    nenhum na prateleira.

    A data não responde isso; a hora responde. Só se afirma quando as pontas
    existem: a hora da foto no log, do mesmo dia da foto no banco, e XML
    gerado depois dela. O movimento que falta começa no primeiro dia do
    XML mais antigo desses - a foto tem tudo até o dia anterior."""
    foto = texto(inventario_em)[:10]
    if not (foto and foto_hora) or foto_hora.date().isoformat() != foto:
        return None
    inicios = [inicio_do_xml(dados) for hora, dados in depois_da_foto or []
               if hora > foto_hora]
    inicios = [d for d in inicios if d]
    if not inicios:
        return None
    return (min(inicios) - datetime.timedelta(days=1)).isoformat()


# Quando o ponteiro do Digifarma andou, de minuto em minuto (a fila lê os
# ponteiros a cada volta). Só o histórico responde "o que já tinha subido
# quando a foto foi tirada?".
ARQUIVO_PONTEIROS = 'ponteiros_historico.json'
PONTEIROS_GUARDADOS = 300


def guardar_ponteiros(venda, entrada, agora=None):
    """Anota o ponteiro de venda e de entrada quando um deles muda."""
    agora = agora or datetime.datetime.now()
    estado = ler_json_local(ARQUIVO_PONTEIROS)
    lista = [r for r in estado.get('lista') or [] if isinstance(r, dict)]
    if lista and lista[-1].get('venda') == venda and lista[-1].get('entrada') == entrada:
        return False
    lista.append({'em': agora.isoformat(timespec='seconds'),
                  'venda': int(venda), 'entrada': int(entrada)})
    gravar_json_local(ARQUIVO_PONTEIROS, {'lista': lista[-PONTEIROS_GUARDADOS:]})
    return True


def ponteiros_na_hora(hora):
    """Os ponteiros que valiam em `hora`: o último registro até ela. None
    sem hora, ou sem registro tão antigo (aí não se sabe, e não se chuta)."""
    if not hora:
        return None
    achado = None
    for r in ler_json_local(ARQUIVO_PONTEIROS).get('lista') or []:
        try:
            if datetime.datetime.fromisoformat(r['em']) <= hora:
                achado = r
        except (KeyError, TypeError, ValueError):
            continue
    return achado


def formatar_pendentes(pendentes):
    """As linhas do banco no formato de resultado['pendentes']."""
    return {
        tipo: [{
            'id': l.get('VENDA_NOTA_ID') or l.get('CAB_NOTA_ID') or l.get('PERDA_ID'),
            'data': texto(l.get('DATA') or l.get('DATA_RECEBIMENTO') or l.get('DATA_EMISSAO')),
            # a hora só existe na venda, e é ela que deixa a folha de
            # conferência conversar com o cupom: mesma venda, mesma hora
            'hora': texto_hora(l.get('DATA_HORA'))[11:16],
            'descricao': texto(l.get('PRODUTO')),
            'ms': texto(l.get('REGISTRO_MS')),
            'lote': texto(l.get('NUM_LOTE')),
            'quantidade': numero(l.get('QUANTIDADE')),
        } for l in linhas_tipo]
        for tipo, linhas_tipo in pendentes.items()
    }


def fila_desde_a_foto(conexao, na_foto, ptr_venda, ptr_entrada, pendentes_atuais):
    """O que NÃO estava na ANVISA quando a foto foi tirada: o movimento
    depois dos ponteiros daquela hora, e não dos de agora.

    Em 21/10 a foto saiu de manhã, o envio das vendas de 20/10 andou o
    ponteiro logo depois, e a sincronização das 09:05 já não as contava como
    "falta transmitir". Fora da foto e fora da fila, elas viraram -6 na
    QUETIAPINA, -2 na OLANZAPINA e outras, todas falsas, até a ANVISA validar
    e o Anvisa.exe baixar a foto de novo.

    Devolve os pendentes (formato de resultado['pendentes']) ou None quando
    os ponteiros não andaram desde a foto."""
    if not na_foto:
        return None
    venda = min(int(numero(na_foto.get('venda'))), ptr_venda)
    entrada = min(int(numero(na_foto.get('entrada'))), ptr_entrada)
    if venda >= ptr_venda and entrada >= ptr_entrada:
        return None
    pendentes = dict(pendentes_atuais or {})
    novos = formatar_pendentes({
        'vendas': consultar(conexao, CONSULTAS['saidas_pendentes'], (venda,)),
        'entradas': consultar(conexao, CONSULTAS['entradas_pendentes'], (entrada,)),
    })
    pendentes.update(novos)
    return pendentes


def correcao_do_saldo(conexao, inventario_em, na_fila, ultimo_envio=None,
                      sem_envio_desde=None):
    """A correção que a comparação de saldo usa, e de onde ela veio.

    Devolve (correção, base). As duas juntas de propósito: um plante que
    trocava a correção e deixava o rótulo dizendo "foto" passou por um teste
    que olhava só o rótulo. Rótulo que pode discordar do dado que descreve é
    outra forma de o app afirmar o que não sabe.

    QUAL DAS DUAS, E POR QUÊ. A pergunta é sempre a mesma — que movimento
    NÃO está na foto? — e a resposta muda com a idade da foto:

      FOTO EM DIA (tirada depois do último envio): ela já contém tudo que
        subiu. O que falta nela é exatamente a FILA, que é o que ainda não
        subiu. É a conta original, e ela está certa neste caso.

      FOTO VELHA (tirada antes do último envio): entre uma data e outra houve
        transmissão. Esse movimento está na ANVISA de verdade, não está na
        foto, e já passou do ponteiro — logo não está na fila também. Aí a
        conta certa é somar TUDO que se moveu desde a foto.

    Ter só a segunda foi o defeito de 27/08: com a foto tirada no mesmo dia,
    "movimento depois da foto" não pega nada — a venda de hoje tem a data de
    hoje, não é MAIOR que hoje —, a correção ficava vazia e toda venda do dia
    virava divergência. Consertar a foto velha e quebrar a foto em dia é
    trocar um erro por outro."""
    # A FOTO SAIU ANTES DO ENVIO DA MANHÃ (foto_sem_o_ultimo_envio): pelas
    # datas ela parece em dia, mas não tem o período que subiu depois dela.
    # Aí conta tudo que se moveu desde o dia anterior a esse período.
    # Sem volta para a fila aqui: a fila é justamente a conta que errou em
    # 10/10, e "foto" com correção vazia pelo menos diz de onde veio.
    if sem_envio_desde:
        return dict(movimento_desde_a_foto(conexao, sem_envio_desde)), 'foto'
    foto = texto(inventario_em)[:10]
    envio = texto(ultimo_envio)[:10]
    if foto and (not envio or foto >= envio):
        return dict(na_fila or {}), 'fila'
    desde = movimento_desde_a_foto(conexao, foto)
    if desde:
        return dict(desde), 'foto'
    return dict(na_fila or {}), 'fila'


def movimento_por_lote(pendentes):
    """O que ainda não subiu, somado por M.S. + lote — e o que não coube.

    Devolve (movimento, sem_lote). O segundo é a razão de esta função
    existir separada: o laço vivia dentro do montar_inventario e o
    `continue` que descarta movimento sem número de lote não deixava
    rastro nenhum. Testar aquilo exigia montar um inventário inteiro, e por
    isso ninguém testava — o plante que devolvia o descarte calado passava.

    Movimento sem lote não tem como ser somado a lote nenhum. Mas ele
    existe: o Digifarma tem o saldo dele e a ANVISA não. Descartar em
    silêncio deixa na tela uma diferença que ninguém explica olhando a
    prateleira, porque a explicação está num cadastro sem lote."""
    movimento = {}
    sem_lote = {}
    for tipo, itens_tipo in (pendentes or {}).items():
        sinal = 1 if tipo == 'entradas' else -1
        for pendente in itens_tipo or []:
            chave = (so_digitos(pendente.get('ms')),
                     texto(pendente.get('lote')).upper())
            if not chave[1]:
                dados = sem_lote.setdefault(tipo, {'quantos': 0, 'exemplos': []})
                dados['quantos'] += 1
                nome = texto(pendente.get('descricao'))
                if nome and len(dados['exemplos']) < 3 \
                        and nome not in dados['exemplos']:
                    dados['exemplos'].append(nome)
                continue
            movimento[chave] = (movimento.get(chave, 0.0)
                                + sinal * numero(pendente.get('quantidade')))
    return movimento, sem_lote


def confianca_do_saldo(inventario_em, envio_data, retornos,
                       sem_lote=None, sem_casar=None, base='fila'):
    """A comparação de saldo vale? E, se não vale, por quê?

    A conta da aba Saldo é:

        inventário da ANVISA (uma FOTO, de uma data)
        + o que ainda não subiu (do ponteiro do Digifarma para cá)
        = saldo do Digifarma hoje

    Ela só fecha se a foto for de DEPOIS do último envio. Duas coisas
    quebram isso, e as duas aconteceram nesta farmácia:

    1. FOTO VELHA. Se o inventário é de 05/08 e houve transmissão depois,
       o que subiu nesse meio está na ANVISA de verdade mas não na foto —
       e, como já passou do ponteiro, também não entra em "ainda não
       subiu". Fica contado em lugar nenhum, e vira sobra na tela.

    2. LOTE RECUSADO. A ANVISA recusa o lote INTEIRO: um erro numa venda
       derruba todas as movimentações daquele envio. Só que o ponteiro do
       Digifarma andou assim mesmo. Então ele considera transmitido o que
       a ANVISA não registrou, e cada item daquele lote aparece como
       diferença que ninguém consegue explicar na prateleira.

    Nos dois casos o número na tela não é divergência de estoque - é a
    conta comparando coisas de datas diferentes. O app precisa DIZER isso
    em vez de mostrar "+3" como se fosse falta de mercadoria. Foi o que a
    farmácia encontrou em 26/08: "os produtos estão certos, mas o saldo
    não confere".

    Devolve {'confiavel': bool, 'motivos': [...]} — motivo é chave, não
    frase: quem escreve a frase é a tela."""
    motivos = []
    foto = texto(inventario_em)[:10]
    envio = texto(envio_data)[:10]
    if not foto:
        motivos.append('sem_inventario')
    elif base != 'foto' and envio and foto < envio:
        # Só quando a correção vem da FILA. Contando desde a foto, a conta
        # deixou de depender da relação entre as duas datas: ela soma tudo
        # que se moveu depois da foto, transmitido ou não. Continuar
        # reclamando disso seria assustar por um defeito já consertado.
        motivos.append('foto_anterior_ao_envio')
    for r in retornos or []:
        if r.get('aceito') is False:
            motivos.append('lote_recusado')
            break
    # 3. MOVIMENTO QUE NÃO ENTROU NA CONTA. Pendência sem número de lote, ou
    #    com M.S./lote grafado diferente do cadastro, não consegue ser somada
    #    a lote nenhum. O Digifarma tem o saldo, a ANVISA não, e a correção
    #    que explicaria isso ficou de fora — a diferença aparece na tela sem
    #    explicação possível na prateleira.
    if sem_lote:
        motivos.append('pendente_sem_lote')
    if sem_casar:
        motivos.append('pendente_sem_casar')
    return {'confiavel': not motivos, 'motivos': motivos,
            'inventarioEm': foto, 'envioEm': envio}


def parear_lote_em_dois_ms(itens):
    """O MESMO lote aparecendo sob dois registros M.S. diferentes.

    A primeira versão disto chamava o caso de "cadastro duplicado" e mandava
    unificar. A farmácia mandou as duas telas do site da ANVISA e derrubou a
    conclusão:

        M.S. 1.1213.0443.003-4  OLANZAPINA 2,5 MG  BIOSINTÉTICA  lote 2508169
        M.S. 1.0573.0642.003-0  OLANZAPINA 2,5 MG  ACHÉ          lote 2508169

    Dois FABRICANTES diferentes, os dois legítimos, os dois no SNGPC. Lote é
    numeração de fabricante — dois fabricantes usarem o mesmo número é
    coincidência possível, e aqui aconteceu. Mandar unificar teria destruído
    um cadastro bom.

    Então o que se afirma é só o que se observa, e o que se observa tem duas
    leituras possíveis:

      TOTAIS BATEM. A farmácia tem tantas caixas quanto a ANVISA registra, só
        que repartidas entre os cadastros de um jeito diferente. É entrada
        lançada no cadastro errado — problema de escrituração, não de
        prateleira. Foi este o caso da OLANZAPINA: 5 de cada lado, 3+2 lá e
        5+0 aqui.

      TOTAIS NÃO BATEM. Aí há as duas coisas ao mesmo tempo, e a repartição
        entre cadastros não explica tudo. Continua valendo conferir.

    O que esta função NUNCA diz é qual cadastro é o certo, nem que um deles
    sobra. Quem sabe é quem tem a caixa na mão e lê o fabricante nela."""
    por_lote = {}
    for item in itens:
        lote = texto(item.get('lote')).upper()
        ms = so_digitos(item.get('ms'))
        if lote and ms:
            por_lote.setdefault(lote, {}).setdefault(ms, []).append(item)

    pares = 0
    for lote, por_ms in por_lote.items():
        if len(por_ms) < 2:
            continue
        todos = [i for lista in por_ms.values() for i in lista]
        digi = round(sum(numero(i.get('saldoDigifarma')) for i in todos), 3)
        sngpc = round(sum(numero(i.get('saldoSngpc')) for i in todos), 3)
        outros_ms = sorted(por_ms)
        for ms, lista in por_ms.items():
            for item in lista:
                item['motivo'] = 'lote_em_dois_ms'
                item['outroMs'] = ', '.join(o for o in outros_ms if o != ms)
                item['totalDigifarmaLote'] = digi
                item['totalSngpcLote'] = sngpc
                item['totaisBatem'] = (digi == sngpc)
        pares += 1
    return pares


def parear_lote_trocado(itens):
    """O lote que só o Digifarma tem e o que só a ANVISA tem, no mesmo M.S.
    e com a mesma quantidade, são o mesmo estoque com o número de lote
    registrado de dois jeitos. Em 20/10, AMOX+CLAVU tinha 3 no DFG3073A no
    Digifarma e 3 no DFG6142A na ANVISA: o app mandava procurar "entrada não
    transmitida", e a entrada tinha subido havia mais de um mês.

    Só pareia sem movimento pendente dos dois lados (aí a quantidade é a
    foto pura) e um a um: dois candidatos com a mesma quantidade não viram
    par por sorteio."""
    def livre(i):
        return not round(numero(i.get('movimentoDesdeEnvio')), 3)

    so_aqui, so_la = {}, {}
    for item in itens:
        ms = so_digitos(item.get('ms'))
        if not ms or not livre(item):
            continue
        digi = round(numero(item.get('saldoDigifarma')), 3)
        sngpc = round(numero(item.get('saldoSngpc')), 3)
        if item.get('motivo') == 'anvisa_zerada_lote' and digi > 0 and not sngpc:
            so_aqui.setdefault((ms, digi), []).append(item)
        elif item.get('motivo') == 'so_na_anvisa' and sngpc > 0 and not digi:
            so_la.setdefault((ms, sngpc), []).append(item)

    pares = 0
    for chave, aqui in so_aqui.items():
        la = so_la.get(chave, [])
        if len(aqui) != 1 or len(la) != 1:
            continue
        a, b = aqui[0], la[0]
        a['motivo'] = b['motivo'] = 'lote_trocado'
        a['loteParceiro'], b['loteParceiro'] = b['lote'], a['lote']
        pares += 1
    return pares


def marcar_resto_no_lote(itens, controlados):
    """Produto zerado no balcão (PROD_SALDO) e na ANVISA, mas com saldo na
    tabela de lotes: o resto ficou em LOTES, que não acompanhou a baixa. Em
    20/10, QUETROS tinha 1 no lote e 0 no balcão e no site. Não é
    divergência com a ANVISA, e a etiqueta "zerado na ANVISA" mandava mexer
    na escrituração."""
    produto = {texto(c.get('codigo')): c.get('saldoProduto')
               for c in controlados or [] if texto(c.get('codigo'))}
    marcados = 0
    for item in itens:
        if item.get('motivo') not in ('anvisa_zerada_produto', 'anvisa_zerada_lote', 'quantidade'):
            continue
        saldo_produto = produto.get(texto(item.get('codigo')))
        if saldo_produto is None or round(numero(saldo_produto), 3):
            continue
        sngpc_ms = item.get('saldoSngpcMs', item.get('saldoSngpc'))
        if (numero(item.get('saldoDigifarma')) > 0 and not round(numero(sngpc_ms), 3)
                and not round(numero(item.get('movimentoDesdeEnvio')), 3)):
            item['motivo'] = 'resto_no_lote'
            item['saldoProduto'] = 0.0
            marcados += 1
    return marcados


def classificar_divergencia(registro, saldo_anvisa, ms_no_inventario):
    """Divergência de saldo não é uma coisa só, e cada tipo se resolve num
    lugar diferente. Sem isso o app mistura 'falta transmitir a entrada'
    com 'a contagem não fecha' na mesma etiqueta de sobra.

    O nome diz o que se OBSERVA, não a causa. Um lote ausente do inventário
    da ANVISA quer dizer saldo zero lá, e zero tanto pode ser entrada que
    não subiu quanto saldo errado no Digifarma — a farmácia confirmou os
    dois casos no mesmo dia. Afirmar a causa na etiqueta manda gente
    mexer na escrituração quando o problema era o estoque."""
    if registro['saldoDigifarma'] < 0:
        # o Digifarma é a verdade, mas aqui a verdade dele está torta:
        # saída lançada sem a entrada correspondente
        return 'negativo'
    if not registro['ms']:
        # a chave da comparação é M.S. + lote. Sem M.S. o item não pode
        # casar com a ANVISA nem por acaso: qualquer diferença que apareça
        # é do cadastro, não do estoque, e mandar conferir prateleira por
        # causa dela é trabalho jogado fora.
        return 'sem_ms'
    if not saldo_anvisa:
        return ('anvisa_zerada_produto' if registro['ms'] not in ms_no_inventario
                else 'anvisa_zerada_lote')
    return 'quantidade'


def listar_controlados(conexao, info):
    """Todo produto marcado como psicotrópico ou antimicrobiano, com saldo.

    A aba Saldo só enxerga quem diverge da ANVISA. Produto marcado por
    engano e sem movimento nenhum nunca aparece lá — e é exatamente ele que
    se quer achar para desmarcar. Por isso esta lista é o cadastro inteiro,
    não o que sobrou de uma comparação.

    Devolve o que a tela precisa para decidir sem ir ao servidor: as duas
    marcas separadas (desmarcar uma não é desmarcar a outra) e os dois
    saldos que o Digifarma guarda."""
    sql = CONSULTAS['controlados_em_estoque'].replace(
        '{EXPRESSAO}', montar_expressao_saldo(info))
    itens = []
    for linha in consultar(conexao, sql):
        psico = texto(linha.get('PSICOTROPICO')).strip().upper() == 'S'
        anti = texto(linha.get('ANTIMICROBIANO')).strip().upper() == 'S'
        if not psico and not anti:
            continue
        itens.append({
            'codigo': texto(linha.get('PRODUTO_ID')),
            'descricao': texto(linha.get('PRODUTO')).strip(),
            'ms': so_digitos(linha.get('REGISTRO_MS')),
            'ean': so_digitos(linha.get('COD_BARRAS')),
            'psicotropico': psico,
            'antimicrobiano': anti,
            'saldo': round(numero(linha.get('SOMA_LOTES')), 3),
            'saldoProduto': round(numero(linha.get('PROD_SALDO')), 3),
            # Cadastro inativo entrava nas vendas e não nesta lista: o
            # Somalium vendido em 29/10 não aparecia aqui. Fica na lista,
            # marcado, porque a venda dele vai para o SNGPC do mesmo jeito.
            'inativo': texto(linha.get('PROD_ATIVO')).strip().upper() not in ('', 'S'),
        })
    return itens


def montar_inventario(conexao, config, data_inventario=None, usar_envio=False):
    import mapa_xml

    resultado = {'atualizadoEm': datetime.datetime.now().isoformat(timespec='seconds')}
    DESCRICOES.clear()
    DESCRICOES_POR_MS.clear()

    # ------------------------------------------------------------
    # 1. ponteiros do último envio
    # ------------------------------------------------------------
    linhas = consultar(conexao, CONSULTAS['ponteiros'])
    ponteiros = linhas[0] if linhas else {}
    ptr_venda, ponteiro_forcado = ponteiro_de_venda(ponteiros, config)
    ptr_entrada = int(numero(ponteiros.get('ULT_ENTRADA_CAB_NOTA_ID')))
    ptr_perda = int(numero(ponteiros.get('ULT_SAIDA_PERDA_ID')))
    ptr_transf = int(numero(ponteiros.get('ULT_SAIDA_TRANSFERENCIA_ID')))
    ultimo_envio = texto(ponteiros.get('ULTIMO_ENVIO_SNGPC'))[:10] or None

    # ------------------------------------------------------------
    # 2. XML da última transmissão
    # ------------------------------------------------------------
    caminho_xml = arquivar_xml(config)
    try:
        da_rede, situacao_rede = copiar_xml_da_rede(config)
        if situacao_rede:
            resultado['xmlRede'] = situacao_rede
    except Exception as e:
        registrar('Falha ao trazer o XML dos outros computadores (%s).' % type(e).__name__)
        da_rede = []
    # o último envio pode ter saído do caixa: vale o arquivo mais novo
    candidatos = [c for c in [caminho_xml] + da_rede if c and os.path.exists(c)]
    if candidatos:
        caminho_xml = max(candidatos, key=os.path.getmtime)
    dados_xml = None
    if caminho_xml:
        try:
            dados_xml = mapa_xml.ler(caminho_xml)
        except Exception as e:
            registrar('Não consegui ler o XML (%s): %s' % (caminho_xml, e))

    cabecalho = (dados_xml or {}).get('cabecalho', {})
    # o período vem do cabeçalho do XML — é exato, não precisa deduzir
    periodo_de = cabecalho.get('dataInicio') or anterior(ultimo_envio)
    periodo_ate = cabecalho.get('dataFim') or ultimo_envio
    # ULTIMO_ENVIO_SNGPC é o FIM do período, não o dia da transmissão: o
    # período 17 a 18/10, transmitido em 19/10, virava um "Envio de 18/10"
    # pendente nos Aceites, que nunca existiu. Com XML arquivado, a data do
    # envio é a do arquivo (a mesma chave dos enviosConhecidos).
    do_arquivo = re.match(r'sngpc_(\d{4}-\d{2}-\d{2})',
                          os.path.basename(caminho_xml or ''), re.I)
    data_envio = (do_arquivo.group(1) if do_arquivo else None) or ultimo_envio or periodo_ate

    resultado['envio'] = {
        'data': data_envio,
        'movimentosDe': periodo_de,
        'movimentosAte': periodo_ate,
        'ULT_SAIDA_VENDA_NOTA_ID': ptr_venda,
        'ULT_ENTRADA_CAB_NOTA_ID': ptr_entrada,
        'arquivoXml': os.path.basename(caminho_xml) if caminho_xml else None,
        'envioPorApi': texto(ponteiros.get('ENVIO_API')).upper() in ('S', 'T', '1', 'TRUE'),
        'ponteiroForcado': ponteiro_forcado,
        # o que o Digifarma diz, mesmo com o remendo do config por cima:
        # sem isto o app mostra so o numero remendado e nao da para ver
        # quanto ele andou alem do banco.
        'ponteiroDoDigifarma': int(numero(ponteiros.get('ULT_SAIDA_VENDA_NOTA_ID'))),
        # O aceite do INVENTÁRIO o Digifarma guarda — é o INVENTARIO_ACEITO.
        # O de cada envio de movimentação, não: para esse a aba Aceites
        # continua sendo marcada à mão. São coisas diferentes e o app
        # precisa dizer qual é qual.
        'inventarioAceito': texto(ponteiros.get('INVENTARIO_ACEITO')).upper()
                            in ('S', 'T', '1', 'TRUE'),
        'inventarioEnviadoEm': texto(ponteiros.get('ULTIMO_ENVIO_INVENTARIO'))[:10] or None,
        'periodoTransmitido': texto(ponteiros.get('ULTIMO_PERIODO_TRANSMITIDO')),
        # qual máquina rodou a última sincronização: é o que responde
        # "quem transmitiu?" quando o ponteiro daqui não avança
        'terminalSinc': texto(ponteiros.get('ID_TERMINAL_SINC')),
        'sincronizadoEm': texto_hora(ponteiros.get('DATA_HORA_SINC')),
    }

    # NÃO tente deduzir daqui se o último lote foi transmitido.
    #
    # A tentativa óbvia é comparar 'movimentosAte' (cabeçalho do XML) com
    # 'data' (ULTIMO_ENVIO_SNGPC) e gritar quando o XML passa do envio. Foi
    # feito em 18/08/2026 e acusou de cara uma farmácia que estava em dia:
    # as duas datas NÃO seguem a mesma convenção. No caso real, o site da
    # ANVISA exibia o lote aceito como 15/08 a 16/08, o cabeçalho do mesmo
    # XML dizia 16/08 a 17/08, e o ULTIMO_ENVIO_SNGPC marcava 15/08 — três
    # números diferentes para uma transmissão que estava perfeita.
    #
    # Um alarme que acende todo dia numa tela que diz "os números abaixo
    # estão errados" é pior que nenhum: ensina a farmácia a ignorar avisos.
    # Quem sabe se o lote foi aceito é o Relatório Status de Transmissão do
    # site, e o Digifarma não guarda esse retorno para movimentação — só
    # para o inventário, no INVENTARIO_ACEITO. Por isso o aceite de envio
    # continua sendo marcado à mão, na aba Aceites.

    if dados_xml:
        resultado['xml_envio'] = {
            'arquivo': dados_xml['arquivo'],
            'total': dados_xml['total'],
            'datas': dados_xml['datas'],
            'porTipo': {t: round(sum(i['quantidade'] for i in b.values()), 3)
                        for t, b in dados_xml['movimentos'].items()},
        }

    # ------------------------------------------------------------
    # 3. pendentes de transmissão — pelos PONTEIROS
    # ------------------------------------------------------------
    corte_data = periodo_ate or (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    pendentes = {}
    try:
        pendentes['vendas'] = consultar(conexao, CONSULTAS['saidas_pendentes'], (ptr_venda,))
        pendentes['entradas'] = consultar(conexao, CONSULTAS['entradas_pendentes'], (ptr_entrada,))
        # ponteiro de perda e de transferência ficam em 0: corta por data
        pendentes['perdas'] = consultar(conexao, CONSULTAS['perdas_pendentes'], (corte_data, ptr_perda))
        pendentes['transferencias'] = consultar(
            conexao, CONSULTAS['transferencias_pendentes'], (ptr_transf, corte_data))
    except Exception as e:
        registrar('Falha ao levantar pendentes: %s' % e)

    resultado['pendentes'] = formatar_pendentes(pendentes)
    resultado['resumoPendentes'] = {t: len(v) for t, v in resultado['pendentes'].items()}

    # de qual nota fiscal veio cada lote que entrou
    try:
        resultado['entradasPorNota'] = entradas_recentes(conexao, ptr_entrada,
                                                          config=config)
    except Exception as e:
        registrar('Falha ao levantar as entradas por nota: %s' % e)

    # o que a ANVISA respondeu de cada transmissão
    retorno = retorno_sngpc(conexao)
    if retorno is not None:
        resultado['retornoSngpc'] = retorno
    try:
        resultado['retornoArquivos'] = retornos_em_arquivo(config)
    except Exception as e:
        registrar('Falha ao ler os arquivos de retorno da ANVISA: %s' % e)

    # A escrita no Digifarma está aberta? Até quando?
    #
    # Ligada pelo app, ela vale uma hora e se fecha sozinha. Ligada no
    # servidor, pelo ATUALIZAR_AGENTE.bat, fica SEM PRAZO — de propósito:
    # quem está na máquina sabe o que está fazendo. Só que o app não dizia
    # isso em lugar nenhum, e uma porta que ninguém vê aberta é
    # exatamente o problema que este projeto passou semanas fechando.
    ligada, limite = prazo_do_ajuste(config)
    resultado['escrita'] = {
        'ligada': bool(ligada),
        'ate': limite.isoformat(timespec='seconds') if limite else '',
        'semPrazo': bool(ligada and not limite),
    }

    # ------------------------------------------------------------
    # 3b. movimento desde o último envio, por M.S. + lote
    # ------------------------------------------------------------
    # O inventário do SNGPC é a foto do ÚLTIMO ENVIO; o saldo do Digifarma é
    # de agora. Entre um e outro a farmácia vendeu e recebeu. Comparar as
    # duas fotos direto acusa como divergência tudo que se moveu no
    # intervalo — inclusive a entrada de ontem, que ainda nem podia estar
    # no inventário. A conta certa é:
    #
    #     SNGPC (último envio) + entradas − vendas − perdas − transferências
    #     = saldo do Digifarma hoje
    #
    # E o que NÃO entra nesta conta precisa ser contado, não descartado. Um
    # movimento pendente sem número de lote não tem como ser somado a lote
    # nenhum — mas ele existe, o Digifarma tem o saldo dele, e a ANVISA não.
    # Descartar calado deixa uma diferença na tela que ninguém consegue
    # explicar olhando a prateleira, porque a explicação não está lá: está
    # num cadastro sem lote.
    #
    # Foi assim que a farmácia encontrou "os produtos estão certos, mas o
    # saldo não confere", e é o mesmo defeito que a ANVISA já tinha apontado
    # de outro jeito: "lote nao informado".
    movimento_pendente, sem_lote = movimento_por_lote(resultado['pendentes'])
    if sem_lote:
        resultado['pendenteSemLote'] = sem_lote
        registrar('Movimento pendente SEM LOTE ficou de fora da conta do '
                  'saldo: %s. A diferença desses itens aparece na tela sem '
                  'explicação possível na prateleira.'
                  % ', '.join('%d em %s' % (v['quantos'], t)
                              for t, v in sorted(sem_lote.items())))

    # ------------------------------------------------------------
    # 4. saldo do Digifarma × inventário da ANVISA
    # ------------------------------------------------------------
    saldo_anvisa, inventario_em, campos_anvisa, fora_do_criterio = ler_inventario_anvisa(conexao)
    # data do inventário: prioridade é a data pedida na linha de comando;
    # senão, se veio de "--envio"/botão "Atualizar envio", a data do último
    # envio ao SNGPC; senão, o carimbo que o próprio Anvisa.exe deixou.
    data_do_inventario = (
        data_inventario
        or (ultimo_envio if usar_envio else None)
        or (inventario_em or '')[:10]
        or None
    )
    resultado['inventario'] = {
        'data': data_do_inventario,
        'origem': 'INVENTARIO_SNGPC (site da ANVISA, via Anvisa.exe)',
        'itens': len(saldo_anvisa),
        'camposAnvisa': {k: texto(v) for k, v in (campos_anvisa or {}).items() if v},
        # quantas linhas do inventário do SNGPC ficaram de fora por não
        # estarem marcadas como psicotrópico nem antimicrobiano
        'foraDoCriterio': fora_do_criterio,
    }
    # A tela do Saldo mostrava "+3" com a mesma cara para divergência de
    # verdade e para conta comparando datas diferentes. Aqui o agente diz
    # qual é qual; a frase quem escreve é o app.
    # A confiança é calculada aqui e RECALCULADA depois da comparação: o
    # pendenteSemCasar só existe quando os dois laços já consumiram o que
    # deu para consumir. Deixar só aqui daria um veredito sobre um dado que
    # ainda não foi apurado — parecendo certo e sendo cego para metade dos
    # motivos.
    resultado['inventario']['confianca'] = confianca_do_saldo(
        data_do_inventario, ultimo_envio, resultado.get('retornoSngpc'),
        resultado.get('pendenteSemLote'), resultado.get('pendenteSemCasar'))

    # antes de consumir saldo_anvisa: saber se o M.S. aparece em ALGUM lote
    # do inventário é o que separa "não transmiti a entrada" de "o lote
    # sumiu do inventário"
    # A CORREÇÃO QUE A COMPARAÇÃO USA.
    #
    # Era o movimento PENDENTE — o que está depois do ponteiro. Só que a foto
    # da ANVISA não é da data do ponteiro: é da data em que o Anvisa.exe
    # baixou. Entre uma e outra, tudo que se moveu ficava contado em lugar
    # nenhum, e virava divergência na tela.
    #
    # Agora é tudo que se moveu DESDE A FOTO, transmitido ou não. Não depende
    # do ponteiro, e por isso continua certa mesmo com o ponteiro errado.
    foto_hora = hora_da_foto(config)
    sem_envio_desde = foto_sem_o_ultimo_envio(
        inventario_em, foto_hora, xml_depois_da_foto(config, foto_hora))
    if sem_envio_desde:
        resultado['inventario']['fotoAntesDoEnvio'] = sem_envio_desde
    # o que a API do SNGPC respondeu (cache do servidor, sem rede aqui)
    try:
        resultado['apiSngpc'] = envios_da_api_em_cache()
        sem_validacao = foto_sem_envio_validado(
            inventario_em, foto_hora, resultado['apiSngpc']['envios'])
        if sem_validacao:
            resultado['inventario']['fotoAntesDaValidacao'] = sem_validacao
            if not sem_envio_desde or sem_validacao < sem_envio_desde:
                sem_envio_desde = sem_validacao
    except Exception as e:
        registrar('Falha ao ler o resultado da API do SNGPC: %s' % e)
    # o ponteiro andou depois da foto: a fila da conta começa no ponteiro
    # daquela hora. Com o ponteiro remendado no config, fica a conta antiga.
    if not ponteiro_forcado:
        try:
            na_foto = ponteiros_na_hora(foto_hora)
            da_foto = fila_desde_a_foto(conexao, na_foto, ptr_venda, ptr_entrada,
                                        resultado['pendentes'])
            if da_foto is not None:
                movimento_pendente, _ = movimento_por_lote(da_foto)
                resultado['inventario']['ponteiroNaFoto'] = {
                    'em': na_foto.get('em'), 'venda': na_foto.get('venda'),
                    'entrada': na_foto.get('entrada')}
                registrar('O ponteiro andou depois da foto (venda %s -> %s, entrada %s -> %s): '
                          'a conta do saldo conta o movimento desde o ponteiro da foto.'
                          % (na_foto.get('venda'), ptr_venda, na_foto.get('entrada'), ptr_entrada))
        except Exception as e:
            registrar('Falha ao contar o movimento desde o ponteiro da foto: %s' % e)
    movimento_pendente, resultado['baseDaCorrecao'] = correcao_do_saldo(
        conexao, inventario_em, movimento_pendente, ultimo_envio, sem_envio_desde)

    ms_no_inventario = {chave[0] for chave in saldo_anvisa}
    # totais por medicamento, somando os lotes. A tela do Digifarma mostra o
    # PRODUTO; o app compara LOTE a lote. Sem os dois números lado a lado,
    # quem confere lê 6 no app, 9 no Digifarma e conclui que o app erra —
    # quando os outros 3 estão em lotes que batem e por isso nem aparecem.
    total_ms_anvisa = {}
    for (ms_lote, _), quantidade in saldo_anvisa.items():
        total_ms_anvisa[ms_lote] = total_ms_anvisa.get(ms_lote, 0.0) + quantidade
    # o dicionário é consumido na comparação (pop); guardar a cópia é o que
    # permite listar depois TODOS os lotes de um medicamento
    anvisa_por_lote = dict(saldo_anvisa)

    itens = []
    try:
        por_chave, info_saldo = saldo_por_lote(conexao, config)
        resultado['inventario']['colunaSaldo'] = info_saldo['coluna']
        resultado['inventario']['modoSaldo'] = info_saldo['modo']

        # O cadastro inteiro de controlados, para a aba Controlados. Falhar
        # aqui não pode derrubar o inventário: é lista de consulta, não a
        # conta do saldo.
        try:
            resultado['controlados'] = listar_controlados(conexao, info_saldo)
        except Exception as e:
            registrar('Não consegui listar os controlados do cadastro: %s' % e)

        total_ms_digifarma = {}
        for (ms_lote, _), registro in por_chave.items():
            total_ms_digifarma[ms_lote] = (total_ms_digifarma.get(ms_lote, 0.0)
                                           + registro['saldoDigifarma'])

        # todos os lotes de cada medicamento, dos dois lados. A lista só
        # mostra o lote que diverge; sem os irmãos, não dá para entender por
        # que o total do Digifarma é maior nem conferir contra a tela.
        lotes_por_ms = {}
        for (ms_lote, num_lote), registro in por_chave.items():
            lotes_por_ms.setdefault(ms_lote, {})[num_lote] = {
                'lote': num_lote,
                'digifarma': registro['saldoDigifarma'],
                'sngpc': 0.0,
            }
        for (ms_lote, num_lote), quantidade in anvisa_por_lote.items():
            irmao = lotes_por_ms.setdefault(ms_lote, {}).setdefault(
                num_lote, {'lote': num_lote, 'digifarma': 0.0, 'sngpc': 0.0})
            irmao['sngpc'] = round(quantidade, 3)
        # o movimento que ainda falta subir, por lote irmão: sem ele a tela
        # mostra a foto (5) de um lote que hoje está em 4 na ANVISA e não
        # consegue ver que o total da ANVISA bate com o saldo do balcão
        for ms_lote, lotes in lotes_por_ms.items():
            for num_lote, irmao in lotes.items():
                # sempre presente (mesmo 0): é como a tela sabe que pode somar
                irmao['pendente'] = round(movimento_pendente.get((ms_lote, num_lote), 0.0), 3)

        ja_na_anvisa = 0
        lotes_ja_na_anvisa = []
        for chave, registro in por_chave.items():
            anvisa = saldo_anvisa.pop(chave, 0.0)
            pendente = round(movimento_pendente.pop(chave, 0.0), 3)
            # Lote que JÁ bate com a ANVISA sem precisar do movimento
            # pendente: sinal de que o site já recebeu essa venda, mas o
            # ponteiro deste Digifarma não avançou — envio feito por outra
            # máquina, por exemplo. Aí a conta desconta a mesma venda duas
            # vezes (a ANVISA já descontou, e o agente desconta de novo) e
            # inventa divergência. Contamos para poder avisar em vez de
            # publicar número inflado sem explicação.
            if pendente and not round(registro['saldoDigifarma'] - anvisa, 3):
                ja_na_anvisa += 1
                # guardar QUAIS, e não só quantos: é cruzando estes lotes
                # com as vendas da fila que se descobre até onde o envio
                # já foi — a pergunta que o agente vinha jogando de volta
                # para a farmácia responder de cabeça
                lotes_ja_na_anvisa.append(list(chave))
            # lote zerado dos dois lados não é divergência nem notícia:
            # publicar tudo só engorda o farmacia/inventario
            if not registro['saldoDigifarma'] and not anvisa and not pendente:
                continue
            esperado = round(anvisa + pendente, 3)
            registro['saldoSngpc'] = round(anvisa, 3)
            if pendente:
                # o que ainda não subiu: é o que explica a diferença entre a
                # foto do envio e o saldo de agora
                registro['movimentoDesdeEnvio'] = pendente
                registro['esperadoSngpc'] = esperado
            registro['diferenca'] = round(registro['saldoDigifarma'] - esperado, 3)
            if registro['diferenca']:
                registro['motivo'] = classificar_divergencia(
                    registro, anvisa, ms_no_inventario)
            # só quando o medicamento tem mais de um lote: aí o número do
            # lote não bate com a tela do Digifarma e o total explica
            digi_ms = round(total_ms_digifarma.get(chave[0], 0.0), 3)
            anvisa_ms = round(total_ms_anvisa.get(chave[0], 0.0), 3)
            irmaos = lotes_por_ms.get(chave[0], {})
            if digi_ms != registro['saldoDigifarma'] or anvisa_ms != registro['saldoSngpc']:
                registro['saldoDigifarmaMs'] = digi_ms
                registro['saldoSngpcMs'] = anvisa_ms
            if registro.get('motivo') and len(irmaos) > 1:
                registro['lotesDoMs'] = sorted(irmaos.values(), key=lambda x: x['lote'])
            itens.append(registro)
        resultado['inventario']['jaNaAnvisa'] = ja_na_anvisa
        resultado['inventario']['lotesJaNaAnvisa'] = lotes_ja_na_anvisa
    except Exception as e:
        registrar('Falha ao levantar o saldo por lote: %s' % e)

    # o que a ANVISA tem e o Digifarma não
    for (ms, lote), quantidade in saldo_anvisa.items():
        pendente = round(movimento_pendente.pop((ms, lote), 0.0), 3)
        esperado = round(quantidade + pendente, 3)
        if not esperado:
            continue  # o movimento pendente já zerou o lote: nada a conferir
        item = {
            'codigo': '',
            'descricao': (DESCRICOES.get((ms, lote))
                          or DESCRICOES_POR_MS.get(ms)
                          or '(só no inventário da ANVISA)'),
            'ms': ms, 'ean': '', 'lote': lote, 'validade': '',
            'saldoDigifarma': 0.0, 'saldoSngpc': round(quantidade, 3),
            'diferenca': round(-esperado, 3),
            'motivo': 'so_na_anvisa',
        }
        if pendente:
            item['movimentoDesdeEnvio'] = pendente
            item['esperadoSngpc'] = esperado
        itens.append(item)

    # A segunda perda silenciosa. Os dois laços acima consomem
    # movimento_pendente com .pop(): o que sobra é movimento que a farmácia
    # tem na fila e que não casou com lote nenhum — nem do Digifarma, nem da
    # ANVISA. Em geral é M.S. ou lote grafado diferente entre o cadastro e o
    # movimento.
    #
    # Ele estava sendo jogado fora sem uma linha de log. E é justamente o que
    # deveria estar explicando alguma diferença na tela: enquanto ele não é
    # aplicado, o lote correspondente aparece como sobra sem motivo.
    sobrou_pendente = {k: v for k, v in movimento_pendente.items() if round(v, 3)}
    if sobrou_pendente:
        resultado['pendenteSemCasar'] = [
            {'ms': ms, 'lote': lote, 'quantidade': round(q, 3)}
            for (ms, lote), q in sorted(sobrou_pendente.items())][:20]
        registrar('%d movimento(s) pendente(s) não casaram com lote nenhum '
                  'dos dois lados e ficaram de fora da conta: %s'
                  % (len(sobrou_pendente),
                     ', '.join('%s/%s' % (ms or '(sem M.S.)', lote)
                               for ms, lote in sorted(sobrou_pendente)[:5])))

    # O mesmo lote nos dois lados com M.S. diferentes é UM problema de
    # cadastro, não duas divergências de estoque. Parear tem que vir depois
    # de todos os itens existirem, porque o par mora em metades diferentes
    # da comparação.
    pares_ms = parear_lote_em_dois_ms(itens)
    if pares_ms:
        resultado['inventario']['loteEmDoisMs'] = pares_ms
        registrar('%d lote(s) aparecem sob dois registros M.S. diferentes. '
                  'Pode ser entrada lançada no cadastro errado — ou dois '
                  'fabricantes com o mesmo número de lote.' % pares_ms)

    trocados = parear_lote_trocado(itens)
    if trocados:
        resultado['inventario']['loteTrocado'] = trocados
        registrar('%d lote(s) com número diferente entre o Digifarma e a ANVISA '
                  '(mesmo M.S., mesma quantidade).' % trocados)
    restos = marcar_resto_no_lote(itens, resultado.get('controlados'))
    if restos:
        resultado['inventario']['restoNoLote'] = restos
        registrar('%d lote(s) com saldo em LOTES e produto zerado no balcão e na '
                  'ANVISA.' % restos)

    # o veredito do caso "iguais com movimento", lote a lote: falhar aqui
    # só tira o veredito da tela, nunca a sincronização
    resultado['itens'] = itens
    try:
        anotar_vereditos(resultado)
    except Exception as e:
        registrar('Falha ao calcular o veredito dos lotes: %s' % e)

    # agora sim, com tudo apurado
    resultado['inventario']['confianca'] = confianca_do_saldo(
        data_do_inventario, ultimo_envio, resultado.get('retornoSngpc'),
        resultado.get('pendenteSemLote'), resultado.get('pendenteSemCasar'),
        resultado.get('baseDaCorrecao', 'fila'))

    # As vendas de cada lote que diverge. É a primeira pergunta da farmácia
    # diante de uma diferença — "esse saiu?" — e sem a resposta ela vai
    # conferir na prateleira um lote que simplesmente foi vendido.
    #
    # Só nos itens COM motivo: quem bate não gera pergunta, e pendurar
    # venda em 700 lotes certos engorda o farmacia/inventario à toa.
    try:
        saidas = vendas_recentes_por_lote(conexao)
        for i in itens:
            if not i.get('motivo'):
                continue
            venda = saidas.get((i['ms'], texto(i.get('lote')).upper()))
            if venda and venda['linhas']:
                i['vendas'] = venda
    except Exception as e:
        registrar('Falha ao cruzar as divergências com as vendas: %s' % e)

    # de que lista é cada item — psicotrópico ou antimicrobiano. Vai junto
    # com o item para o app e para a folha de conferência não precisarem
    # voltar ao banco só para separar as duas listas.
    try:
        classe_produto, classe_ms = classes_por_medicamento(conexao)
        for i in itens:
            i['classe'] = (classe_produto.get(i.get('codigo'))
                           or classe_ms.get(i['ms']) or '')
        # o movimento pendente também: cada lista leva as suas vendas
        for linhas_tipo in resultado['pendentes'].values():
            for p in linhas_tipo:
                p['classe'] = classe_ms.get(so_digitos(p['ms']), '')
    except Exception as e:
        registrar('Falha ao classificar psicotrópico/antimicrobiano: %s' % e)

    # o laboratório, para quem confere a caixa na prateleira
    try:
        laboratorios = laboratorios_por_medicamento(conexao)
        anotar_laboratorio(itens, *laboratorios)
    except Exception as e:
        laboratorios = ({}, {})
        registrar('Falha ao levantar o laboratório dos produtos: %s' % e)

    resultado['itens'] = itens
    resultado['resumoSaldo'] = {}
    for i in itens:
        if i.get('motivo'):
            resultado['resumoSaldo'][i['motivo']] = resultado['resumoSaldo'].get(i['motivo'], 0) + 1

    # ------------------------------------------------------------
    # 5. conferência do XML contra as vendas do período
    # ------------------------------------------------------------
    # "0 divergências" tanto pode ser conferência limpa quanto conferência
    # que não aconteceu — sem XML, sem período, ou sem venda nenhuma no
    # período. O app precisa saber a diferença; o mesmo zero enganoso do
    # saldo, que fazia 4135 sobras parecerem divergência.
    resumo_xml = {
        'temXml': bool(dados_xml),
        'arquivo': (dados_xml or {}).get('arquivo'),
        'periodoDe': periodo_de,
        'periodoAte': periodo_ate,
        # só o fim escrito no XML; o periodoAte cai para o último envio
        # registrado quando o cabeçalho não tem data
        'fimNoXml': texto(cabecalho.get('dataFim'))[:10],
    }
    if dados_xml and periodo_de and periodo_ate:
        saidas = consultar(conexao, CONSULTAS['saidas_periodo'], (periodo_de, periodo_ate))
        do_banco = [{
            'ms': texto(l.get('REGISTRO_MS')),
            'lote': texto(l.get('NUM_LOTE')),
            'descricao': texto(l.get('PRODUTO')),
            'quantidade': numero(l.get('QUANTIDADE')),
            'venda': l.get('VENDA'),
        } for l in saidas]
        # só as VENDAS do XML entram aqui; entradas são outro balde
        vendas_xml = dados_xml['movimentos'].get('venda', {})
        divergencias = mapa_xml.comparar(vendas_xml, do_banco)
        periodo = '%s a %s' % (br(periodo_de), br(periodo_ate))
        for d in divergencias:
            d['periodo'] = periodo
            d['arquivo'] = dados_xml['arquivo']
        anotar_laboratorio(divergencias, *laboratorios)
        descrever_pelo_cadastro(conexao, divergencias)
        resultado['conferencia_xml'] = divergencias
        resumo_xml.update({
            'conferiu': True,
            'vendasNoBanco': len(do_banco),
            'totalNoBanco': round(sum(l['quantidade'] for l in do_banco), 3),
            'itensNoXml': len(vendas_xml),
            'totalNoXml': round(sum(i['quantidade'] for i in vendas_xml.values()), 3),
            'divergencias': len(divergencias),
        })
    else:
        resumo_xml['conferiu'] = False
        resumo_xml['porque'] = ('o agente não achou o XML da transmissão em %s'
                                % config.get('pasta_xml') if not dados_xml
                                else 'o XML não trouxe o período da transmissão')
    resultado['conferenciaXmlResumo'] = resumo_xml

    # ------------------------------------------------------------
    # 6. vendas com problema
    # ------------------------------------------------------------
    problemas = []
    try:
        for linha in consultar(conexao, CONSULTAS['vendas_problema'], (corte_data,)):
            if not linha.get('RECEITA'):
                motivo = 'sem_receita'
            elif not texto(linha.get('NUM_LOTE')):
                motivo = 'sem_lote'
            else:
                motivo = 'sem_ms'
            problemas.append({
                'venda': linha.get('VENDA'),
                'data': texto(linha.get('DATA')),
                'descricao': texto(linha.get('PRODUTO')),
                'ms': texto(linha.get('REGISTRO_MS')),
                'lote': texto(linha.get('NUM_LOTE')),
                'quantidade': numero(linha.get('QUANTIDADE')),
                'operador': texto(linha.get('VENDEDOR')),
                'motivo': motivo,
            })
    except Exception as e:
        registrar('Falha ao levantar vendas com problema: %s' % e)
    anotar_laboratorio(problemas, *laboratorios)
    resultado['vendas_problema'] = problemas
    # a consulta corta por data: sem dizer desde quando, "nenhuma venda com
    # problema" parece valer para sempre
    resultado['vendasProblemaDesde'] = corte_data

    # acompanhamento das vendas; a tarefa de 5 minutos regrava só este ramo
    try:
        resultado['vendasRecentes'] = vendas_recentes(conexao)
        resultado['vendasRecentesEm'] = datetime.datetime.now().isoformat(timespec='seconds')
    except Exception as e:
        registrar('Falha ao levantar as vendas recentes: %s' % e)
    try:
        resultado['vendasSemReceita'] = vendas_sem_receita_pendentes(conexao, config)
    except Exception as e:
        registrar('Falha ao levantar as vendas sem receita: %s' % e)
    try:
        resultado['diagnostico'] = snapshot_diagnostico(conexao)
    except Exception as e:
        registrar('Falha ao montar o diagnóstico: %s' % e)

    # ------------------------------------------------------------
    # 7. saúde da sincronização com o site da ANVISA
    # ------------------------------------------------------------
    resultado['anvisa'] = estado_do_anvisa(config, inventario_em)
    # qual arquivo está rodando no servidor — sem isso, atualizar de longe é
    # pedir e torcer
    resultado['agente'] = versao_do_agente()
    resultado['agente']['chave'] = identidade_da_chave(config)

    # XMLs já arquivados, para a aba Aceites.
    #
    # O nome do arquivo carrega a data em que ele foi arquivado, e essa data
    # NÃO é como o site da ANVISA identifica a transmissão: lá cada linha é
    # rotulada pelo PERÍODO (Data Inicial a Data Final). A farmácia abriu os
    # dois lado a lado e não conseguiu casar linha com linha — o app dizia
    # "Envio de 19/08" e o site, "17/08 a 18/08", para a mesma coisa.
    #
    # Por isso o período de cada arquivo sobe junto. A data continua sendo a
    # chave do aceite (é o que já está gravado em farmacia/aceites), mas
    # quem manda no rótulo passa a ser o período.
    pasta_enviados = os.path.join(config['pasta_xml'], 'enviados')
    if os.path.isdir(pasta_enviados):
        arquivos = sorted(
            n for n in os.listdir(pasta_enviados)
            if n.lower().startswith('sngpc_') and n.lower().endswith('.xml'))[-ENVIOS_NA_TELA:]
        # sngpc_2026-10-15.xml e sngpc_2026-10-15_CAIXA.xml são o mesmo dia
        resultado['enviosConhecidos'] = sorted({n[6:16] for n in arquivos})

        periodos = {}
        # o período de TODOS os que estão na tela: sem ele o envio só casa pela
        # data, e o arquivado num dia e recebido no outro perdia a resposta
        for nome in arquivos:
            try:
                cab = mapa_xml.ler(os.path.join(pasta_enviados, nome)).get('cabecalho', {})
            except Exception:
                continue
            de, ate = cab.get('dataInicio'), cab.get('dataFim')
            if de or ate:
                periodos[nome[6:16]] = {'de': de, 'ate': ate}
        if periodos:
            resultado['periodosDeEnvio'] = periodos

    # O número que acerta o ponteiro, publicado para o app.
    #
    # Ele saía só no --ponteiro, que roda NO SERVIDOR — e a farmácia não tem
    # mais acesso ao servidor. O botão de acertar o ponteiro já existia no
    # app há semanas, esperando alguém digitar um número que só o servidor
    # sabia dizer. Botão sem o número é botão que não se usa.
    corte_ponteiro, fim_periodo, presas = corte_por_data(resultado)
    if corte_ponteiro is not None:
        resultado['ponteiroSugerido'] = {
            'corte': corte_ponteiro,
            'ate': fim_periodo,
            'presas': presas,
        }

    # Resposta da ANVISA que não casou com envio nenhum. Sem isto, o erro de
    # formato do PERIODO seria invisível: as telas diriam "Enviado" para
    # sempre e ninguém teria por onde começar.
    sobraram = retorno_sem_casar(resultado.get('retornoSngpc'),
                                 resultado.get('periodosDeEnvio'))
    if sobraram:
        resultado['retornoSemCasar'] = sobraram
        registrar('A ANVISA respondeu %d período(s) que não casam com envio '
                  'conhecido: %s' % (len(sobraram), ', '.join(sobraram[:5])))

    return resultado


# Onde o Anvisa.exe escreve o que fez. Uma lista só, porque havia DUAS: o
# estado_do_anvisa olhava em Anvisa\\anvisa.log e o --log-anvisa olhava em
# outros três lugares, nenhum deles esse. Em 26/08 o botão respondeu "não
# achei o anvisa.log" enquanto a outra metade do agente lia o arquivo sem
# problema — a farmácia concluiu que o programa nunca tinha rodado.
CAMINHOS_LOG_ANVISA = (
    os.path.join('Anvisa', 'anvisa.log'),
    'anvisa.log',
    'Anvisa.log',
    os.path.join('log', 'anvisa.log'),
)


def achar_log_anvisa(config):
    """O primeiro que existir, ou None."""
    pasta = (config or {}).get('pasta_xml') or ''
    if not pasta:
        return None
    return next((c for c in (os.path.join(pasta, n) for n in CAMINHOS_LOG_ANVISA)
                 if os.path.exists(c)), None)


def estado_do_anvisa(config, inventario_em):
    """O Anvisa.exe é automação de navegador e PARA no login do site.
    Aqui a gente só mede há quanto tempo ele não completa, para o app
    poder avisar quem precisa ir lá logar."""
    log = achar_log_anvisa(config) or os.path.join(
        config['pasta_xml'], CAMINHOS_LOG_ANVISA[0])
    ultima_conclusao = None
    ultima_tentativa = None
    if os.path.exists(log):
        try:
            with open(log, encoding='latin-1', errors='replace') as f:
                for linha in f:
                    if 'Aplicação iniciada' in linha:
                        ultima_tentativa = linha[:19]
                    if 'Processo de sincronização finalizado' in linha:
                        ultima_conclusao = linha[:19]
        except Exception as e:
            registrar('Não consegui ler o anvisa.log: %s' % e)

    dias = None
    if ultima_conclusao:
        try:
            d = datetime.datetime.strptime(ultima_conclusao[:10], '%d/%m/%Y').date()
            dias = (datetime.date.today() - d).days
        except ValueError:
            pass

    return {
        'ultimaTentativa': ultima_tentativa,
        'ultimaConclusao': ultima_conclusao,
        'diasSemSincronizar': dias,
        'inventarioEm': inventario_em,
        'precisaLogin': dias is None or dias > 1,
    }


def anterior(data_iso):
    if not data_iso:
        return None
    try:
        d = datetime.date.fromisoformat(str(data_iso)[:10])
    except ValueError:
        return None
    return (d - datetime.timedelta(days=1)).isoformat()


def br(data_iso):
    if not data_iso:
        return '—'
    p = str(data_iso)[:10].split('-')
    return '%s/%s/%s' % (p[2], p[1], p[0]) if len(p) == 3 else str(data_iso)


# ============================================================
# PUBLICAÇÃO
# ============================================================
def erro_de_permissao(e):
    """O Firebase devolve 401 'Permission denied' quando as REGRAS recusam a
    escrita — não é chave de serviço inválida nem internet fora."""
    return 'permission denied' in str(e).lower()


def recado_de_permissao(config):
    uid = config.get('uid_agente') or CONFIG_PADRAO['uid_agente']
    return (
        'O Firebase recusou a escrita em farmacia/inventario.\n'
        'Pelas regras, só escreve quem está cadastrado em farmacia/agentes:\n'
        '\n'
        '    farmacia/agentes/%s   precisa existir e valer true\n'
        '\n'
        'Console do Firebase > Realtime Database > aba Dados. O valor tem de ser\n'
        'o booleano true, sem aspas — "true" como texto não passa na regra.\n'
        'Confira também se o "uid_agente" do agente_config.json é exatamente\n'
        'esse nome. A chave de serviço não é passe livre: o agente entra com\n'
        'esse UID e as regras valem para ele igual valem para o app.' % uid)


def resumo_do_dia(dados):
    """Os números do placar da Situação, para farmacia/historico/<dia>.

    A tela mostrava só a foto de agora: "14 divergências" não diz se a
    conferência está ganhando ou perdendo. As contas são as MESMAS do app
    (diferença diferente de zero, XML fora de 'ok', vendas com problema) —
    histórico que conta de outro jeito que o placar só gera discussão."""
    itens = dados.get('itens') or []
    confianca = (dados.get('inventario') or {}).get('confianca') or {}
    return {
        'em': dados.get('atualizadoEm')
              or datetime.datetime.now().isoformat(timespec='seconds'),
        'divergencias': sum(1 for i in itens if round(numero(i.get('diferenca')), 3)),
        'porMotivo': dict(dados.get('resumoSaldo') or {}),
        'xml': sum(1 for c in (dados.get('conferencia_xml') or [])
                   if c and c.get('situacao') != 'ok'),
        'vendasProblema': len(dados.get('vendas_problema') or []),
        # dia com a comparação prejudicada não se compara com os outros
        'confiavel': bool(confianca.get('confiavel', True)),
    }


def publicar_historico(db, dados):
    """Um nó por dia; cada sincronização do dia regrava o mesmo — fica o
    último retrato do dia, e o histórico cresce um registro por dia."""
    dia = datetime.date.today().isoformat()
    db.reference('farmacia/historico/%s' % dia).set(resumo_do_dia(dados))


# ============================================================
# AVISOS NO CELULAR (Firebase Cloud Messaging)
# ============================================================
# O app só mostrava o problema para quem o abria. Venda de controlado sem
# receita escriturada é o que derruba o envio, e o conserto é barato só
# ANTES de transmitir: por isso o aviso vai ao celular sem ninguém pedir.
#
# Cada celular que ligou os avisos grava o seu token em
# farmacia/notificacoes/<id>. O agente manda para todos; token que o FCM diz
# que morreu (app desinstalado, permissão revogada) sai da lista.
ARQUIVO_AVISOS = 'avisos_enviados.json'
HORA_DO_RESUMO = 8          # o resumo do dia sai na 1ª sincronização depois disto
URL_APP = 'https://lubiell.github.io/digifarma-sngpc/'


def _messaging():
    from firebase_admin import messaging
    return messaging


def ler_avisos():
    """O que já foi avisado. Arquivo estranho vale como vazio: memória
    perdida custa um aviso repetido; memória que trava custa todos."""
    caminho = os.path.join(PASTA, ARQUIVO_AVISOS)
    try:
        with open(caminho, encoding='utf-8') as f:
            estado = json.load(f)
    except Exception:
        return {}
    if not isinstance(estado, dict):
        return {}
    if not isinstance(estado.get('vendas', []), list):
        estado['vendas'] = []
    return estado


def gravar_avisos(chave, valor):
    """Grava UMA chave, relendo o arquivo na hora.

    A fila (5 min) grava 'vendas' e a sincronização (1 h) grava 'resumo', e
    as duas coincidem na hora cheia. Gravar o estado lido lá no começo
    devolvia ao disco a chave velha da outra — e a venda era avisada de
    novo. Relida aqui, cada uma só mexe na sua. Escrita em arquivo à parte
    e troca atômica: queda de energia no meio não deixa JSON pela metade."""
    try:
        estado = ler_avisos()
        estado[chave] = valor
        caminho = os.path.join(PASTA, ARQUIVO_AVISOS)
        with open(caminho + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(estado, f, ensure_ascii=False)
        os.replace(caminho + '.tmp', caminho)
    except Exception as e:
        registrar('Não consegui guardar o que já foi avisado: %s' % e)


def tokens_de_aviso(db):
    """{id: token} dos celulares que ligaram os avisos."""
    cadastro = db.reference('farmacia/notificacoes').get() or {}
    return {chave: texto(d.get('token')) for chave, d in cadastro.items()
            if isinstance(d, dict) and texto(d.get('token'))}


def enviar_aviso(db, titulo, corpo, tokens=None):
    """Manda para todos os celulares cadastrados. Devolve quantos receberam."""
    messaging = _messaging()
    if tokens is None:
        tokens = tokens_de_aviso(db)
    entregues = 0
    for chave, token in tokens.items():
        mensagem = messaging.Message(
            token=token,
            data={'titulo': titulo, 'texto': corpo},
            webpush=messaging.WebpushConfig(
                notification=messaging.WebpushNotification(
                    title=titulo, body=corpo, icon='icon-192.png'),
                fcm_options=messaging.WebpushFCMOptions(link=URL_APP)))
        try:
            messaging.send(mensagem)
            entregues += 1
        except Exception as e:
            # celular que desligou os avisos ou apagou o app: o token não
            # volta a valer, e tentar de novo a cada 5 minutos só suja o log
            if type(e).__name__ in ('UnregisteredError', 'SenderIdMismatchError') \
                    or 'registration token' in str(e).lower():
                try:
                    db.reference('farmacia/notificacoes/%s' % chave).delete()
                except Exception:
                    pass
                registrar('Aviso: celular %s saiu da lista (%s).' % (chave, type(e).__name__))
            else:
                registrar('Não consegui avisar o celular %s: %s' % (chave, e))
    return entregues


def avisar_vendas_sem_receita(db, sem_receita):
    """Avisa a venda de controlado sem receita que ainda NÃO foi avisada.

    Uma vez por venda: o aviso que se repete a cada 5 minutos é o aviso que
    se desliga. Só conta como avisada quando chegou a algum celular — sem
    ninguém cadastrado, ela espera, e quem ligar os avisos recebe."""
    if not sem_receita:
        return 0
    estado = ler_avisos()
    pendentes = {}
    for v in sem_receita:
        venda = texto(v.get('venda'))
        if venda:
            pendentes.setdefault(venda, texto(v.get('descricao')).strip())
    ja = set(estado.get('vendas', []))
    novas = sorted((v for v in pendentes if v not in ja), key=numero)
    if not novas:
        # venda corrigida sai da memória — senão a lista cresce para sempre
        if ja - set(pendentes):
            gravar_avisos('vendas', sorted(ja & set(pendentes), key=numero))
        return 0
    if len(novas) == 1:
        corpo = 'Venda %s: %s sem receita. Lance antes do próximo envio.' % (
            novas[0], pendentes[novas[0]][:40] or 'controlado')
    else:
        corpo = '%d vendas de controlado sem receita (%s%s). Lance antes do próximo envio.' % (
            len(novas), ', '.join(novas[:5]), '…' if len(novas) > 5 else '')
    entregues = enviar_aviso(db, 'Venda sem receita', corpo)
    if entregues:
        # só as que ainda estão pendentes: a lista não cresce para sempre
        gravar_avisos('vendas', sorted((ja | set(novas)) & set(pendentes), key=numero))
    return entregues


def avisar_resumo_do_dia(db, dados, agora=None):
    """Um resumo por dia, de manhã, e só quando há o que corrigir."""
    agora = agora or datetime.datetime.now()
    if agora.hour < HORA_DO_RESUMO:
        return 0
    estado = ler_avisos()
    hoje = agora.date().isoformat()
    if estado.get('resumo') == hoje:
        return 0
    r = resumo_do_dia(dados)
    sem_receita = len(dados.get('vendasSemReceita') or [])
    if not (r['divergencias'] or r['vendasProblema'] or sem_receita):
        return 0
    corpo = '%d divergência(s) de saldo, %d venda(s) com problema, %d sem receita para o próximo envio.' % (
        r['divergencias'], r['vendasProblema'], sem_receita)
    entregues = enviar_aviso(db, 'Conferência do dia', corpo)
    if entregues:
        gravar_avisos('resumo', hoje)
    return entregues


# O que já virou aviso de aceite e de retorno fica no Firebase, em
# farmacia/avisado, e não no avisos_enviados.json: a fila roda de minuto em
# minuto, e sem a marca o mesmo aceite viraria ~1440 avisos por dia.
#
# A marca é gravada ANTES de mandar. Se gravar falha, não manda: perder um
# aviso custa uma olhada no app; repetir a cada minuto faz desligar os avisos.
#
# Ramo sem marca nenhuma é a primeira volta depois da atualização: o que já
# existe entra como avisado, calado. Sem isso, cada aceite antigo viraria um
# aviso no dia em que esta versão chegasse ao servidor. O '_desde' mantém o
# ramo de pé mesmo vazio — ramo vazio no Firebase é ramo que não existe.
NO_AVISADO = 'farmacia/avisado'
MAX_CORPO_AVISO = 180


def _marcar_avisado(ref, valor, anterior):
    """Grava a marca; devolve a função que a desfaz (aviso não entregue)."""
    ref.set(valor)

    def desfazer():
        try:
            if anterior is None:
                ref.delete()
            else:
                ref.set(anterior)
        except Exception as e:
            registrar('Não consegui desfazer a marca de avisado: %s' % e)
    return desfazer


def _semear(db, ramo, chaves):
    semente = dict(chaves)
    semente['_desde'] = datetime.datetime.now().isoformat(timespec='seconds')
    db.reference('%s/%s' % (NO_AVISADO, ramo)).set(semente)
    registrar('Avisos de %s: %d já existente(s) marcado(s) como avisado(s), sem aviso.'
              % (ramo, len(chaves)))


def avisar_aceites(db):
    """Avisa a marcação de aceite/recusa feita no app (farmacia/aceites).

    O carimbo "em" muda a cada marcação: carimbo diferente do avisado é
    marcação nova, inclusive a que troca aceito por recusado."""
    aceites = db.reference('farmacia/aceites').get() or {}
    avisado = db.reference('farmacia/avisado/aceites').get()
    if avisado is None:
        _semear(db, 'aceites', {d: texto(a.get('em')) for d, a in aceites.items()
                                if isinstance(a, dict) and texto(a.get('em'))})
        return 0
    novos = [(d, a) for d, a in sorted(aceites.items())
             if isinstance(a, dict) and texto(a.get('em'))
             and texto(a.get('status')) in ('aceito', 'recusado')
             and texto(a.get('em')) != texto(avisado.get(d))]
    if not novos:
        return 0
    tokens = tokens_de_aviso(db)
    if not tokens:      # ninguém ligou os avisos: espera, como a venda sem receita
        return 0
    entregues = 0
    for data, a in novos:
        status = texto(a.get('status'))
        partes = data.split('-')
        corpo = 'Envio de %s marcado como %s por %s' % (
            '/'.join(reversed(partes)) if len(partes) == 3 else data,
            status.upper(), texto(a.get('por')) or '(sem nome)')
        erro = ' '.join(mascarar_retorno(texto(a.get('erro'))).split())
        if status == 'recusado' and erro:
            corpo += ' — ' + erro
        if len(corpo) > MAX_CORPO_AVISO:
            corpo = corpo[:MAX_CORPO_AVISO - 1] + '…'
        desfazer = _marcar_avisado(db.reference('farmacia/avisado/aceites/%s' % data),
                                   texto(a.get('em')), avisado.get(data))
        try:
            n = enviar_aviso(db, 'Envio ' + status, corpo, tokens)
        except Exception:
            desfazer()
            raise
        if n:
            entregues += n
            registrar('Aviso: envio de %s marcado como %s.' % (data, status))
        else:
            desfazer()
    return entregues


def campos_do_retorno(texto_arquivo):
    """{RÓTULO: valor} do arquivo de retorno, rótulo sem acento.

    Formato visto: uma linha por campo ("HASH: ...", "MSG DE RETORNO: ...").
    Linha que não é rótulo em maiúsculas continua o campo de cima — a
    mensagem da ANVISA pode ocupar mais de uma linha."""
    campos, atual = {}, None
    for linha in str(texto_arquivo or '').splitlines():
        m = re.match(r'^\s*([A-ZÀ-Ú][A-ZÀ-Ú ]*?)\s*:\s*(.*)$', linha)
        if m:
            atual = normalizar_texto(m.group(1))
            campos[atual] = m.group(2).strip()
        elif atual and linha.strip() and not re.match(r'^-+$', linha.strip()):
            campos[atual] = (campos[atual] + ' ' + linha.strip()).strip()
    return campos


def retorno_de_verdade(item):
    """(identidade, campos) do arquivo que traz resposta da ANVISA; None se
    é o arquivo vazio de sempre.

    De verdade = hash E mensagem preenchidos E data que não é 30/12/1899
    (a data zero do Digifarma). A identidade é hash + data do CONTEÚDO, não
    o nome do arquivo: "retorno_anvisa_2026_10_15_43.txt" apareceu como
    "Resposta de 14/10" — o nome não diz de quando é a resposta, e o mesmo
    conteúdo pode voltar com outro nome."""
    campos = campos_do_retorno((item or {}).get('texto'))
    hash_ = campos.get('HASH', '')
    mensagem = campos.get('MSG DE RETORNO', '')
    data = campos.get('DATA TRANSMISSAO') or campos.get('DATA VALIDACAO') or ''
    if not (hash_ and mensagem and data) or data.startswith('30/12/1899'):
        return None
    identidade = '%s_%s' % (re.sub(r'[^0-9A-Za-z]', '', hash_)[:64], so_digitos(data))
    return identidade, campos


def avisar_retornos(db, retornos):
    """Avisa o arquivo de retorno que traz resposta de verdade da ANVISA.

    É raro — quase sempre o Digifarma grava o arquivo vazio —, mas é o único
    alarme de recusa que não depende de alguém abrir o site da ANVISA."""
    reais = {}
    for item in retornos or []:
        achado = retorno_de_verdade(item)
        if achado:
            reais.setdefault(achado[0], (achado[1], item))
    avisado = db.reference('farmacia/avisado/retorno').get()
    if avisado is None:
        _semear(db, 'retorno', {i: True for i in reais})
        return 0
    novos = [i for i in sorted(reais) if i not in avisado]
    if not novos:
        return 0
    tokens = tokens_de_aviso(db)
    if not tokens:
        return 0
    entregues = 0
    for identidade in novos:
        campos, item = reais[identidade]
        com_erro = bool(item.get('linhasDeErro')) or any(
            p in normalizar_texto(campos['MSG DE RETORNO']) for p in PALAVRAS_DE_ERRO)
        de, ate = campos.get('INICIO PERIODO', ''), campos.get('FIM DO PERIODO', '')
        if de and ate and not de.startswith('30/12/1899'):
            quando = 'Período %s a %s' % (de[:10], ate[:10])
        else:
            quando = 'Transmissão de %s' % (campos.get('DATA TRANSMISSAO') or campos.get('DATA VALIDACAO'))[:10]
        corpo = '%s: %s' % (quando, campos['MSG DE RETORNO'])
        if len(corpo) > MAX_CORPO_AVISO:
            corpo = corpo[:MAX_CORPO_AVISO - 1] + '…'
        desfazer = _marcar_avisado(db.reference('farmacia/avisado/retorno/%s' % identidade),
                                   datetime.datetime.now().isoformat(timespec='seconds'), None)
        try:
            n = enviar_aviso(db, 'Resposta da ANVISA' + (' com erro' if com_erro else ''),
                             corpo, tokens)
        except Exception:
            desfazer()
            raise
        if n:
            entregues += n
            registrar('Aviso: resposta da ANVISA (%s).' % quando)
        else:
            desfazer()
    return entregues


def publicar(db, dados):
    db.reference('farmacia/inventario').set(dados)
    try:
        publicar_publico(db, dados)
    except Exception as e:
        registrar('Não consegui publicar o quadro do balcão: %s' % e)
    try:
        publicar_historico(db, dados)
    except Exception as e:
        registrar('Não consegui gravar o histórico do dia: %s' % e)
    try:
        avisar_resumo_do_dia(db, dados)
    except Exception as e:
        registrar('Não consegui mandar o resumo do dia: %s' % e)
    # O .set() acima troca o nó INTEIRO. Se alguma consulta falhou ao montar
    # os dados, o ramo dela nem entra no dicionário — e some do Firebase.
    #
    # Antes isso se curava sozinho: a fila regravava as vendas a cada
    # rodada, desse jeito ou daquele. Depois que ela passou a só escrever o
    # que mudou, não cura mais: a marca diz "igual ao que já publiquei", o
    # banco não tem nada, e o ramo fica sumido até uma venda nova acontecer.
    #
    # Esquecer as marcas devolve a cura: a próxima rodada da fila republica
    # tudo. Custa uma escrita por hora — o preço certo por não deixar a
    # farmácia sem a lista de vendas na tela.
    esquecer_publicado()
    inventario = dados.get('inventario', {})
    registrar('Publicado: %d itens, %d divergências de XML, %d vendas com problema.' % (
        len(dados.get('itens', [])),
        len(dados.get('conferencia_xml', [])),
        len(dados.get('vendas_problema', [])),
    ))
    registrar('Saldo apurado por LOTES.%s (modo %s); inventário da ANVISA com %d lote(s).' % (
        inventario.get('colunaSaldo', '?'),
        inventario.get('modoSaldo', '?'),
        inventario.get('itens', 0),
    ))
    # Sem isto não dá para saber se a conta do movimento desde o envio teve
    # com o que trabalhar: pendentes zerados e divergência de pé significam
    # que o que foi transmitido não voltou no inventário.
    envio = dados.get('envio', {})
    resumo = dados.get('resumoPendentes', {})
    registrar('Pendentes de transmissão: %s. Ponteiros: venda %s, entrada %s.' % (
        ', '.join('%d %s' % (n, t) for t, n in sorted(resumo.items())) or 'nenhum',
        envio.get('ULT_SAIDA_VENDA_NOTA_ID', '?'),
        envio.get('ULT_ENTRADA_CAB_NOTA_ID', '?'),
    ))
    divergem = sum(1 for i in dados.get('itens', []) if i.get('motivo'))
    registrar('Divergências: %d de %d lote(s) publicados. Por tipo: %s.' % (
        divergem, len(dados.get('itens', [])),
        ', '.join('%d %s' % (n, t) for t, n in sorted(
            dados.get('resumoSaldo', {}).items())) or 'nenhuma',
    ))
    # o motivo é um só por item, e 'negativo' ganha de 'sem_ms': contar por
    # aqui é o único jeito de o controlado sem registro aparecer quando o
    # lote dele também está negativo — que foi como um deles passou meses
    # se movimentando fora do SNGPC
    # o ponteiro deste Digifarma não avançou, mas a ANVISA já recebeu: a
    # mesma venda é descontada duas vezes e a lista incha sem motivo. Pior
    # que o número errado é o risco do próximo envio daqui reenviar tudo.
    # O alerta contava LOTES, e mandou a farmácia parar de transmitir por
    # causa de três que eram de UMA venda só — com oito vendas anteriores a
    # ela sem bater. A transmissão ao SNGPC é sequencial: se aquela subiu,
    # as anteriores subiram antes. Ponteiro atrasado tem cara de PREFIXO da
    # fila, não de mancha no meio dela.
    #
    # Errar aqui custa dos dois lados. Alarme a mais faz a farmácia deixar
    # de transmitir o que devia; alarme a menos faz transmitir em dobro, e
    # desfazer isso no SNGPC é bem pior. Por isso a conta agora é a mesma
    # do --ponteiro, e cada situação tem o seu recado.
    situacao, subiram, faltam, corte = analisar_ponteiro(dados)
    forcado = dados.get('envio', {}).get('ponteiroForcado')
    pendentes_vendas = (dados.get('resumoPendentes') or {}).get('vendas') or 0

    if situacao == 'atrasado' and not forcado:
        registrar('ATENÇÃO: as %d venda(s) mais antigas da fila JÁ estão na ANVISA. '
                  'O site recebeu até a %d e o ponteiro deste Digifarma parou na '
                  '%s — envio feito por outra máquina. As divergências acima estão '
                  'infladas, e transmitir por AQUI escrituraria essas vendas em '
                  'dobro.'
                  % (len(subiram), corte,
                     dados.get('envio', {}).get('ULT_SAIDA_VENDA_NOTA_ID') or '?'))
        registrar('Acerte antes de transmitir: ATUALIZAR_AGENTE.bat /auto %d — ou '
                  'transmitido_ate_venda no agente_config.json. Confira o número no '
                  'Relatório Status de Transmissão do site.' % corte)
    elif situacao == 'coincidencia':
        registrar('%d lote(s) batem com a ANVISA sem contar o pendente, mas as '
                  'venda(s) deles (%s) estão no MEIO da fila, com venda mais antiga '
                  'sem bater. Envio é sequencial, então isso não é ponteiro '
                  'atrasado: é divergência que a venda pendente compensa por acaso. '
                  'As %d venda(s) da fila podem ser transmitidas.'
                  % (dados.get('inventario', {}).get('jaNaAnvisa') or 0,
                     ', '.join(str(n) for n in subiram[:5]), pendentes_vendas))
    sem_ms = sum(1 for i in dados.get('itens', []) if not i.get('ms'))
    if sem_ms:
        registrar('%d lote(s) de controlado SEM registro M.S.: não são '
                  'escriturados, nem a entrada nem a venda. Use --produto '
                  'para achar o cadastro.' % sem_ms)


# ============================================================
# MODOS
# ============================================================
# Quanto tempo esperar antes de tentar abrir o Anvisa.exe de novo. Janela
# que abre sozinha a cada rodada vira praga na tela de quem está usando a
# máquina — e o Anvisa.exe PARA no login, então insistir de hora em hora
# não adianta: ou alguém digitou, ou não.
HORAS_ENTRE_TENTATIVAS = 6
ARQUIVO_TENTATIVA = 'ultima_tentativa_anvisa.txt'


def quando_tentou_anvisa(config):
    """Quando o agente tentou abrir o Anvisa.exe por conta própria.

    Num arquivo, não em memória: o agente morre e nasce a cada rodada da
    tarefa agendada. Variável de módulo esqueceria tudo e ele tentaria a
    cada minuto."""
    caminho = os.path.join(config.get('pasta_xml') or '.', ARQUIVO_TENTATIVA)
    try:
        with open(caminho, encoding='utf-8') as f:
            return datetime.datetime.fromisoformat(f.read().strip())
    except Exception:
        return None


def marcar_tentativa_anvisa(config):
    caminho = os.path.join(config.get('pasta_xml') or '.', ARQUIVO_TENTATIVA)
    try:
        with open(caminho, 'w', encoding='utf-8') as f:
            f.write(datetime.datetime.now().isoformat(timespec='seconds'))
    except Exception as e:
        registrar('Não consegui gravar a marca da tentativa: %s' % e)


def tentar_anvisa_sozinho(config, dados):
    """Abre o Digifarma e o Anvisa.exe sem ninguém pedir, quando o
    inventário está velho.

    Por que isto existe: a farmácia não tem mais acesso ao servidor. Havia
    um botão no celular, e um botão ainda é alguém tendo que lembrar de
    apertar — todo dia, para um programa que precisa rodar todo dia. O que
    faltava era o agente reparar sozinho que o inventário envelheceu.

    O que ele NÃO faz: o login no site do SNGPC. Isso é a ANVISA exigindo
    uma pessoa, e nenhum código daqui contorna. Se o Digifarma guarda
    e-mail e senha na configuração dele, o Anvisa.exe entra sozinho e a
    corrente fecha; se não guarda, ele para na tela de login e alguém
    precisa digitar uma vez.

    Devolve o recado do que aconteceu, ou None quando não era hora de
    tentar. O recado sobe para o app: tentativa silenciosa é a mesma coisa
    que tentativa nenhuma para quem está longe."""
    anvisa = (dados or {}).get('anvisa') or {}
    if not anvisa.get('precisaLogin'):
        return None

    quando = quando_tentou_anvisa(config)
    if quando:
        faltam = datetime.timedelta(hours=HORAS_ENTRE_TENTATIVAS) - \
                 (datetime.datetime.now() - quando)
        if faltam.total_seconds() > 0:
            return None

    # Sem sessão não abre janela nenhuma, e a tentativa só queimaria a
    # espera de 6 horas à toa.
    if sessao_interativa() is False:
        return None

    marcar_tentativa_anvisa(config)
    try:
        recado = abrir_anvisa(config)
    except Exception as e:
        recado = 'não consegui: %s' % e
    registrar('Tentativa automática de abrir o Anvisa.exe: %s' % recado)
    return recado


# A troca completa (baixar tudo, conferir, publicar as regras) fica para uma
# vez por dia OU quando a verificação leve abaixo vê arquivo novo no GitHub.
HORAS_ENTRE_ATUALIZACOES = 20
ARQUIVO_ULTIMA_ATUALIZACAO = 'ultima_atualizacao.txt'

# Verificação leve: em 16/10 a correção estava no GitHub e o servidor seguia
# com a versão velha por até 20 h. Pergunta com If-None-Match: sem mudança o
# GitHub responde 304, sem corpo, e nada é baixado.
MINUTOS_ENTRE_VERIFICACOES = 10
ARQUIVO_VERIFICACAO = 'verificacao_atualizacao.json'
ARQUIVO_RESULTADO_ATUALIZACAO = 'resultado_atualizacao.json'


def _caminho_local(nome):
    return os.path.join(PASTA, nome)


def ler_json_local(nome):
    try:
        with open(_caminho_local(nome), encoding='utf-8') as f:
            dados = json.load(f)
        return dados if isinstance(dados, dict) else {}
    except Exception:
        return {}


def gravar_json_local(nome, dados):
    caminho = _caminho_local(nome)
    try:
        with open(caminho + '.novo', 'w', encoding='utf-8') as f:
            json.dump(dados, f, ensure_ascii=False)
        os.replace(caminho + '.novo', caminho)
    except Exception as e:
        registrar('Não consegui gravar %s: %s' % (nome, e))


def abrir_condicional(url, etag):
    """(status, etag, texto) do GET com If-None-Match; texto None no 304."""
    import urllib.request
    import urllib.error
    pedido = urllib.request.Request(url, headers={'If-None-Match': etag} if etag else {})
    try:
        with urllib.request.urlopen(pedido, timeout=60) as resposta:
            return resposta.status, resposta.headers.get('ETag') or '', \
                resposta.read().decode('utf-8')
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, etag, None
        raise


def versao_nova_no_github(config, abrir=None, agora=None):
    """O agente_auto.py do GitHub é diferente do que está rodando? No máximo
    uma pergunta a cada MINUTOS_ENTRE_VERIFICACOES; erro de rede vale "não"."""
    abrir = abrir or abrir_condicional
    agora = agora or datetime.datetime.now()
    estado = ler_json_local(ARQUIVO_VERIFICACAO)
    try:
        if agora < datetime.datetime.fromisoformat(estado.get('tentar_depois_de', '')):
            return False
    except (TypeError, ValueError):
        pass
    try:
        ultima = datetime.datetime.fromisoformat(estado.get('em', ''))
        if agora - ultima < datetime.timedelta(minutes=MINUTOS_ENTRE_VERIFICACOES):
            return False
    except (TypeError, ValueError):
        pass
    estado['em'] = agora.isoformat(timespec='seconds')
    url = config.get('url_atualizacao') or URL_AGENTE
    try:
        status, etag, remoto = abrir(url, estado.get('etag', ''))
    except Exception as e:
        registrar('Verificação de versão nova falhou: %s' % e)
        gravar_json_local(ARQUIVO_VERIFICACAO, estado)
        return False
    # o etag só é guardado depois de ver o conteúdo: troca que falha não
    # repete a cada 10 min (o 304 segura), e a diária tenta de novo
    estado['etag'] = etag or estado.get('etag', '')
    gravar_json_local(ARQUIVO_VERIFICACAO, estado)
    if status == 304 or remoto is None:
        return False
    try:
        with open(os.path.abspath(__file__), encoding='utf-8') as f:
            local = f.read()
    except Exception:
        return True
    return remoto.replace('\r\n', '\n') != local.replace('\r\n', '\n')


MINUTOS_RECUO_ATUALIZACAO = 60


def adiar_verificacao(agora=None):
    """Troca que falhou (rede no meio do download, carimbo que não grava):
    esquece o etag, senão o 304 segura a versão nova até a diária de 20 h, e
    espera uma hora para não baixar tudo de 10 em 10 minutos."""
    agora = agora or datetime.datetime.now()
    estado = ler_json_local(ARQUIVO_VERIFICACAO)
    estado.pop('etag', None)
    estado['tentar_depois_de'] = (agora + datetime.timedelta(
        minutes=MINUTOS_RECUO_ATUALIZACAO)).isoformat(timespec='seconds')
    gravar_json_local(ARQUIVO_VERIFICACAO, estado)


def guardar_resultado_atualizacao(ok, mensagem, como):
    """O que a última troca disse, para a aba Servidor mostrar sem ninguém
    precisar abrir o log no servidor."""
    gravar_json_local(ARQUIVO_RESULTADO_ATUALIZACAO, {
        'em': datetime.datetime.now().isoformat(timespec='seconds'),
        'ok': bool(ok), 'como': como, 'mensagem': texto(mensagem)[:300]})


def publicar_versao(db):
    """A versão em disco vai para a aba Servidor na hora. update, não set:
    set apagava a identidade da chave, que só a sincronização publica."""
    if db is None:
        return
    try:
        db.reference('farmacia/inventario/agente').update(versao_do_agente())
    except Exception as e:
        registrar('Não consegui publicar a versão do agente: %s' % e)


def hora_da_atualizacao():
    """Ja passou tempo suficiente desde a ultima procura por versao nova?"""
    caminho = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           ARQUIVO_ULTIMA_ATUALIZACAO)
    try:
        with open(caminho, encoding='utf-8') as f:
            quando = datetime.datetime.fromisoformat(f.read().strip())
    except Exception:
        return caminho, True
    passou = datetime.datetime.now() - quando
    return caminho, passou >= datetime.timedelta(hours=HORAS_ENTRE_ATUALIZACOES)


def atualizar_sozinho(config, db=None):
    """Procura versao nova sem ninguem pedir: a troca completa uma vez por
    dia, e a cada 10 minutos uma pergunta leve ao GitHub (versao_nova_no_github).

    Ate aqui o agente so se atualizava quando alguem apertava um botao ou
    ia ate o servidor. Foi assim que a maquina da loja ficou com um agente
    de 02/09 rodando em 08/10, cinco semanas atras de todas as correcoes.

    Falhar aqui nao pode derrubar a volta: a atualizacao e conveniencia, e
    o trabalho do agente e que importa. O carimbo e gravado mesmo quando a
    troca falha, senao uma falha persistente vira uma tentativa por hora."""
    caminho, na_hora = hora_da_atualizacao()
    if not na_hora:
        try:
            na_hora = versao_nova_no_github(config)
        except Exception as e:
            registrar('Verificação de versão nova falhou: %s' % e)
            return
        if not na_hora:
            return
    try:
        with open(caminho, 'w', encoding='utf-8') as f:
            f.write(datetime.datetime.now().isoformat(timespec='seconds'))
    except Exception as e:
        registrar('Nao consegui gravar o carimbo da atualizacao: %s' % e)
        adiar_verificacao()
        return
    try:
        recado = atualizar_agente(config)
        registrar(recado)
        # a diária que não achou nada não apaga da tela a última troca de fato
        if not recado.startswith('O agente já estava'):
            guardar_resultado_atualizacao(True, recado, 'automática')
    except Exception as e:
        registrar('Atualizacao automatica falhou: %s' % e)
        guardar_resultado_atualizacao(False, e, 'automática')
        adiar_verificacao()
    publicar_versao(db)


def modo_auto(config, data_inventario=None, usar_envio=False):
    db = conectar_firebase(config)
    conexao = conectar_firebird(config)
    try:
        try:
            atualizar_api_sngpc(conexao, config)
        except Exception as e:
            registrar('Falha ao consultar a API do SNGPC (%s).' % type(e).__name__)
        dados = montar_inventario(conexao, config, data_inventario, usar_envio)
        # Antes de publicar: se o inventário está velho, tentar destravá-lo
        # sozinho. O recado entra nos dados para aparecer no app — quem está
        # longe precisa saber que houve tentativa e onde ela parou.
        try:
            recado = tentar_anvisa_sozinho(config, dados)
            if recado:
                dados['anvisa']['tentativaAutomatica'] = {
                    'em': datetime.datetime.now().isoformat(timespec='seconds'),
                    'recado': recado,
                }
        except Exception as e:
            registrar('Falha na tentativa automática do Anvisa.exe: %s' % e)
        publicar(db, dados)
    except Exception as e:
        if erro_de_permissao(e):
            registrar(recado_de_permissao(config))
        raise
    finally:
        fechar(conexao)


def vendas_publicas(linhas):
    """A lista de vendas como o quadro do balcão a mostra.

    O nome de quem atendeu ficou de fora na primeira versão, por decisão
    minha: o endereço é público, e funcionário amarrado a venda de
    controlado na internet aberta é do tipo que não se desfaz. Falei isso à
    farmácia, ela pediu o nome de volta, e o dado é dela.

    Fica registrado o que a escolha custa, porque quem decide precisa saber:
    quem abrir o endereço vê o primeiro nome de quem atendeu cada venda de
    controlado dos últimos dias. Continua sem nome de paciente."""
    return [dict(venda) for venda in linhas]


def notas_publicas(entradas):
    """As entradas por nota fiscal, como o quadro do balcão as mostra.

    Vai inteiro: nota, distribuidora, data e os produtos com lote e M.S.
    Não há nome de pessoa aqui — é de quem a farmácia compra e o quê, que
    é dado comercial dela, e foi a conta que ela escolheu fazer ao querer
    esta aba sem senha."""
    return [dict(nota) for nota in (entradas or [])]


def retorno_sem_casar(retornos, periodos):
    """As conferências da ANVISA que não casaram com envio nenhum.

    O casamento é por texto exato: o `PERIODO` da STATUS_CONFERENCIA_SNGPC
    contra o "de;ate" lido do XML de cada envio. E aqui mora um risco que
    não dá para esconder: quando esta leitura foi escrita, a tabela do
    servidor tinha ZERO linhas. As colunas foram descobertas no banco, mas
    o FORMATO do conteúdo do PERIODO nunca foi visto com dado real.

    Se ele vier diferente do esperado — outra separação, data em dd/mm/aaaa
    — nada casa, e as duas telas continuam dizendo "Enviado" para sempre.
    Calado, que é o pior jeito de errar: ninguém procura defeito numa tela
    que não reclama.

    Por isso esta função existe. Ela não conserta o casamento; ela faz a
    falha aparecer, com o texto que veio, para o conserto ser possível."""
    esperados = set()
    for p in (periodos or {}).values():
        de, ate = texto(p.get('de')), texto(p.get('ate'))
        if de or ate:
            esperados.add('%s;%s' % (de, ate))
    sobraram = []
    for r in retornos or []:
        periodo = texto(r.get('periodo'))
        if periodo and periodo not in esperados and periodo not in sobraram:
            sobraram.append(periodo)
    return sobraram


def resposta_por_periodo(retornos):
    """O que a ANVISA respondeu, indexado pelo período — e só isso.

    O `periodo` da STATUS_CONFERENCIA_SNGPC vem como "de;ate", que é
    exatamente o par que o envio guarda. É por ele que os dois se encontram:
    a data do arquivo não serve, porque um XML é gerado num dia e conferido
    noutro.

    Vai para o nó público, que qualquer um abre pelo link. Então sai o
    VEREDITO e o TIPO do movimento que deu erro — "erro em vendas" —, nunca
    o texto que a ANVISA devolveu: ele é livre e costuma trazer número de
    venda e de lote. Quem precisa consertar abre o app, que pede senha.
    Lista de permissão, como o resto do que é público aqui."""
    mapa = {}
    for r in retornos or []:
        periodo = texto(r.get('periodo'))
        if not periodo:
            continue
        # a tabela vem do mais novo para o mais velho; a primeira resposta
        # de cada período é a que vale
        if periodo in mapa:
            continue
        mapa[periodo] = {
            'resposta': 'aceito' if r.get('aceito') else 'recusado',
            'em': texto(r.get('quando')),
            'errosEm': sorted({texto(e.get('tipo')) for e in (r.get('erros') or [])
                               if texto(e.get('tipo'))}),
        }
    return mapa


def envios_publicos(dados, aceites, retornos=None):
    """Um envio por linha, já casado com o aceite — a aba Aceites de fora.

    A conta é a mesma que o app faz na tela, feita aqui: quem lê sem conta
    recebe o resultado, não os pedaços. Sem o "por": marcar aceite é ato de
    quem tem senha, e quem marcou é assunto de dentro.

    Cada linha carrega DUAS coisas que parecem uma só e não são:

      status ...... o que uma pessoa marcou no app, olhando o site;
      anvisa ...... o que o Digifarma puxou do site sozinho.

    A segunda é a que o balcão esperava e não tinha: o quadro dizia
    "PENDENTE" para sempre, mesmo depois de a ANVISA já ter aceitado, porque
    ninguém tinha ido marcar à mão. Agora o envio aparece nos dois assim que
    o XML é arquivado, e a resposta troca sozinha quando ela chega."""
    respostas = resposta_por_periodo(retornos)
    datas = set(aceites or {})
    datas.update(texto(d)[:10] for d in dados.get('enviosConhecidos') or [])
    envio = texto((dados.get('envio') or {}).get('data'))[:10]
    if envio:
        datas.add(envio)

    periodos = dados.get('periodosDeEnvio') or {}
    saida = []
    for data in sorted(d for d in datas if d):
        periodo = periodos.get(data) or {}
        de = periodo.get('de') or ''
        ate = periodo.get('ate') or ''
        linha = {
            'data': data,
            'de': de,
            'ate': ate,
            'status': texto((aceites or {}).get(data, {}).get('status')) or 'pendente',
            # arquivo arquivado é arquivo enviado: é o que a farmácia quer
            # ver dos dois lados enquanto a resposta não vem
            'enviado': True,
            'anvisa': '',
            'anvisaEm': '',
            'errosEm': [],
        }
        resposta = respostas.get('%s;%s' % (de, ate)) if de and ate else None
        if resposta:
            linha['anvisa'] = resposta['resposta']
            linha['anvisaEm'] = resposta['em']
            linha['errosEm'] = resposta['errosEm']
        saida.append(linha)
    return list(reversed(saida))


def ler_aceites(db):
    """Os aceites, para espelhar no nó público.

    Quem escreve aceite é o app; o agente só lê. Se a regra que permite
    isso ainda não foi publicada, a leitura falha — e aí o nó público sai
    com os envios e sem o aceite, que é bem melhor que não sair."""
    try:
        return db.reference('farmacia/aceites').get() or {}
    except Exception as e:
        registrar('Não consegui ler os aceites para o quadro público: %s' % e)
        return {}


def atualizar_envios_publicos(db):
    """Recompõe publico/envios a partir do que já está no Firebase.

    Os envios saíam só na sincronização completa, de hora em hora, e o
    quadro do balcão ficava dizendo "nenhum envio conhecido ainda" o tempo
    todo — a metade que a farmácia mais queria ver. O aceite muda no
    segundo em que alguém marca no app, então quem acompanha isso tem que
    ser a fila de cada minuto.

    Sem reler o Digifarma: a lista de envios e os períodos já foram
    publicados pela sincronização, e o aceite mora no Firebase. São três
    leituras pequenas.

    Devolve se chegou a escrever — é isso que decide se o carimbo de
    "atualizado em" muda. Carimbo que anda sozinho a cada minuto mente
    sobre dado parado."""
    dados = {
        'enviosConhecidos': db.reference('farmacia/inventario/enviosConhecidos').get() or [],
        'periodosDeEnvio': db.reference('farmacia/inventario/periodosDeEnvio').get() or {},
        'envio': {'data': db.reference('farmacia/inventario/envio/data').get()},
    }
    # o retorno vem junto porque é ele que muda sozinho: a ANVISA responde
    # no dia seguinte, e quem espera olhando o balcão não vai marcar nada à
    # mão para descobrir. Sem esta leitura o quadro só trocaria de estado na
    # sincronização de hora em hora.
    retornos = db.reference('farmacia/inventario/retornoSngpc').get() or []
    envios = envios_publicos(dados, ler_aceites(db), retornos)
    if not mudou('publico/envios', envios):
        return False
    db.reference('%s/envios' % NO_PUBLICO).set(envios)
    return True


def publicar_publico(db, dados, aceites=None):
    """O quadro de parede: vendas e aceites, sem conta e sem escrita.

    A farmácia quis uma tela que o balcão abre pelo link, em tempo real,
    só para OLHAR. Isso não podia ser feito afrouxando as regras de quem
    já existe — "auth != null" foi exatamente esse erro. Então o que é
    público é um nó separado, escrito pelo agente, com o mínimo dentro."""
    corpo = {
        'atualizadoEm': datetime.datetime.now().isoformat(timespec='seconds'),
        'vendas': vendas_publicas(dados.get('vendasRecentes') or []),
        'notas': notas_publicas(dados.get('entradasPorNota')),
        'envios': envios_publicos(dados, aceites if aceites is not None
                                  else ler_aceites(db),
                                  dados.get('retornoSngpc')),
    }
    db.reference(NO_PUBLICO).set(corpo)
    return corpo


def publicar_vendas_recentes(config, db):
    """Regrava só o ramo das vendas, sem refazer a sincronização inteira.

    Escreve em farmacia/inventario/vendasRecentes: como a regra do banco
    libera farmacia/inventario para o agente, os filhos vêm junto e não é
    preciso mexer nas regras publicadas."""
    conexao = conectar_firebird(config)
    try:
        linhas = vendas_recentes(conexao)
        try:
            sem_receita = vendas_sem_receita_pendentes(conexao, config)
        except Exception as e:
            registrar('Não consegui levantar as vendas sem receita: %s' % e)
            sem_receita = None
        try:
            diagnostico = snapshot_diagnostico(conexao)
        except Exception as e:
            registrar('Não consegui montar o diagnóstico: %s' % e)
            diagnostico = None
        # As entradas por nota saíam só na sincronização de hora em hora, e
        # a aba XML ficava dizendo "o agente ainda não publicou" boa parte
        # do dia. Nota lançada de manhã tem que aparecer de manhã.
        try:
            entradas = entradas_recentes(
                conexao, (diagnostico or {}).get('ponteiroEntrada') or 0,
                config=config)
        except Exception as e:
            registrar('Não consegui levantar as entradas por nota: %s' % e)
            entradas = None
        # o retorno da ANVISA chega quando chega; esperar a sincronização de
        # hora em hora para ver uma recusa é uma hora a mais de venda sendo
        # escriturada em cima de um envio que não passou
        retorno = retorno_sngpc(conexao)
        # A lista de controlados saía só de hora em hora. Remédio de nota
        # lançada hoje aparecia na aba Vendas e não na aba Controlados até a
        # sincronização seguinte (Somalium, 29/10). O "mudou" abaixo
        # segura a escrita quando nada mudou.
        try:
            controlados = listar_controlados(conexao, detectar_coluna_saldo(conexao, config))
        except Exception as e:
            registrar('Não consegui listar os controlados do cadastro: %s' % e)
            controlados = None
    finally:
        fechar(conexao)
    # o arquivo de retorno chega quando a ANVISA responde, a qualquer hora:
    # esperar a sincronização de hora em hora é esperar à toa
    try:
        retorno_arquivos = retornos_em_arquivo(config)
    except Exception as e:
        registrar('Não consegui ler os arquivos de retorno da ANVISA: %s' % e)
        retorno_arquivos = None

    # Só escreve o que mudou. A fila roda de minuto em minuto para o botão do
    # app responder rápido, e numa farmácia a maior parte desses minutos não
    # tem venda nenhuma de controlado — reescrever a mesma lista 1440 vezes
    # por dia gasta banda do servidor e faz o app repintar a tela à toa.
    # O carimbo da hora acompanha: se nada mudou, ele também não muda, e
    # "atualizado agora" para de mentir sobre dado velho.
    escritos = []
    for caminho, valor in (('vendasRecentes', linhas),
                           ('entradasPorNota', entradas),
                           ('retornoSngpc', retorno),
                           ('retornoArquivos', retorno_arquivos),
                           ('vendasSemReceita', sem_receita),
                           ('controlados', controlados),
                           ('diagnostico', diagnostico)):
        if valor is None:      # a consulta falhou: não apaga o que está lá
            continue
        if not mudou(caminho, valor):
            continue
        db.reference('farmacia/inventario/%s' % caminho).set(valor)
        escritos.append(caminho)

    # o aviso olha a lista inteira, não o "mudou": venda que chegou quando
    # ninguém tinha ligado os avisos ainda precisa sair quando alguém ligar
    if sem_receita:
        try:
            avisar_vendas_sem_receita(db, sem_receita)
        except Exception as e:
            registrar('Não consegui avisar as vendas sem receita: %s' % e)
    # pasta fora do ar (compartilhamento desmontado) dá lista vazia, e lista
    # vazia na 1ª volta viraria semente vazia — e rajada quando a pasta voltar
    if retorno_arquivos is not None and os.path.isdir((config or {}).get('pasta_xml') or ''):
        try:
            avisar_retornos(db, retorno_arquivos)
        except Exception as e:
            registrar('Não consegui avisar a resposta da ANVISA: %s' % e)

    if escritos:
        db.reference('farmacia/inventario/vendasRecentesEm').set(
            datetime.datetime.now().isoformat(timespec='seconds'))
        registrar('Publicado: %s (%d venda(s); %s sem receita para o próximo envio).'
                  % (', '.join(escritos), len(linhas),
                     len(sem_receita) if sem_receita is not None else '?'))

    # DUAS PERGUNTAS DIFERENTES, e por muito tempo só uma resposta:
    #
    #   atualizadoEm ... quando o DADO mudou pela última vez
    #   vistoEm ........ quando o AGENTE passou por aqui pela última vez
    #
    # O carimbo de cima fica parado de propósito numa manhã sem venda —
    # carimbo que anda sozinho a cada minuto mente sobre dado parado. Só
    # que o alarme de "agente parado" olhava justamente ele, e numa
    # quinta-feira calma acusou parada de 49 minutos com o agente vivo.
    #
    # Alarme que toca à toa vira alarme que se ignora, e o dia em que ele
    # tiver razão será o dia em que ninguém vai olhar. Este carimbo anda
    # SEMPRE, e é ele que responde "tem alguém rodando aí?".
    #
    # E vem ANTES do quadro, num try só dele. Em 10/10 ele morava no fim do
    # bloco do quadro: a gravação em farmacia/publico falhava, a exceção
    # pulava o carimbo, e o app passou o dia dizendo "o agente não publicou
    # vistoEm — versão antiga" com o agente vivo, atendendo a fila de minuto
    # em minuto. Falha no quadro é falha no quadro, não sinal de agente
    # parado.
    agora_iso = datetime.datetime.now().isoformat(timespec='seconds')
    try:
        db.reference('farmacia/inventario/vistoEm').set(agora_iso)
    except Exception as e:
        registrar('Não consegui registrar a passagem do agente: %s' % e)

    # O quadro do balcão é "ao vivo" porque acompanha ESTA fila, não a
    # sincronização de hora em hora.
    #
    # E fica FORA do "if escritos": o aceite muda sem que venda nenhuma
    # mude — alguém marca no app e pronto. Preso ao escritos, o quadro
    # ficaria com o aceite velho até a próxima venda de controlado, que
    # numa tarde parada é o dia inteiro.
    try:
        if 'vendasRecentes' in escritos:
            db.reference('%s/vendas' % NO_PUBLICO).set(vendas_publicas(linhas))
        if 'entradasPorNota' in escritos:
            db.reference('%s/notas' % NO_PUBLICO).set(notas_publicas(entradas))
        if atualizar_envios_publicos(db) or escritos:
            db.reference('%s/atualizadoEm' % NO_PUBLICO).set(
                datetime.datetime.now().isoformat(timespec='seconds'))
        db.reference('%s/vistoEm' % NO_PUBLICO).set(agora_iso)
    except Exception as e:
        registrar('Não consegui atualizar o quadro do balcão: %s' % e)
    return linhas


ARQUIVO_ULTIMO = os.path.join(PASTA, 'ultimo_publicado.json')


def esquecer_publicado():
    """Apaga as marcas do que já foi publicado, para a próxima rodada da
    fila reescrever tudo. Chamado depois de qualquer escrita que troque o
    nó inteiro: aí o agente não sabe mais o que ficou lá."""
    try:
        if os.path.exists(ARQUIVO_ULTIMO):
            os.remove(ARQUIVO_ULTIMO)
    except Exception as e:
        registrar('Não consegui esquecer o que já foi publicado: %s' % e)


def mudou(caminho, valor):
    """Diz se este ramo mudou desde a última publicação, e já anota o novo.

    Guarda impressão digital, não o conteúdo: o arquivo fica pequeno e não
    vira uma segunda cópia dos dados no disco, com a chance de divergir da
    primeira. Em qualquer dúvida — arquivo ilegível, hash que não bate,
    erro de escrita — responde que MUDOU. Publicar à toa custa banda;
    deixar de publicar esconde venda da farmácia, que é bem pior."""
    import hashlib
    try:
        digital = hashlib.sha256(
            json.dumps(valor, sort_keys=True, default=str).encode('utf-8')).hexdigest()
    except Exception:
        return True

    try:
        with open(ARQUIVO_ULTIMO, encoding='utf-8') as f:
            anotado = json.load(f)
        if not isinstance(anotado, dict):
            anotado = {}
    except Exception:
        anotado = {}

    if anotado.get(caminho) == digital:
        return False

    anotado[caminho] = digital
    try:
        with open(ARQUIVO_ULTIMO, 'w', encoding='utf-8') as f:
            json.dump(anotado, f)
    except Exception as e:
        # sem conseguir anotar, a próxima rodada publica de novo — que é o
        # lado seguro de errar
        registrar('Não consegui anotar o que já foi publicado: %s' % e)
    return True


# Um lugar so. Trocar de repositorio e trocar esta linha; os .bat tem a
# linha equivalente, e o teste confere que as quatro concordam.
REPO_CRU = 'https://raw.githubusercontent.com/Lubiell/digifarma-sngpc/main/agente'

URL_AGENTE = REPO_CRU + '/agente_auto.py'

# quantos agente_auto_antes_de_*.py ficam na pasta depois de cada atualização
BACKUPS_GUARDADOS = 3

# Só estas chaves podem ser mudadas pelo app. Nada que aponte para arquivo,
# banco ou credencial entra aqui: o que se ajusta de longe é a leitura, não
# a instalação.
CONFIG_REMOTO = {
    'transmitido_ate_venda': 'inteiro',
    'coluna_saldo': 'texto',
    'modo_saldo': 'modo',
}


# O vigia que religa a ponte da cotação se ela cair. O SEMPRE_LIGADO.bat cria,
# mas pede alguém no servidor. Em 06/11 a primeira rodada lá deixou o vigia
# para depois, e ninguém volta ao servidor; o agente, que roda lá como
# SYSTEM, cria sozinho com o modo /vigia, que não pergunta nada e, na
# dúvida, não cria.
VIGIA_PONTE = 'PonteCotacao_Vigia'
URL_SEMPRE_LIGADO = REPO_CRU + '/SEMPRE_LIGADO.bat'


def garantir_vigia_ponte(pasta=None, rodar=None, baixar=None, hoje=None):
    """Cria o vigia da ponte se ainda não existe. Uma tentativa por dia.

    Devolve o recado para o log, ou None quando não havia o que fazer.
    Fora do Windows não faz nada (o teste injeta `rodar`)."""
    if rodar is None and os.name != 'nt':
        return None
    import subprocess
    rodar = rodar or subprocess.run
    baixar = baixar or baixar_texto
    pasta = pasta or PASTA
    hoje = hoje or datetime.date.today().isoformat()
    carimbo = os.path.join(pasta, 'vigia_ponte_tentado.txt')
    try:
        with open(carimbo, encoding='utf-8') as f:
            if f.read().strip() == hoje:
                return None
    except OSError:
        pass
    # o carimbo vem antes de tudo: falha que se repete vira uma tentativa
    # por dia, não uma por minuto
    with open(carimbo, 'w', encoding='utf-8') as f:
        f.write(hoje)
    sem_janela = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    r = rodar(['schtasks', '/Query', '/TN', VIGIA_PONTE], capture_output=True,
              timeout=30, stdin=subprocess.DEVNULL, creationflags=sem_janela)
    if r.returncode == 0:
        return None
    bruto = baixar(URL_SEMPRE_LIGADO)
    if '@echo off' not in bruto or '#== POWERSHELL ==' not in bruto:
        raise RuntimeError('o SEMPRE_LIGADO.bat baixado não parece o arquivo certo')
    bat = os.path.join(pasta, 'SEMPRE_LIGADO.bat')
    # o cmd perde rótulo de goto com LF sozinho
    with open(bat, 'w', encoding='cp1252', newline='') as f:
        f.write(bruto.replace('\r\n', '\n').replace('\n', '\r\n'))
    # saída para arquivo, não para pipe: se o PowerShell neto travar, o
    # timeout mata o cmd e o run volta. Com pipe, o neto seguraria o pipe
    # aberto e o run esperaria para sempre - e a fila pararia junto.
    saida_arq = os.path.join(pasta, 'vigia_ponte_saida.txt')
    try:
        with open(saida_arq, 'wb') as saida_f:
            r = rodar(['cmd', '/c', bat, '/vigia'], stdout=saida_f, stderr=subprocess.STDOUT,
                      timeout=300, cwd=pasta, stdin=subprocess.DEVNULL, creationflags=sem_janela)
    except subprocess.TimeoutExpired:
        raise RuntimeError('o SEMPRE_LIGADO.bat /vigia passou de 5 minutos') from None
    finally:
        try:
            os.remove(bat)
        except OSError:
            pass
    with open(saida_arq, 'rb') as f:
        saida = f.read().decode('cp1252', errors='replace')
    # só as linhas de veredito: a linha "ponte: <comando>" pode trazer
    # argumento com chave, e não vai para o log
    ditas = [l.strip() for l in saida.splitlines()
             if re.search(r'ok: tarefa|PULEI|FALHOU|Nao achei|Escolha pulada|Vigia da ponte', l)]
    return 'Vigia da ponte: ' + (' | '.join(ditas) if ditas else 'rodei, sem recado (código %s)' % r.returncode)

def identidade_da_chave(config):
    """QUAL chave o agente está usando — o identificador dela, não ela.

    O `private_key_id` é o nome da chave, não a chave: sem a parte privada
    ele não abre nada. É o mesmo número que o TROCAR_CHAVE_FIREBASE.bat
    imprime na tela, e o mesmo que aparece no console do Google.

    Existe porque a troca da chave vai ser feita do CELULAR, e o servidor
    fica longe. Sem isto, a única forma de saber se a chave nova entrou seria
    voltar ao servidor — que é justamente o que não dá para fazer. Com isto,
    a farmácia troca no console, olha o app e vê o número mudar.

    A parte privada NUNCA sai daqui. O que sobe é o identificador e a conta,
    que são os dois públicos: a conta aparece no console para quem já tem
    acesso, e o identificador sem a chave é um número solto."""
    caminho = texto(config.get('chave_firebase'))
    if not caminho or not os.path.exists(caminho):
        return {}
    try:
        with open(caminho, encoding='utf-8') as f:
            dados = json.load(f)
    except Exception as e:
        registrar('Não consegui ler a identidade da chave: %s' % e)
        return {}
    return {
        'id': texto(dados.get('private_key_id')),
        'conta': texto(dados.get('client_email')),
        'projeto': texto(dados.get('project_id')),
    }


def versao_do_agente():
    """Tamanho e impressão digital do próprio arquivo. É o que diz, de fora,
    se o servidor está rodando a versão que a gente acha que está."""
    try:
        with open(os.path.abspath(__file__), 'rb') as f:
            dados = f.read()
        import hashlib
        versao = {'bytes': len(dados),
                  'hash': hashlib.sha1(dados).hexdigest()[:12],
                  'em': datetime.datetime.fromtimestamp(
                      os.path.getmtime(os.path.abspath(__file__))).isoformat(timespec='seconds')}
    except Exception:
        return {}
    resultado = ler_json_local(ARQUIVO_RESULTADO_ATUALIZACAO)
    if resultado:
        versao['ultimaAtualizacao'] = resultado
    return versao


# O agente é mais de um arquivo, e quem diz quais é o próprio repositório:
# agente/arquivos.json, {"arquivos": {nome: trecho que o arquivo precisa ter}}.
# Lida a cada atualização, a lista nova já vale para a própria atualização —
# é o que permite, mais tarde, dividir o agente em módulos sem deixar o
# servidor com o principal novo importando um módulo que ele nunca baixou.
# Sem a lista no repositório (404), vale esta.
ARQUIVOS_PADRAO = {'agente_auto.py': 'def principal(', 'mapa_xml.py': 'def comparar('}
NOME_DE_ARQUIVO = re.compile(r'^[a-z][a-z0-9_]*\.py$')
MAX_ARQUIVOS = 30


def baixar_texto(url):
    import urllib.request
    with urllib.request.urlopen(url, timeout=60) as resposta:
        return resposta.read().decode('utf-8')


def lista_de_arquivos(base):
    """{arquivo: trecho obrigatório}, do arquivos.json do repositório.

    O nome vira caminho no disco do servidor: só nome simples de módulo,
    nada de pasta nem "..". Lista estranha para tudo — atualizar pela metade
    é pior que não atualizar."""
    import urllib.error
    try:
        bruto = json.loads(baixar_texto(base + '/arquivos.json'))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return dict(ARQUIVOS_PADRAO)
        raise
    arquivos = bruto.get('arquivos') if isinstance(bruto, dict) else None
    if not isinstance(arquivos, dict) or 'agente_auto.py' not in arquivos \
            or len(arquivos) > MAX_ARQUIVOS:
        raise RuntimeError('arquivos.json do repositório não é uma lista válida')
    for nome, marca in arquivos.items():
        if not NOME_DE_ARQUIVO.match(nome) or not isinstance(marca, str) or not marca:
            raise RuntimeError('arquivos.json tem um nome inválido: %r' % nome)
    return arquivos


def conferir_baixado(nome, texto_novo, marca):
    if nome == 'agente_auto.py' and (len(texto_novo) < 20000
                                     or 'def principal(' not in texto_novo
                                     or 'CONSULTAS' not in texto_novo):
        raise RuntimeError('o arquivo baixado não parece o agente (%d bytes)' % len(texto_novo))
    if marca not in texto_novo:
        raise RuntimeError('%s baixado não tem "%s" — não parece o arquivo certo' % (nome, marca))
    compile(texto_novo, nome, 'exec')  # erro de sintaxe morre aqui, não no servidor


def conferir_importacao(pasta, modulos):
    """Importa os módulos novos num processo à parte, na pasta do agente.

    Sintaxe certa não basta: o principal pode importar um módulo que não
    veio, ou um nome que o módulo não tem. Isso só aparece importando — e
    tem de aparecer aqui, com o backup na mão, e não na próxima rodada da
    tarefa agendada, com o agente parado e ninguém no servidor."""
    import subprocess
    codigo = 'import ' + ', '.join(modulos)
    # sem janela piscando na tela de quem usa o servidor, e sem herdar um
    # teclado que a tarefa agendada não tem
    r = subprocess.run([sys.executable, '-c', codigo], cwd=pasta,
                       capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if r.returncode != 0:
        raise RuntimeError('o agente novo não carrega: %s'
                           % (r.stderr.strip().splitlines() or ['erro sem mensagem'])[-1])


def atualizar_agente(config):
    """Baixa o agente do GitHub e se substitui.

    É o que tira a farmácia da obrigação de ir ao servidor a cada correção.
    Por isso mesmo, com cinto e suspensório: todos os arquivos são baixados
    e conferidos (conteúdo e SINTAXE) antes de encostar no que está rodando;
    o atual é guardado em backup; depois da troca, o agente novo é importado
    num processo à parte e, se não carregar, TODOS os arquivos voltam ao que
    eram. Um agente quebrado num servidor onde ninguém está é pior do que
    um agente desatualizado."""
    url = config.get('url_atualizacao') or URL_AGENTE
    base = url.rsplit('/', 1)[0]
    arquivos = lista_de_arquivos(base)
    novos = {}
    for nome, marca in arquivos.items():
        novos[nome] = baixar_texto(base + '/' + nome)
        conferir_baixado(nome, novos[nome], marca)

    # tudo baixado e conferido: só agora encosta no disco
    antes = versao_do_agente()
    carimbo = datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')
    trocados = []          # (destino, backup ou None se o arquivo é novo)
    try:
        for nome, texto_novo in novos.items():
            destino = os.path.join(PASTA, nome)
            backup = None
            if os.path.exists(destino):
                with open(destino, encoding='utf-8') as f:
                    if f.read() == texto_novo:
                        continue
                backup = os.path.join(PASTA, '%s_antes_de_%s.py' % (nome[:-3], carimbo))
                shutil.copy2(destino, backup)
            provisorio = destino + '.novo'
            with open(provisorio, 'w', encoding='utf-8') as f:
                f.write(texto_novo)
            os.replace(provisorio, destino)
            trocados.append((destino, backup))
        if trocados:
            conferir_importacao(PASTA, [n[:-3] for n in novos
                                        if not n.startswith('teste_')])
    except Exception as e:
        for destino, backup in reversed(trocados):
            try:
                if backup:
                    shutil.copy2(backup, destino)
                else:
                    os.remove(destino)
            except Exception as e2:
                registrar('NÃO consegui voltar %s: %s' % (destino, e2))
        raise RuntimeError('a atualização falhou e o agente voltou à versão '
                           'anterior: %s' % e)

    # Guardar backup a cada atualização e nunca limpar enche a pasta de
    # cópias quase iguais — cinco num único dia, na farmácia. Os últimos
    # poucos servem para voltar atrás; os antigos só confundem quem procura
    # o arquivo certo numa emergência.
    for nome in novos:
        prefixo = '%s_antes_de_' % nome[:-3]
        try:
            antigos = sorted(n for n in os.listdir(PASTA)
                             if n.startswith(prefixo) and n.endswith('.py'))
            for velho in antigos[:-BACKUPS_GUARDADOS]:
                os.remove(os.path.join(PASTA, velho))
            if len(antigos) > BACKUPS_GUARDADOS:
                registrar('Apaguei %d backup(s) antigo(s) de %s; ficaram os %d últimos.'
                          % (len(antigos) - BACKUPS_GUARDADOS, nome, BACKUPS_GUARDADOS))
        except Exception as e:
            registrar('Não consegui limpar os backups antigos: %s' % e)

    # As regras do banco andam junto com o agente: função nova quase sempre
    # quer uma ação nova liberada, e enquanto o JSON não é copiado à mão para
    # o console o botão novo é recusado sem dizer por quê. Vai aqui de
    # propósito, e não no --auto: atualizar é o momento em que o servidor se
    # alinha com o repositório. Falhar aqui não desfaz a atualização.
    recado_regras = ''
    try:
        recado_regras = ' ' + publicar_regras(config)
    except Exception as e:
        recado_regras = ' Não consegui publicar as regras do Firebase: %s' % e
        registrar(recado_regras.strip())

    depois = versao_do_agente()
    if not trocados:
        return ('O agente já estava na versão mais nova (%s).%s'
                % (antes.get('hash'), recado_regras))
    return ('Agente atualizado: %s -> %s (%d bytes); arquivos trocados: %s. '
            'Backup com o carimbo %s. A próxima execução já roda a versão nova.%s'
            % (antes.get('hash'), depois.get('hash'), depois.get('bytes') or 0,
               ', '.join(os.path.basename(d) for d, _ in trocados), carimbo,
               recado_regras))


URL_REGRAS = REPO_CRU + '/regras-firebase.json'

# Sem estes nós o arquivo baixado não é as regras deste projeto, e publicar
# seria trocar a tranca da porta por um arquivo qualquer.
NOS_OBRIGATORIOS = ('inventario', 'comando', 'relatorios', 'autorizados', 'agentes')

# O único nó do projeto que se lê sem conta. Fica aqui, e não espalhado, para
# que abrir um segundo seja uma decisão visível — não um ".read": true que
# passa numa revisão.
NO_PUBLICO = 'farmacia/publico'

# "auth != null" e nada mais — inclusive com um complemento que não olha
# quem é, como o "!data.exists()" do histórico, que só diz "não sobrescreve".
SO_AUTENTICADO = re.compile(r'^\s*auth\s*!=\s*null'
                            r'(\s*&&\s*!\s*data\.exists\(\)\s*)?$')


def conferir_regras(regras):
    """Recusa o que não pode ser publicado.

    Publicar regra é mexer na tranca do banco. O agente já baixa e executa o
    próprio código do mesmo repositório, então a confiança é a mesma — mas
    uma regra frouxa não quebra nada na hora, só abre o banco calada, e
    ninguém percebe. Por isso a conferência é explícita."""
    if not isinstance(regras, dict) or not isinstance(regras.get('rules'), dict):
        raise RuntimeError('o arquivo baixado não tem "rules" — não são as regras')

    raiz = regras['rules']
    if raiz.get('.read') is not False or raiz.get('.write') is not False:
        raise RuntimeError('a raiz precisa começar fechada (".read": false, ".write": false)')

    farmacia = raiz.get('farmacia')
    if not isinstance(farmacia, dict):
        raise RuntimeError('não achei o nó "farmacia" nas regras')
    faltando = [n for n in NOS_OBRIGATORIOS if n not in farmacia]
    if faltando:
        raise RuntimeError('as regras não têm %s — não são as deste projeto'
                           % ', '.join(faltando))

    # Um ".read": true perdido no meio libera a subárvore inteira para
    # qualquer pessoa logada. É o erro que passa despercebido numa revisão.
    #
    # E "auth != null" sozinho é a mesma coisa disfarçada. Ele só quis dizer
    # "alguém da farmácia" enquanto a única entrada era e-mail e senha;
    # bastou o provedor Anônimo ficar ligado no console para que qualquer
    # pessoa na internet passasse a ter conta neste projeto. Uma regra que
    # depende de um interruptor que ninguém deste lado enxerga não é tranca.
    def varrer(no, caminho):
        if not isinstance(no, dict):
            return
        for chave, valor in no.items():
            if chave in ('.read', '.write'):
                if valor in (True, 'true'):
                    # UMA exceção, e ela é nominal: farmacia/publico existe
                    # para ser lido sem conta, e o agente só põe ali o que
                    # pode ser lido sem conta. Escrita aberta não tem
                    # exceção nenhuma.
                    if chave == '.read' and caminho == NO_PUBLICO:
                        continue
                    raise RuntimeError('regra aberta em %s: %s liberado para '
                                       'todos' % (caminho or 'raiz', chave))
                if isinstance(valor, str) and SO_AUTENTICADO.match(valor):
                    raise RuntimeError(
                        'regra frouxa em %s: %s aceita qualquer conta. Peça '
                        'autorizados/agentes ou pelo menos um provedor que '
                        'não seja o anônimo' % (caminho or 'raiz', chave))
            varrer(valor, '%s/%s' % (caminho, chave) if caminho else chave)

    varrer(raiz, '')
    return regras


def token_de_administrador(config):
    """Um token OAuth da chave de serviço, com escopo para mexer no banco.

    O firebase-admin fala com os DADOS do banco; as REGRAS ficam noutra
    porta, que só aceita token. A chave de serviço que já está no servidor
    serve para as duas coisas — o que muda é o escopo pedido."""
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
    except ImportError:
        raise RuntimeError('falta google-auth ou requests, que vêm com o '
                           'firebase-admin. Rode: pip install google-auth requests')

    if not os.path.exists(config['chave_firebase']):
        raise RuntimeError('não achei a chave %s' % config['chave_firebase'])

    credencial = service_account.Credentials.from_service_account_file(
        config['chave_firebase'],
        scopes=['https://www.googleapis.com/auth/firebase.database',
                'https://www.googleapis.com/auth/userinfo.email'])
    credencial.refresh(Request())
    return credencial.token


def chamar_regras(config, token, corpo=None):
    """GET ou PUT em /.settings/rules.json. Devolve o texto da resposta."""
    import urllib.error
    import urllib.request
    url = str(config['url_banco']).rstrip('/') + '/.settings/rules.json'
    pedido = urllib.request.Request(
        url,
        data=None if corpo is None else corpo.encode('utf-8'),
        method='GET' if corpo is None else 'PUT',
        headers={'Authorization': 'Bearer ' + token,
                 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(pedido, timeout=60) as resposta:
            return resposta.read().decode('utf-8')
    except urllib.error.HTTPError as e:
        detalhe = ''
        try:
            detalhe = e.read().decode('utf-8', 'replace')[:300]
        except Exception:
            pass
        if e.code in (401, 403):
            raise RuntimeError(
                'o Firebase recusou (%s). A chave de serviço precisa do papel '
                '"Firebase Realtime Database Admin" no console do Google Cloud '
                '> IAM. Detalhe: %s' % (e.code, detalhe))
        raise RuntimeError('o Firebase recusou (%s): %s' % (e.code, detalhe))


def publicar_regras(config, origem=None):
    """Baixa as regras do GitHub e publica no Firebase, se mudaram.

    A farmácia vinha copiando o JSON à mão para o console a cada função nova
    do app — e enquanto não copiava, o botão novo era recusado sem explicar
    por quê. O servidor já tem a chave de administrador; não havia motivo
    para o passo manual existir."""
    import urllib.request
    url = origem or config.get('url_regras') or URL_REGRAS
    with urllib.request.urlopen(url, timeout=60) as resposta:
        baixado = resposta.read().decode('utf-8')

    novas = conferir_regras(json.loads(baixado))

    token = token_de_administrador(config)
    try:
        atuais = json.loads(chamar_regras(config, token))
    except Exception as e:
        # não saber o que está publicado não impede publicar; só tira a
        # chance de dizer "já estavam iguais"
        registrar('Não consegui ler as regras publicadas: %s' % e)
        atuais = None

    if atuais == novas:
        return 'As regras do Firebase já estavam iguais às do GitHub.'

    chamar_regras(config, token, json.dumps(novas, ensure_ascii=False, indent=2))
    return 'Regras do Firebase publicadas a partir do GitHub.'


TAREFA_ANVISA = 'AnvisaSNGPC_Login'


def processo_rodando(nome):
    """Diz se um .exe está na lista de processos do Windows."""
    import subprocess
    try:
        saida = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq %s' % nome],
            capture_output=True, text=True, timeout=30).stdout
    except Exception as e:
        registrar('Não consegui listar os processos: %s' % e)
        return None
    return nome.lower() in (saida or '').lower()


# O Anvisa.exe não abre sozinho: no servidor, em 26/08, ele só abriu com o
# DIGIFARMA JÁ ABERTO. Faz sentido — ele é um acessório do Digifarma, mora
# dentro da pasta dele e usa o mesmo banco.
#
# O nome exato do executável do Digifarma não está em lugar nenhum deste
# projeto, e chutar um nome faria a conferência dizer "não está aberto" com
# ele aberto na tela — que é pior que não conferir. Por isso procura por
# PREFIXO e devolve o que encontrou: assim a resposta traz o nome de volta,
# em vez de exigir que alguém adivinhe do lado de cá.
PREFIXO_DIGIFARMA = 'digifarma'


def processos_com_prefixo(prefixo):
    """Os .exe rodando cujo nome começa com o prefixo.

    Devolve a lista de nomes, ou None se não deu para perguntar ao Windows —
    e None não é lista vazia: "não sei" e "não tem nenhum" mandam fazer
    coisas diferentes."""
    import subprocess
    try:
        saida = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'],
                               capture_output=True, text=True, timeout=30).stdout
    except Exception as e:
        registrar('Não consegui listar os processos: %s' % e)
        return None
    achados = set()
    for linha in (saida or '').splitlines():
        nome = linha.split('","')[0].lstrip('"').strip()
        if nome.lower().startswith(prefixo.lower()):
            achados.add(nome)
    return sorted(achados)


def digifarma_aberto():
    """(está aberto?, quais processos) — o primeiro pode ser None."""
    achados = processos_com_prefixo(PREFIXO_DIGIFARMA)
    if achados is None:
        return None, []
    return bool(achados), achados


def so_usuario(nome):
    """DROGARIA\\jefferson e jefferson são a mesma pessoa. Comparar sem tirar
    o domínio faria o agente acusar troca de usuário onde não há."""
    return texto(nome).replace('/', '\\').split('\\')[-1].strip().lower()


def ler_sessoes():
    """Quem está conectado na máquina, pelo Windows.

    Devolve a lista de nomes, [] quando não há ninguém, ou None quando não
    deu para perguntar — e esses três casos são diferentes de propósito.
    "Não sei" virar "não tem ninguém" mandaria a farmácia mexer no login
    automático por nada.

    O quser não existe em toda edição do Windows; o query session existe em
    mais lugares e serve de segunda tentativa.

    Três coisas enganam quem lê essa saída, e as três aparecem no servidor
    da farmácia: a linha de services, que existe sempre e não é gente; a
    sessão Disc, que é alguém desconectado e não conta; e o Windows em
    português, onde Active vira Ativo."""
    import subprocess
    for comando in (['quser'], ['query', 'session']):
        try:
            r = subprocess.run(comando, capture_output=True, text=True, timeout=30)
        except Exception:
            continue
        saida = (r.stdout or '')
        if not saida.strip():
            continue
        nomes = []
        for linha in saida.splitlines()[1:]:
            baixa = linha.lower()
            if 'active' not in baixa and 'ativo' not in baixa:
                continue
            if 'services' in baixa or 'rdp-tcp ' in baixa:
                continue
            # o > marca a própria sessão no quser e não faz parte do nome
            partes = linha.replace('>', ' ').split()
            if partes and partes[0].strip():
                nomes.append(partes[0])
        return nomes
    return None


def sessao_interativa():
    """True, False, ou None se não deu para saber."""
    sessoes = ler_sessoes()
    return None if sessoes is None else bool(sessoes)


def usuario_conectado():
    """O nome de quem está na sessão, ou '' se não há ninguém ou não deu
    para saber."""
    sessoes = ler_sessoes()
    return sessoes[0] if sessoes else ''


def campo_da_tarefa(nome, *rotulos):
    """Lê um campo do schtasks /Query /V. Os rótulos mudam com o idioma do
    Windows, então vêm vários e vale o primeiro que casar."""
    import subprocess
    try:
        r = subprocess.run(['schtasks', '/Query', '/TN', nome, '/FO', 'LIST', '/V'],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return ''
    for linha in (r.stdout or '').splitlines():
        esquerda = linha.split(':', 1)[0].strip().lower()
        for rotulo in rotulos:
            if rotulo in esquerda:
                return linha.split(':', 1)[-1].strip()
    return ''


def ultimo_resultado_da_tarefa(nome):
    """O codigo do ultimo disparo da tarefa agendada, como texto."""
    import subprocess
    try:
        r = subprocess.run(['schtasks', '/Query', '/TN', nome, '/FO', 'LIST', '/V'],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return ''
    for linha in (r.stdout or '').splitlines():
        if 'last result' in linha.lower() or 'ltimo resultado' in linha.lower():
            return linha.split(':', 1)[-1].strip()
    return ''


def abrir_anvisa(config):
    """Abre o Anvisa.exe NA TELA de quem está no servidor.

    Parece bobo mandar o agente abrir um programa, e não é: ele roda como
    SYSTEM, numa tarefa agendada. Programa aberto por SYSTEM nasce na
    sessão 0, isolada do desktop desde o Windows Vista — a janela existe e
    ninguém vê. O Anvisa.exe PARA na tela de login do site; janela invisível
    significa processo pendurado para sempre, que é exatamente como ele já
    apareceu quebrado aqui.

    Por isso quem abre é a tarefa AnvisaSNGPC_Login, criada com /IT: ela
    roda como o usuário conectado, na sessão dele. Se não houver ninguém
    conectado, ela não roda — e isso é a resposta certa, não um erro.

    O que este botão resolve: alguém no balcão consegue abrir o programa
    sem saber onde ele fica. O login continua sendo de quem está lá."""
    import subprocess

    ja = processo_rodando('Anvisa.exe')
    if ja:
        return ('O Anvisa.exe JÁ ESTÁ ABERTO no servidor. Se ninguém vê a '
                'janela, ela pode ter ficado pendurada de uma vez anterior: '
                'feche pelo Gerenciador de Tarefas e peça de novo.')

    # O Anvisa.exe não abre com o Digifarma fechado. Antes isto era um
    # recado mandando alguém ir até o servidor — e a farmácia não tem mais
    # acesso à máquina. Abrir o pai é a parte que dá para fazer daqui.
    recado_digi = ''
    tem_digi, _ = digifarma_aberto()
    if tem_digi is False:
        abriu, recado_digi = abrir_digifarma(config)
        if abriu:
            registrar('Digifarma aberto antes do Anvisa.exe: %s' % recado_digi)

    try:
        r = subprocess.run(['schtasks', '/Run', '/TN', TAREFA_ANVISA],
                           capture_output=True, text=True, timeout=60)
    except Exception as e:
        raise RuntimeError('não consegui disparar a tarefa %s: %s' % (TAREFA_ANVISA, e))

    if r.returncode != 0:
        detalhe = (r.stderr or r.stdout or '').strip()[:200]
        raise RuntimeError(
            'a tarefa %s não rodou (%s). Ela é criada pelo AGENDAR_ANVISA.bat, '
            'no servidor, e só roda com alguém conectado na máquina. Detalhe: %s'
            % (TAREFA_ANVISA, r.returncode, detalhe))

    # Dar tempo de o processo aparecer antes de responder. Sem isto a
    # resposta seria sempre "mandei" — que é o tipo de recado que não
    # informa nada a quem está longe.
    import time
    for _ in range(6):
        time.sleep(2)
        if processo_rodando('Anvisa.exe'):
            return ('Anvisa.exe aberto no servidor. Alguém precisa fazer o '
                    'login no site do SNGPC na tela de lá — daí ele lê o '
                    'inventário sozinho.')

    # Aqui o agente parava de ajudar e começava a chutar. Perguntar ao
    # Windows quem está conectado troca "o mais provável é" por uma
    # resposta — e as duas apontam para consertos diferentes.
    tem_gente = sessao_interativa()
    resultado = ultimo_resultado_da_tarefa(TAREFA_ANVISA)
    rabicho = (' Último resultado da tarefa: %s.' % resultado) if resultado else ''

    # Primeira pergunta, porque foi a resposta no servidor: o Anvisa.exe é
    # acessório do Digifarma e não abre com ele fechado. Antes o agente
    # pulava direto para sessão e usuário da tarefa — duas investigações
    # inteiras para um programa que só faltava ter o pai aberto.
    tem_digi, quais = digifarma_aberto()
    if tem_digi is False:
        return ('O DIGIFARMA NÃO ESTÁ ABERTO no servidor, e o Anvisa.exe é '
                'acessório dele. Tentei abrir e não consegui: %s%s'
                % (recado_digi or 'sem detalhe.', rabicho))

    if tem_gente is False:
        return ('NÃO HÁ NINGUÉM CONECTADO no servidor, então o Windows não '
                'abriu nada: a tarefa %s só roda com usuário na sessão. É a '
                'mesma razão pela qual o inventário fica velho — a tarefa '
                'diária dela também não roda com a máquina na tela de '
                'bloqueio. O conserto é a máquina entrar sozinha na área de '
                'trabalho: netplwiz, desmarcar "Os usuários devem digitar um '
                'nome e uma senha".%s' % (TAREFA_ANVISA, rabicho))

    if tem_gente is True:
        # Sessão existe, e mesmo assim nada abriu. A causa que sobra e que
        # ninguém procura: a tarefa foi criada com /IT por UM usuário — em
        # geral o administrador que rodou o AGENDAR_ANVISA.bat — e quem
        # entra sozinho na máquina é OUTRO. Com /IT, o Windows só abre a
        # janela na sessão do dono da tarefa. Se não for a mesma pessoa,
        # ele obedece e não abre nada, sem erro nenhum.
        de_quem = campo_da_tarefa(TAREFA_ANVISA, 'run as user', 'executar como',
                                  'usuário para execução', 'usuario para execucao')
        quem_esta = usuario_conectado()
        if de_quem and quem_esta and so_usuario(de_quem) != so_usuario(quem_esta):
            return ('É ISTO: a tarefa %s roda como "%s", mas quem está '
                    'conectado na máquina é "%s". Criada com /IT, ela só abre '
                    'janela na sessão do próprio dono — com outro usuário na '
                    'tela, o Windows obedece e não abre nada, sem erro. '
                    'Recrie a tarefa com o AGENDAR_ANVISA.bat logado como '
                    '"%s".%s' % (TAREFA_ANVISA, de_quem, quem_esta,
                                 quem_esta, rabicho))

        return ('Há alguém conectado no servidor ("%s"), e mesmo assim o '
                'Anvisa.exe não apareceu. Não é falta de sessão. Pode ser a '
                'tarefa %s apontando para caminho errado, ou o programa '
                'abrindo e fechando na hora. O DIAGNOSTICO_ANVISA.bat '
                'responde no servidor.%s'
                % (quem_esta or '?', TAREFA_ANVISA, rabicho))

    return ('Pedi para abrir e o Anvisa.exe não apareceu na lista de '
            'processos. Não consegui perguntar ao Windows quem está '
            'conectado, então não dá para dizer se é falta de sessão ou '
            'outra coisa. O DIAGNOSTICO_ANVISA.bat responde no servidor.%s'
            % rabicho)


def modo_log_anvisa(config, quantas=''):
    """As últimas linhas do anvisa.log, que é onde o Anvisa.exe conta o que
    fez.

    Era o DIAGNOSTICO_ANVISA.bat que lia isso, no servidor. A farmácia
    perdeu o acesso à máquina, e sem o log de longe a pergunta "onde ele
    parou?" fica sem resposta — que é justamente a pergunta que decide se o
    problema é do programa, do login do site, ou de não ter rodado."""
    try:
        limite = int(str(quantas).strip()) if str(quantas).strip() else 40
    except ValueError:
        limite = 40
    limite = max(5, min(limite, 300))

    pasta = config.get('pasta_xml') or ''
    caminho = achar_log_anvisa(config)

    if not caminho:
        print('Não achei anvisa.log em %s.' % (pasta or '(pasta não configurada)'))
        print('')
        print('Procurei em:')
        for n in CAMINHOS_LOG_ANVISA:
            print('  %s' % os.path.join(pasta, n))
        print('')
        print('O programa pode nunca ter chegado a escrever — o que já é uma')
        print('pista: se ele abre e fecha na hora, não passa da primeira linha.')
        return False

    try:
        linhas = ler_log_anvisa(caminho)
    except Exception as e:
        print('Não consegui ler %s: %s' % (caminho, e))
        return False

    try:
        quando = datetime.datetime.fromtimestamp(os.path.getmtime(caminho))
        idade = datetime.datetime.now() - quando
    except Exception:
        quando, idade = None, None

    print('ANVISA.LOG — últimas %d linha(s) de %d' % (min(limite, len(linhas)), len(linhas)))
    print('%s' % caminho)
    if quando:
        print('escrito pela última vez em %s (%d dia(s) atrás)'
              % (quando.strftime('%d/%m/%Y %H:%M'), idade.days))
    print('=' * 78)
    for linha in linhas[-limite:]:
        print(linha)
    print('=' * 78)

    print('')
    for frase in conclusao_log_anvisa(linhas):
        print(frase)
    return True


def conclusao_log_anvisa(linhas):
    """O que a última execução do Anvisa.exe fez, em uma ou duas frases.

    Antes bastava "aguardando" aparecer em qualquer das últimas linhas para
    dizer "parou no login". Só que toda execução passa por "Site do SNGPC
    carregado, aguardando login" - inclusive a que baixa o inventário. Em
    10/10 o relatório mandou a farmácia logar numa execução que tinha
    terminado às 07:18:40."""
    ultima = ultima_execucao_anvisa(linhas)
    for linha in reversed(ultima):
        if 'sincronização finalizado' in linha:
            return ['A última execução terminou: o inventário da ANVISA foi '
                    'gravado no banco em %s.' % linha[:19]]
    if any('aguardando login' in l.lower() for l in ultima) and \
            not any('Listando o invent' in l for l in ultima):
        return ['Ele chegou ao site e PAROU esperando o login. Não é defeito do',
                'programa nem do servidor: falta alguém entrar na conta.']
    return ['A última execução não chegou a "Processo de sincronização '
            'finalizado". Veja nas linhas acima onde ela parou.']


TAREFA_DIGIFARMA = 'Digifarma_Abrir'


def achar_digifarma(config):
    """O .exe do Digifarma no disco, sem ninguém precisar digitar o caminho.

    A farmácia não tem mais acesso à máquina, então perguntar "onde fica o
    Digifarma?" é uma pergunta sem quem responda. O que se sabe daqui é o
    caminho do BANCO, que está na configuração:

        C:\\Digifarma\\Dados\\Digifarma6.fdb

    A raiz da instalação é a pasta acima de Dados. Procura ali, do topo para
    baixo, o primeiro .exe cujo nome começa com Digifarma — e devolve o mais
    RASO, porque o executável principal fica na raiz e os acessórios ficam
    em subpastas, como o próprio Anvisa.exe em Aplicativos\\VerificaXML.

    Devolve o caminho, ou None. None não é erro: é "não achei", e quem
    chamou é que decide o que dizer."""
    banco = texto(config.get('banco'))
    if not banco:
        return None
    raiz = os.path.dirname(os.path.dirname(banco))    # ...\Digifarma
    if not raiz or not os.path.isdir(raiz):
        return None
    achados = []
    for pasta, _, arquivos in os.walk(raiz):
        for nome in arquivos:
            if (nome.lower().startswith(PREFIXO_DIGIFARMA)
                    and nome.lower().endswith('.exe')):
                caminho = os.path.join(pasta, nome)
                achados.append((caminho.count(os.sep), caminho))
    if not achados:
        return None
    return sorted(achados)[0][1]


def abrir_digifarma(config):
    """Abre o Digifarma NA TELA do servidor, e espera ele aparecer.

    Mesmo problema do Anvisa.exe, mesma solução: o agente roda como SYSTEM,
    e programa aberto por SYSTEM nasce na sessão 0, invisível. Quem abre é
    uma tarefa com /IT, na sessão de quem está conectado.

    Devolve (abriu?, recado). Ninguém conectado não é defeito: é a resposta.
    """
    import subprocess, time

    aberto, quais = digifarma_aberto()
    if aberto:
        return True, 'Digifarma já estava aberto (%s).' % ', '.join(quais)

    quem = usuario_conectado()
    if not quem:
        return False, ('não há ninguém conectado no servidor, e sem sessão o '
                       'Windows não abre janela nenhuma. É a mesma razão pela '
                       'qual o inventário fica velho. O conserto é a máquina '
                       'entrar sozinha na área de trabalho: netplwiz, '
                       'desmarcar "Os usuários devem digitar um nome e uma '
                       'senha".')

    caminho = achar_digifarma(config)
    if not caminho:
        return False, ('não achei o executável do Digifarma a partir de %s. '
                       'Ele é procurado na pasta acima de Dados, que é onde '
                       'o banco mora.' % texto(config.get('banco')))

    comando = ['schtasks', '/Create', '/TN', TAREFA_DIGIFARMA, '/F',
               '/SC', 'DAILY', '/ST', '08:00', '/IT',
               '/RU', quem, '/TR', '"%s"' % caminho]
    try:
        r = subprocess.run(comando, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False, ('o Windows recusou criar a tarefa %s (%s): %s'
                           % (TAREFA_DIGIFARMA, r.returncode,
                              (r.stderr or r.stdout or '').strip()[:200]))
        r = subprocess.run(['schtasks', '/Run', '/TN', TAREFA_DIGIFARMA],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False, ('a tarefa %s não rodou (%s): %s'
                           % (TAREFA_DIGIFARMA, r.returncode,
                              (r.stderr or r.stdout or '').strip()[:200]))
    except Exception as e:
        return False, 'não consegui abrir o Digifarma: %s' % e

    # O Digifarma é pesado e demora a aparecer. Esperar aqui é o que permite
    # abrir o Anvisa.exe em seguida sem uma segunda viagem ao servidor.
    for _ in range(15):
        time.sleep(2)
        aberto, quais = digifarma_aberto()
        if aberto:
            return True, 'Digifarma aberto (%s).' % ', '.join(quais)
    return False, ('pedi para abrir o Digifarma (%s) e ele não apareceu na '
                   'lista de processos em 30 segundos.' % caminho)


def arrumar_tarefa_anvisa(config):
    """Recria a tarefa AnvisaSNGPC_Login no nome de quem usa a máquina.

    Existia só no AGENDAR_ANVISA.bat, rodado no servidor. A farmácia perdeu
    o acesso ao servidor, e sem isto o Anvisa.exe fica travado para sempre:
    a tarefa pertence ao administrador que a criou, e com /IT o Windows só
    abre janela na sessão do dono. Com outro usuário na tela, ele obedece e
    não abre nada, sem erro.

    O agente roda como SYSTEM, então tem permissão para criar tarefa. O
    usuário vem de quem está conectado agora — que é justamente quem precisa
    ver a janela."""
    import subprocess

    quem = usuario_conectado()
    if not quem:
        raise RuntimeError(
            'não há ninguém conectado no servidor agora, e é o nome dessa '
            'pessoa que a tarefa precisa ter. Peça para alguém entrar na '
            'máquina e tente de novo.')

    caminho = os.path.join(config.get('pasta_xml') or '', 'Anvisa.exe')
    if not os.path.exists(caminho):
        raise RuntimeError('não achei o Anvisa.exe em %s' % caminho)

    dono_antes = campo_da_tarefa(TAREFA_ANVISA, 'run as user', 'executar como',
                                 'usuário para execução', 'usuario para execucao')

    # /IT = só roda com usuário na sessão, que é o ponto: o programa PARA
    # esperando alguém digitar o login do site. Sem /IT ele abriria invisível
    # na sessão 0 e ficaria pendurado.
    # /SC ONCE com hora passada + /F: a tarefa existe para ser disparada à
    # mão, não para rodar sozinha num horário.
    comando = ['schtasks', '/Create', '/TN', TAREFA_ANVISA, '/F',
               '/SC', 'DAILY', '/ST', '08:30', '/IT',
               '/RU', quem, '/TR', '"%s"' % caminho]
    try:
        r = subprocess.run(comando, capture_output=True, text=True, timeout=60)
    except Exception as e:
        raise RuntimeError('não consegui criar a tarefa: %s' % e)

    if r.returncode != 0:
        detalhe = (r.stderr or r.stdout or '').strip()[:250]
        raise RuntimeError(
            'o Windows recusou criar a tarefa para "%s" (%s). Detalhe: %s'
            % (quem, r.returncode, detalhe))

    virou = ' Antes ela era de "%s".' % dono_antes if dono_antes and \
            so_usuario(dono_antes) != so_usuario(quem) else ''
    return ('Tarefa %s recriada no nome de "%s", que é quem está na máquina '
            'agora.%s Agora o botão "Abrir o Anvisa.exe" deve abrir a janela '
            'na tela de lá.' % (TAREFA_ANVISA, quem, virou))


def modo_tarefa_anvisa(config):
    """Recria a tarefa à mão, do servidor."""
    try:
        print(arrumar_tarefa_anvisa(config))
        return True
    except Exception as e:
        print('Não consegui: %s' % e)
        return False


def modo_anvisa(config):
    """Abre o Anvisa.exe à mão, do servidor."""
    try:
        print(abrir_anvisa(config))
        return True
    except Exception as e:
        print('Não consegui: %s' % e)
        return False


NOME_PENDENTE = {
    'vendas': 'VENDAS',
    'saidas': 'VENDAS',
    'entradas': 'ENTRADAS (notas de compra)',
    'perdas': 'PERDAS',
    'transferencias': 'TRANSFERÊNCIAS',
}


class ParserQueExplica(argparse.ArgumentParser):
    """Erro de argumento que diz o que fazer, em vez de despejar a ajuda.

    Todo modo novo deste agente nasce aqui e leva um tempo até chegar ao
    servidor. Nesse meio, quem digita o comando novo num agente velho
    recebia a lista inteira de opções e a linha "unrecognized arguments" no
    fim — parede de texto que não diz o principal, que é: o comando existe,
    este arquivo é que está atrasado.

    Aconteceu na primeira vez que o --ponteiro foi usado. Vai acontecer de
    novo a cada modo novo, então a explicação fica no lugar do erro."""

    def error(self, message):
        desconhecido = 'unrecognized arguments' in message or 'invalid choice' in message
        # a lista de opções continua saindo: o texto abaixo manda olhar
        # "a lista acima", e sem ela a frase não teria a que se referir
        self.print_usage(sys.stderr)
        sys.stderr.write('\n%s\n' % message)
        if desconhecido:
            pedido = ' '.join(a for a in sys.argv[1:] if a.startswith('--'))
            sys.stderr.write(
                '\nEste agente não conhece %s.\n\n'
                'Quase sempre é porque ele está atrasado: o comando existe, e\n'
                'este arquivo é de antes dele. Atualize e tente de novo:\n\n'
                '    ATUALIZAR_AGENTE.bat\n\n'
                'Se depois de atualizar continuar igual, aí sim o comando não\n'
                'existe — a lista acima mostra os que existem.\n'
                % (pedido or 'esse comando'))
        else:
            sys.stderr.write('\nUse -h para ver as opções.\n')
        raise SystemExit(2)


def analisar_ponteiro(dados):
    """Até onde o SNGPC já recebeu, deduzido do próprio banco.

    Devolve (situação, subiram, faltam, corte):

      'nada'         não há fila, ou nenhum lote dela bate com a ANVISA;
      'atrasado'     as vendas que já batem são as MAIS ANTIGAS da fila —
                     desenho de envio interrompido no meio. O corte é o
                     número a pôr no ponteiro;
      'coincidencia' elas estão espalhadas no meio da fila.

    A diferença entre as duas últimas é o que este projeto errou em 26/08.
    O alerta contava LOTES: viu três batendo e mandou a farmácia parar de
    transmitir. Só que os três eram de UMA venda só, a 46506, com oito
    vendas anteriores a ela sem bater.

    A transmissão ao SNGPC é sequencial. Se a 46506 tivesse subido, as
    oito anteriores teriam subido antes, e os lotes delas bateriam. Não
    batem — logo ela também não subiu, e os três lotes batem por outro
    motivo: divergência que a venda pendente compensa por acaso.

    Ponteiro atrasado tem cara de PREFIXO, não de mancha no meio."""
    ja = {(c[0], c[1]) for c in
          (dados.get('inventario', {}).get('lotesJaNaAnvisa') or [])}
    fila = dados.get('pendentes', {}).get('vendas') or []
    if not fila or not ja:
        return 'nada', [], [], None

    subiram, faltam = set(), set()
    for venda in fila:
        chave = (so_digitos(venda.get('ms')), texto(venda.get('lote')).upper())
        if not venda.get('id'):
            continue
        (subiram if chave in ja else faltam).add(int(numero(venda['id'])))

    # UMA VENDA TEM VÁRIOS LOTES, e o laço acima classifica por LOTE. A venda
    # com um lote que bate e outro que não cai nas duas listas — foi o que o
    # servidor imprimiu em 26/08: a 46505 aparecendo em "já bate" e em "ainda
    # precisa", na mesma tela.
    #
    # O que se transmite é a VENDA, inteira. Se um lote dela ainda precisa do
    # pendente para bater, ela não subiu — não importa quantos outros lotes
    # dela batam. Então "subiu" é quem NÃO tem nenhum lote faltando.
    #
    # É a mesma lição de 26/08 mais cedo, a um nível de distância: aquela vez
    # o alerta contava lotes achando que contava vendas; esta vez ele conta
    # vendas, mas deixava a mesma venda contar dos dois lados.
    subiram -= faltam

    subiram, faltam = sorted(subiram), sorted(faltam)
    if not subiram:
        return 'nada', subiram, faltam, None
    corte = max(subiram)
    if faltam and min(faltam) <= corte:
        return 'coincidencia', subiram, faltam, None
    return 'atrasado', subiram, faltam, corte


def fim_do_ultimo_envio(dados):
    """A data final do período mais recente já transmitido.

    Vem dos XML arquivados — cada um carrega o período que cobre —, com o
    envio corrente como reserva. É a data até a qual o SNGPC recebeu
    movimento, desde que aquele envio tenha sido aceito."""
    fins = []
    for periodo in (dados.get('periodosDeEnvio') or {}).values():
        fim = texto(periodo.get('ate'))[:10]
        if fim:
            fins.append(fim)
    fim = texto((dados.get('envio') or {}).get('movimentosAte'))[:10]
    if fim:
        fins.append(fim)
    return max(fins) if fins else ''


def corte_por_data(dados):
    """Até qual venda o SNGPC já recebeu, pela DATA — não pelo lote.

    A farmácia respondeu, em 26/08, o que o banco não sabia dizer:

        "todos os envios à ANVISA até hoje foram aprovados; o que falta é
         enviar as vendas e as entradas de hoje, que serão enviadas amanhã."

    Com isso a dedução deixa de ser indireta. Se todo envio foi aceito, toda
    venda com data DENTRO de um período já transmitido subiu — não importa se
    o lote dela bate ou não. E venda na fila com data anterior ao fim do
    último envio é sinal claro de ponteiro atrasado: ela devia ter saído da
    fila junto com o envio que a cobria.

    Isto é bem mais forte que o casamento de lote, que era o que havia antes:
    lote bate ou não bate por vários motivos, e um deles é acaso — foi
    exatamente o que confundiu o diagnóstico duas vezes. Data não tem acaso.

    O ÚLTIMO DIA DO PERÍODO NÃO VALE POR DATA. Em 10/10 o Digifarma baixou a
    foto do inventário às 07:18 e transmitiu o período 09/10 às 07:21. As
    vendas 48252 a 48307 subiram, mas não estavam na foto. A regra "data
    dentro do período" sugeriu 48307, alguém apertou, elas saíram da conta
    do Saldo sem estar na foto, e 10 divergências viraram 25. O que importa
    aqui não é se a ANVISA recebeu, é se a FOTO já tem: e isso só os lotes
    dizem. Dia anterior ao fim é dia fechado e conta pela data. O último dia
    só conta quando os lotes confirmam (analisar_ponteiro diz 'atrasado'),
    e só até onde confirmam.

    Devolve (corte, fim, quantas) — corte é None quando não há venda na fila
    dentro de período já transmitido, que é o estado saudável."""
    fim = fim_do_ultimo_envio(dados)
    if not fim:
        return None, '', 0
    dentro, no_ultimo_dia = [], []
    for venda in (dados.get('pendentes') or {}).get('vendas') or []:
        if not venda.get('id'):
            continue
        quando = texto(venda.get('data'))[:10]
        if quando and quando < fim:
            dentro.append(int(numero(venda['id'])))
        elif quando == fim:
            no_ultimo_dia.append(int(numero(venda['id'])))
    situacao, _, _, corte_lote = analisar_ponteiro(dados)
    if situacao == 'atrasado' and corte_lote is not None:
        dentro += [i for i in no_ultimo_dia if i <= corte_lote]
    if not dentro:
        return None, fim, 0
    return max(dentro), fim, len(set(dentro))


def frase_coincidencia(subiram, faltam):
    """As duas linhas que explicam por que NÃO é ponteiro atrasado.

    Mora fora do print porque o print não se testa, e esta frase já saiu
    errada no servidor: "A venda 46467, 46481, 46483, ... bate, mas 1
    venda(s) MAIS ANTIGAS que ela não batem" — doze números onde a frase
    promete um, e um "ela" sem antecedente.

    A venda que interessa é a MAIS NOVA que bate: é contra ela que se
    pergunta se há venda mais antiga sem bater. Se há, a transmissão
    sequencial não explica o casamento dela, e o lote bate por outro
    motivo."""
    if not subiram:
        return []
    mais_nova = max(subiram)
    antes = sorted(n for n in faltam if n < mais_nova)
    return [
        'A venda %d bate, mas %d venda(s) MAIS ANTIGAS que ela não batem:'
        % (mais_nova, len(antes)),
        '  %s' % (', '.join(str(n) for n in antes) or '(nenhuma)'),
    ]


def modo_ponteiro(config):
    """Descobre até qual venda o SNGPC já recebeu, em vez de perguntar.

    O agente vinha avisando que o ponteiro estava atrás e mandando a
    farmácia "confirmar com quem transmitiu". Só que a resposta está no
    próprio banco: os lotes que JÁ batem com a ANVISA sem contar o
    pendente, cruzados com a fila de vendas.

    A conta mora em analisar_ponteiro(), junto do alerta que sai na
    sincronização — os dois precisam concordar, e concordar é mais fácil
    quando é a mesma linha de código."""
    conexao = conectar_firebird(config)
    try:
        dados = montar_inventario(conexao, config)
    finally:
        fechar(conexao)

    situacao, subiram, faltam, corte = analisar_ponteiro(dados)
    ponteiro = dados.get('envio', {}).get('ULT_SAIDA_VENDA_NOTA_ID') or '?'

    print('ATÉ QUAL VENDA O SNGPC JÁ RECEBEU — %s'
          % datetime.datetime.now().strftime('%d/%m/%Y %H:%M'))
    print('=' * 78)
    print('Ponteiro deste Digifarma: %s' % ponteiro)
    print('')

    # A resposta pela DATA vem primeiro porque é a forte. O casamento de lote
    # é indireto — lote bate ou não bate por vários motivos, e um deles é
    # acaso, o que confundiu este diagnóstico duas vezes. Data não tem acaso.
    corte_data, fim, quantas = corte_por_data(dados)
    if corte_data is not None:
        print('=' * 78)
        print('PELA DATA: HÁ VENDA NA FILA QUE JÁ DEVIA TER SUBIDO.')
        print('')
        print('  Último período transmitido vai até ..... %s' % fim)
        print('  Vendas na fila com data até essa ....... %d' % quantas)
        print('  A mais nova delas ...................... %d' % corte_data)
        print('')
        print('Venda com data dentro de período já transmitido devia ter saído')
        print('da fila junto com o envio que a cobria. Se aquele envio foi')
        print('ACEITO — confira no Relatório Status de Transmissão —, o')
        print('ponteiro está atrasado e o número certo é este:')
        print('')
        print('    ATUALIZAR_AGENTE.bat /auto %d' % corte_data)
        print('')
        print('Se o envio daquele período NÃO foi aceito, não rode nada: a')
        print('ANVISA recusa o lote inteiro, essas vendas não foram')
        print('registradas lá, e elas precisam subir de novo.')
        print('')
        print('=' * 78)
        print('')
        print('Abaixo, a leitura pelo casamento de lote, que é indireta e')
        print('serve de segunda opinião.')
        print('')

    if situacao == 'nada':
        if not (dados.get('pendentes', {}).get('vendas') or []):
            print('Não há venda na fila. Nada a descobrir.')
        elif corte_data is not None:
            print('Nenhum lote da fila bate com a ANVISA sem contar o pendente,')
            print('mas a leitura pela data acima vale por si: ela não depende')
            print('de lote nenhum casar.')
        else:
            print('Nenhum lote da fila bate com a ANVISA sem contar o pendente.')
            print('')
            print('Ou seja: não há sinal de que o site tenha recebido o que está')
            print('na fila. O ponteiro está certo, e o que falta transmitir')
            print('falta mesmo.')
        return True

    print('Vendas cujo lote JÁ bate com a ANVISA:')
    print('  %s' % ', '.join(str(n) for n in subiram))
    print('')
    print('Vendas cujo lote AINDA precisa do pendente para bater:')
    print('  %s' % (', '.join(str(n) for n in faltam) or 'nenhuma'))
    print('')
    print('=' * 78)

    if situacao == 'atrasado':
        print('O PONTEIRO ESTÁ ATRASADO.')
        print('')
        print('Tudo que já bate vem ANTES de tudo que falta — desenho de envio')
        print('interrompido no meio.')
        print('')
        print('  Última venda transmitida ...... %d' % corte)
        print('  Primeira que ainda falta ...... %s'
              % (faltam[0] if faltam else '(nenhuma)'))
        print('')
        print('Para acertar, rode:')
        print('')
        print('    ATUALIZAR_AGENTE.bat /auto %d' % corte)
        print('')
        print('Confira antes no Relatório Status de Transmissão do site: o')
        print('período do último envio aceito tem que cobrir a venda %d.' % corte)
        return True

    # 'coincidencia' — e aqui há conclusão, não só ausência de resposta
    print('NÃO É PONTEIRO ATRASADO.')
    print('')
    for linha_frase in frase_coincidencia(subiram, faltam):
        print(linha_frase)
    print('')
    print('A transmissão ao SNGPC é sequencial. Se aquela tivesse subido, estas')
    print('teriam subido antes — e os lotes delas bateriam. Não batem, então')
    print('ela também não subiu.')
    print('')
    print('O que faz esse lote bater é outra coisa: uma divergência que a venda')
    print('pendente compensa por acaso. Vale olhar esses lotes no Saldo, mas')
    print('NÃO é motivo para segurar a transmissão.')
    print('')
    print('As vendas da fila podem ser transmitidas normalmente.')
    return True


def modo_pendentes(config):
    """O que exatamente vai no próximo envio ao SNGPC.

    A tela dizia "21 movimentos" e parava aí. Saber o número não ajuda a
    decidir nada: a pergunta da farmácia é *quais*, para conferir se o
    período bate com o que ela pretende transmitir e para achar o que está
    faltando quando a ANVISA acusa saldo diferente.

    Sai por tipo e por dia, porque é assim que o envio é recortado — e o
    total por dia é o que se compara com a tela do Digifarma."""
    conexao = conectar_firebird(config)
    try:
        dados = montar_inventario(conexao, config)
    finally:
        fechar(conexao)

    envio = dados.get('envio', {})
    pendentes = dados.get('pendentes', {})
    total = sum(len(v) for v in pendentes.values())

    print('MOVIMENTO AGUARDANDO TRANSMISSÃO — %s'
          % datetime.datetime.now().strftime('%d/%m/%Y %H:%M'))
    print('=' * 78)
    print('Contado pelos ponteiros da tabela SNGPC, não por data:')
    print('  última venda transmitida ... %s' % (envio.get('ULT_SAIDA_VENDA_NOTA_ID') or '?'))
    print('  última entrada transmitida . %s' % (envio.get('ULT_ENTRADA_CAB_NOTA_ID') or '?'))
    print('  último envio registrado .... %s' % br(envio.get('data')))
    print('')

    if not total:
        print('NADA PENDENTE. Tudo o que o Digifarma marcou como transmitido já subiu.')
        print('')
        print('Se a ANVISA ainda mostra saldo diferente, o problema não é falta')
        print('de transmissão — é o que já foi transmitido não ter sido aceito,')
        print('e isso se confere no Relatório Status de Transmissão do site.')
        return True

    print('%d movimento(s) no total.' % total)
    print('')

    # O RITMO DA FARMÁCIA, dito por ela: a venda do dia sobe no dia
    # seguinte. Sem isso, o movimento de hoje aparece como pendência e
    # assusta todo fim de tarde — quando é o funcionamento normal.
    #
    # O que interessa saber é o que passou do prazo. Movimento de anteontem
    # ainda aqui não é ritmo, é envio que não aconteceu, e aí a divergência
    # de saldo tem explicação.
    hoje = datetime.date.today().isoformat()
    ontem = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()

    atrasados = 0
    for linhas_tipo in pendentes.values():
        for l in linhas_tipo:
            if texto(l.get('data'))[:10] < ontem:
                atrasados += 1

    # O ponteiro parado engana o "ontem ou hoje": em 17/10 o envio das
    # vendas de 16/10 foi aceito e o Digifarma não registrou (ponteiro e
    # último envio ficaram como antes). O XML arquivado diz o que já foi.
    xml = dados.get('conferenciaXmlResumo') or {}
    ate_xml = texto(xml.get('fimNoXml'))[:10] if xml.get('temXml') else ''
    ja_no_xml = [l for l in pendentes.get('vendas') or []
                 if ate_xml and texto(l.get('data'))[:10] and texto(l.get('data'))[:10] <= ate_xml]
    if ja_no_xml:
        try:
            comeco = br((datetime.date.fromisoformat(ate_xml) + datetime.timedelta(days=1)).isoformat())
        except ValueError:
            comeco = 'o dia seguinte'
        print('*** ATENÇÃO: %d venda(s) daqui têm data até %s, e o último XML de envio'
              % (len(ja_no_xml), br(ate_xml)))
        print('(%s) já cobre esse período. Se esse envio foi aceito (confira em'
              % (os.path.basename(texto(xml.get('arquivo'))) or 'arquivado'))
        print('Aceites), o Digifarma não registrou que enviou — último envio')
        print('registrado: %s, venda %s — e pode mandar essas vendas de novo.'
              % (br(envio.get('data')), envio.get('ULT_SAIDA_VENDA_NOTA_ID') or '?'))
        print('No próximo envio o período tem de começar em %s. Se começar antes,' % comeco)
        print('não envie: peça ao suporte do Digifarma para acertar o ponteiro.')
    elif atrasados:
        print('*** %d movimento(s) de ANTES DE ONTEM ainda aqui.' % atrasados)
        print('A venda do dia sobe no dia seguinte, então isso passou do')
        print('ritmo: é envio que não aconteceu, e explica divergência de')
        print('saldo contra a ANVISA.')
    else:
        print('Nada atrasado: tudo que está aqui é de ontem ou de hoje, e a')
        print('venda do dia sobe no dia seguinte.')
    print('')

    # a chave das vendas é 'vendas' (montar_inventario); 'saidas' ficava
    # sem nada, e a lista saía só com o total
    for tipo in ('vendas', 'entradas', 'perdas', 'transferencias'):
        linhas_tipo = pendentes.get(tipo) or []
        if not linhas_tipo:
            continue
        print('-' * 78)
        print('%s — %d' % (NOME_PENDENTE.get(tipo, tipo.upper()), len(linhas_tipo)))
        print('-' * 78)

        por_dia = {}
        for l in linhas_tipo:
            por_dia.setdefault(texto(l.get('data'))[:10], []).append(l)

        for dia in sorted(por_dia):
            do_dia = por_dia[dia]
            soma = round(sum(numero(l.get('quantidade')) for l in do_dia), 3)
            if tipo == 'vendas' and ja_no_xml and dia and dia <= ate_xml:
                quando = 'JÁ NO ÚLTIMO XML'
            elif dia == hoje:
                quando = 'sobe amanhã'
            elif dia == ontem:
                quando = 'sobe hoje'
            elif dia:
                quando = 'ATRASADO'
            else:
                quando = ''
            print('')
            print('  %s — %d movimento(s), %g unidade(s)%s'
                  % (br(dia) or '(sem data)', len(do_dia), soma,
                     '  [%s]' % quando if quando else ''))
            for l in sorted(do_dia, key=lambda x: (texto(x.get('hora')),
                                                   numero(x.get('id')))):
                print('    %-6s %-5s %-38s lote %-14s %g'
                      % (texto(l.get('id')), texto(l.get('hora')),
                         texto(l.get('descricao'))[:38],
                         texto(l.get('lote')) or '(vazio)',
                         numero(l.get('quantidade'))))
        print('')

    print('=' * 78)
    print('Esta lista só lê. Quem transmite é o Digifarma.')
    return True


# Onde um retorno da ANVISA poderia estar guardado. Nome de tabela varia
# entre versões do Digifarma, então a busca é por pedaço do nome.
PISTAS_RETORNO = ('SNGPC', 'ENVIO', 'TRANSM', 'RETORNO', 'RECIBO',
                  'PROTOCOL', 'ANVISA', 'CRITICA', 'OCORRENC')
# "LOTE" fica de fora de propósito: aqui lote é o do SNGPC, mas o nome
# arrastaria LOTES e ITEM_VENDAS_LOTES, que são estoque.

# Lista de PERMISSÃO, não de exclusão. A tabela SNGPC guarda e-mail, senha e
# CPF do responsável ao lado do que interessa; uma lista do que não pode sair
# erra por omissão na primeira coluna nova, e aí a credencial vai para o
# Firebase. Aqui, coluna que não está prevista sai como "preenchido/vazio".
VALORES_PERMITIDOS = ('SITUAC', 'STATUS', 'ACEIT', 'RECUS', 'ERRO', 'CRITICA',
                      'MENSAG', 'MOTIVO', 'PROTOCOL', 'RECIBO', 'RETORNO',
                      'DATA', 'PERIODO', 'NUMERO', 'ENVIO', 'TRANSM', 'LOTE')

# E, por cima da permissão, o veto. A permissão sozinha basta hoje e não
# basta amanhã: uma coluna chamada SENHA_ENVIO casaria com "ENVIO" e a
# senha iria para o Firebase — que é exatamente o acidente que já
# aconteceu uma vez neste projeto.
#
# Vetado junto o que é do PACIENTE. Uma tabela chamada SNGPC_PACIENTES casa
# com a pista "SNGPC", e uma coluna DATA_NASCIMENTO casaria com "DATA" e
# iria inteira para o Firebase. Nome de receita não sai daqui.
SEGREDOS = ('SENHA', 'EMAIL', 'CPF', 'CNPJ', 'TOKEN', 'CHAVE', 'LOGIN',
            'USUARIO', 'PASS',
            'PACIENT', 'COMPRADOR', 'PRESCRITOR', 'NASC', 'ENDERECO',
            'TELEFONE', 'CELULAR', 'RECEITUARIO', 'CONSELHO')


def pode_imprimir(coluna):
    return (any(p in coluna for p in VALORES_PERMITIDOS)
            and not any(s in coluna for s in SEGREDOS))


def arquivos_xml(pasta, profundidade=3):
    """Os XML da pasta do SNGPC e das subpastas (enviados\\ incluída)."""
    achados = []
    base = os.path.abspath(pasta)
    for raiz, dirs, nomes in os.walk(base):
        if raiz[len(base):].count(os.sep) >= profundidade:
            dirs[:] = []
        for nome in nomes:
            if nome.lower().endswith('.xml'):
                achados.append(os.path.join(raiz, nome))
    return sorted(achados)


def lote_parecido(a, b):
    """Mesmo lote escrito de outro jeito: espaço, traço, letra a mais no fim."""
    a = re.sub(r'[^0-9A-Z]', '', texto(a).upper())
    b = re.sub(r'[^0-9A-Z]', '', texto(b).upper())
    return bool(a and b and a != b and (a.startswith(b) or b.startswith(a)))


def modo_buscar_xml(config, alvo='', so_lote=False):
    """Procura M.S. e lote nos XML de transmissão que existem no servidor.

    Responde "essa entrada subiu? com que M.S.? com que lote?" - a pergunta
    que sobra de cada divergência do Saldo. Sem alvo, procura os lotes que
    estão com divergência agora. Imprime só tipo, período, M.S., lote,
    descrição e quantidade: nada de paciente, prescritor ou receita.

    O limite vem dito: só existem os XML que o agente arquivou e o da última
    transmissão, porque o Digifarma sobrescreve o SNGPC.XML a cada envio.
    Não aparecer aqui não prova que não subiu."""
    import mapa_xml
    pasta = config['pasta_xml']
    if not os.path.isdir(pasta):
        print('Pasta do XML não encontrada: %s' % pasta)
        return False

    procurados = []
    alvo = texto(alvo).strip()
    if alvo:
        digitos = so_digitos(alvo)
        # so_lote: quem chama já sabe que é lote (a investigação do Saldo),
        # e lote só de dígitos não pode virar M.S. pela cara
        if not so_lote and len(digitos) >= 9 and not re.search(r'[A-Za-z]', alvo):
            procurados.append({'ms': digitos, 'lote': '', 'descricao': ''})
        else:
            procurados.append({'ms': '', 'lote': alvo.upper(), 'descricao': ''})
    else:
        db = conectar_firebase(config)
        itens = db.reference('farmacia/inventario/itens').get() or []
        if isinstance(itens, dict):
            itens = list(itens.values())
        for i in itens:
            if i and numero(i.get('diferenca')) != 0 and (i.get('ms') or i.get('lote')):
                procurados.append({'ms': so_digitos(i.get('ms')),
                                   'lote': texto(i.get('lote')).upper(),
                                   'descricao': texto(i.get('descricao'))})
        if not procurados:
            print('Nenhum lote com divergência no Saldo agora. Para procurar um')
            print('lote ou M.S. específico, informe-o no app.')
            return True

    lidos, ilegiveis, datas = [], 0, []
    for caminho in arquivos_xml(pasta):
        try:
            dados = mapa_xml.ler(caminho)
        except Exception:
            ilegiveis += 1
            continue
        cab = dados.get('cabecalho') or {}
        de = texto(cab.get('dataInicio'))[:10] or (dados.get('datas') or [''])[0]
        ate = texto(cab.get('dataFim'))[:10] or (dados.get('datas') or [''])[-1]
        datas += [d for d in (de, ate) if d]
        lidos.append((os.path.relpath(caminho, pasta), de, ate, dados.get('movimentos') or {}))

    cobertos = [(de, ate) for _, de, ate, _ in lidos if de and ate]
    fichas = {}
    lotes_buscados = [p['lote'] for p in procurados if p['lote']]
    if lotes_buscados and alvo:
        try:
            conexao = conectar_firebird(config)
            try:
                for lote in lotes_buscados:
                    fichas[lote] = ficha_do_lote(conexao, lote)
            finally:
                fechar(conexao)
        except (Exception, SystemExit) as e:
            registrar('Ficha do lote: não abri o banco (%s).' % type(e).__name__)

    print('BUSCA NOS XML DE TRANSMISSÃO')
    print('=' * 78)
    print('Pasta: %s' % pasta)
    print('XML lidos: %d%s' % (len(lidos), (' (%d ilegível(is))' % ilegiveis) if ilegiveis else ''))
    if datas:
        print('Períodos cobertos: de %s a %s' % (br(min(datas)), br(max(datas))))
    print('Só existem os XML arquivados pelo agente e o da última transmissão:')
    print('o Digifarma sobrescreve o SNGPC.XML a cada envio. Não aparecer aqui')
    print('não prova que não subiu.')

    for p in procurados:
        print()
        rotulo = ' '.join(x for x in (
            p['descricao'], p['ms'] and 'M.S. %s' % p['ms'], p['lote'] and 'lote %s' % p['lote']) if x)
        print('-' * 78)
        print(rotulo)
        print('-' * 78)
        exatos, outros, conta = [], [], []
        ficha = fichas.get(p['lote']) if p['lote'] else None
        for arquivo, de, ate, movimentos in lidos:
            for tipo, balde in movimentos.items():
                for (ms, lote), reg in balde.items():
                    mesmo_ms = not p['ms'] or ms == p['ms']
                    mesmo_lote = not p['lote'] or lote == p['lote']
                    linha = '  %s a %s  %-13s qtd %-6g M.S. %s  lote %s  (%s)' % (
                        br(de), br(ate), tipo, numero(reg.get('quantidade')), ms, lote, arquivo)
                    if mesmo_ms and mesmo_lote:
                        exatos.append(linha)
                        conta.append((de, ate, tipo, ms, numero(reg.get('quantidade'))))
                    elif p['ms'] and p['lote'] and mesmo_lote:
                        outros.append(linha + '  <- mesmo lote, OUTRO M.S.')
                    elif p['ms'] and p['lote'] and mesmo_ms and lote_parecido(lote, p['lote']):
                        outros.append(linha + '  <- mesmo M.S., lote escrito diferente')
        for l in exatos:
            print(l)
        if not exatos:
            print('  não aparece em nenhum dos %d XML lidos' % len(lidos))
        for l in outros:
            print(l)
        if p['lote'] and conta:
            imprimir_conta_do_lote(conta, cobertos)
        if p['lote'] and ficha is not None:
            imprimir_ficha_do_lote(ficha, conta, cobertos)
    return True


# A ficha do lote no Digifarma: as MESMAS consultas do que vai ao SNGPC
# (mesmos filtros de controlado, CFOP, venda paga, item não cancelado), com o
# corte por ponteiro trocado por "desde sempre" e o lote no WHERE.
COLUNA_LOTE_NA_CONSULTA = {'vendas': 'IVL.NUM_LOTE', 'entradas': 'L.NUM_LOTE',
                           'perdas': 'PP.LOTE', 'transferencias': 'IL.NUM_LOTE'}
DATA_NA_CONSULTA = {'vendas': 'DATA', 'entradas': 'DATA_RECEBIMENTO',
                    'perdas': 'DATA', 'transferencias': 'DATA_EMISSAO'}
DOC_NA_CONSULTA = {'vendas': 'VENDA_NOTA_ID', 'entradas': 'CAB_NOTA_ID',
                   'perdas': 'PERDA_ID', 'transferencias': 'CAB_NOTA_ID'}
PONTEIRO_DO_TIPO = {'vendas': 'ULT_SAIDA_VENDA_NOTA_ID', 'entradas': 'ULT_ENTRADA_CAB_NOTA_ID',
                    'perdas': 'ULT_SAIDA_PERDA_ID', 'transferencias': 'ULT_SAIDA_TRANSFERENCIA_ID'}
TIPO_DA_FICHA = {'vendas': 'venda', 'entradas': 'entrada', 'perdas': 'perda',
                 'transferencias': 'transferencia'}


def ficha_do_lote(conexao, lote):
    """[{data, tipo, qtd, doc, nota, ms, transmitido}] do lote no Digifarma,
    do mais antigo ao mais novo. Nada de paciente, prescritor ou receita."""
    lote = texto(lote).strip().upper()
    try:
        ponteiros = (consultar(conexao, CONSULTAS['ponteiros']) or [{}])[0]
    except Exception:
        ponteiros = {}
    linhas = []
    for tipo, (base, antes, depois) in DESDE_A_FOTO.items():
        sql = CONSULTAS[base]
        if antes not in sql:
            registrar('Ficha do lote: o WHERE de %s mudou de forma.' % tipo)
            continue
        sql = sql.replace(antes, '%s AND UPPER(TRIM(%s)) = ?' % (
            depois, COLUNA_LOTE_NA_CONSULTA[tipo]))
        try:
            achados = consultar(conexao, sql, ('2000-01-01', lote))
        except Exception as e:
            registrar('Ficha do lote: falha ao ler %s: %s' % (tipo, type(e).__name__))
            continue
        ptr = int(numero(ponteiros.get(PONTEIRO_DO_TIPO[tipo])))
        for l in achados:
            doc = int(numero(l.get(DOC_NA_CONSULTA[tipo])))
            linhas.append({
                'data': texto(l.get(DATA_NA_CONSULTA[tipo]))[:10],
                'tipo': TIPO_DA_FICHA[tipo],
                'qtd': numero(l.get('QUANTIDADE')),
                'doc': doc,
                'nota': texto(l.get('NOTA_FISCAL')).strip(),
                'ms': so_digitos(l.get('REGISTRO_MS')),
                'transmitido': bool(ptr) and doc <= ptr,
            })
    linhas.sort(key=lambda x: (x['data'], 0 if x['tipo'] == 'entrada' else 1, x['doc']))
    return linhas


def imprimir_ficha_do_lote(ficha, conta_xml, cobertos):
    """A ficha do Digifarma e, por dia, a diferença para os XML lidos."""
    print()
    print('  FICHA DO LOTE NO DIGIFARMA (tudo que entra no SNGPC, desde o início)')
    if not ficha:
        print('  nenhum movimento deste lote no banco do Digifarma.')
        return
    print('  %-10s %-13s %7s %8s  %-22s %s' % ('data', 'movimento', 'qtd', 'saldo', 'documento', 'passou do ponteiro?'))
    saldo = 0
    for m in ficha:
        saldo += m['qtd'] if m['tipo'] == 'entrada' else -m['qtd']
        doc = ('NF %s (nota %d)' % (m['nota'], m['doc'])) if m['nota'] else ('nº %d' % m['doc'])
        print('  %-10s %-13s %7g %8g  %-22s %s' % (
            br(m['data']), m['tipo'], m['qtd'], saldo, doc[:22], 'sim' if m['transmitido'] else 'NÃO'))
    print('  saldo pelo Digifarma: %g' % saldo)
    outros_ms = sorted({m['ms'] for m in ficha if m['ms']})
    if len(outros_ms) > 1:
        print('  ATENÇÃO: o mesmo lote aparece com %d M.S. diferentes: %s' % (len(outros_ms), ', '.join(outros_ms)))

    # por período de XML: o que o Digifarma tem contra o que o XML levou
    def somar(itens):
        e = sum(q for t, q in itens if t == 'entrada')
        return e, sum(q for t, q in itens if t != 'entrada')
    xml_por_periodo, vistos = {}, set()
    for de, ate, tipo, ms, qtd in conta_xml or []:
        if (de, ate, tipo, ms, qtd) in vistos:
            continue
        vistos.add((de, ate, tipo, ms, qtd))
        xml_por_periodo.setdefault((de, ate), []).append((tipo, qtd))
    periodos = sorted(set(cobertos))
    print()
    print('  DIGIFARMA x XML, POR PERÍODO DE ENVIO (entrada/saída)')
    diferencas = 0
    for de, ate in periodos:
        d = somar([(m['tipo'], m['qtd']) for m in ficha if de <= m['data'] <= ate])
        x = somar(xml_por_periodo.get((de, ate), []))
        if d == x:
            continue
        diferencas += 1
        print('  %-25s Digifarma %g/%g  XML %g/%g  <- DIFERENTE' % (
            '%s a %s' % (br(de), br(ate)), d[0], d[1], x[0], x[1]))
    fora = [m for m in ficha if not any(de <= m['data'] <= ate for de, ate in periodos)]
    if not diferencas:
        print('  nos períodos que têm XML guardado, o Digifarma e o XML batem.')
    if fora:
        e, s_ = somar([(m['tipo'], m['qtd']) for m in fora])
        print('  %d movimento(s) em dias sem XML guardado (entrada %g, saída %g): não dá'
              % (len(fora), e, s_))
        print('  para comparar daqui — confira esses no Relatório do site da ANVISA.')


def conta_do_lote(movimentos, periodos=None):
    """Saldo do lote período a período, como a ANVISA soma: entrada entra,
    venda/perda/transferência sai. O mesmo período em dois XML (o arquivado e
    o SNGPC.XML do último envio, ou um reenvio) conta uma vez só. Período
    que cabe dentro de outro maior também sai: é envio que não validou e o
    Digifarma refez esticando o fim (30/10 a 02/11, depois 30/10 a 03/11...),
    e o maior já leva o movimento do menor. `periodos` são todos os períodos
    dos XML lidos, mesmo os em que o lote não se mexeu. Devolve
    ([(de, ate, entra, sai, saldo)], quantos repetidos saíram)."""
    todos = set(periodos or ()) | {(de, ate) for de, ate, _, _, _ in movimentos}
    cobertos = {(de, ate) for de, ate in todos
                if any(d2 <= de and ate <= a2 and (d2, a2) != (de, ate)
                       for d2, a2 in todos)}
    vistos, unicos = set(), []
    for de, ate, tipo, ms, qtd in movimentos:
        chave = (de, ate, tipo, ms, qtd)
        if chave in vistos or (de, ate) in cobertos:
            continue
        vistos.add(chave)
        unicos.append((de, ate, tipo, qtd))
    por_periodo = {}
    for de, ate, tipo, qtd in unicos:
        entra, sai = por_periodo.get((de, ate), (0, 0))
        if tipo == 'entrada':
            entra += qtd
        else:
            sai += qtd
        por_periodo[(de, ate)] = (entra, sai)
    linhas, saldo = [], 0
    for (de, ate) in sorted(por_periodo):
        entra, sai = por_periodo[(de, ate)]
        saldo += entra - sai
        linhas.append((de, ate, entra, sai, saldo))
    return linhas, len(movimentos) - len(unicos)


def imprimir_conta_do_lote(movimentos, periodos=None):
    linhas, repetidos = conta_do_lote(movimentos, periodos)
    print()
    print('  CONTA DO LOTE PELOS XML (como a ANVISA soma: entrada entra, o resto sai)')
    print('  começa em 0 no primeiro XML lido: estoque de antes dele, do inventário,')
    print('  não entra. Período repetido em dois XML conta uma vez, e período que')
    print('  cabe dentro de um reenvio maior fica só no maior.%s' % (
        ' (%d repetido(s) tirado(s))' % repetidos if repetidos else ''))
    print('  %-25s %8s %8s %8s' % ('período', 'entrada', 'saída', 'saldo'))
    avisado = False
    for de, ate, entra, sai, saldo in linhas:
        marca = ''
        if saldo < 0 and not avisado:
            marca = '  <- NEGATIVO aqui pelos XML lidos (se a entrada for anterior ao 1º XML, não é erro)'
            avisado = True
        print('  %-25s %8g %8g %8g%s' % ('%s a %s' % (br(de), br(ate)), entra, sai, saldo, marca))
    if linhas:
        final = linhas[-1][4]
        print('  saldo pelos XML no fim: %g' % final)


def modo_retorno_anvisa(config):
    """Procura ONDE o Digifarma guarda o aceite/recusa que puxa do site.

    O Digifarma busca sozinho o resultado da transmissão e, quando dá erro,
    mostra onde foi. O app não mostra porque não sabe em que tabela isso
    cai — e não dá para escrever o leitor de uma tabela que não se pode
    olhar. A farmácia perdeu o acesso à máquina; este botão é o jeito de
    enxergar o banco de longe.

    Que já existe uma ponta: o INVENTARIO_ACEITO da tabela SNGPC guarda o
    retorno do INVENTÁRIO. Se o da movimentação também for guardado, está
    perto dele."""
    conexao = conectar_firebird(config)
    try:
        mapa = campos_por_tabela(conexao)
        candidatas = sorted(t for t in mapa
                            if any(p in t for p in PISTAS_RETORNO))

        print('ONDE O DIGIFARMA PODE GUARDAR O RETORNO DA ANVISA')
        print('=' * 78)
        print('Nenhuma credencial é impressa: só sai o valor de coluna que')
        print('fala de transmissão, e o resto vira "preenchido/vazio".')
        print('')

        if not candidatas:
            print('Nenhuma tabela com nome parecido. O retorno pode estar em')
            print('arquivo, e não no banco — veja a lista de arquivos abaixo.')

        for tabela in candidatas:
            campos = sorted(mapa[tabela])
            try:
                linhas = consultar(conexao, 'SELECT COUNT(*) AS N FROM %s' % tabela)
                quantas = int(numero(linhas[0].get('N'))) if linhas else 0
            except Exception as e:
                print('%s — não consegui contar: %s' % (tabela, e))
                continue

            print('%s — %d linha(s), %d coluna(s)' % (tabela, quantas, len(campos)))
            print('  ' + ', '.join(campos))

            if not quantas:
                print('')
                continue

            # uma linha qualquer, só para ver o FORMATO do que a coluna
            # guarda. Sem saber a chave da tabela não dá para pedir a mais
            # recente, e dizer que este é o último envio seria inventar.
            try:
                amostra = consultar(conexao, 'SELECT FIRST 1 %s FROM %s'
                                    % (', '.join(campos), tabela))
            except Exception as e:
                print('  (não consegui ler uma linha: %s)' % e)
                print('')
                continue

            linha = amostra[0] if amostra else {}
            for c in campos:
                if pode_imprimir(c):
                    print('    %-30s %s' % (c, texto(linha.get(c))[:60]))
                else:
                    print('    %-30s %s' % (
                        c, 'preenchido' if preenchido(linha.get(c)) else 'vazio'))
            print('')
    finally:
        fechar(conexao)

    pasta = config.get('pasta_xml') or ''
    print('ARQUIVOS DE RETORNO NA PASTA DO XML')
    print('=' * 78)
    if not pasta or not os.path.isdir(pasta):
        print('pasta_xml não configurada ou inexistente: %s' % (pasta or '(vazio)'))
        return True

    achados = []
    for raiz, _, arquivos in os.walk(pasta):
        for nome in arquivos:
            alto = nome.upper()
            if any(p in alto for p in ('RET', 'RECIBO', 'PROTOCOL', 'RESP', 'ERRO')):
                caminho = os.path.join(raiz, nome)
                try:
                    quando = datetime.datetime.fromtimestamp(os.path.getmtime(caminho))
                    achados.append((quando, os.path.getsize(caminho), caminho))
                except OSError:
                    continue

    if not achados:
        print('Nenhum arquivo com cara de retorno em %s.' % pasta)
        return True

    for quando, tamanho, caminho in sorted(achados, reverse=True)[:40]:
        print('  %s  %8d B  %s' % (quando.strftime('%d/%m/%Y %H:%M'), tamanho, caminho))
    print('')

    # O conteúdo dos últimos, mascarado (CPF, e-mail, linha de senha). Sem
    # ver o texto não dá para ensinar o agente a ler aceite e recusa.
    print('CONTEÚDO DOS ÚLTIMOS ARQUIVOS DE RETORNO')
    print('=' * 78)
    retornos = retornos_em_arquivo(config, limite=5)
    if not retornos:
        print('Nenhum arquivo retorno*.txt/.xml/.json na pasta.')
    for r in retornos:
        print('--- %s (%s, %s)' % (r['arquivo'], r['pasta'], r['em'].replace('T', ' ')))
        print(r['texto'] + ('\n(... cortado)' if r['cortado'] else ''))
        print('')
    print('Com esta saída na mão dá para escrever o leitor: o app passa a')
    print('mostrar aceito/recusado e o erro, sem ninguém abrir o Digifarma.')
    return True


def modo_login_sngpc(config):
    """Diz se o Digifarma já tem as credenciais do site do SNGPC guardadas.

    A farmácia perguntou se o login no site não podia ser feito pelo
    programa. A resposta útil não é automatizar o site por fora — é
    descobrir se o próprio Digifarma já sabe entrar e só não está usando.
    A tabela SNGPC tem colunas de e-mail e senha; se estiverem vazias, é
    por isso que o Anvisa.exe para esperando alguém digitar.

    NUNCA imprime o valor. Diz preenchido ou vazio, que é o que decide o
    próximo passo — e é a mesma lição do dia em que o diagnóstico publicou
    EMAIL e SENHA no Firebase sem ninguém notar."""
    conexao = conectar_firebird(config)
    try:
        campos = colunas_da_tabela(conexao, 'SNGPC')
        interesse = [c for c in campos
                     if any(p in c for p in ('EMAIL', 'SENHA', 'USUARIO', 'LOGIN',
                                             'CPF_RESPONSAVEL'))]
        if not interesse:
            print('A tabela SNGPC não tem coluna de e-mail nem de senha nesta')
            print('instalação. Então o Digifarma não guarda o login do site.')
            return True

        linhas = consultar(conexao, 'SELECT FIRST 1 %s FROM SNGPC'
                           % ', '.join(interesse))
        linha = linhas[0] if linhas else {}

        print('LOGIN DO SITE DO SNGPC, guardado no Digifarma')
        print('=' * 78)
        print('Nenhum valor é impresso — só se está preenchido.')
        print('')
        vazios = []
        for c in interesse:
            cheio = preenchido(linha.get(c))
            print('  %-28s %s' % (c, 'preenchido' if cheio else 'VAZIO'))
            if not cheio:
                vazios.append(c)
        print('')

        if vazios:
            print('Há campo em branco. É a explicação mais simples para o')
            print('Anvisa.exe parar no login: ele não tem o que digitar.')
            print('')
            print('Preencha na configuração do SNGPC dentro do Digifarma — não')
            print('por aqui. O agente não escreve credencial em lugar nenhum, e')
            print('digitar direto na tabela pularia a validação dele.')
            print('')
            print('Depois disso, rode o Anvisa.exe e veja se ele passa sozinho.')
        else:
            print('Está tudo preenchido. Então o Anvisa.exe tem as credenciais')
            print('e mesmo assim para — o que aponta para o site exigir algo que')
            print('não se automatiza, como um código de imagem, ou para o')
            print('programa do Digifarma não usar o que está guardado.')
            print('')
            print('Nesse caso o login continua sendo de uma pessoa. Vale abrir')
            print('chamado no Digifarma perguntando por que o Anvisa.exe não usa')
            print('as credenciais que a própria tabela dele guarda.')
        print('')
        PASTA_XML_ATUAL[0] = config.get('pasta_xml') or PASTA_XML_ATUAL[0]
        try:
            testar_api_sngpc(conexao)
        except Exception as e:
            # o teste da API é acréscimo: falhar nele não pode levar o
            # relatório de cima junto, nem mostrar mensagem que cite segredo
            print('O teste da API parou num erro (%s).' % type(e).__name__)
        print('')
        try:
            cache = ler_cache_api()
            procurar_hash_nos_arquivos(
                PASTA_XML_ATUAL[0],
                list(cache.get('envios') or {}) + list(cache.get('_informados') or [])
                + [cache.get('_doDigifarma') or ''])
        except Exception as e:
            print('A procura do hash nos arquivos parou num erro (%s).' % type(e).__name__)
        print('')
        try:
            sessao_do_site()
        except Exception as e:
            print('A leitura da sessão do site parou num erro (%s).' % type(e).__name__)
        return True
    finally:
        fechar(conexao)


# ------------------------------------------------------------
# API oficial do SNGPC — etapa 1 da docs/specs/2026-10-16-aceite-pela-api-sngpc.md
# ------------------------------------------------------------
# O Digifarma já transmite por ela (ENVIO_API=S) com o login que guarda na
# tabela SNGPC. Aqui o agente só CONSULTA, com o mesmo login, lido na hora e
# usado em memória: senha, token, e-mail e hash nunca vão para a tela, o log
# ou o Firebase. Os endereços vêm do que outros sistemas publicaram (fórum do
# ACBr, 2025/2026) — a documentação da ANVISA fica atrás do gov.br — e é por
# isso que esta etapa é um relatório: confirmar antes de automatizar.
API_SNGPC_PADRAO = 'https://sngpc-api.anvisa.gov.br'
# Só estes hosts recebem o login. Lista exata, e não "*.anvisa.gov.br": um
# subdomínio abandonado ou tomado receberia a senha da farmácia.
API_SNGPC_HOSTS = {'sngpc-api.anvisa.gov.br'}
# Campos da resposta que podem ir para a tela, pelo pedaço do nome. Texto
# livre (mensagem de validação) pode citar paciente ou prescritor: dele só
# se diz que existe.
API_CAMPOS_PUBLICOS = ('data', 'situacao', 'status', 'protocolo', 'codigo',
                       'aceit', 'valid', 'recebid', 'periodo', 'tipo')
API_INTERVALO_MINUTOS = 10
ARQUIVO_TESTE_API = os.path.join(PASTA, 'api_sngpc_ultimo_teste.txt')
API_SNGPC_TOKEN = '/v1/Authentication/GetToken'
API_SNGPC_CONSULTA = '/v1/FileXml/ConsultaDadosArquivoXml/{email}/{cnpj}/{hash}'


def base_da_api(link):
    """O endereço da API: o LINK_API do Digifarma se for https num domínio da
    ANVISA, senão o padrão. A senha só sai para *.anvisa.gov.br — um LINK_API
    trocado não pode levá-la para outro lugar."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(texto(link).strip())
        host = (u.hostname or '').lower()
    except ValueError:
        return API_SNGPC_PADRAO
    if u.scheme == 'https' and host in API_SNGPC_HOSTS:
        return 'https://' + host
    return API_SNGPC_PADRAO


def chamar_api(metodo, url, corpo=None, token=None, timeout=30):
    """Uma chamada HTTP à API. Devolve (status, conteúdo); status None quando
    nem chegou a responder (rede, tempo esgotado, certificado)."""
    import urllib.error
    import urllib.request
    dados = json.dumps(corpo).encode('utf-8') if corpo is not None else None
    cabecalho = {'Accept': 'application/json', 'User-Agent': 'agente-sngpc'}
    if dados is not None:
        cabecalho['Content-Type'] = 'application/json'
    if token:
        cabecalho['Authorization'] = 'Bearer ' + token
    pedido = urllib.request.Request(url, data=dados, headers=cabecalho, method=metodo)

    class SemRedirecionar(urllib.request.HTTPRedirectHandler):
        # redirect levaria o Authorization (e o e-mail e o hash do caminho)
        # para onde a resposta mandasse: 3xx volta como erro, e pronto
        def redirect_request(self, *args, **kwargs):
            return None
    abrir = urllib.request.build_opener(SemRedirecionar())
    try:
        with abrir.open(pedido, timeout=timeout) as resposta:
            return resposta.status, resposta.read(1000000).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(100000).decode('utf-8', 'replace')
        except Exception:
            return e.code, ''
    except Exception as e:
        return None, '%s: %s' % (type(e).__name__, e)


def ler_json(conteudo):
    try:
        return json.loads(conteudo)
    except (TypeError, ValueError):
        return None


def token_da_resposta(conteudo):
    """O token vem como string JSON ("eyJ...") ou num objeto; aceita os dois."""
    dados = ler_json(conteudo)
    if isinstance(dados, str):
        return dados.strip() or None
    if isinstance(dados, dict):
        for chave in ('token', 'accessToken', 'access_token', 'jwt', 'Token'):
            if texto(dados.get(chave)).strip():
                return texto(dados.get(chave)).strip()
    return None


def limpar_da_api(valor, segredos=()):
    """Texto da API pronto para a tela: sem os segredos usados na chamada, sem
    e-mail, CPF, CNPJ ou outra sequência longa de dígitos (a mensagem de
    validação pode citar paciente ou prescritor), e curto."""
    from urllib.parse import quote
    t = texto(valor)
    for segredo in segredos:
        if segredo and len(segredo) >= 4:
            t = t.replace(segredo, '•••').replace(quote(segredo, safe=''), '•••')
    t = re.sub(r'[\w.+-]+@[\w-]+(\.[\w-]+)+', '[e-mail]', t)
    t = re.sub(r'\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}', '[CNPJ]', t)
    t = re.sub(r'\d{3}\.?\d{3}\.?\d{3}-?\d{2}', '[CPF]', t)
    t = re.sub(r'\d{11,}', '[número]', t)
    t = re.sub(r'[A-Za-z0-9+/=_-]{20,}', '[código]', t)   # hash, token, base64
    t = ' '.join(t.split())
    return t[:300] + ('…' if len(t) > 300 else '')


def credenciais_sngpc(conexao):
    """E-mail, senha, LINK_API, CNPJ e os HASH da tabela SNGPC do Digifarma.
    Devolve (valores, nomes das colunas de hash). Não imprime nada."""
    campos = colunas_da_tabela(conexao, 'SNGPC')
    def exata(*nomes):
        # nome exato, na ordem de preferência: por pedaço do nome, um
        # ULTIMO_LOGIN ou EMAIL_SMTP iria para a ANVISA como credencial
        for nome in nomes:
            if nome in campos:
                return nome
        return None
    colunas = {
        'email': exata('EMAIL', 'EMAIL_SNGPC', 'USUARIO_SNGPC', 'LOGIN_SNGPC'),
        'senha': exata('SENHA', 'SENHA_SNGPC'),
        'link': exata('LINK_API'),
        'cnpj': exata('CNPJ', 'CNPJ_EMPRESA'),
    }
    hashes = [c for c in campos if 'HASH' in c]
    pedir = [c for c in list(colunas.values()) + hashes if c]
    if not pedir:
        return {}, []
    linhas = consultar(conexao, 'SELECT FIRST 1 %s FROM SNGPC' % ', '.join(pedir))
    linha = linhas[0] if linhas else {}
    valores = {k: texto(linha.get(c)).strip() if c else '' for k, c in colunas.items()}
    valores['hashes'] = [(c, texto(linha.get(c)).strip()) for c in hashes]
    if not valores['cnpj']:
        # na instalação da farmácia o CNPJ não está na SNGPC: fica na CONFIG,
        # de onde a consulta dos ponteiros já o lê (foi o "CNPJ: VAZIO" de 16/10)
        try:
            ponteiros = consultar(conexao, CONSULTAS['ponteiros'])
            valores['cnpj'] = texto((ponteiros[0] if ponteiros else {}).get('CNPJ')).strip()
            colunas['cnpj'] = 'CONFIG.CNPJ' if valores['cnpj'] else colunas['cnpj']
        except Exception:
            pass
    valores['colunas'] = colunas
    return valores, hashes


def campo_da_api(chave, valor, segredos):
    """Uma linha do que a API respondeu. Só valor simples de campo da lista
    API_CAMPOS_PUBLICOS vai como está (limpo); o resto vira descrição."""
    nome = chave if re.fullmatch(r'[A-Za-z0-9_]{1,40}', texto(chave)) else '[campo]'
    baixo = nome.lower()
    if any(p in baixo for p in ('hash', 'email', 'senha', 'cnpj', 'cpf', 'token')):
        return '%-28s %s' % (nome, 'preenchido' if texto(valor).strip() else 'vazio')
    if isinstance(valor, (dict, list)):
        return '%-28s %s com %d item(ns), não publicado' % (
            nome, 'objeto' if isinstance(valor, dict) else 'lista', len(valor))
    texto_livre = any(p in baixo for p in ('mensagem', 'msg', 'texto', 'descri', 'observ',
                                             'erro', 'motivo', 'detalhe', 'nome'))
    if isinstance(valor, (bool, int, float)) or valor is None or (
            not texto_livre and any(p in baixo for p in API_CAMPOS_PUBLICOS)):
        return '%-28s %s' % (nome, limpar_da_api(valor, segredos))
    return '%-28s texto com %d caractere(s), não publicado (pode citar paciente)' % (
        nome, len(texto(valor)))


# Palavras que dizem do que um texto fala sem publicar o texto: a resposta que
# não é objeto pode ser uma mensagem solta, e mensagem pode citar paciente.
PALAVRAS_DA_RESPOSTA = ('aceit', 'valid', 'recebid', 'process', 'erro', 'invalid',
                        'não encontrad', 'nao encontrad', 'not found', 'inexistente',
                        'pendente', 'rejeit', 'recusad', 'hash', 'arquivo', 'token',
                        'autoriz', 'expirad')


def imprimir_campos_da_api(reg, segredos, recuo='  ', fundo=0):
    """Os campos da resposta, e os de dentro de objetos (como "result"),
    pela mesma regra do campo_da_api: valor só de campo público."""
    for chave in sorted(reg, key=texto):
        valor = reg[chave]
        print(recuo + campo_da_api(chave, valor, segredos))
        if isinstance(valor, list) and valor and isinstance(valor[0], dict):
            valor = valor[0]
        if isinstance(valor, dict) and fundo < 2:
            imprimir_campos_da_api(valor, segredos, recuo + '  ', fundo + 1)


def forma_da_resposta(conteudo):
    """O que a API devolveu, em registros (dicionários) e uma descrição.

    Em 16/10 a consulta voltou HTTP 200 com 303 caracteres que não eram
    objeto JSON — e o relatório só dizia isso. API .NET costuma devolver o
    objeto serializado DENTRO de uma string JSON ("{\\"hash\\":...}"), ou
    XML. Aqui se tenta cada forma; o que não for objeto vira descrição com
    as palavras-chave que aparecem, nunca o texto."""
    dados = ler_json(conteudo)
    camadas = 0
    while isinstance(dados, str) and camadas < 2:
        interno = ler_json(dados)
        if interno is None:
            break
        dados, camadas = interno, camadas + 1
    dentro = ' (dentro de texto JSON)' if camadas else ''
    if isinstance(dados, dict):
        return [dados], 'objeto JSON' + dentro
    if isinstance(dados, list):
        objetos = [d for d in dados if isinstance(d, dict)]
        return objetos, 'lista JSON com %d item(ns), %d objeto(s)%s' % (len(dados), len(objetos), dentro)
    bruto = dados if isinstance(dados, str) else texto(conteudo)
    if bruto.lstrip().startswith('<'):
        import xml.etree.ElementTree as ET
        try:
            raiz = ET.fromstring(bruto.strip())
        except ET.ParseError:
            return None, 'começa com "<" mas não é XML válido (%d caractere(s)); HTML?' % len(bruto)
        campos = {}
        for el in raiz.iter():
            if len(el) == 0:
                campos[el.tag.split('}')[-1]] = (el.text or '').strip()
        return [campos], 'XML (raiz %s)%s' % (raiz.tag.split('}')[-1][:40], dentro)
    baixo = bruto.lower()
    achadas = [p for p in PALAVRAS_DA_RESPOSTA if p in baixo]
    tipo = 'texto JSON' if isinstance(dados, str) else ('número/booleano JSON' if dados is not None else 'texto')
    return None, '%s com %d caractere(s), não publicado; palavras: %s' % (
        tipo, len(bruto), ', '.join(achadas) or 'nenhuma da lista')


def teste_api_recente(agora=None):
    """Minutos desde o último teste, se foi há menos que o intervalo. Cada
    teste é um login de verdade na ANVISA: com senha errada, clique repetido
    pode travar a conta da farmácia."""
    agora = agora or datetime.datetime.now()
    try:
        with open(ARQUIVO_TESTE_API, encoding='utf-8') as f:
            antes = datetime.datetime.fromisoformat(f.read().strip())
    except (OSError, ValueError):
        return None
    passados = (agora - antes).total_seconds() / 60
    return passados if 0 <= passados < API_INTERVALO_MINUTOS else None


def carimbar_teste_api():
    try:
        with open(ARQUIVO_TESTE_API, 'w', encoding='utf-8') as f:
            f.write(datetime.datetime.now().isoformat(timespec='seconds'))
    except OSError:
        pass


def testar_api_sngpc(conexao, chamar=None):
    """O relatório da etapa 1: o login do Digifarma abre a API? A consulta do
    último envio responde o quê? Só imprime status, nomes de campo e valores
    limpos — nunca senha, token, e-mail, CNPJ ou hash."""
    chamar = chamar or chamar_api
    print('API OFICIAL DO SNGPC (só consulta, com o login do Digifarma)')
    print('=' * 78)
    try:
        cred, colunas_hash = credenciais_sngpc(conexao)
    except Exception as e:
        print('Não consegui ler a tabela SNGPC (%s).' % type(e).__name__)
        return False
    email, senha = cred.get('email', ''), cred.get('senha', '')
    usadas = cred.get('colunas') or {}
    print('colunas do login: e-mail = %s, senha = %s' % (
        usadas.get('email') or 'nenhuma', usadas.get('senha') or 'nenhuma'))
    if not (email and senha):
        print('O Digifarma não tem e-mail e senha da API guardados: nada a testar.')
        return False
    recente = teste_api_recente()
    if recente is not None:
        print('Testado há %d minuto(s). Espere %d minutos entre um teste e outro: cada'
              % (recente, API_INTERVALO_MINUTOS))
        print('teste é um login de verdade, e senha errada repetida pode travar a conta.')
        return False
    carimbar_teste_api()
    base = base_da_api(cred.get('link'))
    print('endereço: %s' % base)
    if cred.get('link') and base_da_api(cred.get('link')) == API_SNGPC_PADRAO \
            and API_SNGPC_PADRAO not in texto(cred.get('link')).lower():
        print('  o LINK_API do Digifarma aponta para outro endereço; o login só vai para')
        print('  o endereço acima.')
    segredos = [email, senha] + [h for _, h in cred.get('hashes', [])]

    status, conteudo = chamar('POST', base + API_SNGPC_TOKEN,
                              {'username': email, 'password': senha})
    token = token_da_resposta(conteudo) if status and 200 <= status < 300 else None
    if token:
        segredos.append(token)
    print('token (POST %s): %s' % (API_SNGPC_TOKEN,
        'recebido' if token else 'NÃO veio — HTTP %s' % (status or 'sem resposta')))
    if not token:
        erro = ler_json(conteudo)
        if isinstance(erro, dict):
            print('  resposta: %s' % limpar_da_api(erro.get('title') or erro.get('message')
                                                   or erro.get('detail') or '', segredos))
        elif status is None:
            print('  sem resposta: %s' % limpar_da_api(conteudo, segredos))
        if status in (401, 403):
            print('  A API recusou. Pode ser a senha guardada cifrada pelo Digifarma, ou')
            print('  bloqueio da ANVISA a este endereço (outros sistemas relataram 403).')
        return False

    cnpj = so_digitos(cred.get('cnpj'))
    hashes = [(c, h) for c, h in cred.get('hashes', []) if h]
    print('CNPJ (%s): %s · hash na tabela SNGPC: %s' % (
        usadas.get('cnpj') or 'nenhuma coluna', 'preenchido' if cnpj else 'VAZIO',
        ', '.join('%s %s' % (c, 'preenchido' if h else 'vazio')
                  for c, h in cred.get('hashes', [])) or 'nenhuma coluna HASH'))
    if not (cnpj and hashes):
        print('Sem CNPJ ou sem hash não dá para consultar um envio.')
        return True

    from urllib.parse import quote
    for coluna, hash_ in hashes[:3]:
        url = base + API_SNGPC_CONSULTA.format(email=quote(email, safe=''),
                                               cnpj=cnpj, hash=quote(hash_, safe=''))
        status, conteudo = chamar('GET', url, token=token)
        print('')
        print('consulta do envio de %s (GET %s): HTTP %s' % (
            coluna, API_SNGPC_CONSULTA, status or 'sem resposta'))
        registros, forma = forma_da_resposta(conteudo)
        print('  formato: %s' % forma)
        for reg in (registros or [])[:3]:
            imprimir_campos_da_api(reg, segredos)
        envio = envio_da_resposta(conteudo)
        if envio:
            print('  lido pelo agente: período %s a %s, transmitido %s, validado %s, %s' % (
                envio['de'] or '?', envio['ate'] or '?', envio['transmissao'] or '?',
                envio['validacao'] or 'ainda não', envio['situacao']))
        elif status == 200:
            print('  o agente NÃO consegue ler esta resposta: mande este relatório.')
    print('')
    hash_envio = dict(cred.get('hashes', [])).get(coluna_hash_do_envio(colunas_hash))
    formula, arquivo = descobrir_formula_do_hash(
        [hash_envio] + list(ler_cache_api().get('_informados') or []),
        xml_arquivados(PASTA_XML_ATUAL[0]))
    if formula:
        extensao = os.path.splitext(arquivo)[1].lower()
        servem = sorted(d for d, c in xml_arquivados(PASTA_XML_ATUAL[0])
                        if c.lower().endswith(extensao))
        print('fórmula do hash: %s (bateu com %s).' % (
            NOME_FORMULA.get(formula, formula), os.path.basename(arquivo)))
        print('Com ela o agente consulta sozinho os envios com %s guardado: %d, o mais' % (
            extensao, len(servem)))
        print('novo de %s. Envio sem esse arquivo continua precisando do relatório colado.' % (
            dataBR_texto(servem[-1]) if servem else '?'))
    else:
        arquivados = xml_arquivados(PASTA_XML_ATUAL[0])
        print('fórmula do hash: nenhuma das %d contas testadas bateu com os hashes' % len(NOME_FORMULA))
        print('conhecidos (%d XML e %d zip arquivados). Só esses envios podem ser' % (
            sum(c.lower().endswith('.xml') for _, c in arquivados),
            sum(c.lower().endswith('.zip') for _, c in arquivados)))
        print('consultados.')
    situacao_dos_xml(PASTA_XML_ATUAL[0])
    print('')
    try:
        procurar_hashes_no_banco(conexao, hash_envio)
    except Exception as e:
        print('procura de hash nas outras tabelas falhou (%s).' % type(e).__name__)
    print('')
    listar_rotas_da_api(base, chamar)
    return True


# ------------------------------------------------------------
# Sessão do site do SNGPC — etapa 1 da
# docs/specs/2026-12-02-aceite-sem-hash-do-digifarma.md (só leitura)
# ------------------------------------------------------------
# O site entra pelo gov.br, que o agente não faz. O Anvisa.exe abre o Chrome
# pelo chromedriver, e alguém faz o login nele todo dia. Chrome aberto assim
# escuta numa porta de depuração só deste computador (127.0.0.1). A etapa 1
# só responde: o agente alcança essa sessão já logada? O Relatório Status
# de Transmissão abre por ela? Quantos envios ele mostra? Não clica, não
# navega a aba do Anvisa.exe, não lê cookie e não imprime hash.
SESSAO_HOST = 'sngpc.anvisa.gov.br'
CDP_SEGUNDOS = 15
PORTA_NA_LINHA = re.compile(r'--remote-debugging-port=(\d+)')
PERFIL_NA_LINHA = re.compile(r'--user-data-dir=(?:"([^"]+)"|(\S+))')
HASH_NA_PAGINA = re.compile(r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])')

# Roda DENTRO da aba logada. GET do link "Status de Transmissão" com a sessão
# dela (fetch, sem navegar), e devolve só contagens e datas, nunca hash.
JS_SESSAO = r"""
(async () => {
  const docs = [];
  const juntar = (w) => {
    try { if (w.document) docs.push(w.document); } catch (e) { return; }
    for (let i = 0; i < w.frames.length; i++) juntar(w.frames[i]);
  };
  juntar(window);
  const hex = /(^|[^0-9A-Fa-f])([0-9A-Fa-f]{32})(?![0-9A-Fa-f])/g;
  const contar = (t) => new Set([...String(t).matchAll(hex)].map((m) => m[2].toUpperCase())).size;
  const datas = (t) => (String(t).match(/\b\d{2}\/\d{2}\/\d{4}\b/g) || [])
    .map((d) => d.split('/').reverse().join('-')).sort();
  const links = [];
  docs.forEach((d) => d.querySelectorAll('a').forEach((a) => links.push([(a.innerText || a.textContent || '').trim(), a.href || ''])));
  const status = links.filter(([t]) => /status\s+de\s+transmiss/i.test(t)).map(([, h]) => h);
  const tela = docs.map((d) => (d.body ? d.body.innerText : '')).join('\n');
  const saida = { frames: docs.length, linksStatus: status.length,
                  linkJavascript: status.some((h) => /^javascript:/i.test(h)),
                  hashesNaTela: contar(tela), relatorio: null };
  const aqui = (u) => String(u).split('#')[0];
  // link "#" ou para a propria pagina baixaria a tela atual e daria falso "deu certo"
  const proprias = new Set(docs.map((d) => aqui(d.location ? d.location.href : '')));
  const alvo = status.find((h) => h && !/^javascript:/i.test(h) && !proprias.has(aqui(h)));
  if (alvo) {
    try {
      const r = await fetch(alvo, { credentials: 'include',
                                    signal: AbortSignal.timeout ? AbortSignal.timeout(12000) : undefined });
      const html = await r.text();
      const d = datas(html);
      saida.relatorio = { http: r.status, caminho: new URL(r.url).pathname,
                          hashes: contar(html), ultimaData: d.length ? d[d.length - 1] : '' };
    } catch (e) {
      saida.relatorio = { erro: String(e && e.name || e) };
    }
  }
  return JSON.stringify(saida);
})()
"""


DIAG_CHROME = {}


def portas_do_chrome(rodar=None, temp_glob=None):
    """[(porta, de onde veio)] dos Chrome com porta de depuração. A linha de
    comando vem do Windows (Get-CimInstance); com porta 0, como o
    chromedriver abre, a porta de verdade está no DevToolsActivePort do
    perfil. Sem PowerShell, procura esse arquivo nas pastas temporárias."""
    import glob
    import subprocess
    rodar = rodar or subprocess.run
    linhas = []
    try:
        r = rodar(['powershell', '-NoProfile', '-Command',
                   "Get-CimInstance Win32_Process | Where-Object { $_.Name -match "
                   "'^(chrome|chromedriver|msedge|msedgedriver|msedgewebview2|cefsharp\\..*|anvisa)\\.exe$' } | "
                   "ForEach-Object { $_.Name + [char]9 + $_.CommandLine }"],
                  capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        saida = r.stdout.decode('utf-8', 'replace') if isinstance(r.stdout, bytes) else (r.stdout or '')
        linhas = saida.splitlines()
        DIAG_CHROME['powershell'] = True
    except (OSError, subprocess.TimeoutExpired):
        DIAG_CHROME['powershell'] = False
    # o que está rodando, só nome e contagem: diz por que não achou porta
    contagem = {}
    for linha in linhas:
        nome, _, comando = linha.partition('\t')
        nome = nome.strip().lower()
        if not nome:
            continue
        item = contagem.setdefault(nome, [0, 0, 0])
        item[0] += 1
        if not comando.strip():
            item[1] += 1  # sem linha de comando: processo de outro usuário
        if '--remote-debugging-pipe' in comando:
            item[2] += 1
    DIAG_CHROME['processos'] = contagem
    linhas = [l.partition('\t')[2] if '\t' in l else l for l in linhas]
    achadas = []

    def guardar(porta, origem):
        if 0 < porta < 65536 and porta not in [p for p, _ in achadas]:
            achadas.append((porta, origem))

    def do_perfil(perfil):
        try:
            with open(os.path.join(perfil, 'DevToolsActivePort'), encoding='utf-8') as f:
                return int((f.readline() or '0').strip() or 0)
        except (OSError, ValueError):
            return 0
    for linha in linhas:
        if '--type=' in linha:
            continue  # processo filho (aba, GPU): a porta é do principal
        m = PORTA_NA_LINHA.search(linha)
        if not m:
            continue
        porta = int(m.group(1))
        if porta == 0:
            p = PERFIL_NA_LINHA.search(linha)
            porta = do_perfil(p.group(1) or p.group(2)) if p else 0
        guardar(porta, 'linha de comando do Chrome')
    padroes = temp_glob if temp_glob is not None else [
        os.path.join(os.environ['TEMP'], 'scoped_dir*') if os.environ.get('TEMP') else '',
        r'C:\Users\*\AppData\Local\Temp\scoped_dir*',
        r'C:\Windows\Temp\scoped_dir*']
    for padrao in padroes:
        if not padrao:
            continue
        for perfil in glob.glob(padrao)[:50]:
            guardar(do_perfil(perfil), 'perfil temporário do chromedriver')
    return achadas


def get_local(url, timeout=CDP_SEGUNDOS):
    """GET em 127.0.0.1, sem proxy. (status, texto) ou (None, erro)."""
    import urllib.request

    class SemRedirecionar(urllib.request.HTTPRedirectHandler):
        # porta velha reaproveitada por outro serviço não leva o GET para fora
        def redirect_request(self, *args, **kwargs):
            return None
    abrir = urllib.request.build_opener(urllib.request.ProxyHandler({}), SemRedirecionar())
    try:
        with abrir.open(url, timeout=timeout) as r:
            return r.status, r.read(2000000).decode('utf-8', 'replace')
    except Exception as e:
        return None, type(e).__name__


def ws_quadro(texto_msg, mascara=None):
    """Um quadro WebSocket de texto, mascarado (cliente sempre mascara)."""
    import struct
    dados = texto_msg.encode('utf-8')
    mascara = mascara or os.urandom(4)
    n = len(dados)
    if n < 126:
        cab = struct.pack('!BB', 0x81, 0x80 | n)
    elif n < 65536:
        cab = struct.pack('!BBH', 0x81, 0x80 | 126, n)
    else:
        cab = struct.pack('!BBQ', 0x81, 0x80 | 127, n)
    return cab + mascara + bytes(b ^ mascara[i % 4] for i, b in enumerate(dados))


def ws_ler_exato(sock, n):
    partes = b''
    while len(partes) < n:
        pedaco = sock.recv(n - len(partes))
        if not pedaco:
            raise ConnectionError('conexão fechada')
        partes += pedaco
    return partes


def ws_receber(sock):
    """Uma mensagem de texto inteira (junta continuação, responde ping)."""
    import struct
    mensagem = b''
    while True:
        b1, b2 = ws_ler_exato(sock, 2)
        fim, codigo, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
        if n == 126:
            n = struct.unpack('!H', ws_ler_exato(sock, 2))[0]
        elif n == 127:
            n = struct.unpack('!Q', ws_ler_exato(sock, 8))[0]
        mascara = ws_ler_exato(sock, 4) if b2 & 0x80 else None
        dados = ws_ler_exato(sock, n)
        if mascara:
            dados = bytes(b ^ mascara[i % 4] for i, b in enumerate(dados))
        if codigo == 0x8:
            raise ConnectionError('o Chrome fechou a conexão')
        if codigo == 0x9:
            sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))  # pong vazio
            continue
        if codigo in (0x0, 0x1, 0x2):
            mensagem += dados
            if fim:
                return mensagem.decode('utf-8', 'replace')


def cdp_avaliar(ws_url, expressao, timeout=CDP_SEGUNDOS):
    """Runtime.evaluate numa aba, pelo WebSocket de depuração dela. Só aceita
    127.0.0.1/localhost. Devolve o valor (texto) ou levanta RuntimeError."""
    import base64
    import socket
    from urllib.parse import urlsplit
    partes = urlsplit(ws_url)
    if partes.scheme != 'ws' or partes.hostname not in ('127.0.0.1', 'localhost'):
        raise RuntimeError('endereço de depuração fora deste computador')
    sock = socket.create_connection((partes.hostname, partes.port or 80), timeout=timeout)
    try:
        chave = base64.b64encode(os.urandom(16)).decode()
        # sem cabeçalho Origin: o Chrome 111+ recusa Origin que não foi liberado
        sock.sendall(('GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n'
                      'Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                      'Sec-WebSocket-Version: 13\r\n\r\n'
                      % (partes.path or '/', partes.hostname, partes.port or 80, chave)).encode())
        resposta = b''
        while b'\r\n\r\n' not in resposta:
            pedaco = sock.recv(4096)
            if not pedaco:
                raise RuntimeError('o Chrome não respondeu ao WebSocket')
            resposta += pedaco
        if b' 101 ' not in resposta.split(b'\r\n', 1)[0]:
            raise RuntimeError('o Chrome recusou o WebSocket: %s'
                               % resposta.split(b'\r\n', 1)[0].decode('latin-1')[:80])
        sock.sendall(ws_quadro(json.dumps({'id': 1, 'method': 'Runtime.evaluate', 'params': {
            'expression': expressao, 'awaitPromise': True, 'returnByValue': True}})))
        while True:
            msg = ler_json(ws_receber(sock))
            if isinstance(msg, dict) and msg.get('id') == 1:
                break
        if msg.get('error'):
            raise RuntimeError('o Chrome recusou a leitura: %s'
                               % texto((msg['error'] or {}).get('message'))[:80])
        resultado = msg.get('result') or {}
        if resultado.get('exceptionDetails'):
            raise RuntimeError('a leitura deu erro na página')
        return (resultado.get('result') or {}).get('value')
    finally:
        sock.close()


def sem_consulta(url):
    """Endereço sem ?consulta nem #: o que vem depois pode ter token."""
    return re.split(r'[?#]', texto(url), maxsplit=1)[0][:120]


def sessao_do_site(portas=None, get=None, avaliar=None, host=SESSAO_HOST):
    """O relatório da etapa 1. Devolve um dict com o que achou; imprime só
    contagens, datas e endereços sem consulta. Nunca hash ou cookie."""
    get = get or get_local
    avaliar = avaliar or cdp_avaliar
    print('SESSÃO DO SITE DO SNGPC (só leitura: etapa 1 da spec de 02/12)')
    print('=' * 78)
    portas = portas_do_chrome() if portas is None else portas
    achado = {'portas': len(portas), 'abas': 0, 'abaDoSite': False, 'relatorio': None}
    if not portas:
        diagnostico_sem_porta()
        print('Nenhum Chrome com porta de depuração aberto agora. Rode este')
        print('relatório com o Anvisa.exe ABERTO e já logado no site (depois do')
        print('login da manhã). O Chrome comum, aberto à mão, não tem a porta.')
        return achado
    abas = []
    for porta, origem in portas:
        status, conteudo = get('http://127.0.0.1:%d/json/list' % porta)
        lista = ler_json(conteudo) if status == 200 else None
        paginas = [a for a in lista if isinstance(a, dict) and a.get('type') == 'page'] \
            if isinstance(lista, list) else None
        print('porta %d (%s): %s' % (porta, origem, '%d aba(s)' % len(paginas)
              if paginas is not None else 'não respondeu (%s)' % (status or conteudo)))
        abas += paginas or []
    achado['abas'] = len(abas)
    for a in abas[:10]:
        print(HASH_NA_PAGINA.sub('***', '  aba: %s · %s' % (sem_consulta(a.get('url')),
                                                          texto(a.get('title'))[:60])))
    from urllib.parse import urlsplit
    def e_do_site(url):
        h = urlsplit(texto(url)).hostname or ''
        return h == host or h.endswith('.' + host)
    do_site = [a for a in abas if e_do_site(a.get('url')) and a.get('webSocketDebuggerUrl')]
    if not do_site:
        print('Nenhuma aba aberta no %s. O Anvisa.exe pode ter fechado o' % host)
        print('navegador depois de ler o inventário, ou o login não foi feito.')
        return achado
    achado['abaDoSite'] = True
    try:
        valor = ler_json(avaliar(do_site[0]['webSocketDebuggerUrl'], JS_SESSAO))
    except Exception as e:
        print('Não consegui ler a aba do site: %s' % limpar_texto_erro(e))
        return achado
    if not isinstance(valor, dict):
        print('A aba do site respondeu num formato inesperado.')
        return achado
    print('aba do site: %d quadro(s), %d link(s) "Status de Transmissão", %d hash(es) na tela'
          % (valor.get('frames') or 0, valor.get('linksStatus') or 0, valor.get('hashesNaTela') or 0))
    rel = valor.get('relatorio')
    achado['relatorio'] = rel
    if not valor.get('linksStatus'):
        print('Sem o link "Status de Transmissão": a aba não está logada, ou está')
        print('numa tela sem o menu. Faça o login no Anvisa.exe e rode de novo.')
    elif rel is None:
        print('O link existe mas é %s: abrir o relatório por fora exigiria clicar'
              % ('um comando javascript' if valor.get('linkJavascript') else 'vazio'))
        print('na tela. A etapa 2 teria de ser diferente; mande este resultado.')
    elif rel.get('erro'):
        print('O relatório não abriu pela sessão: %s' % texto(rel.get('erro'))[:80])
    else:
        print(HASH_NA_PAGINA.sub('***', 'Relatório Status de Transmissão: HTTP %s em %s, %d envio(s) com hash,'
              % (rel.get('http'), sem_consulta(rel.get('caminho')), rel.get('hashes') or 0)))
        print('data mais recente na página: %s.' % (dataBR_texto(rel.get('ultimaData')) or 'nenhuma'))
        if rel.get('hashes'):
            print('Deu certo: a etapa 2 pode pegar esses hashes sozinha, sem colar.')
        else:
            print('A página abriu, mas sem hash: pode ter voltado ao login (sessão')
            print('expirada). Rode logo depois do login da manhã.')
    return achado


def diagnostico_sem_porta(diag=None):
    """Por que não achou porta: o que está rodando (nome e contagem)."""
    diag = DIAG_CHROME if diag is None else diag
    if diag.get('powershell') is False:
        print('O PowerShell não rodou: não deu para ver os programas abertos.')
        return
    processos = diag.get('processos') or {}
    if not processos:
        print('Nenhum chrome, chromedriver, msedge ou Anvisa.exe rodando agora.')
        return
    if 'anvisa.exe' in processos and not any(n in processos for n in ('chromedriver.exe', 'msedgedriver.exe')):
        print('O Anvisa.exe está aberto, mas sem chromedriver nem msedgedriver: ele não está')
        print('controlando um navegador agora (ou usa um embutido, listado abaixo se houver).')
    for nome in sorted(processos):
        total, sem_linha, pipe = processos[nome]
        extra = []
        if sem_linha:
            extra.append('%d sem linha de comando visível (de outro usuário do Windows?)' % sem_linha)
        if pipe:
            extra.append('%d controlado(s) por pipe, sem porta' % pipe)
        print('  %-18s %d processo(s)%s' % (nome, total, (': ' + '; '.join(extra)) if extra else ''))
    if any(v[1] for v in processos.values()):
        print('Há processo de outro usuário: o agente pode estar rodando como outro')
        print('usuário que o do login. A etapa 2 teria de rodar na sessão de quem loga.')
    print('')


def limpar_texto_erro(e):
    """Nome e começo da mensagem do erro, sem nada que pareça hash."""
    return HASH_NA_PAGINA.sub('***', '%s: %s' % (type(e).__name__, e))[:120]


def dataBR_texto(iso):
    t = texto(iso)
    return '%s/%s/%s' % (t[8:10], t[5:7], t[:4]) if re.fullmatch(r'\d{4}-\d{2}-\d{2}', t) else ''


HASH_COLUNAS_MAX = 40


def procurar_hashes_no_banco(conexao, hash_conhecido=''):
    """Onde mais o Digifarma guarda hash, além da SNGPC.HASH_ULT_ENVIO.

    A API só consulta um envio pelo hash, não tem endereço que liste os envios
    (o Swagger de 16/10 mostrou só GetToken, Consulta e Enviar), e o hash não
    sai do XML arquivado. Se alguma tabela guardar o hash de CADA envio, o
    agente consulta todos. Imprime tabela.coluna e contagens — nunca um valor.
    Devolve [(tabela, coluna, linhas, preenchidas, distintos, tem_o_conhecido)]."""
    campos = consultar(conexao, """
        SELECT TRIM(RF.RDB$RELATION_NAME) AS TABELA,
               TRIM(RF.RDB$FIELD_NAME) AS CAMPO
          FROM RDB$RELATION_FIELDS RF
          JOIN RDB$RELATIONS R ON (R.RDB$RELATION_NAME = RF.RDB$RELATION_NAME)
         WHERE COALESCE(R.RDB$SYSTEM_FLAG, 0) = 0
           AND R.RDB$VIEW_BLR IS NULL
           AND RF.RDB$FIELD_NAME CONTAINING 'HASH'
         ORDER BY 1, 2
    """)
    pares = [(texto(l.get('TABELA')).strip().upper(), texto(l.get('CAMPO')).strip().upper())
             for l in campos]
    # nome que veio do catálogo vai entre aspas; nada fora do padrão entra no SQL
    pares = [(t, c) for t, c in pares if re.fullmatch(r'[A-Z0-9_$]{1,63}', t)
             and re.fullmatch(r'[A-Z0-9_$]{1,63}', c)]
    print('colunas com HASH nas tabelas do Digifarma: %d' % len(pares))
    alvo = texto(hash_conhecido).strip()
    achados = []
    for tabela, coluna in pares[:HASH_COLUNAS_MAX]:
        try:
            conta = consultar(conexao, 'SELECT COUNT(*) AS LINHAS, COUNT("%s") AS PREENCHIDAS, '
                              'COUNT(DISTINCT "%s") AS DISTINTOS FROM "%s"' % (coluna, coluna, tabela))
            conta = conta[0] if conta else {}
            tem = None
            if alvo:
                igual = consultar(conexao, 'SELECT COUNT(*) AS N FROM "%s" WHERE TRIM("%s") = ?'
                                  % (tabela, coluna), (alvo,))
                tem = bool(igual and igual[0].get('N'))
        except Exception as e:
            print('  %s.%s: não deu para contar (%s)' % (tabela, coluna, type(e).__name__))
            continue
        linhas, cheias, distintos = (int(conta.get(k) or 0)
                                     for k in ('LINHAS', 'PREENCHIDAS', 'DISTINTOS'))
        achados.append((tabela, coluna, linhas, cheias, distintos, tem))
        print('  %s.%s: %d linha(s), %d preenchida(s), %d diferente(s)%s' % (
            tabela, coluna, linhas, cheias, distintos,
            '' if tem is None else ' · tem o hash do último envio: %s' % ('sim' if tem else 'não')))
    if len(pares) > HASH_COLUNAS_MAX:
        print('  ... e mais %d coluna(s) não contadas' % (len(pares) - HASH_COLUNAS_MAX))
    historico = [a for a in achados if a[4] > 1]
    if historico:
        print('Há coluna com mais de um hash guardado: pode ser o histórico dos envios.')
    else:
        print('Nenhuma coluna guarda mais de um hash: o Digifarma só tem o do último envio.')
    return achados


API_SNGPC_DOC = ('/swagger/v1/swagger.json', '/swagger/swagger.json', '/swagger/v1/api/v1/swagger.json')


def rotas_do_swagger(conteudo):
    """[(MÉTODO, caminho)] de um swagger.json. Nada além de método e caminho."""
    dados = ler_json(conteudo)
    if not isinstance(dados, dict) or not isinstance(dados.get('paths'), dict):
        return []
    rotas = []
    for caminho, metodos in dados['paths'].items():
        if not isinstance(metodos, dict):
            continue
        for metodo in metodos:
            if metodo.lower() in ('get', 'post', 'put', 'delete', 'patch'):
                rotas.append((metodo.upper(), texto(caminho)[:120]))
    return sorted(rotas, key=lambda r: (r[1], r[0]))


def listar_rotas_da_api(base, chamar=None):
    """A documentação pública da API (Swagger), sem login: quais endereços
    existem. Serve para achar um que liste os envios sem precisar do hash —
    o Digifarma só guarda o hash do último, e ele parou em 07/10. Da nuvem a
    ANVISA bloqueia (403); do servidor da farmácia a API responde."""
    chamar = chamar or chamar_api
    for doc in API_SNGPC_DOC:
        status, conteudo = chamar('GET', base + doc)
        rotas = rotas_do_swagger(conteudo) if status == 200 else []
        if rotas:
            print('endereços da API (documentação pública em %s): %d' % (doc, len(rotas)))
            for metodo, caminho in rotas[:60]:
                print('  %-6s %s' % (metodo, caminho))
            return rotas
    print('documentação da API (Swagger) não respondeu (último HTTP %s).' % (status or 'sem resposta'))
    return []


# ------------------------------------------------------------
# etapa 2: consulta automática, de hora em hora, com cache no servidor
# ------------------------------------------------------------
ARQUIVO_CACHE_API = os.path.join(PASTA, 'api_sngpc_cache.json')
# a sincronização roda de hora em hora: com o corte em 60 min, a volta
# seguinte chegava 59 min e alguns segundos depois e pulava, e a consulta
# virava de 2 em 2 horas (visto em 17/10: consultada 13:05, nada às 14:05)
API_CONSULTA_MINUTOS = 50
API_CONSULTAS_POR_VEZ = 25
API_RECUO_HASH_HORAS = 24      # hash sem resposta válida espera um dia
API_CACHE_GUARDA = 60          # envios fora dos alvos guardados no cache
# Quantos envios a aba Aceites acompanha, o mesmo número nas três listas que
# ela cruza (XML arquivados, períodos e respostas da API). Eram 60, 20 e 30:
# o envio velho continuava na tela, mas a resposta dele não subia mais, e o
# já conferido voltava a "Pendente" (23/12: a recusa de 14/10 virou "sem
# resposta da ANVISA").
ENVIOS_NA_TELA = 60
API_RECUO_LOGIN_HORAS = 6      # login recusado: senha errada repetida trava a conta
API_FOTO_JANELA_DIAS = 7       # envio de período mais antigo que isso não mexe no Saldo
SITUACOES_FINAIS = ('validado', 'com_erro')
API_LEITOR_VERSAO = 3  # 2: lê os campos dentro de "result" (02/12); 3: sem falso aceite (07/12)
NOME_FORMULA = {'md5': 'MD5 do XML', 'sha1': 'SHA-1 do XML', 'sha256': 'SHA-256 do XML',
                'md5_limpo': 'MD5 do XML sem BOM e espaços nas pontas',
                'sha1_limpo': 'SHA-1 do XML sem BOM e espaços nas pontas',
                'sha256_limpo': 'SHA-256 do XML sem BOM e espaços nas pontas',
                'zip_md5': 'MD5 do sngpc.zip', 'zip_sha1': 'SHA-1 do sngpc.zip',
                'zip_sha256': 'SHA-256 do sngpc.zip', 'zip_md5_b64': 'MD5 do sngpc.zip em base64',
                'md5_b64': 'MD5 do XML em base64', 'md5_utf16': 'MD5 do XML em UTF-16',
                'md5_utf8': 'MD5 do XML convertido para UTF-8',
                'md5_latin1': 'MD5 do XML convertido para Latin-1',
                'md5_crlf': 'MD5 do XML com quebras do Windows',
                'md5_lf': 'MD5 do XML com quebras simples',
                'md5_sem_quebras': 'MD5 do XML sem quebras de linha'}
# a pasta do XML vem do config; o relatório Login SNGPC não recebe config,
# então quem o chama deixa a pasta aqui (lista para poder trocar sem global)
PASTA_XML_ATUAL = [CONFIG_PADRAO['pasta_xml']]


def coluna_hash_do_envio(colunas_hash):
    """A coluna do hash da MOVIMENTAÇÃO (HASH_ULT_ENVIO), não a do inventário."""
    for c in colunas_hash or []:
        if 'ENVIO' in c and 'INVENT' not in c:
            return c
    for c in colunas_hash or []:
        if 'INVENT' not in c:
            return c
    return None


def hashes_do_arquivo(caminho):
    """As contas que o Digifarma pode ter usado para o hash: do XML (cru e
    limpo) ou, no .zip, dos bytes do zip que foi para a API."""
    import base64
    import hashlib

    def md5(b):
        return hashlib.md5(b).hexdigest().upper()
    with open(caminho, 'rb') as f:
        bruto = f.read()
    if caminho.lower().endswith('.zip'):
        saida = {'zip_' + nome: hashlib.new(nome, bruto).hexdigest().upper()
                 for nome in ('md5', 'sha1', 'sha256')}
        saida['zip_md5_b64'] = md5(base64.b64encode(bruto))
        return saida
    limpo = bruto[3:] if bruto.startswith(b'\xef\xbb\xbf') else bruto
    limpo = limpo.strip()
    saida = {}
    for nome in ('md5', 'sha1', 'sha256'):
        saida[nome] = hashlib.new(nome, bruto).hexdigest().upper()
        saida[nome + '_limpo'] = hashlib.new(nome, limpo).hexdigest().upper()
    # 23/12: o mesmo XML gravado de outro jeito antes da conta. Tentar mais
    # contas não arrisca aceite errado: só vale a que dá, letra por letra, um
    # hash que a ANVISA já mostrou
    try:
        como_texto = limpo.decode('utf-8')
    except UnicodeDecodeError:
        como_texto = limpo.decode('latin-1')
    lf = limpo.replace(b'\r\n', b'\n')
    saida.update({
        'md5_b64': md5(base64.b64encode(bruto)),
        'md5_utf16': md5(como_texto.encode('utf-16-le')),
        'md5_utf8': md5(como_texto.encode('utf-8')),
        'md5_latin1': md5(como_texto.encode('latin-1', 'replace')),
        'md5_crlf': md5(lf.replace(b'\n', b'\r\n')),
        'md5_lf': md5(lf),
        'md5_sem_quebras': md5(lf.replace(b'\n', b'')),
    })
    return saida


# ------------------------------------------------------------
# 23/12: o Digifarma envia, atualiza a data do último envio e não grava o
# hash. Será que ele deixa o hash em algum arquivo? Só leitura.
# ------------------------------------------------------------
BUSCA_HASH_DIAS = 100
BUSCA_HASH_MAX_ARQUIVO = 20 * 1024 * 1024
BUSCA_HASH_SEGUNDOS = 40       # roda na fila de pedidos, que não pode travar
BUSCA_HASH_PULA = ('.fdb', '.gdb', '.fbk', '.gbk', '.exe', '.dll', '.bpl', '.ocx',
                   '.png', '.jpg', '.jpeg', '.bmp', '.ico', '.pdf')
BUSCA_HASH_NOME = re.compile(
    r'(?i)(?:anvisa|sngpc|digifarma|chromedriver|selenium|config|api|envio)[a-z0-9_.-]{0,30}\.(?:log|ini)')
HASH_EM_BYTES = re.compile(rb'(?<![0-9A-F])(?:[0-9A-F]{32}|[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12})(?![0-9A-F])')


def arquivos_de(raiz, prazo, fora=''):
    """(caminho, tamanho, mtime) de tudo em `raiz`; o último item é None se o
    prazo acabou. Usa o que o Windows já devolve ao listar a pasta: um os.stat
    por arquivo estourou o tempo no servidor (23/12). Não entra em link nem em
    junction, que podem dar volta."""
    import time
    fila = [raiz]
    while fila:
        try:
            itens = os.scandir(fila.pop(0))
        except OSError:
            continue
        with itens:
            while True:
                if time.monotonic() > prazo:
                    yield None
                    return
                try:
                    item = next(itens, None)
                    if item is None:
                        break
                    info = item.stat(follow_symlinks=False)
                    if item.is_symlink():
                        continue
                    if item.is_dir(follow_symlinks=False):
                        # 0x400 é junction; em arquivo é só compactação ou nuvem
                        if getattr(info, 'st_file_attributes', 0) & 0x400:
                            continue
                        if os.path.normcase(os.path.abspath(item.path)) != fora:
                            fila.append(item.path)
                        continue
                except OSError:
                    continue
                yield item.path, info.st_size, info.st_mtime


def situacao_dos_xml(pasta_xml):
    """De quando são os arquivos de envio da pasta e os guardados pelo agente.
    O hash sai do sngpc.zip: se ele parou num dia e o XML seguiu, os envios de
    depois não têm hash para calcular."""
    print('arquivos de envio na pasta do Digifarma:')
    for nome in XML_DE_ENVIO:
        try:
            quando = datetime.datetime.fromtimestamp(os.path.getmtime(os.path.join(pasta_xml, nome)))
            print('  %-18s %s' % (nome, quando.strftime('%d/%m/%Y %H:%M')))
        except OSError:
            print('  %-18s não existe' % nome)
    guardados = xml_arquivados(pasta_xml)
    for extensao in ('.xml', '.zip'):
        datas = [d for d, c in guardados if c.lower().endswith(extensao)]
        print('  guardados pelo agente em %s: %d%s' % (extensao, len(datas),
              ', o mais novo de %s' % dataBR_texto(max(datas)) if datas else ''))


def raiz_do_digifarma(pasta_xml):
    """C:\\Digifarma a partir de C:\\Digifarma\\Aplicativos\\VerificaXML; sem uma
    pasta com esse nome no caminho, a própria pasta do XML (nunca o disco todo)."""
    atual = os.path.abspath(pasta_xml)
    while os.path.dirname(atual) != atual:
        if os.path.basename(atual).lower() == 'digifarma':
            return atual
        atual = os.path.dirname(atual)
    return os.path.abspath(pasta_xml)


def procurar_hash_nos_arquivos(pasta_xml, conhecidos, agora=None, segundos=BUSCA_HASH_SEGUNDOS):
    """Procura, nos arquivos do Digifarma mexidos há pouco, os hashes que a
    ANVISA já mostrou: dentro do arquivo, no nome dele, ou como MD5 do próprio
    arquivo, cru ou em base64 (o que foi enviado). Imprime nomes e contagens, nunca um hash.
    Devolve {caminho relativo: {'dentro', 'md5', 'outros'}}."""
    import base64
    import hashlib
    import time
    conhecidos = {texto(h).strip().upper() for h in conhecidos or []}
    conhecidos = {h for h in conhecidos if re.fullmatch(r'[0-9A-F]{32}', h)}
    print('HASH NOS ARQUIVOS DO DIGIFARMA (só leitura)')
    print('=' * 78)
    print('hashes da ANVISA que o agente conhece: %d' % len(conhecidos))
    if len(conhecidos) < 2:
        print('É pouco para procurar. Na aba Aceites, use "Colar relatório da ANVISA" e')
        print('rode este relatório de novo.')
        return {}
    raiz = raiz_do_digifarma(pasta_xml)
    if not os.path.isdir(raiz):
        print('A pasta do Digifarma não existe neste computador.')
        return {}
    corte = (agora or time.time()) - BUSCA_HASH_DIAS * 86400
    prazo = time.monotonic() + segundos
    # a pasta do agente guarda os hashes colados: acharia a si mesma
    daqui = os.path.normcase(os.path.abspath(PASTA))
    candidatos, pulados, estourou = [], 0, False
    # metade do tempo para listar, o resto para ler
    for achado in arquivos_de(raiz, prazo - segundos / 2, daqui):
        if achado is None:
            estourou = True
            break
        caminho, tamanho, quando = achado
        if quando < corte or caminho.lower().endswith(BUSCA_HASH_PULA):
            continue
        if tamanho > BUSCA_HASH_MAX_ARQUIVO:
            pulados += 1
            continue
        candidatos.append((quando, caminho))
    candidatos.sort(reverse=True)  # os mais novos primeiro, se o tempo acabar
    achados, lidos, sem_acesso = {}, 0, 0
    for quando, caminho in candidatos:
        if time.monotonic() > prazo:
            estourou = True
            break
        try:
            with open(caminho, 'rb') as f:
                bruto = f.read()
        except OSError:
            sem_acesso += 1
            continue
        lidos += 1
        # sem os zeros, texto em UTF-16 vira ASCII; o nome entra junto
        conteudo = bruto.replace(b'\0', b'').upper() + b'\n' + os.path.basename(caminho).upper().encode('utf-8', 'replace')
        vistos = {m.replace(b'-', b'').decode('ascii') for m in HASH_EM_BYTES.findall(conteudo)}
        dentro = len(vistos & conhecidos)
        # 23/12: o hash da ANVISA é o MD5 do zip em base64
        bate = bool({hashlib.md5(b).hexdigest().upper()
                     for b in (bruto, base64.b64encode(bruto))} & conhecidos)
        if dentro or bate or vistos:
            achados[os.path.relpath(caminho, raiz)] = {
                'dentro': dentro, 'md5': bate, 'outros': len(vistos - conhecidos), 'em': quando}
    print('arquivos dos últimos %d dias lidos: %d de %d%s%s' % (
        BUSCA_HASH_DIAS, lidos, len(candidatos),
        ', %d grande(s) demais' % pulados if pulados else '',
        ', %d sem acesso' % sem_acesso if sem_acesso else ''))
    if estourou:
        print('O tempo acabou antes do fim: a procura foi PARCIAL.')

    def nome_limpo(rel):
        rel = re.sub(r'(?i)[0-9a-f]{8}(-?[0-9a-f]{4}){3}-?[0-9a-f]{12}', '[hash]', rel)
        return re.sub(r'\d{3}\.?\d{3}\.?\d{3}-?\d{2,}', '[número]', rel)
    print('')
    certos = [r for r in achados if achados[r]['dentro'] or achados[r]['md5']]
    if certos:
        print('ACHEI: %d arquivo(s) com hash da ANVISA:' % len(certos))
        for rel in certos[:20]:
            a = achados[rel]
            dia = datetime.datetime.fromtimestamp(a['em']).strftime('%d/%m/%Y')
            print('  %s (%s): %s' % (nome_limpo(rel), dia, ' e '.join(
                (['%d hash(es) dentro' % a['dentro']] if a['dentro'] else [])
                + (['é o arquivo enviado (o hash dele bate)'] if a['md5'] else []))))
        if len(certos) > 20:
            print('  ... e mais %d' % (len(certos) - 20))
    else:
        print('Nenhum arquivo guarda um hash que a ANVISA já mostrou.')
    outros = [r for r in achados if r not in certos]
    if outros:
        print('')
        print('%d arquivo(s) com códigos do mesmo formato que o agente não reconhece' % len(outros))
        print('(podem ser de outra coisa):')
        # só a pasta e a extensão: o nome pode ser de paciente
        grupos = {}
        for rel in outros:
            partes = rel.replace('\\', '/').split('/')
            extensao = os.path.splitext(partes[-1])[1].lower()[:8]
            # o nome só aparece quando é claramente de programa
            chave = '%s: %s' % (nome_limpo(partes[0]) if len(partes) > 1 else 'raiz',
                                nome_limpo(partes[-1]) if BUSCA_HASH_NOME.fullmatch(partes[-1])
                                else '*' + extensao)
            grupos[chave] = grupos.get(chave, 0) + 1
        for chave in sorted(grupos, key=grupos.get, reverse=True)[:10]:
            print('  %s — %d arquivo(s)' % (chave, grupos[chave]))
    return achados


def xml_arquivados(pasta_xml):
    """[(chave do aceite AAAA-MM-DD, caminho)] dos XML e dos zip em
    enviados\\, os 20 mais novos de cada."""
    pasta = os.path.join(pasta_xml or '', 'enviados')
    if not os.path.isdir(pasta):
        return []
    saida = []
    for extensao in ('.xml', '.zip'):
        nomes = sorted(n for n in os.listdir(pasta)
                       if n.lower().startswith('sngpc_') and n.lower().endswith(extensao))[-20:]
        saida += [(n[6:16], os.path.join(pasta, n)) for n in nomes]
    return sorted(saida)


def descobrir_formula_do_hash(hashes_conhecidos, arquivados):
    """Qual conta sobre qual arquivo arquivado dá algum dos hashes que se
    conhecem: o que o Digifarma guardou e os colados do relatório do site.
    Só o do Digifarma não bastava: ele parou no envio de 08/10 e o XML
    daquele dia pode já não estar igual. Devolve (fórmula, caminho) ou
    (None, None). Nada é impresso aqui."""
    if isinstance(hashes_conhecidos, str):
        hashes_conhecidos = [hashes_conhecidos]
    alvos = {texto(h).strip().upper() for h in hashes_conhecidos or [] if texto(h).strip()}
    if not alvos:
        return None, None
    for _, caminho in reversed(arquivados or []):
        try:
            contas = hashes_do_arquivo(caminho)
        except OSError:
            continue
        for formula, valor in contas.items():
            if valor in alvos:
                return formula, caminho
    return None, None


def data_da_api(valor):
    """'08/10/2026 23:00:02' (ou ISO) em 'AAAA-MM-DDTHH:MM:SS'; '' se não der.

    Ano antes de 2000 também é '': a API da ANVISA é .NET, e lá data vazia
    sai como 01/01/0001. Lida como data, ela virava "validado" sem a ANVISA
    ter validado nada — falso aceite."""
    t = texto(valor).strip()
    for formato in ('%d/%m/%Y %H:%M:%S', '%d/%m/%Y', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d'):
        try:
            data = datetime.datetime.strptime(t[:19], formato)
        except ValueError:
            continue
        return data.isoformat() if data.year >= 2000 else ''
    return ''


def envio_da_resposta(conteudo):
    """O que interessa da consulta, sem texto livre: período, transmissão,
    validação e a situação. None quando a resposta não é de um envio.

    Formato antigo (até 26/11, campos soltos): a ANVISA não manda campo de
    situação; com validação e sem mensagem é 'validado', com mensagem
    'com_erro', sem validação 'processando'.

    Formato novo (02/12: {"sucess": true, "result": {...}}): os nomes de
    dentro ainda não foram vistos. Duas revisões acharam falso aceite em
    toda regra montada por palpite, e falso aceite de remédio controlado é
    o pior erro. Então aqui só se leem as datas, e a situação fica
    'desconhecida' (ou 'processando', sem validação) até o relatório Login
    SNGPC mostrar os campos de verdade e o leitor exato ser escrito."""
    registros, _ = forma_da_resposta(conteudo)
    if not registros:
        return None
    topo = registros[0]
    envelope = envio_do_envelope(topo)
    if envelope is not False:
        return envelope
    if not any(isinstance(v, dict) or (isinstance(v, list) and any(isinstance(i, dict) for i in v))
               for v in topo.values()):
        return envio_formato_antigo({texto(k).lower(): v for k, v in topo.items()})
    return envio_formato_novo(topo)


def envio_do_envelope(topo):
    """Formato visto no servidor em 02/12 (Login SNGPC):
    {"sucess": true, "result": {"message": "...", "statusCode": 200,
     "retorno": {DataInicioReferencia, DataFimReferencia, DataTransmissao,
                 DataValidacao, Hash, MensagemValidacao}}}.
    O "retorno" tem os mesmos seis campos do formato antigo e segue a mesma
    regra; o "message" de cima é da consulta, não da validação. False quando
    a resposta não tem esse envelope; None quando tem, mas a ANVISA não
    respondeu bem (sucess diferente de true, statusCode diferente de 200)."""
    chaves = {texto(k).lower(): v for k, v in topo.items()}
    resultado = chaves.get('result')
    if not isinstance(resultado, dict):
        return False
    dentro = {texto(k).lower(): v for k, v in resultado.items()}
    retorno = dentro.get('retorno')
    if not isinstance(retorno, dict):
        return False
    if chaves.get('sucess', chaves.get('success')) is not True:
        return None
    codigo = dentro.get('statuscode')
    if codigo is not None and texto(codigo).strip() != '200':
        return None
    if any(isinstance(v, (dict, list)) for v in retorno.values()):
        return False  # mais aninhado que o visto: cai no leitor só de datas
    return envio_formato_antigo({texto(k).lower(): v for k, v in retorno.items()})


def envio_formato_antigo(reg):
    def campo(*pedacos):
        for k, v in reg.items():
            if all(p in k for p in pedacos):
                return v
        return ''
    de = data_da_api(campo('inicio', 'refer'))[:10]
    transmissao = data_da_api(campo('data', 'transmiss'))
    if not (de or transmissao):
        # "hash não encontrado" e afins também vêm como objeto: sem período
        # nem transmissão não é envio, e virar 'com_erro' final o deixaria
        # na tela como "validado com erro" de um arquivo que a ANVISA não achou
        return None
    validacao = data_da_api(campo('data', 'validac'))
    # TODOS os campos de mensagem, não só o primeiro: com MensagemValidacao
    # vazia e um MensagemErro preenchido, ler só o primeiro dava "validado"
    # para um arquivo recusado
    # só texto conta: um TemMensagem false ou QtdMensagens 0 viraria "False"
    # e "0", e o envio, recusado por engano
    mensagem = texto_da_mensagem([v for k, v in reg.items() if 'mensagem' in k
                                  and not isinstance(v, (bool, int, float))])
    if mensagem:
        situacao = 'com_erro'
    elif validacao:
        situacao = 'validado'
    else:
        situacao = 'processando'
    return {
        'de': de,
        'ate': data_da_api(campo('fim', 'refer'))[:10],
        'transmissao': transmissao,
        'validacao': validacao,
        'situacao': situacao,
        'temMensagem': bool(mensagem),
    }


def todos_os_campos(registro, fundo=0):
    """[(chave em minúsculas, valor)] de todos os níveis e itens de lista."""
    saida = []
    if fundo > 4:
        return saida
    for k, v in (registro or {}).items():
        nome = texto(k).lower()
        if isinstance(v, dict):
            saida += todos_os_campos(v, fundo + 1)
        elif isinstance(v, list) and any(isinstance(i, dict) for i in v):
            for item in v:
                if isinstance(item, dict):
                    saida += todos_os_campos(item, fundo + 1)
        else:
            saida.append((nome, v))
    return saida


def texto_da_mensagem(valor):
    """Mensagem em texto; lista de mensagens vira uma só."""
    if isinstance(valor, (list, tuple)):
        return ' '.join(texto_da_mensagem(v) for v in valor).strip()
    if isinstance(valor, dict):
        return ' '.join(texto_da_mensagem(v) for v in valor.values()).strip()
    return '' if valor is None else texto(valor).strip()


def envio_formato_novo(topo):
    """Só as datas; a situação não é decidida (ver envio_da_resposta)."""
    campos = todos_os_campos(topo)

    def data(*opcoes):
        for pedacos in opcoes:
            for k, v in campos:
                if all(p in k for p in pedacos) and not isinstance(v, (dict, list)):
                    d = data_da_api(v)
                    if d:
                        return d
        return ''
    de = data(('inicio', 'refer'), ('datainicial',), ('data_inicial',))[:10]
    ate = data(('fim', 'refer'), ('datafinal',), ('data_final',))[:10]
    transmissao = data(('data', 'transmiss'), ('data', 'receb'))
    if not (de or transmissao):
        return None
    validacao = data(('data', 'validac'))
    return {
        'de': de,
        'ate': ate,
        'transmissao': transmissao,
        'validacao': validacao,
        'situacao': 'desconhecida' if validacao else 'processando',
        'temMensagem': False,
    }


def ler_cache_api():
    try:
        with open(ARQUIVO_CACHE_API, encoding='utf-8') as f:
            dados = json.load(f)
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def gravar_cache_api(cache):
    # arquivo temporário + os.replace: um corte no meio da escrita não deixa
    # JSON pela metade (que faria refazer todas as consultas)
    temporario = ARQUIVO_CACHE_API + '.tmp'
    try:
        with open(temporario, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
        os.replace(temporario, ARQUIVO_CACHE_API)
    except OSError as e:
        registrar('Não consegui gravar o cache da API do SNGPC: %s' % e)


def atualizar_api_sngpc(conexao, config, chamar=None, agora=None):
    """Consulta a API pelos envios ainda sem resposta final, no máximo uma vez
    por hora, e guarda tudo em api_sngpc_cache.json (no servidor: o hash não
    sobe). Falhar aqui nunca derruba a sincronização."""
    if not config.get('consultar_api_sngpc', True):
        return
    chamar = chamar or chamar_api
    agora = agora or datetime.datetime.now()
    cache = ler_cache_api()
    try:
        ultima = datetime.datetime.fromisoformat(cache.get('_em', ''))
        if 0 <= (agora - ultima).total_seconds() < API_CONSULTA_MINUTOS * 60:
            return
    except ValueError:
        pass
    try:
        if agora < datetime.datetime.fromisoformat(cache.get('_loginRecusadoAte', '')):
            return
    except ValueError:
        pass
    cache['_em'] = agora.isoformat(timespec='seconds')
    cache['_erro'] = ''
    if cache.get('_leitor') != API_LEITOR_VERSAO:
        # a versão que lê o formato novo (02/12) tenta de novo já os hashes
        # que a anterior jogou fora e pôs para esperar um dia
        cache['_falhas'] = {}
        # 07/12: o leitor anterior dava "validado" com a data vazia do .NET
        # (01/01/0001). Validado é final e não seria consultado de novo; sem
        # validação de verdade, sai do cache e volta para a fila.
        cache['envios'] = {h: e for h, e in (cache.get('envios') or {}).items()
                           if not (isinstance(e, dict) and e.get('situacao') == 'validado'
                                   and not data_da_api(e.get('validacao')))}
        cache['_leitor'] = API_LEITOR_VERSAO
    try:
        cred, colunas_hash = credenciais_sngpc(conexao)
    except Exception as e:
        cache['_erro'] = 'não li a tabela SNGPC (%s)' % type(e).__name__
        gravar_cache_api(cache)
        return
    email, senha, cnpj = cred.get('email'), cred.get('senha'), so_digitos(cred.get('cnpj'))
    hash_envio = dict(cred.get('hashes', [])).get(coluna_hash_do_envio(colunas_hash)) or ''
    # qual envio o Digifarma diz ser o último: se ele ficar para trás dos XML
    # arquivados, o hash parou (08/10 e de novo em 26/11) e o app avisa
    cache['_doDigifarma'] = texto(hash_envio).strip().upper()
    if not (email and senha and cnpj):
        cache['_erro'] = 'sem e-mail, senha ou CNPJ no Digifarma'
        gravar_cache_api(cache)
        return

    arquivados = xml_arquivados(config.get('pasta_xml'))
    formula = cache.get('_formula')
    conhecidos = ([hash_envio] if hash_envio else []) + list(cache.get('_informados') or [])
    if not formula and conhecidos:
        formula, achado = descobrir_formula_do_hash(conhecidos, arquivados)
        cache['_formula'] = formula or ''
        if formula:
            registrar('Fórmula do hash da ANVISA achada: %s (%s). Os envios '
                      'arquivados passam a ser consultados sozinhos.'
                      % (NOME_FORMULA.get(formula, formula), os.path.basename(achado)))
    alvos = {}
    if hash_envio:
        alvos[hash_envio.upper()] = ''
    # os que a farmácia colou do Relatório Status de Transmissão do site
    for h in cache.get('_informados') or []:
        alvos.setdefault(h, '')
    if formula:
        for chave, caminho in arquivados:
            try:
                alvos[hashes_do_arquivo(caminho)[formula]] = chave
            except (OSError, KeyError):
                continue
    # Envio já consultado continua no cache mesmo depois de sair dos alvos.
    # 04/11: o Digifarma troca o HASH_ULT_ENVIO a cada envio (e o XML mais
    # velho sai dos 20 arquivados); o envio de ontem, já validado, sumia do
    # cache, do apiSngpc e da aba Aceites, que voltava a dizer "Pendente".
    # O limite é por quantidade, os mais recentes, para não crescer sem fim.
    guardados = {h: v for h, v in (cache.get('envios') or {}).items() if isinstance(v, dict)}
    fora = sorted((h for h in guardados if h not in alvos),
                  key=lambda h: (guardados[h].get('de') or '', guardados[h].get('transmissao') or ''),
                  reverse=True)
    for h in fora[:API_CACHE_GUARDA]:
        alvos[h] = texto(guardados[h].get('arquivo'))
    envios = {h: v for h, v in guardados.items() if h in alvos}
    cache['envios'] = envios
    falhas = {h: v for h, v in (cache.get('_falhas') or {}).items() if h in alvos}
    cache['_falhas'] = falhas

    def em_recuo(h):
        try:
            return agora < datetime.datetime.fromisoformat(falhas.get(h, ''))
        except ValueError:
            return False
    pendentes = [h for h in alvos
                 if (envios.get(h) or {}).get('situacao') not in SITUACOES_FINAIS and not em_recuo(h)]
    # 'desconhecida' por último: o leitor não decide esses, e repeti-los
    # toda hora ocupava as 25 consultas e deixava sem resposta um envio novo
    pendentes.sort(key=lambda h: (envios.get(h) or {}).get('situacao') == 'desconhecida')
    if not pendentes:
        gravar_cache_api(cache)
        return

    status, conteudo = chamar('POST', API_SNGPC_PADRAO + API_SNGPC_TOKEN,
                              {'username': email, 'password': senha})
    token = token_da_resposta(conteudo) if status and 200 <= status < 300 else None
    if not token:
        cache['_erro'] = 'a API não deu token (HTTP %s)' % (status or 'sem resposta')
        if status in (400, 401, 403):
            cache['_loginRecusadoAte'] = (agora + datetime.timedelta(
                hours=API_RECUO_LOGIN_HORAS)).isoformat(timespec='seconds')
        gravar_cache_api(cache)
        return
    from urllib.parse import quote
    for hash_ in pendentes[:API_CONSULTAS_POR_VEZ]:
        url = API_SNGPC_PADRAO + API_SNGPC_CONSULTA.format(
            email=quote(email, safe=''), cnpj=cnpj, hash=quote(hash_, safe=''))
        status, conteudo = chamar('GET', url, token=token)
        envio = envio_da_resposta(conteudo) if status == 200 else None
        if envio:
            envio['arquivo'] = alvos[hash_] or (envios.get(hash_) or {}).get('arquivo', '')
            envio['consultadoEm'] = cache['_em']
            envios[hash_] = envio
            falhas.pop(hash_, None)
            if envio.get('situacao') == 'desconhecida':
                # a resposta não muda de hora em hora: uma vez por dia basta
                falhas[hash_] = (agora + datetime.timedelta(
                    hours=API_RECUO_HASH_HORAS)).isoformat(timespec='seconds')
            continue
        if status in (401, 403):
            cache['_erro'] = 'a API recusou a consulta (HTTP %s)' % status
            break
        if status is None or status == 429 or status >= 500:
            # API lenta ou fora do ar: parar a rodada, e não segurar a
            # sincronização com uma fila de chamadas de 30 s cada
            cache['_erro'] = 'a API não respondeu bem (HTTP %s)' % (status or 'sem resposta')
            break
        dados_200 = forma_da_resposta(conteudo)[0] if status == 200 else None
        if dados_200 and any(dados_200[0].get(k) is True for k in ('sucess', 'success')):
            # a ANVISA disse que achou, mas o agente não leu: na tela, e não
            # calado (02/12: a resposta mudou de forma e ninguém soube).
            # "Hash não encontrado" não entra aqui.
            cache['_erro'] = 'a API respondeu num formato que o agente não lê; rode Login SNGPC'
        # 404 ou formato que não é envio: espera um dia para tentar de novo
        falhas[hash_] = (agora + datetime.timedelta(
            hours=API_RECUO_HASH_HORAS)).isoformat(timespec='seconds')
    gravar_cache_api(cache)


HASH_DO_SITE = re.compile(r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{32}(?![0-9A-Fa-f])')
API_INFORMADOS_MAX = 80


def receber_hashes_do_site(colado):
    """Os hashes do Relatório Status de Transmissão, colados no app. O
    Digifarma só guarda o do último envio; o site mostra o de cada um. Ficam
    no cache do servidor (não sobem) e entram na próxima consulta."""
    novos = []
    for h in HASH_DO_SITE.findall(texto(colado)):
        h = h.upper()
        if h not in novos:
            novos.append(h)
    if not novos:
        return []
    cache = ler_cache_api()
    lista = [h for h in (cache.get('_informados') or []) if h not in novos] + novos
    cache['_informados'] = lista[-API_INFORMADOS_MAX:]
    cache['_em'] = ''  # consulta já, sem esperar a hora
    for h in novos:
        (cache.get('_falhas') or {}).pop(h, None)
    gravar_cache_api(cache)
    return novos


def resumo_dos_hashes(hashes, cache=None):
    """'3 validados, 1 com erro, ...' dos hashes colados, sem mostrar hash."""
    cache = ler_cache_api() if cache is None else cache
    envios = cache.get('envios') or {}
    conta = {}
    falhas = cache.get('_falhas') or {}
    for h in hashes:
        # 25 consultas por hora: colar mais que isso deixa o resto na fila, e
        # "sem resposta da API" fazia parecer que a ANVISA não os conhecia
        situacao = ((envios.get(h) or {}).get('situacao')
                    or ('sem resposta' if h in falhas or cache.get('_erro') else 'na fila'))
        conta[situacao] = conta.get(situacao, 0) + 1
    nomes = {'validado': 'validado(s) sem erro', 'com_erro': 'RECUSADO(S) com erro',
             'processando': 'ainda sem validação', 'sem resposta': 'sem resposta da API',
             'na fila': 'na fila (o agente consulta %d por hora)' % API_CONSULTAS_POR_VEZ}
    partes = ['%d %s' % (n, nomes.get(k, k)) for k, n in sorted(conta.items())]
    erro = cache.get('_erro')
    return '%d envio(s) do site: %s.%s' % (len(hashes), ', '.join(partes),
                                           ' API: %s.' % erro if erro else '')


def envios_da_api_em_cache(cache=None):
    """O que a API respondeu, pronto para publicar: SEM o hash, ordenado pelo
    período. É o que vai em farmacia/inventario/apiSngpc."""
    cache = ler_cache_api() if cache is None else cache
    envios = sorted((dict(v) for v in (cache.get('envios') or {}).values() if isinstance(v, dict)),
                    key=lambda e: (e.get('de') or '', e.get('transmissao') or ''))
    return {
        'consultadoEm': cache.get('_em', ''),
        'formulaDoHash': NOME_FORMULA.get(cache.get('_formula') or '', ''),
        'erro': cache.get('_erro', ''),
        'envios': envios[-ENVIOS_NA_TELA:],
        'envioDoDigifarma': envio_do_digifarma(cache),
    }


def envio_do_digifarma(cache):
    """Período e transmissão do envio cujo hash o Digifarma guarda como o
    último, sem o hash. {} quando não há hash ou a API não respondeu por ele.
    O app compara com os XML arquivados para dizer que o hash parou: em
    02/12 os envios de 27/11 e 01/12 ficaram pendentes sem aviso nenhum,
    porque o hash estava no de 26/11, já aceito, e não sobrava o que consultar."""
    envio = (cache.get('envios') or {}).get(cache.get('_doDigifarma') or '')
    if not isinstance(envio, dict):
        return {}
    return {k: envio.get(k, '') for k in ('de', 'ate', 'transmissao', 'situacao')}


def foto_sem_envio_validado(inventario_em, foto_hora, envios):
    """Se a ANVISA validou um envio DEPOIS da foto do inventário, a foto não
    tem aquele período: devolve o dia anterior ao início dele (o mesmo
    formato do foto_sem_o_ultimo_envio). None quando não dá para afirmar.

    É o caso do lote 508023 em 16/10: foto de 15/10 e o envio de 13 e 14/10
    aprovado depois. A data da foto não diz isso; a data de validação diz."""
    foto = texto(inventario_em)[:10]
    if not foto:
        return None
    try:
        limite = (datetime.date.fromisoformat(foto)
                  - datetime.timedelta(days=API_FOTO_JANELA_DIAS)).isoformat()
    except ValueError:
        return None
    candidatos = []
    for e in envios or []:
        if e.get('situacao') != 'validado' or not e.get('validacao') or not e.get('de'):
            continue
        # período antigo validado depois da foto é retransmissão ou
        # retificação: a foto já tem aquele movimento, e recuar a correção até
        # lá somaria de novo semanas de venda
        if (e.get('ate') or e['de']) < limite:
            continue
        try:
            # a API responde em hora de Brasília, a mesma do anvisa.log
            # (transmissão de 15/10 07:21 x foto 07:18) [Provável]
            validado = datetime.datetime.fromisoformat(e['validacao'])
            inicio = datetime.date.fromisoformat(e['de'])
        except ValueError:
            continue
        if foto_hora and foto_hora.date().isoformat() == foto:
            depois = validado > foto_hora
        else:
            depois = validado.date().isoformat() > foto
        if depois:
            candidatos.append((inicio - datetime.timedelta(days=1)).isoformat())
    return min(candidatos) if candidatos else None


def modo_regras(config):
    """Publica as regras à mão, do servidor."""
    try:
        print(publicar_regras(config))
        return True
    except Exception as e:
        print('Não consegui publicar as regras: %s' % e)
        return False


def linhas_do_lote_para_ajuste(conexao, info, ms, lote):
    """As linhas de LOTES daquele M.S. + lote, com o saldo de cada uma.

    A comparação agrupa por M.S. + lote, mas em LOTES isso pode ser mais de
    uma linha. Ajustar sem olhar isso escreveria num pedaço do saldo e
    deixaria o resto — por isso a lista vem inteira, e quem decide o que
    fazer com mais de uma é a função que chama."""
    sql = ("SELECT L.LOTE_ID, L.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, L.NUM_LOTE, "
           "L.%s AS SALDO FROM LOTES L JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID) "
           "WHERE UPPER(CAST(L.NUM_LOTE AS VARCHAR(500))) = ?" % info['coluna'])
    return [l for l in consultar(conexao, sql, (texto(lote).upper(),))
            if not ms or so_digitos(l.get('REGISTRO_MS')) == so_digitos(ms)]


# Quanto tempo a escrita fica liberada quando é ligada pelo app.
#
# A trava era ligada só no servidor, de propósito. Deixou de ser possível:
# a farmácia perdeu o acesso à máquina, e uma trava que ninguém consegue
# desarmar não protege — impede. Mas ligar de longe sem prazo repetiria o
# que já aconteceu aqui: foi liberada num dia, ninguém desligou, e ficou
# aberta por dias com os botões vivos num celular de balcão.
#
# Uma hora chega para o que se faz numa sessão de conferência, e o
# esquecimento deixa de existir como categoria de erro.
JANELA_AJUSTE_MINUTOS = 60


def prazo_do_ajuste(config):
    """Até quando a escrita está liberada. Devolve (ligada, quando_expira).

    Sem prazo salvo, uma configuração antiga com true continua valendo —
    quem ligou no servidor não some por causa desta mudança."""
    if not config.get('permitir_ajuste_estoque'):
        return False, None
    ate = texto(config.get('permitir_ajuste_estoque_ate'))
    if not ate:
        return True, None
    try:
        limite = datetime.datetime.fromisoformat(ate)
    except ValueError:
        # prazo ilegível: trata como sem prazo, e não como liberado para
        # sempre nem como fechado. Quem gravou foi o próprio agente.
        return True, None
    return datetime.datetime.now() <= limite, limite


def conferir_permissao_de_ajuste(config, info):
    """As duas travas que valem para qualquer escrita no saldo do Digifarma."""
    conferir_escrita_liberada(config)
    if info['modo'] != 'saldo':
        # nesta instalação a coluna é de MOVIMENTO: cada linha é um
        # lançamento, e o saldo é a soma. Escrever nela não corrige saldo,
        # inventa um lançamento com valor arbitrário.
        raise RuntimeError(
            'nesta instalação a coluna %s é de movimento, não de saldo. '
            'Ajustar por aqui inventaria lançamento — corrija no Digifarma.'
            % info['coluna'])


def conferir_escrita_liberada(config):
    """A trava que vale para QUALQUER escrita no Digifarma: a liberação com
    prazo, ligada pelo app ou no servidor."""
    ligada, limite = prazo_do_ajuste(config)
    if not ligada:
        if limite:
            raise RuntimeError(
                'a liberação da escrita venceu em %s. Ligue de novo pelo app, '
                'na aba Servidor, bloco "Escrita no Digifarma" — vale %d minutos.'
                % (limite.strftime('%d/%m/%Y %H:%M'), JANELA_AJUSTE_MINUTOS))
        raise RuntimeError(
            'escrita no Digifarma desligada. Ligue pelo app, na aba Servidor, '
            'bloco "Escrita no Digifarma": a liberação vale %d minutos e '
            'depois se fecha sozinha.' % JANELA_AJUSTE_MINUTOS)


def registrar_ajuste(db, dados):
    """Guarda o antes e o depois: no arquivo, no log e no Firebase.

    Escrita em banco de sistema fiscalizado sem rastro é o que transforma um
    acerto em problema seis meses depois, quando ninguém lembra o que mudou."""
    dados['em'] = datetime.datetime.now().isoformat(timespec='seconds')
    caminho = os.path.join(PASTA, 'ajustes_%s.json' % datetime.date.today().isoformat())
    try:
        anteriores = []
        if os.path.exists(caminho):
            with open(caminho, encoding='utf-8') as f:
                anteriores = json.load(f)
        anteriores.append(dados)
        with open(caminho, 'w', encoding='utf-8') as f:
            json.dump(anteriores, f, indent=2, ensure_ascii=False)
    except Exception as e:
        registrar('Não consegui gravar o histórico do ajuste: %s' % e)
    registrar('AJUSTE NO DIGIFARMA: %s' % json.dumps(dados, ensure_ascii=False))
    try:
        db.reference('farmacia/ajustes').push(dados)
    except Exception as e:
        registrar('Não consegui publicar o ajuste: %s' % e)


def zerar_negativos(config, db, pedido):
    """Põe em ZERO os lotes com saldo negativo.

    É a única escrita com valor que não se escolhe: saldo negativo nunca é
    estoque, é lançamento errado, e o destino certo é sempre zero. Por isso
    ela é segura de fazer em lote — e por isso não aceita um valor vindo do
    celular, que é onde um dedo errado viraria estoque inventado.

    Com `lote` (e `ms`), zera só as linhas daquele lote, com a grafia
    exata: é o botão do detalhe do lote no app. O caso do 5O7408 (07/11):
    três linhas em LOTES, uma em -1, e o total 9 contra 10 na prateleira.
    O filtro por `texto` casa pedaço do nome ou do lote, e pegaria lote
    alheio com número parecido."""
    alvo = texto(pedido.get('texto'))
    lote_exato = texto(pedido.get('lote')).strip().upper()
    ms_exato = so_digitos(pedido.get('ms'))
    if lote_exato and not ms_exato:
        # sem o M.S., o mesmo número de lote de outro produto entraria junto
        raise RuntimeError('diga o M.S. do lote %s' % lote_exato)
    conexao = conectar_firebird(config)
    try:
        info = detectar_coluna_saldo(conexao, config)
        conferir_permissao_de_ajuste(config, info)

        sql = ("SELECT L.LOTE_ID, L.PRODUTO_ID, P.PRODUTO, P.REGISTRO_MS, "
               "L.NUM_LOTE, L.%s AS SALDO FROM LOTES L "
               "JOIN PRODUTOS P ON (P.PRODUTO_ID = L.PRODUTO_ID) "
               "WHERE L.%s < 0" % (info['coluna'], info['coluna']))
        negativos = consultar(conexao, sql)
        if lote_exato:
            negativos = [l for l in negativos
                         if texto(l.get('NUM_LOTE')).strip().upper() == lote_exato
                         and so_digitos(l.get('REGISTRO_MS')) == ms_exato]
            alvo = 'lote %s' % texto(pedido.get('lote')).strip()
        elif alvo:
            chave = normalizar_texto(alvo)
            negativos = [l for l in negativos
                         if chave in normalizar_texto(l.get('PRODUTO'))
                         or chave in texto(l.get('NUM_LOTE')).upper()]
        if not negativos:
            return 'Nenhum lote negativo para zerar%s.' % (' em "%s"' % alvo if alvo else '')

        feitos, total = [], 0.0
        for linha in negativos:
            lote_id = linha.get('LOTE_ID')
            saldo = numero(linha.get('SALDO'))
            afetadas = executar(
                conexao,
                'UPDATE LOTES SET %s = 0 WHERE LOTE_ID = ? AND %s < 0'
                % (info['coluna'], info['coluna']),
                (lote_id,))
            if afetadas:
                total += saldo
                feitos.append({'loteId': lote_id, 'produtoId': linha.get('PRODUTO_ID'),
                               'produto': texto(linha.get('PRODUTO')),
                               'ms': so_digitos(linha.get('REGISTRO_MS')),
                               'lote': texto(linha.get('NUM_LOTE')),
                               'de': saldo, 'para': 0})
        registrar_ajuste(db, {
            'tipo': 'zerar_negativos', 'coluna': info['coluna'],
            'por': texto(pedido.get('pedidoPor')), 'filtro': alvo,
            'lotes': feitos, 'unidades': round(total, 3),
        })
        return ('%d lote(s) negativo(s) zerado(s), somando %g unidade(s). '
                'ATENÇÃO: este acerto NÃO pode ser transmitido ao SNGPC.'
                % (len(feitos), abs(round(total, 3))))
    finally:
        fechar(conexao)


def saldo_anvisa_do_ms(conexao, ms):
    """O que o inventário da ANVISA tem daquele registro M.S., lote a lote.

    Devolve {LOTE: quantidade}, com o lote em maiúsculas e sem espaços — a
    mesma normalização frouxa da comparação, porque é justamente a grafia do
    lote que costuma diferir entre os dois lados."""
    linhas = consultar(conexao, CONSULTAS['inventario_sngpc'])
    if not linhas:
        return {}
    campos = list(linhas[0])
    c_ms = escolher_campo(campos, CAMPOS_INVENTARIO['ms'])
    c_lote = escolher_campo(campos, CAMPOS_INVENTARIO['lote'])
    c_qtd = escolher_campo(campos, CAMPOS_INVENTARIO['quantidade'])
    if not (c_ms and c_lote and c_qtd):
        return {}
    por_lote = {}
    for linha in linhas:
        if so_digitos(linha.get(c_ms)) != so_digitos(ms):
            continue
        chave = texto(linha.get(c_lote)).upper().replace(' ', '')
        por_lote[chave] = por_lote.get(chave, 0.0) + numero(linha.get(c_qtd))
    return por_lote


def conferir_zeragem_contra_anvisa(conexao, ms, lote):
    """Recusa zerar um lote que a ANVISA ainda tem.

    Zerar o saldo aqui é correção INTERNA: não vira movimento e não sobe ao
    SNGPC. Se a ANVISA ainda tem estoque naquele lote, zerar não resolve a
    divergência — só troca de sinal, e deixa o site acreditando que a
    farmácia guarda um controlado que ela não tem. O conserto certo é uma
    PERDA escriturada, que é transmitida.

    O caso que ensinou isto: DERMOBAN com 2 unidades no lote "26 111" aqui e
    2 no lote "26111" lá. Mesmo lote, grafias diferentes. Zerar o daqui
    deixaria a ANVISA com 2 e a prateleira com nada.

    Por isso a conferência olha o lote pela chave frouxa E os irmãos do mesmo
    M.S.: quando a grafia difere, é no irmão que o estoque aparece."""
    try:
        na_anvisa = saldo_anvisa_do_ms(conexao, ms)
    except Exception as e:
        # não conseguir ler o inventário não pode travar a correção; o
        # aviso é uma rede a mais, não a única
        registrar('Não consegui conferir a zeragem contra a ANVISA: %s' % e)
        return

    chave = texto(lote).upper().replace(' ', '')
    if na_anvisa.get(chave):
        raise RuntimeError(
            'a ANVISA ainda tem %g no lote %s. Zerar aqui não resolve: o '
            'ajuste é interno e não sobe ao SNGPC, então o site continuaria '
            'com esse saldo. Se a prateleira está vazia, o certo é lançar '
            'PERDA no Digifarma, que é transmitida.'
            % (na_anvisa[chave], lote))

    irmaos = {l: q for l, q in na_anvisa.items() if q}
    if irmaos:
        registrar(
            'Zerando o lote %s do M.S. %s, mas a ANVISA tem saldo em: %s. '
            'Se for o mesmo lote escrito de outro jeito, zerar aqui não '
            'resolve — veja se não é caso de perda.'
            % (lote, formatar_ms(ms),
               ', '.join('%s=%g' % (l, q) for l, q in sorted(irmaos.items()))))


def ajustar_lote(config, db, pedido):
    """Põe o saldo de UM lote no valor contado na prateleira.

    Recusa quando o mesmo M.S. + lote tem mais de uma linha em LOTES: aí não
    existe "o saldo do lote", e escolher em qual linha escrever seria chute
    do agente sobre o estoque da farmácia."""
    ms = so_digitos(pedido.get('ms'))
    lote = texto(pedido.get('lote'))
    contado = numero(pedido.get('quantidade'))
    if not lote:
        raise RuntimeError('diga qual lote')
    if contado < 0:
        raise RuntimeError('quantidade contada não pode ser negativa')

    conexao = conectar_firebird(config)
    try:
        info = detectar_coluna_saldo(conexao, config)
        conferir_permissao_de_ajuste(config, info)
        if not contado:
            conferir_zeragem_contra_anvisa(conexao, ms, lote)
        linhas = linhas_do_lote_para_ajuste(conexao, info, ms, lote)
        if not linhas:
            raise RuntimeError('lote %s não encontrado em LOTES' % lote)
        if len(linhas) > 1:
            raise RuntimeError(
                'o lote %s tem %d linhas em LOTES (saldos %s). Não dá para '
                'saber em qual escrever — este caso é no Digifarma.'
                % (lote, len(linhas),
                   ', '.join('%g' % numero(l.get('SALDO')) for l in linhas)))

        linha = linhas[0]
        antes = numero(linha.get('SALDO'))
        if antes == contado:
            return 'O lote %s já está com %g. Nada a fazer.' % (lote, contado)
        executar(conexao,
                 'UPDATE LOTES SET %s = ? WHERE LOTE_ID = ?' % info['coluna'],
                 (contado, linha.get('LOTE_ID')))
        registrar_ajuste(db, {
            'tipo': 'ajustar_lote', 'coluna': info['coluna'],
            'por': texto(pedido.get('pedidoPor')),
            'motivo': texto(pedido.get('motivo')) or 'contagem de prateleira',
            'lotes': [{'loteId': linha.get('LOTE_ID'),
                       'produtoId': linha.get('PRODUTO_ID'),
                       'produto': texto(linha.get('PRODUTO')),
                       'ms': so_digitos(linha.get('REGISTRO_MS')),
                       'lote': texto(linha.get('NUM_LOTE')),
                       'de': antes, 'para': contado}],
        })
        return ('%s lote %s: %g -> %g. Confira o total do produto na tela do '
                'Digifarma antes de fazer os outros.'
                % (texto(linha.get('PRODUTO'))[:40], lote, antes, contado))
    finally:
        fechar(conexao)


# O que cada pedido do app desmarca na PRODUTOS. São as mesmas colunas que
# decidem, em todas as consultas deste agente, o que é controlado.
COLUNAS_CONTROLADO = {
    'ambos': ('PSICOTROPICO', 'ANTIMICROBIANO'),
    'psicotropico': ('PSICOTROPICO',),
    'antimicrobiano': ('ANTIMICROBIANO',),
}


# Quantos produtos um pedido do app pode desmarcar de uma vez. A lista da
# aba Controlados raramente passa de umas dezenas; o teto só impede que um
# pedido errado (ou adulterado) varra o cadastro.
MAXIMO_DESMARCAR = 300


def codigos_do_pedido(pedido):
    """Os códigos de produto do pedido: 'produtoIds' (vários, separados por
    vírgula) ou 'produtoId' (um). Qualquer coisa que não seja número é
    recusada inteira — nada de desmarcar 'o que deu para entender'."""
    varios = pedido.get('produtoIds')
    if varios not in (None, '', []):
        if isinstance(varios, (list, tuple)):
            partes = [texto(v).strip() for v in varios]
        else:
            partes = [v.strip() for v in re.split(r'[,;\s]+', texto(varios))]
        partes = [v for v in partes if v]
        if not partes or not all(re.fullmatch(r'\d{1,18}', v) for v in partes):
            raise RuntimeError('a lista de produtos tem código inválido')
        if len(partes) > MAXIMO_DESMARCAR:
            raise RuntimeError('no máximo %d produtos por pedido' % MAXIMO_DESMARCAR)
        return list(dict.fromkeys(partes))
    codigo = texto(pedido.get('produtoId')).strip()
    if not re.fullmatch(r'\d{1,18}', codigo):
        raise RuntimeError('diga qual produto (o código do Digifarma)')
    return [codigo]


def desmarcar_um(conexao, db, codigo, quais, pedido, conferidas):
    """Desmarca um produto numa conexão já aberta. Devolve (recado, mudou)."""
    linhas = consultar(conexao,
                       'SELECT PRODUTO_ID, PRODUTO, REGISTRO_MS, PSICOTROPICO, '
                       'ANTIMICROBIANO FROM PRODUTOS WHERE PRODUTO_ID = ?',
                       (int(codigo),))
    if not linhas:
        raise RuntimeError('produto %s não existe no cadastro' % codigo)
    linha = linhas[0]
    nome = texto(linha.get('PRODUTO')).strip()
    marcadas = [c for c in COLUNAS_CONTROLADO[quais]
                if texto(linha.get(c)).strip() == 'S']
    if not marcadas:
        recado = '%s já não estava marcado como %s.' % (
            nome[:40], ' nem '.join(c.lower() for c in COLUNAS_CONTROLADO[quais]))
        # A tela agrupa por M.S. + lote e mostra o código de UM dos
        # cadastros; a marca pode estar em outro com o mesmo registro.
        # Desmarcar esse outro por conta própria seria mexer num produto
        # que ninguém pediu — o recado diz qual é, e a decisão fica com
        # quem está no Digifarma.
        ms = so_digitos(linha.get('REGISTRO_MS'))
        if ms:
            outros = [l for l in consultar(conexao, CONSULTAS['produtos_controlados'])
                      if so_digitos(l.get('REGISTRO_MS')) == ms
                      and texto(l.get('PRODUTO_ID')) != codigo
                      and any(texto(l.get(c)).strip() == 'S'
                              for c in COLUNAS_CONTROLADO[quais])]
            if outros:
                recado += (' Com o mesmo M.S., continua marcado: %s. Desmarque '
                           'esse no cadastro do Digifarma.' % ', '.join(
                               '%s (código %s)' % (texto(l.get('PRODUTO')).strip()[:40],
                                                   texto(l.get('PRODUTO_ID')))
                               for l in outros[:3]))
        return recado, False
    for c in marcadas:
        if c in conferidas:
            continue
        if not consultar(conexao, "SELECT FIRST 1 PRODUTO_ID FROM PRODUTOS "
                                  "WHERE %s = 'N'" % c):
            raise RuntimeError(
                'nenhum produto tem %s = N no cadastro, então não sei como '
                'o Digifarma grava "desmarcado". Desmarque no Digifarma.' % c)
        conferidas.add(c)

    afetadas = executar(
        conexao,
        'UPDATE PRODUTOS SET %s WHERE PRODUTO_ID = ? AND (%s)'
        % (', '.join("%s = 'N'" % c for c in marcadas),
           ' OR '.join("%s = 'S'" % c for c in marcadas)),
        (int(codigo),))
    if not afetadas:
        raise RuntimeError('o Digifarma não aceitou a alteração em %s' % nome[:40])
    registrar_ajuste(db, {
        'tipo': 'desmarcar_controlado',
        'por': texto(pedido.get('pedidoPor')),
        'produtoId': codigo, 'produto': nome,
        'ms': so_digitos(linha.get('REGISTRO_MS')),
        'colunas': [{'coluna': c, 'de': 'S', 'para': 'N'} for c in marcadas],
    })
    return ('%s: desmarcado %s.' % (nome[:40], ' e '.join(c.lower() for c in marcadas)),
            True)


def desmarcar_controlado(config, db, pedido):
    """Tira a marca de psicotrópico e/ou antimicrobiano de um ou mais produtos.

    É o mesmo que desmarcar a caixa no cadastro do Digifarma, feito do
    celular para quem não está no servidor. Desmarcado, o produto sai do
    SNGPC: as vendas dele deixam de ser escrituradas. Por isso só passa com
    a escrita liberada, só mexe nos produtos pedidos e guarda o antes e o
    depois em farmacia/ajustes — remarcar é a caixa de volta no Digifarma.

    Com vários produtos ('produtoIds'), cada um é gravado e registrado por
    si: um que falha (não existe, em uso) não desfaz os outros, e a resposta
    diz quais ficaram de fora.

    'N' tem de ser um valor que o Digifarma já usa na coluna: gravar uma
    marca que o sistema não conhece seria inventar cadastro."""
    codigos = codigos_do_pedido(pedido)
    quais = texto(pedido.get('desmarcar')).strip().lower() or 'ambos'
    if quais not in COLUNAS_CONTROLADO:
        raise RuntimeError('desmarcar aceita ambos, psicotropico ou antimicrobiano')
    conferir_escrita_liberada(config)

    varios = 'produtoIds' in pedido and pedido.get('produtoIds') not in (None, '', [])
    feitos, ja, falhas = [], [], []
    conferidas = set()
    conexao = conectar_firebird(config)
    try:
        for codigo in codigos:
            if not varios:
                recado, mudou = desmarcar_um(conexao, db, codigo, quais, pedido, conferidas)
                if not mudou:
                    return recado
                feitos.append(recado)
                continue
            try:
                recado, mudou = desmarcar_um(conexao, db, codigo, quais, pedido, conferidas)
            except Exception as e:
                # sem o valor de "desmarcado" nenhum outro vai passar: para tudo
                if 'Desmarque no Digifarma' in str(e) and not feitos:
                    raise
                # produto em uso em outro caixa (lock conflict) cai aqui: os
                # outros seguem, e este volta na lista do que ficou de fora
                falhas.append('%s (%s)' % (codigo, ' '.join(str(e).split())[:120]))
                continue
            (feitos if mudou else ja).append(recado if mudou else codigo)
    finally:
        fechar(conexao)

    if varios:
        recado = 'Desmarcados %d de %d produto(s).' % (len(feitos), len(codigos))
        if ja:
            recado += ' Já estavam desmarcados: %s.' % ', '.join(ja[:20])
        if falhas:
            recado += ' Ficaram de fora: %s.' % '; '.join(falhas[:10])
        if feitos:
            recado += ' Para voltar, marque a caixa de novo no cadastro do Digifarma.'
    else:
        recado = feitos[0][:-1] + ('. Para voltar, marque a caixa de novo no '
                                   'cadastro do Digifarma.')
    if not feitos:
        return recado

    # o produto sai da conferência: a tela só reflete isso depois de
    # recalcular, e uma lista que ainda mostra o que foi desmarcado parece
    # que o pedido não funcionou
    try:
        modo_auto(config)
    except Exception as e:
        registrar('Desmarquei, mas a sincronização seguinte falhou: %s' % e)
        # sem isto o produto continua na lista e parece que nada aconteceu
        recado += ' A lista do app só muda na próxima sincronização.'
    return recado


def aplicar_config(config, pedido):
    """Muda uma chave do agente_config.json a pedido do app.

    Só as chaves de CONFIG_REMOTO, e nenhuma delas escreve no Digifarma —
    mudam como o agente LÊ. O valor antigo volta na resposta: mexer na
    configuração de longe só é aceitável se ficar registrado o que era."""
    chave = texto(pedido.get('chave'))

    # A escrita no Digifarma é a única exceção. DESLIGAR de longe vale a
    # qualquer hora e é definitivo. LIGAR de longe também passa, mas sempre
    # com prazo (JANELA_AJUSTE_MINUTOS): fecha sozinha, sem depender de
    # alguém lembrar. (Antes este comentário dizia que ligar era só local;
    # o prazo é o que tornou o ligar de longe aceitável.)
    #
    # Desligar de longe e o prazo não são preciosismo. A escrita foi ligada
    # num dia em que a farmácia estava no servidor, e ficou ligada porque no
    # dia seguinte não estava mais — com os botões que gravam no Digifarma
    # vivos num celular que fica no balcão. Uma trava que não dá para
    # desarmar de longe acaba ficando armada.
    if chave == 'permitir_ajuste_estoque':
        ligar = texto(pedido.get('valor')).lower() in ('true', 'sim', 's', '1', 'on')
        atual_cfg = carregar_config()
        antes_val = bool(atual_cfg.get(chave, False))
        atual_cfg[chave] = ligar

        if ligar:
            # Prazo, sempre. É ele que faz "ligar de longe" ser aceitável:
            # o pior caso deixa de ser "ficou aberto por dias" e passa a ser
            # "ficou aberto até a hora do almoço".
            limite = (datetime.datetime.now()
                      + datetime.timedelta(minutes=JANELA_AJUSTE_MINUTOS))
            atual_cfg['permitir_ajuste_estoque_ate'] = limite.isoformat(timespec='seconds')
            recado = ('Escrita no Digifarma LIGADA até %s (%d minutos). Depois '
                      'disso ela se fecha sozinha — não precisa lembrar de '
                      'desligar.' % (limite.strftime('%H:%M'), JANELA_AJUSTE_MINUTOS))
        else:
            atual_cfg.pop('permitir_ajuste_estoque_ate', None)
            recado = ('Escrita no Digifarma DESLIGADA (estava %s).'
                      % ('ligada' if antes_val else 'desligada'))

        with open(ARQUIVO_CONFIG, 'w', encoding='utf-8') as f:
            json.dump(atual_cfg, f, indent=2, ensure_ascii=False)
        config[chave] = ligar
        config['permitir_ajuste_estoque_ate'] = atual_cfg.get('permitir_ajuste_estoque_ate')
        registrar(recado)
        return recado

    if chave not in CONFIG_REMOTO:
        raise RuntimeError('chave "%s" não pode ser mudada pelo app' % chave)

    bruto = pedido.get('valor')
    tipo = CONFIG_REMOTO[chave]
    if tipo == 'inteiro':
        # numero() devolve 0 para texto que não é número, e aqui isso seria
        # péssimo: "46l08" digitado errado viraria 0 em silêncio, desligando
        # o ajuste sem ninguém perceber. Melhor recusar.
        try:
            valor = int(str(bruto).strip())
        except (TypeError, ValueError):
            raise RuntimeError('%s só aceita número inteiro, e veio "%s"'
                               % (chave, bruto))
        if valor < 0:
            raise RuntimeError('%s não aceita número negativo' % chave)
    elif tipo == 'modo':
        valor = texto(bruto).lower()
        if valor not in ('auto', 'saldo', 'movimento'):
            raise RuntimeError('modo_saldo aceita auto, saldo ou movimento')
    else:
        valor = texto(bruto).upper()

    atual = {}
    if os.path.exists(ARQUIVO_CONFIG):
        with open(ARQUIVO_CONFIG, encoding='utf-8') as f:
            atual = json.load(f)
    antigo = atual.get(chave, CONFIG_PADRAO.get(chave))
    atual[chave] = valor
    with open(ARQUIVO_CONFIG, 'w', encoding='utf-8') as f:
        json.dump(atual, f, indent=2, ensure_ascii=False)
    config[chave] = valor
    return '%s: %s -> %s' % (chave, antigo, valor)


def modo_config(par):
    """--config chave=valor, para não precisar editar JSON à mão.

    Uma vírgula fora do lugar no agente_config.json derruba o agente inteiro,
    e quem está no servidor às pressas não é a pessoa certa para editar JSON.
    Aceita as chaves do app mais permitir_ajuste_estoque — essa só por aqui,
    porque ligar a escrita no Digifarma tem que ser um ato local."""
    if '=' not in texto(par):
        print('Use assim: --config transmitido_ate_venda=46108')
        print('Chaves: %s, permitir_ajuste_estoque'
              % ', '.join(sorted(CONFIG_REMOTO)))
        return False

    chave, _, bruto = texto(par).partition('=')
    chave, bruto = chave.strip(), bruto.strip()
    config = carregar_config()

    if chave == 'permitir_ajuste_estoque':
        valor = bruto.lower() in ('true', 'sim', 's', '1', 'on')
        antigo = config.get(chave, False)
        config[chave] = valor
        # LIGAR AQUI É SEM PRAZO, e isso precisava de uma linha para ser
        # verdade. O app liga com prazo de uma hora e grava a hora em
        # permitir_ajuste_estoque_ate. Se alguém tivesse ligado pelo app antes,
        # esse prazo continuava no arquivo — e o "sem prazo" do servidor
        # vencia junto com ele, calado, no meio da tarde.
        #
        # A farmácia pediu a porta aberta e vai embora do servidor: prazo que
        # ninguém sabe que existe é a pior forma de a porta fechar.
        prazo_antigo = texto(config.pop('permitir_ajuste_estoque_ate', ''))
        with open(ARQUIVO_CONFIG, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        print('permitir_ajuste_estoque: %s -> %s' % (antigo, valor))
        if prazo_antigo:
            print('Havia um prazo gravado (%s), de uma liberação feita pelo '
                  'app. Apaguei: ligar aqui é sem prazo.' % prazo_antigo)
        if valor:
            print('A escrita no Digifarma está LIGADA, SEM PRAZO: o app pode')
            print('zerar lote negativo e gravar contagem, de qualquer celular,')
            print('até alguém desligar. Toda alteração fica registrada.')
        return True

    try:
        print(aplicar_config(config, {'chave': chave, 'valor': bruto}))
    except Exception as e:
        print('Não deu: %s' % e)
        return False
    return True


LOG_AGENTE_DIAS = 7
LOG_AGENTE_POR_DIA = 80       # por dia, não no total: o dia do envio não some
LOG_AGENTE_LARGURA = 200      # 7 dias x 80 x 200 fica abaixo de LIMITE_TEXTO
CARIMBO_DO_LOG = re.compile(r'^\[(\d{2})/(\d{2})/(\d{4}) (\d{2}):\d{2}:\d{2}\] ?(.*)$')
LINHA_QUE_IMPORTA = re.compile(r'(?i)arquivad|erro|falh|traceback|exce|não consegui|nao consegui')


def mascarar_log(linha):
    """O log não deveria ter dado pessoal nem segredo; se algum escapou,
    não sai do servidor por aqui. Rede de segurança: tapa o que tem cara de
    segredo, sem garantir que pega tudo."""
    linha = re.sub(r'[\w.+-]+@[\w-]+\.[\w.-]+', '[e-mail]', linha)
    linha = re.sub(r'(?i)\b(senha|password|passwd|token|secret|auth|bearer|private_key)\b'
                   r'(["\']?\s*[=:]?\s*["\']?)([^\s"\',;&}]+)', r'\1\2[oculto]', linha)
    linha = re.sub(r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])', '[hash]', linha)
    linha = re.sub(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|(?<!\d)\d{14}(?!\d)', '[CNPJ]', linha)
    linha = re.sub(r'\d{3}\.\d{3}\.\d{3}-\d{2}|(?<!\d)\d{11}(?!\d)', '[CPF]', linha)
    return linha


def datas_do_alvo(alvo, hoje=None):
    """'14/10', '14/10/2026', '2026-10-14' ou vários separados por espaço ou
    vírgula. Sem data: os últimos LOG_AGENTE_DIAS dias."""
    hoje = hoje or datetime.date.today()
    datas = set()
    for d, m, a in re.findall(r'(\d{1,2})/(\d{1,2})(?:/(\d{4}))?', alvo or ''):
        try:
            datas.add(datetime.date(int(a or hoje.year), int(m), int(d)))
        except ValueError:
            pass
    for a, m, d in re.findall(r'(\d{4})-(\d{2})-(\d{2})', alvo or ''):
        try:
            datas.add(datetime.date(int(a), int(m), int(d)))
        except ValueError:
            pass
    if not datas:
        datas = {hoje - datetime.timedelta(days=i) for i in range(LOG_AGENTE_DIAS)}
    return datas


def faixas_de_horas(horas):
    """[3, 4, 5, 9] -> '03h às 05h, 09h'"""
    faixas, inicio, fim = [], None, None
    for h in sorted(horas):
        if inicio is not None and h == fim + 1:
            fim = h
            continue
        if inicio is not None:
            faixas.append((inicio, fim))
        inicio = fim = h
    if inicio is not None:
        faixas.append((inicio, fim))
    return ', '.join('%02dh' % a if a == b else '%02dh às %02dh' % (a, b) for a, b in faixas)


def modo_log_agente(config, alvo='', caminho=None, agora=None):
    """O agente.log dos dias pedidos: por dia, as horas em que o agente não
    deixou nenhuma linha (não rodou), e tudo que ele contou fora as
    "Fila vazia." de 5 em 5 minutos. Responde "o agente estava rodando no
    dia do envio? arquivou o XML?" sem ir ao servidor."""
    caminho = caminho or ARQUIVO_LOG
    agora = agora or datetime.datetime.now()
    datas = {d for d in datas_do_alvo(alvo, agora.date()) if d <= agora.date()}
    if not os.path.exists(caminho):
        print('Não achei o log do agente em %s.' % caminho)
        return False

    por_hora = {d: {} for d in datas}
    fila_vazia = {d: 0 for d in datas}
    # um bloco é a linha com carimbo mais as sem carimbo que vêm depois
    # (um traceback). A mesma mensagem no mesmo dia aparece uma vez, com
    # quantas vezes e a hora da primeira.
    blocos, vezes = {d: [] for d in datas}, {}
    atual, dia = None, None

    def fechar_bloco(b):
        if not b:
            return
        chave = (b[0], '\n'.join(b[2]))
        if chave in vezes:
            vezes[chave][1] += 1
        else:
            vezes[chave] = [b[1], 1]
            blocos[b[0]].append(chave)

    with open(caminho, encoding='utf-8', errors='replace') as f:
        for bruta in f:
            bruta = bruta.rstrip('\r\n')
            m = CARIMBO_DO_LOG.match(bruta)
            if not m:
                if atual and bruta.strip():
                    atual[2].append(bruta)
                    atual[1].append(bruta)
                continue
            fechar_bloco(atual)
            atual = None
            try:
                dia = datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                continue
            if dia not in datas:
                continue
            hora = int(m.group(4))
            por_hora[dia][hora] = por_hora[dia].get(hora, 0) + 1
            if m.group(5).strip() == 'Fila vazia.':
                fila_vazia[dia] += 1
                continue
            atual = (dia, [bruta], [m.group(5).strip()])
    fechar_bloco(atual)

    print('LOG DO AGENTE — %s' % ', '.join(br(d.isoformat()) for d in sorted(datas)))
    print('=' * 78)
    print('Arquivo: %s' % caminho)
    print()
    print('POR DIA (o agente passa de 5 em 5 minutos: hora sem linha = não rodou)')
    for d in sorted(datas):
        horas = por_hora[d]
        if not horas:
            print('  %s  NENHUMA linha: o agente não rodou neste dia.' % br(d.isoformat()))
            continue
        # a hora corrente só conta depois de dar tempo de uma passagem
        ultima = 23 if d < agora.date() else (agora.hour if agora.minute >= 10 else agora.hour - 1)
        sem = [h for h in range(0, ultima + 1) if h not in horas]
        print('  %s  %d linha(s), %d "Fila vazia."%s' % (
            br(d.isoformat()), sum(horas.values()), fila_vazia[d],
            ('  SEM NADA: %s' % faixas_de_horas(sem)) if sem else '  todas as horas'))

    print()
    print('O QUE ELE CONTOU (sem as "Fila vazia."; repetida no dia, uma vez;')
    print('por dia, as de erro/arquivado e as %d mais recentes)' % LOG_AGENTE_POR_DIA)
    for d in sorted(datas):
        chaves = blocos[d]
        if not chaves:
            continue
        importa = [c for c in chaves if LINHA_QUE_IMPORTA.search(c[1])]
        ja = set(importa)
        resto = [c for c in chaves if c not in ja]
        sobra = max(0, LOG_AGENTE_POR_DIA - len(importa))
        mostrar = set(importa[-LOG_AGENTE_POR_DIA:]) | set(resto[-sobra:] if sobra else [])
        fora = len(chaves) - len(mostrar)
        print()
        print('  %s%s' % (br(d.isoformat()), (' (%d mensagem(ns) mais antigas ficaram de fora)' % fora) if fora else ''))
        for c in chaves:
            if c not in mostrar:
                continue
            linhas, n = vezes[c]
            for idx, l in enumerate(linhas[:12]):
                l = mascarar_log(l)
                if len(l) > LOG_AGENTE_LARGURA:
                    l = l[:LOG_AGENTE_LARGURA] + '…'
                if idx == 0 and n > 1:
                    l += '  (+%d vez(es) no dia)' % (n - 1)
                print('  ' + l)
            if len(linhas) > 12:
                print('    … mais %d linha(s)' % (len(linhas) - 12))
    if not any(blocos.values()):
        print('  nada.')
    return True


def texto_do_modo(funcao, *argumentos):
    """Roda um dos modos de linha de comando e devolve o que ele imprimiria.

    Os modos foram escritos para o terminal; em vez de duplicá-los numa
    versão "para o app", captura-se a saída. Assim o que aparece no celular
    é exatamente o que apareceria no servidor — sem duas verdades."""
    import contextlib
    import io
    balde = io.StringIO()
    with contextlib.redirect_stdout(balde):
        funcao(*argumentos)
    return balde.getvalue()


RELATORIOS = {
    'tarefas': lambda config, alvo: texto_do_modo(modo_tarefas, config),
    'negativos': lambda config, alvo: texto_do_modo(modo_negativos, config, alvo),
    'comparacao': lambda config, alvo: texto_do_modo(modo_comparacao, config, alvo),
    'resumo': lambda config, alvo: texto_do_modo(modo_resumo, config),
    'inventario': lambda config, alvo: texto_do_modo(modo_inventario, config),
    'produto': lambda config, alvo: texto_do_modo(modo_produto, config, alvo),
    'saldo': lambda config, alvo: texto_do_modo(modo_investigar_lote, config, alvo),
    'colunas': lambda config, alvo: texto_do_modo(modo_colunas, config, alvo or 'LOTES'),
    'totais': lambda config, alvo: texto_do_modo(modo_totais, config, alvo),
    'receitas': lambda config, alvo: texto_do_modo(modo_receitas, config, alvo),
    'pendentes': lambda config, alvo: texto_do_modo(modo_pendentes, config),
    'ponteiro': lambda config, alvo: texto_do_modo(modo_ponteiro, config),
    'login_sngpc': lambda config, alvo: texto_do_modo(modo_login_sngpc, config),
    'retorno_anvisa': lambda config, alvo: texto_do_modo(modo_retorno_anvisa, config),
    'log_anvisa': lambda config, alvo: texto_do_modo(modo_log_anvisa, config, alvo),
    'xml': lambda config, alvo: texto_do_modo(modo_buscar_xml, config, alvo),
    'log_agente': lambda config, alvo: texto_do_modo(modo_log_agente, config, alvo),
}

LIMITE_TEXTO = 120000    # o relatório inteiro cabe; o corte é rede de segurança
LIMITE_HTML = 600000


def publicar_relatorio(db, acao, texto_saida, extras=None):
    """Grava o relatório em farmacia/relatorios/<acao>, para o app mostrar."""
    corpo = {
        'texto': texto_saida[:LIMITE_TEXTO],
        'cortado': len(texto_saida) > LIMITE_TEXTO,
        'em': datetime.datetime.now().isoformat(timespec='seconds'),
    }
    corpo.update(extras or {})
    db.reference('farmacia/relatorios/%s' % acao).set(corpo)


def atender_pedido(config, db, pedido):
    """Um pedido do app. Devolve o recado que vai para a tela."""
    acao = texto(pedido.get('acao'))
    alvo = texto(pedido.get('texto'))

    if acao in ('sincronizar_vendas', 'atualizar_envio'):
        modo_auto(config, usar_envio=(acao == 'atualizar_envio'))
        return 'Sincronização concluída.'

    if acao == 'atualizar_agente':
        # a aba Servidor lê a versão do inventário, que só é republicado na
        # sincronização de hora em hora: sem isto, o botão atualizava e a tela
        # seguia mostrando o arquivo antigo por até uma hora (16/10)
        try:
            recado = atualizar_agente(config)
        except Exception as e:
            guardar_resultado_atualizacao(False, e, 'botão')
            publicar_versao(db)
            raise
        guardar_resultado_atualizacao(True, recado, 'botão')
        publicar_versao(db)
        return recado

    if acao == 'anvisa':
        return abrir_anvisa(config)

    if acao == 'arrumar_tarefa_anvisa':
        return arrumar_tarefa_anvisa(config)

    if acao == 'zerar_negativos':
        return zerar_negativos(config, db, pedido)

    if acao == 'ajustar_lote':
        return ajustar_lote(config, db, pedido)

    if acao == 'desmarcar_controlado':
        return desmarcar_controlado(config, db, pedido)

    if acao == 'testar_aviso':
        tokens = tokens_de_aviso(db)
        if not tokens:
            return 'Nenhum celular com avisos ligados. Ligue no app, aba Servidor.'
        entregues = enviar_aviso(db, 'Teste de aviso',
                                 'Os avisos deste celular estão funcionando.', tokens)
        return 'Aviso de teste entregue a %d de %d celular(es).' % (entregues, len(tokens))

    if acao == 'hashes_anvisa':
        hashes = receber_hashes_do_site(alvo)
        if not hashes:
            raise RuntimeError('não achei nenhum hash (32 letras e números) no texto colado')
        # a sincronização completa consulta a API e publica nos Aceites
        modo_auto(config)
        return resumo_dos_hashes(hashes)

    if acao == 'pasta_rede':
        return guardar_pasta_rede(config, alvo, texto(pedido.get('senha')))

    if acao == 'config':
        recado = aplicar_config(config, pedido)
        # a mudança só aparece nos números depois de recalcular
        modo_auto(config)
        return recado

    if acao in RELATORIOS:
        saida = RELATORIOS[acao](config, alvo)
        extras = {'filtro': alvo} if alvo else {}
        if acao == 'comparacao':
            caminho = os.path.join(
                PASTA, 'comparacao_%s.html' % datetime.date.today().isoformat())
            try:
                with open(caminho, encoding='utf-8') as f:
                    html = f.read()
                if len(html) <= LIMITE_HTML:
                    extras['html'] = html
                else:
                    extras['htmlGrande'] = len(html)
            except Exception as e:
                registrar('Não consegui ler a folha para publicar: %s' % e)
        publicar_relatorio(db, acao, saida, extras)
        return 'Relatório "%s" pronto.' % acao

    raise RuntimeError('não sei atender "%s"' % acao)


def modo_fila(config):
    """Atende os botões do app E atualiza as vendas. Roda de 5 em 5 minutos."""
    db = conectar_firebase(config)

    # antes de qualquer outra coisa: se houver versao nova no GitHub, troca
    # agora, e a proxima volta (5 min) ja roda com ela.
    atualizar_sozinho(config, db)

    # antes da fila: as vendas sobem toda vez, mesmo sem ninguém pedir nada.
    # É isto que faz o acompanhamento ser de 5 em 5 minutos sem obrigar a
    # sincronização completa, que é cara e roda de hora em hora.
    try:
        publicar_vendas_recentes(config, db)
    except Exception as e:
        if erro_de_permissao(e):
            registrar(recado_de_permissao(config))
        registrar('Não consegui publicar as vendas recentes: %s' % e)

    # o aceite é marcado no app, à mão: não depende do Digifarma estar de pé
    try:
        avisar_aceites(db)
    except Exception as e:
        registrar('Não consegui avisar os aceites: %s' % e)

    # a ponte da cotação mora no mesmo servidor: o vigia dela, uma vez
    try:
        recado = garantir_vigia_ponte()
        if recado:
            registrar(recado)
    except Exception as e:
        registrar('Não consegui criar o vigia da ponte: %s' % e)

    ref = db.reference('farmacia/comando')
    pedido = ref.get()
    if not pedido or pedido.get('estado') != 'pendente':
        registrar('Fila vazia.')
        return

    acao = pedido.get('acao')
    pedido = dict(pedido)  # a senha é lida desta cópia, depois de sair do Firebase
    # o que não pode ficar no Firebase: a senha do compartilhamento e os
    # hashes colados do site. Lidos desta cópia, saem do pedido na hora e
    # ficam só no servidor. Sem conseguir apagar, não atende: o pedido fica
    # pendente e a próxima volta tenta de novo.
    apagar = {c: None for c in ('senha',) if pedido.get(c) is not None}
    if acao == 'hashes_anvisa' and pedido.get('texto'):
        apagar['texto'] = None
    if apagar:
        try:
            ref.update(apagar)
        except Exception as e:
            registrar('Não consegui apagar do pedido o dado que não fica no Firebase (%s); fica para a próxima volta.'
                      % type(e).__name__)
            return
    registrar('Atendendo "%s" pedido por %s.' % (acao, pedido.get('pedidoPor')))
    try:
        recado = atender_pedido(config, db, pedido)
        registrar(recado)
        ref.update({
            'estado': 'concluido',
            'mensagem': recado[:300],
            'concluidoEm': datetime.datetime.now().isoformat(timespec='seconds'),
        })
    except Exception as e:
        registrar('Falhou: %s' % e)
        ref.update({
            'estado': 'erro',
            'mensagem': str(e)[:300],
            'concluidoEm': datetime.datetime.now().isoformat(timespec='seconds'),
        })
        raise


def modo_schema(config):
    """Confere se as tabelas que as consultas usam existem na base."""
    conexao = conectar_firebird(config)
    try:
        existentes = {linha['RDB$RELATION_NAME'].strip().upper() for linha in consultar(
            conexao,
            "SELECT RDB$RELATION_NAME FROM RDB$RELATIONS WHERE RDB$SYSTEM_FLAG = 0")}
        faltando = [t for t in TABELAS_ESPERADAS if t not in existentes]
        for tabela in TABELAS_ESPERADAS:
            print(('  OK   ' if tabela in existentes else '  FALTA') + '  ' + tabela)

        if 'LOTES' in existentes:
            try:
                info = detectar_coluna_saldo(conexao, config)
                print('\n  coluna de saldo em LOTES: %s (modo %s)'
                      % (info['coluna'], info['modo']))
                print('  expressão somada: SUM(%s)' % montar_expressao_saldo(info))
                if info['modo'] == 'movimento':
                    print('  -> a coluna é quantidade de movimento, não saldo:')
                    print('     o saldo desconta vendas (ITEM_VENDAS_LOTES) e perdas.')
                    print('     Confira um lote com: python agente_auto.py --saldo NOME')
            except Exception as e:
                print('\n  %s' % e)

        if 'INVENTARIO_SNGPC' in existentes:
            campos = colunas_da_tabela(conexao, 'INVENTARIO_SNGPC')
            print('  colunas de INVENTARIO_SNGPC: %s' % ', '.join(campos))
            print('  colunas escolhidas: %s' % ', '.join(
                '%s=%s' % (k, escolher_campo(campos, r) or '(nenhuma)')
                for k, r in CAMPOS_INVENTARIO.items()))
        else:
            print('\n  INVENTARIO_SNGPC não existe ainda — ela só aparece depois')
            print('  que o Anvisa.exe rodar uma vez e trazer o inventário do site.')

        if faltando:
            print('\nTabelas parecidas na base, para ajustar o bloco CONSULTAS:')
            for t in faltando:
                raiz = t.split('_')[0][:5]
                parecidas = sorted(x for x in existentes if raiz in x)[:8]
                print('  %s -> %s' % (t, ', '.join(parecidas) or 'nenhuma'))
        else:
            print('\nTodas as tabelas esperadas existem.')
        return not faltando
    finally:
        fechar(conexao)


NOME_DE_CAMPO = re.compile(r'^[A-Z][A-Z0-9_$]*$')

# O que conta como "vazio" neste diagnóstico. Zero entra na lista de
# propósito: CONF_VENDEDOR_ID = 0 ou um sinalizador em 0 é campo não
# preenchido, e é justamente a diferença que se está procurando.
VAZIOS = ('', '0', '0.0', '0.00', 'NONE', 'NULL')


def preenchido(valor):
    if valor is None:
        return False
    return str(valor).strip().upper() not in VAZIOS


def modo_receitas(config, filtro):
    """Mostra, venda por venda, QUE COLUNAS de VENDAS_PSICOTROPICOS estão
    preenchidas — nunca o que está escrito nelas.

    Existe por causa de um erro que a farmácia pegou: o app dizia que todas
    as receitas do dia tinham sido lançadas, e não tinham. O agente testava
    "existe linha em VENDAS_PSICOTROPICOS", e o Digifarma cria essa linha
    junto com a venda — a linha nasce vazia e recebe os dados da receita
    depois. Existir não prova nada; faltar é que prova.

    Para consertar o critério é preciso saber qual coluna se preenche só
    quando a receita é lançada. Esta é a ferramenta que responde isso: a
    coluna candidata é a que aparece preenchida em UMAS vendas e vazia em
    outras, e a farmácia sabe quais foram as que ela lançou.

    A tabela guarda paciente, comprador e médico. Por isso o relatório sai
    em 'tem'/'não tem' e nenhum valor é impresso — ele vai para o Firebase,
    e dado de paciente não sobe."""
    try:
        dias = int(str(filtro).strip()) if str(filtro).strip() else 3
    except ValueError:
        print('--receitas recebe o número de dias, e veio "%s".' % filtro)
        return False
    dias = max(1, min(dias, 60))

    conexao = conectar_firebird(config)
    try:
        campos = [c for c in colunas_da_tabela(conexao, 'VENDAS_PSICOTROPICOS')
                  if NOME_DE_CAMPO.match(c)]
        if not campos:
            print('Não achei a tabela VENDAS_PSICOTROPICOS.')
            return False

        # apelidos C1..Cn: nome de campo prefixado estoura os 31 caracteres
        # de identificador do Firebird, e aí a consulta inteira morre
        apelidos = ['C%d' % (i + 1) for i in range(len(campos))]
        sql = CONSULTAS['receitas_diagnostico'].replace(
            '{COLUNAS}',
            ', '.join('VP.%s AS %s' % (c, a) for c, a in zip(campos, apelidos)))

        corte = (datetime.date.today() - datetime.timedelta(days=dias)).isoformat()
        linhas = consultar(conexao, sql, (corte,))
        if not linhas:
            print('Nenhuma venda de controlado nos últimos %d dias.' % dias)
            return False

        print('VENDAS_PSICOTROPICOS — o que está preenchido, últimos %d dias' % dias)
        print('%d linhas (uma por item de venda de controlado)\n' % len(linhas))
        print('Nenhum valor é impresso: a tabela tem paciente, comprador e')
        print('médico, e este relatório sobe para o Firebase. Zero e vazio')
        print('contam como não preenchido.\n')

        apelido_de = dict(zip(campos, apelidos))
        contagem = dict.fromkeys(campos, 0)
        sem_linha = 0
        for linha in linhas:
            # LEFT JOIN sem par devolve NULL em todas as colunas: é assim
            # que se distingue "não tem linha" de "tem linha vazia"
            if all(linha.get(a) is None for a in apelidos):
                sem_linha += 1
                continue
            for campo in campos:
                if preenchido(linha.get(apelido_de[campo])):
                    contagem[campo] += 1

        com_linha = len(linhas) - sem_linha
        print('SEM NENHUMA LINHA em VENDAS_PSICOTROPICOS: %d de %d' % (sem_linha, len(linhas)))
        print('(essas a receita com certeza não foi lançada)\n')

        variaveis = [c for c in campos if 0 < contagem[c] < com_linha]
        sempre = [c for c in campos if com_linha and contagem[c] == com_linha]
        nunca = [c for c in campos if contagem[c] == 0]

        print('== CANDIDATAS: preenchidas em umas vendas e vazias em outras ==')
        print('(é entre estas que está o "a receita foi lançada")')
        if variaveis:
            for c in variaveis:
                print('  %-32s %4d de %d' % (c, contagem[c], com_linha))
        else:
            print('  nenhuma — todas as linhas existentes estão iguais')
        print('')

        print('sempre preenchidas (%d): %s' % (len(sempre), ', '.join(sempre) or '-'))
        print('nunca preenchidas  (%d): %s' % (len(nunca), ', '.join(nunca) or '-'))
        print('')

        if not variaveis:
            print('Sem coluna candidata não dá para melhorar o critério com')
            print('esta amostra. Rode de novo com mais dias: --receitas 15')
            return True

        print('== VENDA POR VENDA ==')
        for i, c in enumerate(variaveis):
            print('  coluna %d = %s' % (i + 1, c))
        print('')
        print('  venda    quando       produto                        colunas')
        for linha in linhas:
            vazia = all(linha.get(a) is None for a in apelidos)
            marcas = 'sem linha' if vazia else ''.join(
                'X' if preenchido(linha.get(apelido_de[c])) else '.'
                for c in variaveis)
            quando = linha.get('QUANDO')
            # dia e hora bastam, e cabem na coluna: o ISO inteiro empurra o
            # resto da linha e a leitura na tela do celular se perde
            curto = (quando.strftime('%d/%m %H:%M')
                     if isinstance(quando, datetime.datetime)
                     else texto_hora(quando)[:11])
            print('  %-8s %-12s %-30s %s' % (
                texto(linha.get('VENDA')), curto,
                texto(linha.get('PRODUTO'))[:30], marcas))

        print('')
        print('Confira contra o que a farmácia sabe: pegue uma venda que VOCÊ')
        print('lançou e uma que não lançou, e veja qual coluna muda entre as')
        print('duas. Essa é a que o agente tem que testar.')
        return True
    finally:
        fechar(conexao)


def modo_colunas(config, tabela):
    """Lista as colunas de uma tabela — para conferir um nome sem abrir o IBExpert."""
    conexao = conectar_firebird(config)
    try:
        campos = colunas_da_tabela(conexao, tabela)
        if not campos:
            print('Tabela %s não encontrada.' % tabela.upper())
            return False
        print('%s:' % tabela.upper())
        for c in campos:
            print('  ' + c)
        return True
    finally:
        fechar(conexao)


# colunas de LOTES que ajudam a ler uma linha crua no relatório --saldo,
# quando existem nesta instalação
COLUNAS_LINHA_CRUA = ('LOTE_ID', 'PRODUTO_ID', 'CAB_NOTA_ID', 'LOTE_FABRICACAO',
                      'LOTE_VENCIMENTO', 'CANCELADO')


def variantes_do_filtro(filtro):
    """O texto procurado e as grafias com O trocado por 0 e vice-versa.
    A ANVISA tem 5O7408 (letra O) e a tela do Digifarma mostra 507408:
    procurar só uma grafia esconderia as linhas da outra."""
    alvo = str(filtro or '').strip().upper()
    variantes = [alvo]
    for trocado in (alvo.replace('O', '0'), alvo.replace('0', 'O')):
        if trocado not in variantes:
            variantes.append(trocado)
    return variantes


def modo_conferir_saldo(config, filtro):
    """Mostra, para os lotes que casam com o texto, COMO o saldo foi apurado:
    as linhas cruas de LOTES, a soma de cada coluna candidata, as baixas e o
    que a ANVISA tem. É com isto que se confere o número contra a tela do
    Digifarma antes de confiar no app."""
    conexao = conectar_firebird(config)
    try:
        info = detectar_coluna_saldo(conexao, config)
        print('coluna de saldo: %s (modo %s)' % (info['coluna'], info['modo']))
        print('expressão somada: SUM(%s)\n' % montar_expressao_saldo(info))

        candidatas = [c for c in (COLUNAS_SALDO + COLUNAS_MOVIMENTO) if c in info['campos']]
        colunas = ['NUM_LOTE'] + candidatas
        if 'ENTRADA_SAIDA' in info['campos']:
            colunas.append('ENTRADA_SAIDA')
        # para listar as linhas cruas: com a soma só, não dá para ver QUAL
        # linha deixa o lote 1 abaixo da tela (bupropiona 5O7408, 06/11:
        # 3 linhas somando 9, a tela Controle de Lotes mostrando 10)
        extras = [c for c in COLUNAS_LINHA_CRUA if c in info['campos'] and c not in colunas]
        colunas += extras
        sql = CONSULTAS['lotes_detalhe'].replace(
            '{COLUNAS}', ', '.join('L.%s' % c for c in colunas))

        linhas, vistos = [], set()
        for variante in variantes_do_filtro(filtro):
            alvo = '%' + variante + '%'
            for linha in consultar(conexao, sql, (alvo, alvo, alvo)):
                marca = linha.get('LOTE_ID')
                if marca is None:
                    marca = tuple(sorted((k, str(v)) for k, v in linha.items()))
                if marca in vistos:
                    continue
                vistos.add(marca)
                linhas.append(linha)
        if not linhas:
            print('Nenhum lote casa com "%s".' % filtro)
            return False

        baixas = baixas_por_lote(conexao)
        por_lote = {}
        for linha in linhas[:4000]:
            chave = (so_digitos(linha.get('REGISTRO_MS')), texto(linha.get('NUM_LOTE')).upper())
            grupo = por_lote.setdefault(chave, {
                'produto': texto(linha.get('PRODUTO')), 'linhas': 0,
                'entradas': 0.0, 'saidas': 0.0,
                'colunas': dict.fromkeys(candidatas, 0.0),
                'cruas': [],
            })
            grupo['linhas'] += 1
            grupo['cruas'].append(linha)
            saida = texto(linha.get('ENTRADA_SAIDA')).upper() == 'S'
            for c in candidatas:
                grupo['colunas'][c] += numero(linha.get(c))
            quantidade = numero(linha.get(info['coluna']))
            grupo['saidas' if saida else 'entradas'] += quantidade

        saldo_anvisa, inventario_em, campos_anvisa, fora_do_criterio = ler_inventario_anvisa(conexao)
        print('inventário da ANVISA: %d lote(s), colunas %s, carimbo %s' % (
            len(saldo_anvisa),
            ', '.join('%s=%s' % (k, v) for k, v in sorted((campos_anvisa or {}).items()) if v)
            or '(nenhuma reconhecida)',
            inventario_em or '(sem data)'))
        if fora_do_criterio:
            print('  (%d linha(s) fora do critério psicotrópico/antimicrobiano)'
                  % fora_do_criterio)
        print('')

        ordenados = sorted(por_lote.items(), key=lambda x: -abs(x[1]['entradas']))
        if len(ordenados) > 40:
            print('%d lotes casam com "%s"; mostrando os 40 maiores.\n'
                  % (len(ordenados), filtro))
        for chave, g in ordenados[:40]:
            print('%s  |  M.S. %s  |  lote %s' % (g['produto'], chave[0] or '—', chave[1] or '—'))
            print('  linhas em LOTES: %d   entradas %g   saídas %g'
                  % (g['linhas'], g['entradas'], g['saidas']))
            print('  somas por coluna: %s'
                  % ', '.join('%s=%g' % (c, v) for c, v in g['colunas'].items()))
            mostrar = [c for c in colunas if c != 'NUM_LOTE']
            for crua in g['cruas'][:30]:
                print('    linha: lote %s  %s' % (
                    texto(crua.get('NUM_LOTE')) or '—',
                    '  '.join('%s=%s' % (c, '—' if crua.get(c) is None else texto(crua.get(c)))
                              for c in mostrar)))
            baixado = baixas.get(chave, 0.0)
            # a conta aqui tem que ser a MESMA de montar_expressao_saldo:
            # no modo 'saldo' a linha de saída não é saldo e fica de fora
            saldo = g['entradas']
            if info['modo'] == 'movimento':
                print('  baixas fora de LOTES (vendas + perdas): %g' % baixado)
                saldo -= g['saidas'] + baixado
            print('  SALDO PUBLICADO: %g     ANVISA: %g'
                  % (round(saldo, 3), round(saldo_anvisa.get(chave, 0.0), 3)))
            # a tela do Digifarma mostra o produto, não o lote
            irmaos = [c for c in por_lote if c[0] == chave[0]]
            if len(irmaos) > 1:
                print('  este M.S. tem %d lotes; a tela do Digifarma soma todos\n'
                      % len(irmaos))
            else:
                print('')
        print('Se o SALDO PUBLICADO não bater com a tela do Digifarma, fixe a coluna')
        print('certa em agente_config.json ("coluna_saldo" e "modo_saldo").')
        return True
    finally:
        fechar(conexao)


TIPO_NA_FILA = {'vendas': 'venda', 'entradas': 'entrada', 'perdas': 'perda',
                 'transferencias': 'transferência'}


def alvo_do_lote(filtro):
    """Separa M.S. e lote do que chegou do app ou da linha de comando.

    O app manda "MS|LOTE": o lote vai inteiro depois da barra, porque lote
    pode ter só dígitos, barra ou espaço, e nenhuma heurística acerta isso.
    Digitado à mão: "MS LOTE" quando o primeiro pedaço tem cara de M.S. (9 ou
    mais dígitos, sem letra); um pedaço só vale como lote OU M.S.

    Devolve (ms, lote, so_um) — so_um quando não dá para saber qual dos dois
    é, e aí o pedaço casa com qualquer um."""
    filtro = texto(filtro).strip()
    if '|' in filtro:
        ms, lote = filtro.split('|', 1)
        return so_digitos(ms), lote.strip().upper(), False
    partes = filtro.split(None, 1)
    if len(partes) == 2 and len(so_digitos(partes[0])) >= 9 \
            and not re.search(r'[A-Za-z]', partes[0]):
        return so_digitos(partes[0]), partes[1].strip().upper(), False
    return '', filtro.upper(), True


def lote_frouxo(lote):
    """Só letra e número, sem zero à esquerda: '00036467' e '36467' são o
    mesmo lote escrito de dois jeitos (a mesma régua do chave_frouxa)."""
    return ''.join(c for c in texto(lote).upper() if c.isalnum()).lstrip('0')


def lote_procurado(item, filtro):
    """O item do Saldo casa com o lote (e o M.S., se veio) que a farmácia
    pediu. Sem LIKE: aqui é UM lote."""
    ms, lote, so_um = alvo_do_lote(filtro)
    if not lote:
        return False
    if so_um:
        return (lote_frouxo(item.get('lote')) == lote_frouxo(lote)
                or (len(so_digitos(lote)) >= 9 and so_digitos(item.get('ms')) == so_digitos(lote)))
    return (lote_frouxo(item.get('lote')) == lote_frouxo(lote)
            and (not ms or so_digitos(item.get('ms')) == ms))


def fila_do_lote(dados, chave):
    """As linhas da fila (o que ainda não subiu, pelo ponteiro) de UM lote:
    [(data, tipo, nº, quantidade com sinal)], na ordem em que aconteceram."""
    fila = []
    for tipo, linhas in (dados.get('pendentes') or {}).items():
        sinal = 1 if tipo == 'entradas' else -1
        for p in linhas or []:
            if (so_digitos(p.get('ms')), texto(p.get('lote')).upper()) == chave:
                fila.append((texto(p.get('data'))[:10], tipo, p.get('id'),
                             sinal * numero(p.get('quantidade'))))
    return sorted(fila, key=lambda x: (x[0], str(x[2])))


def veredito_do_lote(item, dados, analise, fila):
    """O que dá para afirmar do lote com Digifarma IGUAL à foto do SNGPC e
    movimento pendente — o caso "está igual e o app diz que está errado".

    Devolve (código, corte): 'aviso_falso' com o número da venda até onde o
    site já recebeu, 'acaso', 'em_aberto', ou (None, None) quando o lote não
    é desse caso. A mesma conta serve ao relatório do lote e ao Saldo de
    toda sincronização, para as duas telas nunca discordarem.

    Só se fala em ponteiro quando a conta usou a FILA e o movimento do lote
    é inteiro de vendas da fila, com número: na base 'foto' o ponteiro não
    entra na conta, e entrada ou perda na mistura não se resolve olhando a
    sequência de vendas."""
    movido = numero(item.get('movimentoDesdeEnvio'))
    if not (numero(item.get('diferenca')) and movido
            and numero(item.get('saldoDigifarma')) == numero(item.get('saldoSngpc'))):
        return None, None
    situacao, faltam, corte, ja = analise
    chave = (so_digitos(item.get('ms')), texto(item.get('lote')).upper())
    ids = sorted(int(numero(x[2])) for x in fila if x[2])
    so_vendas = (dados.get('baseDaCorrecao', 'fila') == 'fila' and fila
                 and len(ids) == len(fila)
                 and all(x[1] == 'vendas' for x in fila)
                 and round(sum(x[3] for x in fila), 3) == round(movido, 3))
    if so_vendas and situacao == 'atrasado' and corte is not None and max(ids) <= corte:
        return 'aviso_falso', corte
    if so_vendas and situacao == 'coincidencia' and chave in ja \
            and faltam and min(ids) > min(faltam):
        return 'acaso', None
    return 'em_aberto', None


def analise_da_fila(dados):
    """(situação, faltam, corte, lotes que já batem) — o analisar_ponteiro
    uma vez só, para todos os lotes."""
    situacao, _, faltam, corte = analisar_ponteiro(dados)
    ja = {(c[0], c[1]) for c in ((dados.get('inventario') or {}).get('lotesJaNaAnvisa') or [])}
    return situacao, faltam, corte, ja


def anotar_vereditos(dados):
    """Grava em cada lote do Saldo o veredito do caso "iguais com movimento",
    para o app mostrar sem ninguém precisar pedir relatório."""
    analise = analise_da_fila(dados)
    for i in dados.get('itens') or []:
        # a fila varre todos os pendentes: só para o lote que é do caso
        if not (numero(i.get('diferenca')) and numero(i.get('movimentoDesdeEnvio'))
                and numero(i.get('saldoDigifarma')) == numero(i.get('saldoSngpc'))):
            continue
        chave = (so_digitos(i.get('ms')), texto(i.get('lote')).upper())
        codigo, corte = veredito_do_lote(i, dados, analise, fila_do_lote(dados, chave))
        if codigo:
            i['veredito'] = codigo
            if corte is not None:
                i['vereditoCorte'] = corte


def explicar_lote(dados, filtro):
    """Para um lote do Saldo: a conta que o app fez, o movimento que entrou
    nela e o que isso quer dizer. Trabalha só com o que o montar_inventario
    devolve — por isso dá para testar sem banco.

    Nasceu de "os estoques estão iguais no Digifarma e no SNGPC e o app diz
    que está errado". A diferença é contra a foto MAIS o movimento que ainda
    não estaria nela; com os dois saldos iguais, a pergunta é se esse
    movimento já subiu (aviso falso, venda descontada duas vezes) ou não
    (erro compensado por acaso). A fila e o ponteiro respondem isso."""
    achados = [i for i in dados.get('itens') or [] if lote_procurado(i, filtro)]
    inv = dados.get('inventario') or {}
    base = dados.get('baseDaCorrecao', 'fila')
    print('POR QUE O APP ACUSA ESTE LOTE')
    print('=' * 78)
    print('Foto da ANVISA: %s · conta: foto + %s' % (
        br(inv.get('data')),
        'o que está na fila depois do ponteiro (venda %s)'
        % ((dados.get('envio') or {}).get('ULT_SAIDA_VENDA_NOTA_ID') or '?')
        if base == 'fila' else 'tudo que se moveu desde a foto, transmitido ou não'))
    if not achados:
        print('')
        if not dados.get('itens'):
            print('O Saldo veio vazio: a apuração falhou (veja a mensagem acima).')
        else:
            print('"%s" não está na lista do Saldo: o lote bate, ou está zerado nos'
                  % filtro.replace('|', ' '))
            print('dois lados. Confira se o lote foi digitado como no Digifarma.')
        return False

    analise = analise_da_fila(dados)
    for i in achados:
        chave = (so_digitos(i.get('ms')), texto(i.get('lote')).upper())
        digi = numero(i.get('saldoDigifarma'))
        foto = numero(i.get('saldoSngpc'))
        movido = numero(i.get('movimentoDesdeEnvio'))
        esperado = numero(i.get('esperadoSngpc', foto))
        dif = numero(i.get('diferenca'))
        print('')
        print('-' * 78)
        print('%s  |  M.S. %s  |  lote %s' % (
            texto(i.get('descricao')) or '(sem descrição)', chave[0] or '—', chave[1] or '—'))
        print('-' * 78)
        print('  Digifarma hoje ............ %g' % digi)
        print('  SNGPC (foto) .............. %g' % foto)
        print('  movimento desde a foto .... %s' % (('%+g' % movido) if movido else '—'))
        print('  SNGPC esperado hoje ....... %g' % esperado)
        print('  diferença ................. %s' % (('%+g' % dif) if dif else 'nenhuma'))

        fila = fila_do_lote(dados, chave)
        if fila:
            print('  na fila (ainda não transmitido, pelo ponteiro):')
            for data, tipo, ident, qtd in fila:
                print('    %s  %-13s nº %-8s %+g' % (br(data), TIPO_NA_FILA.get(tipo, tipo),
                                                   ident or '—', qtd))
        elif movido:
            print('  nada deste lote na fila: o movimento vem da conta desde a foto.')

        print('')
        if not dif:
            print('  VEREDITO: bate. O app não acusa este lote.')
        elif digi == foto and movido:
            codigo, corte = veredito_do_lote(i, dados, analise, fila)
            if codigo == 'aviso_falso':
                print('  VEREDITO: aviso FALSO, provável. As vendas deste lote estão no')
                print('  começo da fila e já constam na ANVISA: o site recebeu até a venda')
                print('  %d, e o ponteiro deste Digifarma não andou (envio feito por outra' % corte)
                print('  máquina). A conta desconta a mesma venda duas vezes. Confira no')
                print('  Relatório Status de Transmissão e acerte o ponteiro para %d.' % corte)
            elif codigo == 'acaso':
                print('  VEREDITO: erro de verdade, compensado por acaso. As vendas deste')
                print('  lote estão no MEIO da fila, com vendas mais antigas sem bater;')
                print('  envio é sequencial, então elas ainda não subiram. Depois do envio')
                print('  o SNGPC fica com %g e o Digifarma com %g. Confira a prateleira.'
                      % (esperado, digi))
            else:
                print('  VEREDITO: os dois saldos são iguais hoje, mas a conta soma %+g de' % movido)
                print('  movimento que estaria fora da foto. Se esse movimento já está na')
                print('  ANVISA, o aviso é falso; se não está, depois do envio o SNGPC fica')
                print('  com %g. A busca nos XML abaixo diz se ele já subiu.' % esperado)
        elif i.get('motivo') == 'negativo':
            print('  VEREDITO: saldo negativo no Digifarma — saída lançada sem a entrada.')
        elif i.get('motivo') in ('anvisa_zerada_lote', 'anvisa_zerada_produto'):
            print('  VEREDITO: a ANVISA não tem este lote. Costuma ser entrada que não')
            print('  subiu; veja nos XML abaixo se a entrada aparece.')
        elif i.get('motivo') == 'so_na_anvisa':
            print('  VEREDITO: a ANVISA tem este lote e o Digifarma não o conhece.')
        elif i.get('motivo') == 'lote_trocado':
            print('  VEREDITO: provável lote com número diferente. O mesmo M.S. tem a')
            print('  mesma quantidade no lote %s do outro lado. Confira o lote impresso'
                  % i.get('loteParceiro'))
            print('  na caixa antes de mexer.')
        elif i.get('motivo') == 'resto_no_lote':
            print('  VEREDITO: o produto está zerado no balcão e na ANVISA. O saldo vem')
            print('  da tabela de lotes, que não acompanhou a baixa. Não mexa na')
            print('  escrituração.')
        else:
            print('  VEREDITO: o Digifarma tem %+g em relação ao esperado. Conte a' % dif)
            print('  prateleira: é ela que diz qual lado está errado.')
    return True


def modo_investigar_lote(config, filtro):
    """O relatório "saldo" do app: como o saldo do lote foi apurado no banco,
    por que o app acusa (ou não) a divergência e se o movimento aparece nos
    XML transmitidos. Um pedido só, para a farmácia não precisar montar o
    diagnóstico juntando três relatórios."""
    filtro = texto(filtro).strip()
    if not filtro:
        # sem alvo continua sendo o que o --saldo sempre foi: os lotes maiores
        return modo_conferir_saldo(config, filtro)
    ms, lote, _ = alvo_do_lote(filtro)
    alvo_banco = lote or ms
    modo_conferir_saldo(config, alvo_banco)
    print('')
    conexao = conectar_firebird(config)
    try:
        dados = montar_inventario(conexao, config)
    finally:
        fechar(conexao)
    explicou = explicar_lote(dados, filtro)
    print('')
    modo_buscar_xml(config, alvo_banco, so_lote=bool(lote))
    return explicou


def chave_frouxa(chave):
    """A chave da comparação sem os enfeites do número de lote: só letra e
    número, sem zero à esquerda. '00036467' e '36467' viram a mesma coisa.
    Serve para MEDIR quantas divergências são só jeito de escrever o lote —
    não é usada na comparação de verdade, que continua exata."""
    ms, lote = chave
    return (ms, ''.join(c for c in lote if c.isalnum()).lstrip('0'))


FOLHA_ESTILO = """
  @page { size: A4 portrait; margin: 14mm 12mm; }
  * { box-sizing: border-box; }
  body { font: 11px/1.4 Arial, Helvetica, sans-serif; color: #000; margin: 0; }
  h1 { font-size: 16px; margin: 0 0 2px; }
  .sub { font-size: 10.5px; color: #444; margin: 0 0 10px; }
  .aviso { border: 1px solid #000; padding: 6px 8px; margin: 0 0 10px; font-size: 10.5px; }
  table { width: 100%; border-collapse: collapse; }
  thead { display: table-header-group; }   /* repete o cabeçalho a cada página */
  tr { page-break-inside: avoid; }
  th, td { border-bottom: 1px solid #BBB; padding: 4px 5px; text-align: left;
           vertical-align: top; }
  th { border-bottom: 1.5px solid #000; font-size: 9.5px; text-transform: uppercase;
       letter-spacing: .04em; }
  .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .contar { width: 62px; border-bottom: 1px solid #BBB; }
  .med td { background: #EEE; border-top: 1.5px solid #000; padding-top: 6px; }
  .med .ms { font-weight: normal; font-size: 9.5px; color: #444; }
  .lote .rec { padding-left: 16px; }
  .lote.bate td { color: #555; }        /* já bate: fica, mas não chama */
  .secao h2 { font-size: 13px; margin: 0 0 6px; border-bottom: 2px solid #000;
              padding-bottom: 3px; }
  .secao h3 { font-size: 11.5px; margin: 20px 0 2px; page-break-after: avoid; }
  .movimento { margin-top: 4px; }
  .movimento td { font-size: 10.5px; }
  .movimento .semlote td { font-weight: 700; }
  .secao h2 .conta { float: right; font-weight: normal; font-size: 10px;
                     color: #444; padding-top: 3px; }
  /* cada lista começa em página nova: dá para conferir as duas ao mesmo
     tempo, em duas mãos diferentes */
  .quebra { page-break-before: always; }
  .rodape { margin-top: 18px; font-size: 10px; color: #444;
            page-break-inside: avoid; }
  .vazio { border: 1px solid #000; padding: 10px; }
  .assinatura { margin-top: 22px; border-top: 1px solid #000; width: 62%;
                padding-top: 4px; font-size: 10px; page-break-inside: avoid; }
  @media print { .naoimprime { display: none; } }
"""


def resumo_vendas_do_dia(movimentos):
    """Uma linha no topo da folha: as vendas de hoje já estão na conta.
    Quem confere de manhã precisa ver isso antes de marcar falta na
    prateleira por uma caixa que saiu no balcão há uma hora."""
    hoje = datetime.date.today().isoformat()
    vendas = [m for m in movimentos if m.get('tipo') == 'vendas']
    de_hoje = [m for m in vendas if texto(m.get('data'))[:10] == hoje]
    if not vendas:
        return 'Nenhuma venda desde o último envio: a foto do SNGPC vale como está.'
    return ('Vendas já descontadas no Esperado: %d lançamento(s) desde o último '
            'envio, %d de hoje (%g unidade(s) hoje).' % (
                len(vendas), len(de_hoje),
                sum(numero(m.get('quantidade')) for m in de_hoje)))


def escapar_html(valor):
    return (texto(valor).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


NOME_MOVIMENTO = {'vendas': 'Venda', 'entradas': 'Entrada',
                  'perdas': 'Perda', 'transferencias': 'Transferência'}


def bloco_movimento(movimentos):
    """O que se moveu depois do último envio: venda, entrada, perda.

    Sem esta lista a folha parece errada. O inventário do SNGPC é a FOTO do
    último envio e a prateleira é de agora: o que foi vendido hoje já saiu da
    prateleira e ainda está na foto. Quem conta encontra a caixa faltando e
    marca divergência de uma venda que está certa. Aqui estão, com número da
    venda, hora, lote e quantidade, para dar baixa no papel na hora."""
    if not movimentos:
        return ('<p class="sub">Nenhuma venda, entrada ou perda desta lista '
                'desde o último envio — a foto do SNGPC ainda vale como está.</p>')
    linhas = []
    sem_lote = 0
    for m in movimentos:
        # sem lote não entra na conta de lote nenhum: aparece na lista, mas
        # marcado, senão a soma da coluna Movim. não fecha com este anexo —
        # e o lançamento sem lote é problema por si só, o SNGPC exige o lote
        if not texto(m.get('lote')):
            sem_lote += 1
        linhas.append(
            '<tr%s><td>%s%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
            '<td class="num">%s</td></tr>' % (
                ' class="semlote"' if not texto(m.get('lote')) else '',
                br(m['data']) if m.get('data') else '—',
                (' %s' % escapar_html(m['hora'])) if m.get('hora') else '',
                escapar_html(NOME_MOVIMENTO.get(m['tipo'], m['tipo'])),
                escapar_html(m.get('id')) or '—',
                escapar_html(m.get('descricao'))[:42] or '—',
                escapar_html(m.get('lote')) or '(sem lote) *',
                '%+g' % m['assinado']))
    return """<h3>Movimento desde o último envio &mdash; %d lançamento(s)</h3>
<p class="sub">Já saiu (ou entrou) na prateleira e ainda <strong>não</strong> está
no inventário do SNGPC. A coluna Movim. da tabela acima é a soma disto, lote a lote.</p>
<table class="movimento">
<thead><tr>
  <th>Data e hora</th><th>Tipo</th><th>Nº</th><th>Medicamento</th><th>Lote</th>
  <th class="num">Qtd.</th>
</tr></thead>
<tbody>
%s
</tbody></table>%s""" % (len(movimentos), '\n'.join(linhas),
                         ('\n<p class="sub">* %d lançamento(s) sem lote: não entram '
                          'na coluna Movim. porque não há em qual lote somar, e o '
                          'SNGPC exige o lote. Corrija no Digifarma antes do envio.</p>'
                          % sem_lote) if sem_lote else '')


def bloco_sem_prateleira(medicamentos):
    """Medicamento cujo ÚNICO lote está negativo.

    Não tem uma linha para conferir: o saldo que o Digifarma conhece não
    existe. Mas a caixa pode estar na prateleira, vinda de uma entrada que
    nunca foi lançada — e é o lote impresso NA CAIXA que diz qual nota
    procurar. Por isso aqui os campos vão em branco: quem conta escreve o
    lote e a quantidade que achou, ou risca se não achou nada."""
    if not medicamentos:
        return ''
    linhas = []
    for m in medicamentos:
        linhas.append(
            '<tr><td><strong>%s</strong><br><span class="ms">M.S. %s · '
            'Digifarma diz %+g no lote %s</span></td>'
            '<td class="contar"></td><td class="contar"></td>'
            '<td class="contar"></td></tr>' % (
                escapar_html(m['descricao'])[:62], escapar_html(formatar_ms(m['ms'])),
                m['negativo'], escapar_html(', '.join(m['lotes'])[:40]) or '—'))
    return """<h3>Sem lote para conferir &mdash; %d medicamento(s)</h3>
<p class="sub">O único saldo que o Digifarma tem destes é negativo, então não há
linha para conferir. Procure na prateleira: se houver caixa, <strong>copie o lote
da caixa</strong> — é ele que diz qual nota de entrada nunca foi lançada. Se não
houver nada, risque.</p>
<table>
<thead><tr>
  <th>Medicamento</th><th>Lote na caixa</th><th>Validade</th><th>Quantidade</th>
</tr></thead>
<tbody>
%s
</tbody></table>""" % (len(medicamentos), '\n'.join(linhas))


def bloco_conferencia(titulo, medicamentos, quebra=False, nota='', movimentos=None,
                      sem_prateleira=None):
    """Uma lista da folha: o título da classe e a tabela dos medicamentos
    dela, em ordem alfabética, cada um com os seus lotes embaixo, e no fim o
    movimento do dia que ainda não subiu ao SNGPC."""
    linhas = []
    lotes = 0
    for m in medicamentos:
        lotes += len(m['lotes'])
        linhas.append(
            '<tr class="med"><td><strong>%s</strong><br><span class="ms">M.S. %s</span>%s</td>'
            '<td></td><td class="num">%g</td><td class="num">%g</td>'
            '<td class="num">%s</td><td class="num">%g</td>'
            '<td class="num">%s</td><td class="contar"></td></tr>' % (
                escapar_html(m['descricao'])[:62], escapar_html(formatar_ms(m['ms'])),
                ('<span class="ms"> · %d lote(s) negativo(s) fora desta folha, '
                 'somando %+g: conte este medicamento para decidir o acerto</span>'
                 % (m['omitidos'], m['negativo'])) if m['omitidos'] else '',
                m['digifarma'], m['sngpc'],
                ('%+g' % m['movimento']) if m['movimento'] else '—',
                m['esperado'],
                # total do medicamento batendo com lotes divergentes é o
                # caso mais informativo da folha: o estoque existe, o que
                # está errado é em qual lote ele foi lançado
                ('%+g' % round(m['digifarma'] - m['esperado'], 3))
                if round(m['digifarma'] - m['esperado'], 3) else 'total bate'))
        for l in m['lotes']:
            bate = ' bate' if not numero(l.get('diferenca')) else ''
            movido = numero(l.get('movimentoDesdeEnvio'))
            linhas.append(
                '<tr class="lote%s"><td class="rec">lote %s</td><td>%s</td>'
                '<td class="num">%g</td><td class="num">%g</td><td class="num">%s</td>'
                '<td class="num">%g</td><td class="num">%s</td>'
                '<td class="contar"></td></tr>' % (
                    bate, escapar_html(l['lote']) or '—',
                    br(l['validade']) if l['validade'] else '—',
                    numero(l['saldoDigifarma']), numero(l['saldoSngpc']),
                    ('%+g' % movido) if movido else '—',
                    numero(l.get('esperadoSngpc', l['saldoSngpc'])),
                    ('%+g' % numero(l['diferenca'])) if numero(l['diferenca']) else '—'))

    return """<section class="secao%s">
<h2>%s <span class="conta">%d medicamento(s), %d lote(s)</span></h2>
%s<table>
<thead><tr>
  <th>Medicamento &middot; lote</th><th>Validade</th>
  <th class="num">Digifarma</th><th class="num">SNGPC<br>(envio)</th>
  <th class="num">Movim.</th><th class="num">Esperado</th>
  <th class="num">Dif.</th><th>Contado</th>
</tr></thead>
<tbody>
%s
</tbody></table>
%s
%s
<p class="assinatura">Conferido por __________________________________ em ____/____/______</p>
</section>""" % (
        ' quebra' if quebra else '', escapar_html(titulo),
        len(medicamentos), lotes,
        ('<p class="sub">%s</p>' % escapar_html(nota)) if nota else '',
        '\n'.join(linhas),
        bloco_sem_prateleira(sem_prateleira or []),
        bloco_movimento(movimentos or []))


def modo_comparacao(config, filtro=''):
    """Gera a comparação Digifarma × SNGPC em HTML, para imprimir.

    Fica de fora o lote com saldo NEGATIVO: negativo é lançamento errado, não
    estoque, e quem for conferir prateleira com o papel na mão perde tempo
    com linha que não existe. Quantos ficaram de fora sai no cabeçalho —
    sumir em silêncio seria esconder trabalho, não poupar."""
    conexao = conectar_firebird(config)
    try:
        dados = montar_inventario(conexao, config)
    finally:
        fechar(conexao)

    todos = dados.get('itens', [])
    negativos = [i for i in todos if i.get('motivo') == 'negativo']
    sem_ms = [i for i in todos if i.get('motivo') == 'sem_ms']

    # Agrupado por MEDICAMENTO, não por lote solto: quem confere vai à
    # prateleira, acha o remédio e conta as caixas. Para a conta fechar
    # precisa ver TODOS os lotes dele, inclusive os que batem — foi
    # exatamente isso que faltou na pregabalina, com 6 no app e 9 na tela.
    por_ms = {}
    for i in todos:
        if i.get('motivo') == 'sem_ms':
            continue
        por_ms.setdefault((i['ms'], i['descricao']), []).append(i)

    medicamentos, sem_prateleira = [], []
    for (ms, descricao), lotes in por_ms.items():
        # lote negativo não está na prateleira: é lançamento errado, e mandar
        # alguém procurar por ele é desperdiçar a conferência
        visiveis = [l for l in lotes if numero(l['saldoDigifarma']) >= 0]
        se_conta = [l for l in visiveis
                    if l.get('motivo') and l['motivo'] not in ('negativo', 'sem_ms')]
        # Medicamento com lote NEGATIVO entra mesmo que os lotes visíveis
        # batam. O negativo diz que o lançamento está errado, e só a
        # contagem decide de que lado: se a prateleira tem o que o irmão
        # mostra, falta lançar; se tem menos, a baixa foi no lote errado e a
        # ANVISA está sobrando. Sem contar, não dá para escolher o conserto —
        # foi o que aconteceu com a lamotrigina, fora da folha com −7 abertos.
        negativos_do_ms = len(lotes) - len(visiveis)
        if filtro:
            alvo = normalizar_texto(filtro)
            if alvo not in normalizar_texto(descricao) and not any(alvo in l['lote'] for l in lotes):
                continue
        classe_do_ms = ''
        for l in lotes:
            if l.get('classe'):
                classe_do_ms = l['classe']
                break
        # medicamento cujo ÚNICO lote é negativo não tem linha para conferir,
        # mas a caixa pode estar na prateleira: vai para um bloco à parte,
        # com os campos em branco, para quem contar copiar o lote da caixa
        if not visiveis:
            sem_prateleira.append({
                'ms': ms, 'descricao': descricao, 'classe': classe_do_ms,
                'lotes': sorted(l['lote'] for l in lotes),
                'negativo': round(sum(numero(l['saldoDigifarma']) for l in lotes), 3),
            })
            continue
        if not se_conta and not negativos_do_ms:
            continue
        medicamentos.append({
            'ms': ms, 'descricao': descricao, 'classe': classe_do_ms,
            'lotes': sorted(visiveis, key=lambda l: l['lote']),
            'omitidos': negativos_do_ms,
            # quanto os lotes negativos somam: é o tamanho do acerto que a
            # contagem vai decidir, e sem ele a folha manda contar sem dizer
            # o que está em jogo
            'negativo': round(sum(numero(l['saldoDigifarma']) for l in lotes
                                  if numero(l['saldoDigifarma']) < 0), 3),
            'digifarma': round(sum(numero(l['saldoDigifarma']) for l in visiveis), 3),
            'sngpc': round(sum(numero(l['saldoSngpc']) for l in visiveis), 3),
            # o que se moveu depois do envio, e o que o SNGPC teria hoje se
            # já tivesse recebido esse movimento. É contra o ESPERADO que a
            # contagem da prateleira fecha — a foto do envio já está velha.
            'movimento': round(sum(numero(l.get('movimentoDesdeEnvio'))
                                   for l in visiveis), 3),
            'esperado': round(sum(numero(l.get('esperadoSngpc', l['saldoSngpc']))
                                  for l in visiveis), 3),
        })
    # ordem alfabética pelo nome, sem acento e sem caixa — é assim que o
    # medicamento é procurado na prateleira
    medicamentos.sort(key=lambda m: normalizar_texto(m['descricao']))
    sem_prateleira.sort(key=lambda m: normalizar_texto(m['descricao']))

    inventario = dados.get('inventario', {})
    envio = dados.get('envio', {})

    # Psicotrópico e antimicrobiano são duas escriturações e duas
    # conferências: saem em listas separadas, cada uma começando em página
    # nova, para poderem ser conferidas por pessoas diferentes ao mesmo tempo.
    # cada lista repete de onde saiu: a segunda folha vai para outra mão, e
    # papel sem data não serve de conferência
    origem = 'Inventário do SNGPC de %s · gerado em %s' % (
        br(inventario.get('data')) if inventario.get('data') else '(sem data)',
        datetime.datetime.now().strftime('%d/%m/%Y %H:%M'))

    # o movimento que ainda não subiu, em ordem de acontecido — é o que
    # explica a prateleira não bater com a foto do último envio
    movimentos = []
    for tipo, linhas_tipo in (dados.get('pendentes') or {}).items():
        sinal = 1 if tipo == 'entradas' else -1
        for p in linhas_tipo:
            movimentos.append(dict(p, tipo=tipo,
                                   assinado=round(sinal * numero(p['quantidade']), 3)))
    movimentos.sort(key=lambda p: (texto(p.get('data')), texto(p.get('hora')),
                                   normalizar_texto(p.get('descricao'))))

    # a lista do movimento segue a classe do MEDICAMENTO na folha; só quando
    # ele não está na folha é que vale a classe que o agente carimbou
    classe_na_folha = {m['ms']: m['classe'] for m in medicamentos}

    def classe_do_movimento(p):
        return classe_na_folha.get(so_digitos(p['ms']), p.get('classe') or '')

    secoes = []
    conferir = []
    for classe in CLASSES + ('',):
        do_grupo = [m for m in medicamentos if m['classe'] == classe]
        # a lista pode existir só por causa dos medicamentos sem lote para
        # conferir: são trabalho igual, e sumiriam se o corte fosse só o
        # do_grupo
        if not do_grupo and not any(m['classe'] == classe for m in sem_prateleira):
            continue
        for m in do_grupo:
            conferir.extend(m['lotes'])
        # a primeira lista já tem a data no cabeçalho da folha; a partir da
        # segunda a página é outra, e repetir é o que faz a folha solta valer
        nota = origem if secoes else ''
        if not classe:
            nota = ((nota + ' · ') if nota else '') + (
                'classe não marcada no cadastro do Digifarma: estes não '
                'entraram em nenhuma das duas listas.')
        # o filtro da linha de comando também vale para o movimento: folha
        # de um medicamento só com a venda de outro em anexo é ruído
        do_grupo_ms = {m['ms'] for m in do_grupo}
        secoes.append(bloco_conferencia(
            NOME_CLASSE[classe], do_grupo, quebra=bool(secoes), nota=nota,
            sem_prateleira=[m for m in sem_prateleira if m['classe'] == classe],
            movimentos=[p for p in movimentos
                        if (classe_do_movimento(p) == classe
                            and (not filtro or so_digitos(p['ms']) in do_grupo_ms))]))

    fora = []
    if negativos:
        fora.append('%d lote(s) com saldo NEGATIVO no Digifarma' % len(negativos))
    if sem_ms:
        fora.append('%d lote(s) sem registro M.S. no cadastro' % len(sem_ms))

    html = """<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<title>Conferência Digifarma × SNGPC</title>
<style>%s</style></head><body>
<p class="naoimprime"><button type="button" onclick="window.print()"
style="font-size:15px;padding:10px 16px">Imprimir ou salvar em PDF</button>
<span class="sub">No celular: Imprimir &rarr; Salvar como PDF.</span></p>
<h1>Conferência Digifarma &times; SNGPC</h1>
<p class="sub">Inventário do SNGPC de %s &middot; último envio em %s &middot;
saldo por LOTES.%s &middot; gerado em %s</p>
<p class="sub"><strong>%s</strong></p>
%s
%s
<p class="aviso"><strong>Medicamento com lote negativo &mdash; o que fazer com a
contagem.</strong> Não se corrige o lote de uma venda já transmitida, então o
acerto é no estoque, e a contagem diz qual dos dois:<br>
&bull; <strong>contou igual ao SNGPC</strong> &rarr; zere só o(s) lote(s)
negativo(s) e <strong>não encoste no lote cheio</strong>. Os três lados passam a
bater. <strong>Esse acerto NÃO vai para a ANVISA</strong>: ela já está certa, e
transmitir faria o saldo dela subir indevidamente.<br>
&bull; <strong>contou menos que o SNGPC</strong> &rarr; a baixa foi no lote
errado: acerte o lote cheio para o valor contado, zere o negativo, e a diferença
que sobrar contra a ANVISA precisa ser regularizada com ela.</p>
<p class="rodape"><strong>A conta é esta:</strong> SNGPC (foto do último envio)
+ Movim. (o que se moveu depois, e ainda não subiu) = Esperado. A diferença é
<strong>Digifarma &minus; Esperado</strong>, nunca contra a foto do envio — senão
toda venda de hoje vira divergência. O movimento vem detalhado no fim de cada
lista, com número da venda, hora, lote e quantidade.<br>
%d medicamento(s), %d lote(s) no total. Psicotrópicos e antimicrobianos saem em
listas separadas, cada uma em página nova, e dentro de cada lista os
medicamentos vêm em ordem alfabética. A linha em cinza é o medicamento, com a
soma dos lotes abaixo dela — é esse total que aparece na tela do Digifarma. As
linhas seguintes são os lotes, e o SNGPC guarda o estoque assim, lote a lote. Os
lotes que já batem vêm listados de propósito: sem eles a soma não fecha na hora
de conferir a prateleira.</p>
</body></html>
""" % (
        FOLHA_ESTILO,
        br(inventario.get('data')) if inventario.get('data') else '(sem data)',
        br(envio.get('data')) if envio.get('data') else '(sem data)',
        escapar_html(inventario.get('colunaSaldo', '?')),
        datetime.datetime.now().strftime('%d/%m/%Y %H:%M'),
        escapar_html(resumo_vendas_do_dia(movimentos)),
        ('<p class="aviso"><strong>Fora desta folha:</strong> %s. '
         'Não são divergência de estoque e nenhuma contagem os resolve — '
         'são acerto no cadastro do Digifarma. Use --negativos e --tarefas.</p>'
         % '; '.join(fora)) if fora else '',
        '\n'.join(secoes) or '<p class="vazio">Nada a conferir: os lotes que '
                             'entrariam nesta folha já batem com o SNGPC.</p>',
        len(medicamentos), len(conferir))

    caminho = os.path.join(PASTA, 'comparacao_%s.html' % datetime.date.today().isoformat())
    with open(caminho, 'w', encoding='utf-8') as f:
        f.write(html)
    print('%d lote(s) na folha de conferência.' % len(conferir))
    for classe in CLASSES + ('',):
        do_grupo = [m for m in medicamentos if m['classe'] == classe]
        soltos = [m for m in sem_prateleira if m['classe'] == classe]
        if do_grupo or soltos:
            print('  %s: %d medicamento(s), %d lote(s)%s' % (
                NOME_CLASSE[classe], len(do_grupo),
                sum(len(m['lotes']) for m in do_grupo),
                (' · %d sem lote para conferir' % len(soltos)) if soltos else ''))
    if sem_prateleira:
        print('%d medicamento(s) só têm lote negativo: vão num bloco à parte, '
              'para quem contar copiar o lote da caixa — é ele que aponta a '
              'nota que nunca foi lançada.' % len(sem_prateleira))
    if movimentos:
        print('%d lançamento(s) desde o último envio vão em anexo (venda, hora, '
              'lote e quantidade): sem eles a contagem do dia acusa divergência '
              'que não existe.' % len(movimentos))
    if fora:
        print('Fora dela: %s.' % '; '.join(fora))
    print('\nGravado em %s' % caminho)
    print('Abra o arquivo (clique duas vezes) e imprima com Ctrl+P.')
    return True


def modo_negativos(config, filtro=''):
    """Abre cada lote com saldo negativo: o que entrou, o que foi vendido, e
    quais outros lotes do mesmo medicamento têm saldo.

    A última coluna é a que aponta a causa. Lote negativo com IRMÃO cheio é
    assinatura de venda lançada no lote errado — o produto saiu do lote novo
    e o sistema debitou o antigo. Lote negativo sem irmão nenhum é entrada
    que nunca foi lançada. São consertos diferentes.

    Grava a lista num .txt junto: 39 lotes não se resolvem lendo a tela, se
    resolvem com o papel do lado do Digifarma."""
    saida = []

    def diz(linha=''):
        saida.append(linha)
        print(linha)

    conexao = conectar_firebird(config)
    try:
        por_chave, info = saldo_por_lote(conexao, config)
        negativos = {k: v for k, v in por_chave.items() if v['saldoDigifarma'] < 0}
        if filtro:
            alvo = normalizar_texto(filtro)
            negativos = {k: v for k, v in negativos.items()
                         if alvo in normalizar_texto(v['descricao']) or alvo in k[1]}
        if not negativos:
            diz('Nenhum lote com saldo negativo%s.'
                  % (' para "%s"' % filtro if filtro else ''))
            return True

        colunas = ['L.NUM_LOTE'] + ['L.%s' % info['coluna']]
        if 'QUANTIDADE_COMPRA' in info['campos'] and info['coluna'] != 'QUANTIDADE_COMPRA':
            colunas.append('L.QUANTIDADE_COMPRA')
        if 'ENTRADA_SAIDA' in info['campos']:
            colunas.append('L.ENTRADA_SAIDA')
        # LOTE_ID e PRODUTO_ID identificam a LINHA no banco. A tela do
        # Digifarma costuma esconder lote negativo, zerado ou vencido — e aí
        # a farmácia não acha o que corrigir. Com estes dois números o
        # suporte localiza o registro sem depender da tela.
        for extra in ('LOTE_ID', 'PRODUTO_ID'):
            if extra in info['campos']:
                colunas.append('L.%s' % extra)
        sql_entradas = CONSULTAS['entradas_do_lote'].replace('{COLUNAS}', ', '.join(colunas))

        diz('LOTES COM SALDO NEGATIVO — %d\n' % len(negativos))
        com_irmao, sem_irmao, vencidos = [], [], []
        hoje = datetime.date.today().isoformat()

        for chave, registro in sorted(negativos.items(), key=lambda x: x[1]['saldoDigifarma']):
            ms, lote = chave
            # lote vencido não está na prateleira: nenhuma contagem o
            # resolve, e mandar procurar por ele é gastar a conferência
            venceu = bool(registro['validade']) and registro['validade'][:10] < hoje
            if venceu:
                vencidos.append(chave)
            diz('%s' % (registro['descricao'] or '(sem descrição)'))
            diz('  M.S. %s · lote %s · saldo %g%s%s' % (
                formatar_ms(ms), lote or '(vazio)', registro['saldoDigifarma'],
                ' · vence %s' % br(registro['validade']) if registro['validade'] else '',
                ' · VENCIDO' if venceu else ''))
            if registro.get('codigo'):
                diz('  produto %s no cadastro do Digifarma' % registro['codigo'])

            try:
                entradas = [l for l in consultar(conexao, sql_entradas, (lote,))
                            if so_digitos(l.get('REGISTRO_MS')) == ms]
            except Exception as e:
                registrar('Não consegui ler as entradas do lote %s: %s' % (lote, e))
                entradas = []
            for l in entradas:
                # o que ENTROU e o que RESTA são colunas diferentes: mostrar
                # só o saldo na linha da entrada faz parecer que entrou -3
                comprou = ('comprou %g · ' % numero(l.get('QUANTIDADE_COMPRA'))
                           if 'QUANTIDADE_COMPRA' in l else '')
                # o LOTE_ID é o que a tela não mostra e o suporte precisa
                diz('    entrou   nota %-10s de %-10s  %sresta %g%s' % (
                    texto(l.get('NOTA_FISCAL')) or '—', br(texto(l.get('DATA_RECEBIMENTO'))),
                    comprou, numero(l.get(info['coluna'])),
                    ('   [LOTES.LOTE_ID %s]' % texto(l.get('LOTE_ID')))
                    if l.get('LOTE_ID') else ''))
            if not entradas:
                diz('    entrou   (nenhuma linha de entrada em LOTES)')

            try:
                vendas = [l for l in consultar(conexao, CONSULTAS['vendas_do_lote'], (lote,))]
            except Exception as e:
                registrar('Não consegui ler as vendas do lote %s: %s' % (lote, e))
                vendas = []
            for v in vendas[:12]:
                diz('    vendeu   venda %-8s de %-10s  %g' % (
                    texto(v.get('VENDA_NOTA_ID')), br(texto(v.get('DATA'))),
                    numero(v.get('QUANTIDADE'))))
            if len(vendas) > 12:
                diz('             ... e mais %d venda(s)' % (len(vendas) - 12))

            irmaos = [(k[1], r['saldoDigifarma']) for k, r in por_chave.items()
                      if k[0] == ms and k[1] != lote and r['saldoDigifarma'] > 0]
            if irmaos:
                com_irmao.append(chave)
                diz('    outros lotes deste medicamento COM saldo:')
                for l, s in sorted(irmaos, key=lambda x: -x[1])[:6]:
                    diz('             lote %-14s %g' % (l, s))
                diz('    -> a venda pode ter saído de um destes e sido lançada aqui')
            else:
                sem_irmao.append(chave)
                diz('    -> nenhum outro lote deste medicamento tem saldo:')
                diz('       parece entrada que nunca foi lançada')
            diz('')

        diz('=' * 74)
        diz('%d com outro lote cheio — provável venda lançada no lote errado' % len(com_irmao))
        diz('%d sem nenhum lote cheio — provável entrada não lançada' % len(sem_irmao))
        if vencidos:
            diz('%d em lote VENCIDO — não está na prateleira, então não há o que'
                ' contar: é acerto de escrituração, não conferência' % len(vencidos))
        diz('Faltando ao todo: %g unidade(s).'
            % abs(round(sum(r['saldoDigifarma'] for r in negativos.values()), 3)))
        diz('')
        diz('')
        diz('Se o lote não aparece na tela do Digifarma — é comum esconder lote')
        diz('negativo, zerado ou vencido —, a linha existe no banco assim mesmo.')
        diz('Leve ao suporte o LOTE_ID e o código do produto acima: eles')
        diz('identificam o registro em LOTES sem depender da tela.')
        diz('')
        diz('Nada aqui foi alterado no Digifarma: esta lista só lê.')

        caminho = os.path.join(
            PASTA, 'negativos_%s.txt' % datetime.date.today().isoformat())
        try:
            with open(caminho, 'w', encoding='utf-8') as f:
                f.write('\n'.join(saida) + '\n')
            print('\nGravado em %s' % caminho)
        except Exception as e:
            registrar('Não consegui gravar a lista dos negativos: %s' % e)
        return True
    finally:
        fechar(conexao)


def modo_totais(config, filtro=''):
    """PRODUTOS.PROD_SALDO comparado com a soma dos lotes daquele produto.

    O Digifarma guarda dois saldos: o total do produto e o de cada lote. A
    tela do balcao mostra o primeiro; a conferencia com o SNGPC usa o
    segundo. Se os dois discordam, escrever num deles conserta metade e
    estraga a outra — por isso esta medida vem ANTES de qualquer ajuste."""
    conexao = conectar_firebird(config)
    try:
        info = detectar_coluna_saldo(conexao, config)
        if info['modo'] != 'saldo':
            print('Nesta instalação LOTES é tabela de movimento (%s): a soma'
                  % info['coluna'])
            print('das linhas não é o saldo do lote, e a comparação não vale.')
            return False
        sql = CONSULTAS['totais_produto'].replace('{COLUNA}', info['coluna'])
        linhas = consultar(conexao, sql)
    finally:
        fechar(conexao)

    if filtro:
        alvo = normalizar_texto(filtro)
        linhas = [l for l in linhas if alvo in normalizar_texto(l.get('PRODUTO'))]

    batem, divergem, sem_lote = 0, [], 0
    sem_lote_com_saldo = []
    for l in linhas:
        total = numero(l.get('PROD_SALDO'))
        soma = l.get('SOMA_LOTES')
        if soma is None:
            # Controlado sem nenhuma linha em LOTES. Com saldo ZERO é só
            # cadastro parado, e há milhares. Com saldo MAIOR que zero é
            # outra coisa: o SNGPC escritura por lote, então esse estoque
            # não tem como ser transmitido nem conferido.
            sem_lote += 1
            if total:
                sem_lote_com_saldo.append((total, l))
            continue
        diferenca = round(total - numero(soma), 3)
        if diferenca:
            divergem.append((diferenca, l, total, numero(soma)))
        else:
            batem += 1

    print('PROD_SALDO (total do produto) x SOMA DOS LOTES — %d controlado(s)'
          % (batem + len(divergem) + sem_lote))
    print('  %d batem' % batem)
    print('  %d divergem' % len(divergem))
    if sem_lote:
        print('  %d sem nenhuma linha em LOTES (%d com saldo, %d zerados)'
              % (sem_lote, len(sem_lote_com_saldo), sem_lote - len(sem_lote_com_saldo)))
    print('')

    if sem_lote_com_saldo:
        sem_lote_com_saldo.sort(key=lambda x: -x[0])
        print('CONTROLADO COM SALDO E SEM LOTE — %d' % len(sem_lote_com_saldo))
        print('O SNGPC escritura por lote. Estoque aqui não tem como ser')
        print('transmitido nem conferido: é acerto de cadastro.')
        for total, l in sem_lote_com_saldo[:40]:
            print('  %-46s %8g' % (texto(l.get('PRODUTO'))[:46], total))
        if len(sem_lote_com_saldo) > 40:
            print('  ... e mais %d' % (len(sem_lote_com_saldo) - 40))
        print('')

    if divergem:
        divergem.sort(key=lambda x: -abs(x[0]))
        print('%-42s %10s %10s %8s' % ('MEDICAMENTO', 'PRODUTOS', 'LOTES', 'DIF.'))
        for diferenca, l, total, soma in divergem[:60]:
            print('%-42s %10g %10g %+8g'
                  % (texto(l.get('PRODUTO'))[:42], total, soma, -diferenca))
        if len(divergem) > 60:
            print('... e mais %d' % (len(divergem) - 60))
        print('')
        print('A coluna DIF. é quanto os LOTES têm a mais que o total do produto.')
        print('Enquanto isso não fechar, a tela do Digifarma e a conferência do')
        print('SNGPC contam histórias diferentes — e nenhum ajuste deve ser feito')
        print('em cima de um número que só metade do sistema enxerga.')
    else:
        print('Os dois saldos do Digifarma estão de acordo em todos os')
        print('controlados. O total do produto é a soma dos lotes.')
    return True


def modo_produto(config, texto_busca):
    """Mostra o cadastro dos produtos que casam com um nome: código, registro
    M.S., código de barras e a marcação de controlado.

    Serve para o caso do controlado sem registro M.S. — que não é
    transmitido ao SNGPC, nem a entrada nem a venda. O registro em falta NÃO
    se adivinha nem se copia de outro cadastro: ele é do produto daquele
    fabricante, e está impresso na caixa e na nota fiscal. O que este modo
    faz é mostrar o que a farmácia já tem cadastrado — inclusive um segundo
    cadastro do mesmo produto, com o registro preenchido, que é o achado
    mais comum."""
    if not texto_busca:
        print('Diga o que procurar, por exemplo: --produto AMOXICILINA')
        return False

    conexao = conectar_firebird(config)
    try:
        linhas = consultar(conexao, CONSULTAS['produtos_por_nome'],
                           ('%%%s%%' % texto_busca.upper(),))
    finally:
        fechar(conexao)

    if not linhas:
        print('Nenhum cadastro com "%s" no nome.' % texto_busca)
        return True

    print('CADASTROS QUE CASAM COM "%s" — %d\n' % (texto_busca.upper(), len(linhas)))
    sem_ms = 0
    for l in linhas:
        ms = so_digitos(l.get('REGISTRO_MS'))
        marcas = []
        if texto(l.get('PSICOTROPICO')).upper() == 'S':
            marcas.append('psicotrópico')
        if texto(l.get('ANTIMICROBIANO')).upper() == 'S':
            marcas.append('antimicrobiano')
        print('  cód %-8s %s' % (texto(l.get('PRODUTO_ID')), texto(l.get('PRODUTO'))))
        if ms:
            print('    registro M.S. %s' % formatar_ms(ms))
        else:
            print('    registro M.S. EM BRANCO  <-- não vai para o SNGPC')
            if marcas:
                sem_ms += 1
        print('    cód. barras   %s' % (texto(l.get('COD_BARRAS')) or '(vazio)'))
        print('    controlado    %s' % (' e '.join(marcas) or 'não marcado'))
        print('')

    if sem_ms:
        print('=' * 74)
        print('%d controlado(s) sem registro M.S.: enquanto ficar assim, nem a '
              'entrada nem a venda dele são escrituradas.' % sem_ms)
        print('O registro é do produto DAQUELE fabricante — não copie de outro')
        print('cadastro da lista. Ele está impresso na caixa e na nota fiscal de')
        print('entrada, e dá para conferir pelo código de barras no site da ANVISA.')
    return True


def modo_tarefas(config):
    """As divergências viram três listas de trabalho, na ordem em que se
    resolvem: primeiro o que é dado torto no Digifarma (vai reaparecer em
    toda conferência até ser corrigido), depois o que é escrituração, e por
    último o que exige contar prateleira — que é o mais caro e o menor.

    Não escreve no Digifarma nem transmite nada: só lista, com a evidência
    de cada caso do lado, e grava um .txt para imprimir."""
    conexao = conectar_firebird(config)
    try:
        dados = montar_inventario(conexao, config)
        info = detectar_coluna_saldo(conexao, config)
        compras = {}
        if 'QUANTIDADE_COMPRA' in info['campos']:
            compras = total_por_lote(conexao, dict(info, coluna='QUANTIDADE_COMPRA',
                                                   modo='movimento'))
        baixas = baixas_por_lote(conexao)
        entradas = {}
        try:
            for linha in consultar(conexao, CONSULTAS['entradas_por_lote']):
                entradas[(so_digitos(linha.get('REGISTRO_MS')),
                          texto(linha.get('NUM_LOTE')).upper())] = {
                    'nota': int(numero(linha.get('CAB_NOTA_ID'))),
                    'data': texto(linha.get('DATA')),
                }
        except Exception as e:
            registrar('Não consegui datar as entradas dos lotes: %s' % e)
    finally:
        fechar(conexao)

    ponteiro_entrada = int(numero(dados.get('envio', {}).get('ULT_ENTRADA_CAB_NOTA_ID')))

    por_motivo = {}
    for item in dados.get('itens', []):
        if item.get('motivo'):
            por_motivo.setdefault(item['motivo'], []).append(item)

    # lotes cuja entrada já está na fila do próximo envio: não é pendência
    # de ninguém, o envio resolve sozinho
    na_fila = {(so_digitos(p.get('ms')), texto(p.get('lote')).upper())
               for p in dados.get('pendentes', {}).get('entradas', [])}

    linhas = []

    def escrever(texto_linha=''):
        print(texto_linha)
        linhas.append(texto_linha)

    def chave_do(item):
        return (item['ms'], item['lote'])

    escrever('TAREFAS DE SALDO — %s' % datetime.datetime.now().strftime('%d/%m/%Y %H:%M'))
    escrever('inventário da ANVISA de %s · saldo por LOTES.%s'
             % (dados.get('inventario', {}).get('data') or '(sem data)', info['coluna']))
    escrever('=' * 78)

    # ---------- 1 ----------
    negativos = sorted(por_motivo.get('negativo', []), key=lambda i: i['saldoDigifarma'])
    escrever('')
    escrever('1. CORRIGIR NO DIGIFARMA — %d lote(s) com saldo negativo' % len(negativos))
    escrever('   Estoque físico não fica negativo. "Outras saídas" é quanto saiu do')
    escrever('   lote sem ser venda nem perda registrada — é esse número que se')
    escrever('   procura na tela de movimento do lote, no Digifarma.')
    escrever('')
    for i in negativos:
        chave = chave_do(i)
        comprado = compras.get(chave, 0.0)
        baixado = baixas.get(chave, 0.0)
        # o que o Digifarma tirou do lote por fora do que sabemos ler
        outras = round(comprado - baixado - i['saldoDigifarma'], 3)
        escrever('   %-42s lote %-14s saldo %g' % (
            i['descricao'][:42], i['lote'] or '(vazio)', i['saldoDigifarma']))
        escrever('   %-42s M.S. %-14s comprado %g · vendas e perdas %g · outras saídas %g'
                 % ('', i['ms'] or '(sem M.S.)', comprado, baixado, outras))

    # ---------- 1b ----------
    sem_registro = sorted(por_motivo.get('sem_ms', []),
                          key=lambda i: -i['saldoDigifarma'])
    if sem_registro:
        escrever('')
        escrever('1b. CADASTRAR O REGISTRO M.S. — %d lote(s)' % len(sem_registro))
        escrever('   O SNGPC RECUSA medicamento sem registro M.S. Estes nunca foram')
        escrever('   transmitidos — nem a entrada, nem a venda — e não têm como bater')
        escrever('   com a ANVISA. Não é divergência de estoque: enquanto o cadastro')
        escrever('   não for corrigido, é controlado se movimentando sem escrituração.')
        escrever('')
        for i in sem_registro:
            escrever('   %-42s lote %-14s Digifarma %g' % (
                i['descricao'][:42], i['lote'] or '(vazio)', i['saldoDigifarma']))
            escrever('   %-42s cód. %-14s EAN %s' % (
                '', i['codigo'] or '—', i['ean'] or '—'))

    # ---------- 2 ----------
    escrituracao = (sorted(por_motivo.get('anvisa_zerada_produto', []),
                           key=lambda i: -i['saldoDigifarma'])
                    + sorted(por_motivo.get('anvisa_zerada_lote', []),
                             key=lambda i: -i['saldoDigifarma']))
    esperando = [i for i in escrituracao if chave_do(i) in na_fila]
    faltando = [i for i in escrituracao if chave_do(i) not in na_fila]
    # Entrada posterior ao inventário não podia estar nele: não é pendência,
    # é ordem cronológica. Separar as duas evita mandar conferir 39 lotes
    # quando a maioria só precisa do próximo inventário.
    data_inventario = (dados.get('inventario', {}).get('data') or '')[:10]

    def entrou_depois_do_inventario(item):
        data = entradas.get(chave_do(item), {}).get('data', '')
        return bool(data_inventario) and bool(data) and data >= data_inventario

    recentes = [i for i in faltando if entrou_depois_do_inventario(i)]
    antigas = [i for i in faltando if not entrou_depois_do_inventario(i)]

    escrever('')
    escrever('2. ZERADO NA ANVISA — %d lote(s) com saldo aqui e zero lá' % len(escrituracao))
    escrever('   Zero na ANVISA tanto pode ser entrada que não subiu quanto saldo')
    escrever('   errado no Digifarma. Confira o estoque físico ANTES de mexer na')
    escrever('   escrituração: já apareceram os dois casos.')
    if esperando:
        escrever('   %d estão na fila do próximo envio: o envio resolve sozinho.'
                 % len(esperando))
    if recentes:
        escrever('   %d entraram em %s ou depois, e o inventário da ANVISA é de %s:'
                 % (len(recentes), br(data_inventario), br(data_inventario)))
        escrever('   entrada nova não podia estar num inventário mais velho. Estes não')
        escrever('   são pendência — confira no próximo inventário que o Anvisa.exe baixar.')

    escrever('')
    escrever('   PRECISAM DE ALGUÉM: %d lote(s)' % len(antigas))
    if antigas:
        # agrupar por medicamento: quando TODO lote de um produto falta no
        # SNGPC, mês após mês, o problema é o cadastro dele, não o envio
        grupos = {}
        for i in antigas:
            grupos.setdefault((i['ms'], i['descricao']), []).append(i)
        repetidos = {k: v for k, v in grupos.items() if len(v) > 1}
        if repetidos:
            escrever('   Comece por estes: o registro M.S. inteiro está zerado na ANVISA,')
            escrever('   em vários lotes e de notas de meses diferentes. Um M.S. de cada')
            escrever('   vez resolve vários lotes — confira o saldo dele na ANVISA e o')
            escrever('   estoque físico, e veja se o Digifarma é que está errado.')
            for (ms, desc), itens_grupo in sorted(repetidos.items(), key=lambda x: -len(x[1])):
                escrever('      %-42s M.S. %-16s %d lotes' % (desc[:42], formatar_ms(ms),
                                                              len(itens_grupo)))
        escrever('')
    for i in antigas:
        entrada = entradas.get(chave_do(i), {})
        escrever('   %-42s lote %-14s Digifarma %g · SNGPC %g' % (
            i['descricao'][:42], i['lote'] or '(vazio)',
            i['saldoDigifarma'], i['saldoSngpc']))
        escrever('   %-42s M.S. %-16s %s' % (
            '', formatar_ms(i['ms']),
            ('nota %d de %s · %s' % (
                entrada['nota'], br(entrada.get('data')),
                'já transmitida' if entrada['nota'] <= ponteiro_entrada
                else 'não transmitida')) if entrada.get('nota') else ''))

    if recentes:
        escrever('')
        escrever('   — entradas novas, só conferir no próximo inventário da ANVISA —')
        for i in recentes:
            entrada = entradas.get(chave_do(i), {})
            escrever('   %-42s lote %-14s Digifarma %g · entrou %s' % (
                i['descricao'][:42], i['lote'] or '(vazio)',
                i['saldoDigifarma'], br(entrada.get('data'))))
    if esperando:
        escrever('')
        escrever('   — já na fila do próximo envio, só conferir depois que subir —')
        for i in esperando:
            escrever('   %-42s lote %-14s Digifarma %g' % (
                i['descricao'][:42], i['lote'] or '(vazio)', i['saldoDigifarma']))

    # ---------- 3 ----------
    contar = sorted(por_motivo.get('quantidade', []) + por_motivo.get('so_na_anvisa', [])
                    + por_motivo.get('lote_trocado', []),
                    key=lambda i: -abs(i['diferenca']))
    escrever('')
    escrever('3. CONFERIR NA PRATELEIRA — %d lote(s) com contagem diferente' % len(contar))
    escrever('   Os dois lados conhecem o lote e discordam do número.')
    escrever('')
    # Segunda linha com código e M.S. porque é com eles que se acha o
    # produto no Digifarma e no site da ANVISA. A farmácia leu esta lista,
    # escolheu um item e teve que perguntar o código — o relatório mandava
    # conferir na prateleira sem dizer o que procurar.
    #
    # E quando dois lotes do MESMO medicamento aparecem com diferenças que
    # se anulam, isso vai dito: não falta nem sobra nada, são caixas
    # registradas no lote errado, e a conferência é ler o lote impresso —
    # não contar quantidade.
    por_ms_contar = {}
    for i in contar:
        por_ms_contar.setdefault(i['ms'], []).append(i)

    for i in contar:
        escrever('   %-42s lote %-14s Digifarma %-6g SNGPC %-6g dif %+g' % (
            i['descricao'][:42], i['lote'] or '(vazio)',
            i['saldoDigifarma'], i['saldoSngpc'], i['diferenca']))
        irmaos = por_ms_contar.get(i['ms'], [])
        soma = round(sum(x['diferenca'] for x in irmaos), 3)
        recado = ''
        if len(irmaos) > 1 and not soma:
            outros = [x['lote'] or '(vazio)' for x in irmaos if x is not i]
            recado = ' · TROCA DE LOTE com %s: a soma bate, confira o lote impresso' % (
                ', '.join(outros))
        escrever('   %-42s cód. %-10s M.S. %s%s' % (
            '', i['codigo'] or '—', formatar_ms(i["ms"]) or '—', recado))

    restos = por_motivo.get('resto_no_lote', [])
    if restos:
        escrever('')
        escrever('4. RESTO NA TABELA DE LOTES — %d lote(s)' % len(restos))
        escrever('   Produto zerado no balcão e na ANVISA, com saldo só em LOTES.')
        escrever('   Não é divergência com a ANVISA: não mexa na escrituração.')
        escrever('')
        for i in restos:
            escrever('   %-42s lote %-14s LOTES %g · cód. %s' % (
                i['descricao'][:42], i['lote'] or '(vazio)', i['saldoDigifarma'],
                i['codigo'] or '—'))

    escrever('')
    escrever('=' * 78)
    escrever('Nada aqui foi alterado no Digifarma nem transmitido: esta lista só lê.')

    caminho = os.path.join(PASTA, 'tarefas_saldo_%s.txt'
                           % datetime.date.today().isoformat())
    try:
        with open(caminho, 'w', encoding='utf-8') as f:
            f.write('\n'.join(linhas) + '\n')
        print('\nGravado em %s' % caminho)
    except Exception as e:
        registrar('Não consegui gravar o arquivo das tarefas: %s' % e)
    return True


def classificar_inventario_anvisa(conexao):
    """Separa a INVENTARIO_SNGPC em três: o que entra na comparação, o que
    fica de fora por não ser controlado, e o que entra sem ter produto no
    cadastro. Serve ao --inventario e ao diagnóstico que sobe ao app."""
    linhas = consultar(conexao, CONSULTAS['inventario_sngpc'])
    if not linhas:
        return {'total': 0, 'entram': [], 'fora': [], 'semCadastro': [], 'usados': {}}

    campos = list(linhas[0])
    usados = {chave: escolher_campo(campos, regras)
              for chave, regras in CAMPOS_INVENTARIO.items()}
    campo_produto = next((c for c in campos if c.strip().upper() == 'PRODUTO_ID'), None)

    nomes, controlados, conhecidos, por_ms, barras = {}, set(), set(), {}, {}
    if campo_produto:
        controlados, conhecidos, por_ms, nomes = classes_dos_produtos(conexao, barras)

    grupos = {'entram': [], 'fora': [], 'semCadastro': []}
    for linha in linhas:
        produto = produto_da_linha(linha, campo_produto, usados['ms'], por_ms)
        if not campo_produto:
            nome = 'entram'
        elif produto in controlados:
            nome = 'entram'
        elif produto in conhecidos:
            nome = 'fora'
        else:
            nome = 'semCadastro'
        grupos[nome].append((produto, linha))

    return dict(grupos, total=len(linhas), usados=usados, nomes=nomes, barras=barras,
                temProdutoId=bool(campo_produto))


# O que a tabela SNGPC pode publicar. Fora daqui ficam EMAIL, SENHA,
# CPF_RESPONSAVEL_SNGPC, os HASH e o LINK_API: credencial e dado pessoal
# não sobem para o Firebase nem para a tela de ninguém.
COLUNAS_SNGPC_PUBLICAS = {
    'ULTIMO_ENVIO_SNGPC', 'ULTIMO_ENVIO_INVENTARIO', 'ULTIMO_PERIODO_TRANSMITIDO',
    'ULT_ENTRADA_CAB_NOTA_ID', 'ULT_SAIDA_VENDA_NOTA_ID', 'ULT_SAIDA_PERDA_ID',
    'ULT_SAIDA_TRANSFERENCIA_ID', 'DATA_HORA_INICIO_SINC', 'DATA_HORA_SINC',
    'ID_TERMINAL_SINC', 'DIAS_EXECUCAO_INVENT_SINC', 'ULTIMA_DT_INVENTARIO_SINC',
    'INVENTARIO_ACEITO', 'ENVIO_API', 'XML_MANIPULACAO', 'EXIBE_MSG_MOVIMENTACAO',
}


def snapshot_diagnostico(conexao):
    """Os números que respondem "por que ainda há divergência", num formato
    que cabe na tela do celular. Sobe junto com as vendas, de 5 em 5
    minutos, para quem não está no servidor conseguir ver."""
    linhas = consultar(conexao, CONSULTAS['ponteiros'])
    ponteiros = linhas[0] if linhas else {}
    ptr_venda = int(numero(ponteiros.get('ULT_SAIDA_VENDA_NOTA_ID')))
    ptr_entrada = int(numero(ponteiros.get('ULT_ENTRADA_CAB_NOTA_ID')))
    guardar_ponteiros(ptr_venda, ptr_entrada)

    pendentes = {}
    try:
        pendentes['vendas'] = len(consultar(conexao, CONSULTAS['saidas_pendentes'],
                                            (ptr_venda,)))
        pendentes['entradas'] = len(consultar(conexao, CONSULTAS['entradas_pendentes'],
                                              (ptr_entrada,)))
    except Exception as e:
        registrar('Diagnóstico: não consegui contar os pendentes: %s' % e)

    inventario = {}
    try:
        grupos = classificar_inventario_anvisa(conexao)
        inventario = {
            'linhas': grupos['total'],
            'entram': len(grupos['entram']),
            'foraDoCriterio': len(grupos['fora']),
            'semProdutoNoCadastro': len(grupos['semCadastro']),
        }
    except Exception as e:
        registrar('Diagnóstico: não consegui classificar o inventário: %s' % e)

    # O que a instalação respondeu sobre vendedor, distribuidora e
    # laboratório. Sem isto, coluna que não existe vira campo vazio na tela e
    # ninguém descobre a diferença entre "não achei a coluna" e "a venda não tem vendedor".
    quem = {}
    try:
        mapa = campos_por_tabela(conexao)
        fks = chaves_estrangeiras(conexao)
        for rotulo, tabela, candidatas, pistas in (
                ('vendedor', 'CAB_VENDAS', COLUNAS_VENDEDOR, PISTAS_VENDEDOR),
                ('fornecedor', 'CAB_NOTAS', COLUNAS_FORNECEDOR, PISTAS_FORNECEDOR),
                ('laboratorio', 'PRODUTOS', COLUNAS_LABORATORIO, PISTAS_LABORATORIO)):
            if rotulo == 'laboratorio':
                coluna, apoio, nome, _ = coluna_de_laboratorio(mapa, fks)
            else:
                coluna, apoio, nome, _ = descobrir_quem(mapa, tabela, candidatas,
                                                        pistas, fks)
            quem[rotulo] = {
                'coluna': coluna or '',
                'tabela': apoio or '',
                'nome': nome or '',
                # não achando a COLUNA, as que parecem gente naquela tabela
                'parecidas': sorted(
                    c for c in mapa.get(tabela, ())
                    if any(p in c for p in (pistas if tabela == 'PRODUTOS'
                                            else PARECEM_GENTE))) if not coluna else [],
                # achando a coluna e não o CADASTRO, por que cada candidata
                # foi recusada. "Não achei" manda abrir o banco; "olhei a
                # FORNECEDORES e ela não tem coluna de nome" resolve na hora
                'tentadas': apoios_tentados(mapa, coluna, pistas)
                            if coluna and not apoio else [],
            }
        # O laboratório nunca foi visto no banco real. Sem achar, sobe a
        # lista inteira da PRODUTOS e as tabelas com cara de laboratório:
        # nome de coluna não é dado de ninguém, e é com ele que a próxima
        # correção deixa de ser palpite.
        lab = quem['laboratorio']
        if not lab['coluna'] or not lab['tabela']:
            lab['colunasDaTabela'] = sorted(mapa.get('PRODUTOS', ()))
            lab['tabelasParecidas'] = [
                {'tabela': t, 'colunas': sorted(mapa[t])[:40]}
                for t in sorted(mapa)
                if any(p in t for p in ('LABORAT', 'FABRIC', 'LAB_'))][:10]
        # A chave de acesso é o caminho que não depende de cadastro: dela
        # sai o CNPJ do emitente por aritmética, e o XML da nota traz o
        # nome. Sem saber se a coluna existe, isso é palpite outra vez.
        campos_nota = mapa.get('CAB_NOTAS', set())
        quem['nfe'] = {
            'coluna': next((c for c in COLUNAS_CHAVE_NFE if c in campos_nota), ''),
            'parecidas': sorted(c for c in campos_nota
                                if any(p in c for p in ('CHAVE', 'NFE', 'DANFE'))),
        }
    except Exception as e:
        registrar('Diagnóstico: não consegui ler o esquema: %s' % e)

    return {
        'em': datetime.datetime.now().isoformat(timespec='seconds'),
        'ponteiroVenda': ptr_venda,
        'ponteiroEntrada': ptr_entrada,
        'quem': quem,
        'ultimoEnvio': texto(ponteiros.get('ULTIMO_ENVIO_SNGPC'))[:10] or None,
        'pendentes': pendentes,
        'inventarioSngpc': inventario,
        # Da tabela SNGPC, só o que serve para diagnóstico — por LISTA DE
        # PERMISSÃO, não por bloqueio. Ela guarda EMAIL e SENHA do SNGPC e o
        # CPF do responsável; publicar "tudo menos o que eu lembrar de tirar"
        # é como uma credencial vaza. Coluna nova só aparece aqui depois de
        # alguém olhar para ela e decidir.
        'tabelaSngpc': {texto(k): texto(v)[:60] for k, v in ponteiros.items()
                        if v is not None and texto(k).upper() in COLUNAS_SNGPC_PUBLICAS},
    }


def modo_inventario(config):
    """Abre o inventário do SNGPC linha a linha e diz o que entra, o que sai
    e por quê. Só o banco da farmácia sabe QUAIS são os produtos; este
    comando é o que os nomeia."""
    conexao = conectar_firebird(config)
    try:
        grupos = classificar_inventario_anvisa(conexao)
    finally:
        fechar(conexao)

    if not grupos['total']:
        print('INVENTARIO_SNGPC está vazia. Rode o Anvisa.exe e faça o login.')
        return False

    usados, nomes = grupos['usados'], grupos.get('nomes', {})
    barras = grupos.get('barras', {})
    print('INVENTARIO_SNGPC — %d linha(s)' % grupos['total'])
    print('colunas usadas: %s\n' % ', '.join(
        '%s=%s' % (k, v) for k, v in sorted(usados.items()) if v))
    if not grupos.get('temProdutoId'):
        print('A tabela não tem PRODUTO_ID: não dá para dizer quem é controlado,')
        print('e o inventário entra inteiro.')
        return True

    entram, fora, sem_cadastro = grupos['entram'], grupos['fora'], grupos['semCadastro']

    def mostrar(titulo, grupo, explicacao):
        print('%s: %d' % (titulo, len(grupo)))
        print('  %s' % explicacao)
        for produto, linha in grupo:
            print('     cód %-8s %-38s EAN %-14s M.S. %-18s lote %-14s %g' % (
                produto or '—',
                (nomes.get(produto) or texto(linha.get(usados['descricao'])) or '—')[:38],
                barras.get(produto) or '—',
                formatar_ms(linha.get(usados['ms'])),
                texto(linha.get(usados['lote'])) or '—',
                numero(linha.get(usados['quantidade']))))
        print('')

    mostrar('ENTRAM na comparação (controlados)', entram,
            'psicotrópico ou antimicrobiano no cadastro do Digifarma')
    mostrar('FICAM DE FORA (não controlados)', fora,
            'estão no cadastro e NÃO estão marcados: não são do SNGPC')
    mostrar('ENTRAM, mas sem produto no cadastro', sem_cadastro,
            'o SNGPC tem e o Digifarma não conhece — pode ser divergência de verdade')
    return True


def modo_resumo(config):
    """Divergência que sobra é diferença de estoque de verdade ou lote
    escrito diferente dos dois lados? Este resumo separa uma coisa da
    outra antes de alguém sair conferindo prateleira."""
    conexao = conectar_firebird(config)
    try:
        por_chave, info = saldo_por_lote(conexao, config)
        saldo_anvisa, inventario_em, _, _ = ler_inventario_anvisa(conexao)

        digi = {k: v['saldoDigifarma'] for k, v in por_chave.items() if v['saldoDigifarma']}
        anvisa = {k: v for k, v in saldo_anvisa.items() if v}
        descricao = {k: v['descricao'] for k, v in por_chave.items()}

        comuns = set(digi) & set(anvisa)
        iguais = [k for k in comuns if abs(digi[k] - anvisa[k]) < 0.001]
        so_digi = sorted(set(digi) - set(anvisa), key=lambda k: -digi[k])
        so_anvisa = sorted(set(anvisa) - set(digi), key=lambda k: -anvisa[k])

        print('saldo por LOTES.%s (modo %s)' % (info['coluna'], info['modo']))
        print('inventário da ANVISA de %s\n' % (inventario_em or '(sem data)'))
        print('  lotes com saldo no Digifarma: %d' % len(digi))
        print('  lotes com saldo na ANVISA:    %d' % len(anvisa))
        print('  casaram (M.S. + lote):        %d — %d batendo, %d com valor diferente'
              % (len(comuns), len(iguais), len(comuns) - len(iguais)))
        print('  só no Digifarma:              %d' % len(so_digi))
        print('  só na ANVISA:                 %d' % len(so_anvisa))

        # quantas das que não casaram casariam se o lote fosse comparado
        # ignorando zero à esquerda e pontuação
        frouxa_anvisa = {}
        for k in so_anvisa:
            frouxa_anvisa.setdefault(chave_frouxa(k), []).append(k)
        pares = [(k, frouxa_anvisa[chave_frouxa(k)][0])
                 for k in so_digi if chave_frouxa(k) in frouxa_anvisa]

        print('\n  casariam se o lote fosse comparado sem zero à esquerda\n'
              '  e sem pontuação: %d' % len(pares))
        for d, a in pares[:15]:
            print('      %-40s lote Digifarma %-14s ANVISA %-14s'
                  % (descricao.get(d, '')[:40], d[1] or '(vazio)', a[1] or '(vazio)'))

        # mesmo remédio, lote que a ANVISA não tem de jeito nenhum
        ms_anvisa = {k[0] for k in anvisa}
        sem_o_ms = [k for k in so_digi if k[0] not in ms_anvisa]
        print('\n  no Digifarma com saldo e o M.S. nem aparece na ANVISA: %d' % len(sem_o_ms))
        print('  (costuma ser entrada que ainda não foi transmitida)')

        print('\n  maiores diferenças de valor entre os que casaram:')
        for k in sorted(comuns, key=lambda k: -abs(digi[k] - anvisa[k]))[:15]:
            if abs(digi[k] - anvisa[k]) < 0.001:
                break
            print('      %-40s lote %-12s Digifarma %-8g ANVISA %g'
                  % (descricao.get(k, '')[:40], k[1], digi[k], anvisa[k]))

        sem_ms = [k for k in digi if not k[0]]
        if sem_ms:
            print('\n  lotes com saldo e SEM registro M.S. no cadastro: %d' % len(sem_ms))
            print('  (o SNGPC recusa medicamento sem M.S.: nunca foram transmitidos)')
            for k in sorted(sem_ms, key=lambda k: -digi[k])[:10]:
                print('      %-40s lote %-12s %g'
                      % (descricao.get(k, '')[:40], k[1], digi[k]))

        negativos = [k for k in digi if digi[k] < 0]
        if negativos:
            print('\n  lotes com saldo NEGATIVO no Digifarma: %d' % len(negativos))
            print('  (saída lançada sem entrada; é dado torto no Digifarma, não conta do agente)')
            for k in sorted(negativos, key=lambda k: digi[k])[:10]:
                print('      %-40s lote %-12s %g'
                      % (descricao.get(k, '')[:40], k[1], digi[k]))
        return True
    finally:
        fechar(conexao)


def modo_linhas(config, lote):
    """Despeja TUDO que a base guarda sobre um lote: cada linha de LOTES com
    todas as suas colunas, e cada venda daquele lote. É o que mostra se
    existe uma coluna de saldo que o agente ainda não conhece."""
    conexao = conectar_firebird(config)
    try:
        alvo = str(lote or '').strip().upper()
        linhas = consultar(conexao, CONSULTAS['linhas_do_lote'], (alvo,))
        if not linhas:
            print('Nenhuma linha em LOTES com o lote "%s".' % alvo)
            return False

        print('LOTES — %d linha(s) do lote %s\n' % (len(linhas), alvo))
        for i, linha in enumerate(linhas, 1):
            print('  linha %d' % i)
            for campo in sorted(linha):
                # coluna vazia também é notícia: esconder o que está nulo
                # esconde justamente a coluna que a gente procura
                print('    %-26s %s' % (campo, texto(linha[campo]) or '(vazio)'))
            print('')

        try:
            vendas = consultar(conexao, CONSULTAS['vendas_do_lote'], (alvo,))
        except Exception as e:
            registrar('Não consegui listar as vendas do lote: %s' % e)
            vendas = []

        print('ITEM_VENDAS_LOTES — %d venda(s) do lote %s' % (len(vendas), alvo))
        total = 0.0
        for v in vendas:
            contada = (texto(v.get('CANCELADO')).upper() != 'S'
                       and numero(v.get('RECEBIDO')) > 0)
            if contada:
                total += numero(v.get('QUANTIDADE'))
            print('    venda %-10s %s  qtd %-6g %s' % (
                texto(v.get('VENDA_NOTA_ID')), texto(v.get('DATA')),
                numero(v.get('QUANTIDADE')),
                '' if contada else '(fora da conta: cancelada ou não recebida)'))
        print('\n  total descontado pelo agente: %g' % total)
        print('\nCompare com a tela do Digifarma. Se o saldo de lá for outro,')
        print('alguma coluna acima é o saldo verdadeiro — me diga qual.')
        return True
    finally:
        fechar(conexao)


def modo_teste(config):
    print('Banco Firebird: %s' % config['banco'])
    conexao = conectar_firebird(config)
    linhas = consultar(conexao, CONSULTAS['ponteiros'])
    fechar(conexao)
    # A tabela SNGPC guarda EMAIL, SENHA e o CPF do responsavel. Esta tela
    # aparece no INSTALAR_AGENTE.bat e costuma ser copiada para conversa:
    # mostra so o que ja e publico no diagnostico.
    publicas = {k: v for k, v in (linhas[0] if linhas else {}).items()
                if texto(k).upper() in COLUNAS_SNGPC_PUBLICAS}
    print('  conectou. Ponteiros do SNGPC: %s' % (publicas if linhas else 'tabela SNGPC vazia'))

    print('Firebase: %s' % config['url_banco'])
    db = conectar_firebase(config)
    try:
        db.reference('farmacia/inventario/atualizadoEm').set(
            datetime.datetime.now().isoformat(timespec='seconds'))
    except Exception as e:
        if erro_de_permissao(e):
            print('\n' + recado_de_permissao(config))
            raise SystemExit(1)
        raise
    print('  escreveu em farmacia/inventario/atualizadoEm.')
    print('\nTudo certo.')


# ============================================================
# ENTRADA
# ============================================================
def terminal_aguenta_qualquer_texto():
    """Faz o terminal engolir caractere que ele não sabe imprimir.

    Em 27/08 o servidor abortou o passo do log com

        UnicodeEncodeError: 'charmap' codec can't encode characters
        in position 44-45

    O terminal do Windows é cp1252 e o anvisa.log tem 59 mil linhas escritas
    por outro programa, com o que ele quiser dentro. Uma linha com um
    caractere fora da tabela derrubava o modo INTEIRO — e, no
    CONSERTAR_TUDO, levava junto o passo que colhia o diagnóstico.

    Perder a resposta de uma visita ao servidor por causa de um acento é
    caro demais. Um caractere ilegível vira "?" e a vida segue: o texto está
    ali para ser lido por gente, não conferido byte a byte.

    Vale para as duas saídas e para todos os modos de uma vez — consertar
    print por print seria consertar 229 vezes e esquecer o 230º."""
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors='replace')
        except Exception:
            # StringIO da captura de saída, Python antigo, fluxo fechado:
            # nenhum deles é motivo para o agente não rodar.
            pass


def principal():
    terminal_aguenta_qualquer_texto()
    parser = ParserQueExplica(
        description='Agente SNGPC — Digifarma para Firebase')
    parser.add_argument('data', nargs='?', help='data do inventário, DD/MM/AAAA')
    parser.add_argument('--auto', action='store_true', help='sincronização completa')
    parser.add_argument('--fila', action='store_true', help='atende os botões do app')
    parser.add_argument('--envio', action='store_true', help='usa o inventário vigente no último envio')
    parser.add_argument('--schema', action='store_true', help='confere as tabelas da base')
    parser.add_argument('--teste', action='store_true', help='testa Firebird e Firebase')
    parser.add_argument('--colunas', metavar='TABELA', nargs='?', const='',
                        help='lista as colunas de uma tabela; sem nome, lista as tabelas')
    parser.add_argument('--saldo', metavar='TEXTO', nargs='?', const='',
                        help='mostra como o saldo de um lote foi apurado')
    parser.add_argument('--linhas', metavar='LOTE',
                        help='despeja todas as colunas de LOTES de um lote')
    parser.add_argument('--resumo', action='store_true',
                        help='separa divergência de verdade de lote escrito diferente')
    parser.add_argument('--inventario', action='store_true',
                        help='mostra o inventário do SNGPC: o que entra, o que sai e por quê')
    parser.add_argument('--tarefas', action='store_true',
                        help='as divergências em três listas de trabalho, na ordem de resolver')
    parser.add_argument('--negativos', metavar='TEXTO', nargs='?', const='',
                        help='abre cada lote negativo: o que entrou, o que vendeu, e os lotes irmãos')
    parser.add_argument('--comparacao', metavar='TEXTO', nargs='?', const='',
                        help='gera a folha de conferência em HTML, para imprimir')
    parser.add_argument('--produto', metavar='TEXTO', nargs='?', const='',
                        help='mostra o cadastro: registro M.S., código de barras e a marcação')
    parser.add_argument('--totais', metavar='TEXTO', nargs='?', const='',
                        help='PRODUTOS.PROD_SALDO comparado com a soma dos lotes')
    parser.add_argument('--receitas', metavar='DIAS', nargs='?', const='',
                        help='que colunas de VENDAS_PSICOTROPICOS estão preenchidas em cada venda')
    parser.add_argument('--atualizar', action='store_true',
                        help='baixa a versão mais nova do agente do GitHub e se substitui')
    parser.add_argument('--regras', action='store_true',
                        help='publica as regras do Firebase a partir do GitHub')
    parser.add_argument('--anvisa', action='store_true',
                        help='abre o Anvisa.exe na tela de quem está no servidor')
    parser.add_argument('--log-anvisa', dest='log_anvisa', metavar='LINHAS',
                        nargs='?', const='',
                        help='mostra o fim do anvisa.log, onde o Anvisa.exe conta o que fez')
    parser.add_argument('--tarefa-anvisa', dest='tarefa_anvisa', action='store_true',
                        help='recria a tarefa do Anvisa.exe no nome de quem usa a máquina')
    parser.add_argument('--pendentes', action='store_true',
                        help='lista o que exatamente vai no próximo envio ao SNGPC')
    parser.add_argument('--ponteiro', action='store_true',
                        help='descobre até qual venda o SNGPC já recebeu')
    parser.add_argument('--login-sngpc', dest='login_sngpc', action='store_true',
                        help='diz se o Digifarma guarda o login do site do SNGPC')
    parser.add_argument('--retorno-anvisa', dest='retorno_anvisa', action='store_true',
                        help='procura onde o Digifarma guarda o aceite/recusa do site')
    parser.add_argument('--buscar-xml', dest='buscar_xml', metavar='MS_OU_LOTE', nargs='?', const='',
                        help='procura M.S./lote nos XML de transmissão (vazio: os lotes com divergência)')
    parser.add_argument('--config', metavar='CHAVE=VALOR',
                        help='muda uma chave do agente_config.json sem editar JSON à mão')
    args = parser.parse_args()

    config = carregar_config()
    sys.path.insert(0, PASTA)

    data_inventario = None
    if args.data:
        try:
            data_inventario = datetime.datetime.strptime(args.data, '%d/%m/%Y').date().isoformat()
        except ValueError:
            raise SystemExit('Data em formato DD/MM/AAAA, por exemplo 31/07/2026.')

    try:
        if args.colunas is not None:
            # sem o nome da tabela, dizer QUAIS existem é mais útil que o
            # erro do argparse — quem esqueceu o nome não o tem na cabeça
            if not args.colunas:
                print('Diga a tabela, por exemplo: --colunas PRODUTOS\n')
                print('As que este agente conhece:')
                for nome in TABELAS_ESPERADAS:
                    print('  %s' % nome)
                raise SystemExit(1)
            raise SystemExit(0 if modo_colunas(config, args.colunas) else 1)
        if args.totais is not None:
            raise SystemExit(0 if modo_totais(config, args.totais) else 1)
        if args.receitas is not None:
            raise SystemExit(0 if modo_receitas(config, args.receitas) else 1)
        if args.config:
            raise SystemExit(0 if modo_config(args.config) else 1)
        if args.atualizar:
            print(atualizar_agente(config))
            raise SystemExit(0)
        if args.regras:
            raise SystemExit(0 if modo_regras(config) else 1)
        if args.anvisa:
            raise SystemExit(0 if modo_anvisa(config) else 1)
        if args.log_anvisa is not None:
            raise SystemExit(0 if modo_log_anvisa(config, args.log_anvisa) else 1)
        if args.tarefa_anvisa:
            raise SystemExit(0 if modo_tarefa_anvisa(config) else 1)
        if args.pendentes:
            raise SystemExit(0 if modo_pendentes(config) else 1)
        if args.ponteiro:
            raise SystemExit(0 if modo_ponteiro(config) else 1)
        if args.login_sngpc:
            raise SystemExit(0 if modo_login_sngpc(config) else 1)
        if args.retorno_anvisa:
            raise SystemExit(0 if modo_retorno_anvisa(config) else 1)
        if args.buscar_xml is not None:
            raise SystemExit(0 if modo_buscar_xml(config, args.buscar_xml) else 1)
        if args.produto is not None:
            raise SystemExit(0 if modo_produto(config, args.produto) else 1)
        if args.comparacao is not None:
            raise SystemExit(0 if modo_comparacao(config, args.comparacao) else 1)
        if args.negativos is not None:
            raise SystemExit(0 if modo_negativos(config, args.negativos) else 1)
        if args.tarefas:
            raise SystemExit(0 if modo_tarefas(config) else 1)
        if args.inventario:
            raise SystemExit(0 if modo_inventario(config) else 1)
        if args.resumo:
            raise SystemExit(0 if modo_resumo(config) else 1)
        if args.linhas:
            raise SystemExit(0 if modo_linhas(config, args.linhas) else 1)
        if args.saldo is not None:
            raise SystemExit(0 if modo_investigar_lote(config, args.saldo) else 1)
        if args.schema:
            raise SystemExit(0 if modo_schema(config) else 1)
        if args.teste:
            modo_teste(config)
        elif args.fila:
            modo_fila(config)
        else:
            modo_auto(config, data_inventario, args.envio)
    except SystemExit:
        raise
    except Exception as e:
        registrar('ERRO: %s' % e)
        registrar(traceback.format_exc())
        raise SystemExit(1)


if __name__ == '__main__':
    principal()
