# -*- coding: utf-8 -*-
"""
teste_agente.py — roda o agente com um banco simulado.

Não abre o Digifarma nem escreve no Firebase: substitui a função
consultar() por respostas fixas e confere o que sai. Serve para
validar uma alteração no agente_auto.py antes de levar ao servidor.

    python teste_agente.py
"""

import contextlib
import datetime
import io
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agente_auto as ag  # noqa: E402
import mapa_xml           # noqa: E402

XML_EXEMPLO = """<?xml version="1.0" encoding="UTF-8"?>
<mensagemSNGPC xmlns="urn:sngpc:anvisa">
 <transacao><medicamentos>
  <medicamento>
   <registroMSMedicamento>1.0033.0122.001-9</registroMSMedicamento>
   <descricaoMedicamento>CLONAZEPAM 2MG CX 30 CP</descricaoMedicamento>
   <numeroLoteMedicamento>L2345A</numeroLoteMedicamento>
   <quantidadeMedicamento>30</quantidadeMedicamento>
   <dataVenda>2026-08-09</dataVenda>
  </medicamento>
  <medicamento>
   <registroMSMedicamento>1.0033.0122.001-9</registroMSMedicamento>
   <descricaoMedicamento>CLONAZEPAM 2MG CX 30 CP</descricaoMedicamento>
   <numeroLoteMedicamento>L2345A</numeroLoteMedicamento>
   <quantidadeMedicamento>30</quantidadeMedicamento>
   <dataVenda>2026-08-09</dataVenda>
  </medicamento>
  <medicamento>
   <registroMSMedicamento>1.4444.0001.002-3</registroMSMedicamento>
   <descricaoMedicamento>ALPRAZOLAM 1MG CX 20 CP</descricaoMedicamento>
   <numeroLoteMedicamento>b77z</numeroLoteMedicamento>
   <quantidadeMedicamento>20</quantidadeMedicamento>
   <dataVenda>2026-08-09</dataVenda>
  </medicamento>
 </medicamentos></transacao>
</mensagemSNGPC>
"""

RESPOSTAS = {
    'ponteiros': [{'ULT_SAIDA_VENDA_NOTA_ID': 8821, 'ULT_ENTRADA_CAB_NOTA_ID': 3310,
                   'ULT_SAIDA_PERDA_ID': 0, 'ULT_SAIDA_TRANSFERENCIA_ID': 0,
                   'ULTIMO_ENVIO_SNGPC': datetime.date(2026, 8, 5),
                   'ENVIO_API': 'N', 'CNPJ': '00000000000000'}],
    'saidas_pendentes': [
        {'VENDA_NOTA_ID': 8830, 'DATA': datetime.date(2026, 8, 6), 'PRODUTO': 'CLONAZEPAM',
         'REGISTRO_MS': '1003301220019', 'COD_BARRAS': '789', 'NUM_LOTE': 'L2345A', 'QUANTIDADE': 30},
    ],
    'entradas_pendentes': [
        {'CAB_NOTA_ID': 3315, 'NOTA_FISCAL': '206800', 'DATA_RECEBIMENTO': datetime.date(2026, 8, 6),
         'PRODUTO': 'ALPRAZOLAM', 'REGISTRO_MS': '1444400010023', 'COD_BARRAS': '790',
         'NUM_LOTE': 'B77Z', 'QUANTIDADE': 20},
    ],
    'controlados_em_estoque': [
        {'PRODUTO_ID': 101, 'PRODUTO': 'CLONAZEPAM 2MG', 'REGISTRO_MS': '1.0033.0122.001-9',
         'COD_BARRAS': '789', 'PSICOTROPICO': 'S', 'ANTIMICROBIANO': 'N',
         'PROD_SALDO': 12, 'SOMA_LOTES': 10},
        {'PRODUTO_ID': 102, 'PRODUTO': 'AMOXICILINA 500MG', 'REGISTRO_MS': '1.4444.0001.002-3',
         'COD_BARRAS': '790', 'PSICOTROPICO': 'N', 'ANTIMICROBIANO': 'S',
         'PROD_SALDO': 5, 'SOMA_LOTES': 5, 'PROD_ATIVO': 'S'},
        # cadastro inativo, mas vendido: entra nas vendas, entra aqui (Somalium, 29/10)
        {'PRODUTO_ID': 104, 'PRODUTO': 'SOMALIUM 3MG', 'REGISTRO_MS': '1.0974.0213.001-1',
         'COD_BARRAS': '792', 'PSICOTROPICO': 'S', 'ANTIMICROBIANO': 'N',
         'PROD_SALDO': 0, 'SOMA_LOTES': 0, 'PROD_ATIVO': 'N'},
        {'PRODUTO_ID': 103, 'PRODUTO': 'DIPIRONA 500MG', 'REGISTRO_MS': '1.0000.0000.000-0',
         'COD_BARRAS': '791', 'PSICOTROPICO': 'N', 'ANTIMICROBIANO': 'N',
         'PROD_SALDO': 99, 'SOMA_LOTES': 99},
    ],
    'perdas_pendentes': [],
    'transferencias_pendentes': [],
    'saidas_periodo': [
        # bate com o XML real: 2 vendas do dia 04/08
        {'VENDA': 8801, 'DATA': datetime.date(2026, 8, 4), 'PRODUTO': 'ALPRAZOLAM',
         'REGISTRO_MS': '1023506630204', 'NUM_LOTE': '5F9779', 'QUANTIDADE': 1},
        # esta saiu no banco e NÃO foi para o XML
        {'VENDA': 8802, 'DATA': datetime.date(2026, 8, 4), 'PRODUTO': 'RIVOTRIL',
         'REGISTRO_MS': '1999900090011', 'NUM_LOTE': 'Z9', 'QUANTIDADE': 10},
    ],
    'vendas_problema': [
        {'VENDA': 8802, 'DATA': datetime.date(2026, 8, 4), 'PRODUTO': 'RIVOTRIL',
         'REGISTRO_MS': '1999900090011', 'QUANTIDADE': 10, 'NUM_LOTE': None,
         'RECEITA': None, 'VENDEDOR': 'BALCAO 2'},
    ],
    'inventario_sngpc': [
        {'REGISTRO_MS': '1023506630204', 'MEDICAMENTO': 'ALPRAZOLAM', 'LOTE': '5F9779',
         'QUANTIDADE': 8, 'DATA_ATUALIZACAO': '2026-08-05'},
        {'REGISTRO_MS': '1057306610050', 'MEDICAMENTO': 'ARIPIPRAZOL', 'LOTE': '2604608',
         'QUANTIDADE': 2, 'DATA_ATUALIZACAO': '2026-08-05'},
    ],
    'saldo_digifarma': [
        # 5 no Digifarma contra 8 na ANVISA -> falta 3
        {'PRODUTO_ID': 100, 'PRODUTO': 'ALPRAZOLAM', 'REGISTRO_MS': '1023506630204',
         'COD_BARRAS': '789', 'NUM_LOTE': '5F9779', 'LOTE_VENCIMENTO': datetime.date(2027, 9, 30), 'SALDO': 5},
        # bate certinho
        {'PRODUTO_ID': 200, 'PRODUTO': 'ARIPIPRAZOL', 'REGISTRO_MS': '1057306610050',
         'COD_BARRAS': '790', 'NUM_LOTE': '2604608', 'LOTE_VENCIMENTO': datetime.date(2027, 3, 31), 'SALDO': 2},
    ],
}

falhas = []


def conferir(titulo, condicao, detalhe=''):
    if condicao:
        print('  ok    ' + titulo)
    else:
        falhas.append(titulo)
        print('  FALHA ' + titulo + ('\n        ' + str(detalhe) if detalhe else ''))


def psico_ativo(controlados):
    """Cadastro sem PROD_ATIVO (NULL) ou com 'S' não vira inativo."""
    return all(not c.get('inativo') for c in controlados if c['codigo'] in ('101', '102'))


def numero_ok(item):
    """Lote cujo saldo do Digifarma é diferente da foto: nunca é o caso
    "iguais com movimento"."""
    return item.get('saldoDigifarma') != item.get('saldoSngpc')


def principal():
    print('\nagente SNGPC\n------------')
    # o histórico de ponteiros é estado do servidor: nos testes, fora do repositório
    pasta_ponteiros = tempfile.mkdtemp()
    ag.ARQUIVO_PONTEIROS = os.path.join(pasta_ponteiros, 'ponteiros_historico.json')

    conferir('a transmissão leva o movimento do dia anterior',
             ag.anterior('2026-08-10') == '2026-08-09')
    conferir('data em formato brasileiro', ag.br('2026-08-10') == '10/08/2026')

    # ------------------------------------------------------------
    # XML: usa o arquivo real da farmácia se estiver na pasta,
    # senão o exemplo embutido
    # ------------------------------------------------------------
    pasta = tempfile.mkdtemp()
    # cache e carimbo da API ficam na pasta do teste, nunca na do agente
    ag.ARQUIVO_CACHE_API = os.path.join(pasta, 'api_sngpc_cache.json')
    ag.ARQUIVO_TESTE_API = os.path.join(pasta, 'api_sngpc_ultimo_teste.txt')
    caminho = os.path.join(pasta, 'SNGPC.XML')
    real = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'exemplo_SNGPC.XML')
    if os.path.exists(real):
        shutil.copy(real, caminho)
    else:
        with open(caminho, 'w', encoding='utf-8') as f:
            f.write(XML_EXEMPLO)

    lido = mapa_xml.ler(caminho)
    conferir('o cabeçalho do XML dá o período exato da transmissão',
             bool(lido['cabecalho'].get('dataInicio')), lido['cabecalho'])
    conferir('entrada e venda vão para baldes separados',
             set(lido['movimentos']) <= {'entrada', 'venda', 'perda', 'transferencia', 'outro'}
             and 'venda' in lido['movimentos'], list(lido['movimentos']))
    conferir('o total conta só as vendas, não as entradas',
             lido['total'] == round(sum(i['quantidade']
                                        for i in lido['movimentos']['venda'].values()), 3))
    conferir('lote casa mesmo com caixa diferente',
             all(k[1] == k[1].upper() for k in lido['itens']))

    # ------------------------------------------------------------
    # montagem completa
    # ------------------------------------------------------------
    config = dict(ag.CONFIG_PADRAO, pasta_xml=pasta)
    por_sql = {ag.CONSULTAS[k]: v for k, v in RESPOSTAS.items() if k in ag.CONSULTAS}

    def consultar_falso(conexao, sql, parametros=()):
        if 'RDB$RELATION_FIELDS' in sql:
            return [{'CAMPO': c} for c in ('LOTE_ID', 'PRODUTO_ID', 'NUM_LOTE', 'SALDO')]
        if sql in por_sql:
            return por_sql[sql]
        # o nome pelo M.S., para a venda que só está no XML
        if 'P.REGISTRO_MS IS NOT NULL' in sql:
            return [{'REGISTRO_MS': '1.0047.0434.016-8', 'PRODUTO': 'FLUOXETINA 20MG'}]
        # controlados_em_estoque tambem tem subselect FROM LOTES: precisa
        # ser desviada ANTES, senao cai no ramo do saldo_digifarma e
        # devolve as linhas erradas.
        if 'SOMA_LOTES' in sql and 'P.PSICOTROPICO' in sql:
            return RESPOSTAS['controlados_em_estoque']
        # saldo_digifarma tem o {SALDO} trocado antes de rodar
        if 'FROM LOTES' in sql:
            return RESPOSTAS['saldo_digifarma']
        raise AssertionError('consulta não simulada:\n' + sql[:120])

    ag.consultar = consultar_falso
    dados = ag.montar_inventario(conexao=None, config=config)
    hoje = datetime.date.today().isoformat()

    conferir('lê os ponteiros do último envio',
             dados['envio']['ULT_SAIDA_VENDA_NOTA_ID'] == 8821)
    conferir('o período sai do cabeçalho do XML, não do nome do arquivo',
             dados['envio']['movimentosDe'] == lido['cabecalho']['dataInicio'], dados['envio'])
    conferir('descobre sozinho a coluna de saldo da tabela LOTES',
             dados['inventario'].get('colunaSaldo') == 'SALDO', dados['inventario'])
    conferir('o inventário vem do INVENTARIO_SNGPC (lado ANVISA)',
             dados['inventario']['itens'] == 2, dados['inventario'])

    diferencas = {i['ms']: i['diferenca'] for i in dados['itens']}
    conferir('diferença de saldo por M.S. + lote',
             diferencas.get('1023506630204') == -3.0, diferencas)
    conferir('a sincronização roda o veredito sem quebrar nos lotes comuns',
             not any(i.get('veredito') for i in dados['itens']
                     if numero_ok(i)), [i for i in dados['itens'] if i.get('veredito')])
    conferir('lote que bate não vira divergência',
             diferencas.get('1057306610050') == 0.0, diferencas)

    conferir('vendas pendentes saem pelo ponteiro, não por data',
             dados['resumoPendentes']['vendas'] == 1, dados['resumoPendentes'])
    conferir('entradas pendentes saem pelo ponteiro',
             dados['resumoPendentes']['entradas'] == 1, dados['resumoPendentes'])

    fora = [c for c in dados.get('conferencia_xml', []) if c['situacao'] == 'fora_do_xml']
    conferir('venda que não subiu no XML vira divergência',
             any(c['ms'] == '1999900090011' for c in fora), fora)
    so_xml = {c['ms']: c['descricao'] for c in dados.get('conferencia_xml', [])
              if c['situacao'] == 'so_no_xml'}
    conferir('venda que só está no XML mostra o nome do cadastro',
             so_xml.get('1004704340168') == 'FLUOXETINA 20MG', so_xml)
    conferir('entrada do XML não é confundida com venda',
             not any(c['ms'] == '1052500680092' for c in dados.get('conferencia_xml', [])))

    conferir('venda de controlado sem receita é classificada',
             dados['vendas_problema'][0]['motivo'] == 'sem_receita')

    conferir('o XML da transmissão é arquivado em enviados\\',
             os.path.exists(os.path.join(pasta, 'enviados', 'sngpc_%s.xml' % hoje)))
    conferir('mede há quanto tempo o Anvisa.exe não conclui',
             'precisaLogin' in dados['anvisa'], dados['anvisa'])

    # --- mesmo lote em dois M.S.: o cadastro mudou depois da transmissao ---
    banco = [{'ms': '1.1213.0443.003-4', 'lote': 'AB12', 'quantidade': 2,
              'descricao': 'OLANZAPINA 10MG', 'venda': 46505}]
    xml = {('1057306420030', 'AB12'): {'ms': '1057306420030', 'lote': 'AB12',
                                       'quantidade': 2.0, 'descricao': 'OLANZAPINA 10MG'}}
    casado = mapa_xml.comparar(xml, banco)
    conferir('mesmo lote em dois M.S. vira um aviso, não duas divergências',
             len(casado) == 1 and casado[0]['situacao'] == 'ms_trocado', casado)
    conferir('o aviso de M.S. trocado diz qual é o outro M.S.',
             casado and casado[0].get('outroMs') == '1057306420030', casado)

    # quantidade diferente nao e troca de M.S.: e divergencia de verdade
    banco_dif = [dict(banco[0], quantidade=3)]
    soltas = mapa_xml.comparar(xml, banco_dif)
    conferir('quantidade diferente no mesmo lote continua divergência',
             len(soltas) == 2 and not any(c['situacao'] == 'ms_trocado' for c in soltas), soltas)

    # lote diferente nao casa, mesmo com a quantidade igual
    outro_lote = {('1057306420030', 'ZZ99'): dict(list(xml.values())[0], lote='ZZ99')}
    separadas = mapa_xml.comparar(outro_lote, banco)
    conferir('lote diferente não é casado como M.S. trocado',
             len(separadas) == 2 and not any(c['situacao'] == 'ms_trocado' for c in separadas), separadas)

    # --- o relogio da atualizacao automatica ---
    carimbo = os.path.join(os.path.dirname(os.path.abspath(ag.__file__)),
                           ag.ARQUIVO_ULTIMA_ATUALIZACAO)
    guardado = open(carimbo, encoding='utf-8').read() if os.path.exists(carimbo) else None
    try:
        if os.path.exists(carimbo):
            os.remove(carimbo)
        conferir('sem carimbo, procura atualizacao', ag.hora_da_atualizacao()[1])

        agora_txt = datetime.datetime.now().isoformat(timespec='seconds')
        open(carimbo, 'w', encoding='utf-8').write(agora_txt)
        conferir('carimbo de agora, NAO procura', not ag.hora_da_atualizacao()[1])

        velho = datetime.datetime.now() - datetime.timedelta(
            hours=ag.HORAS_ENTRE_ATUALIZACOES + 1)
        open(carimbo, 'w', encoding='utf-8').write(velho.isoformat(timespec='seconds'))
        conferir('carimbo velho, procura de novo', ag.hora_da_atualizacao()[1])

        open(carimbo, 'w', encoding='utf-8').write('isto nao e data')
        conferir('carimbo ilegivel nao trava, procura', ag.hora_da_atualizacao()[1])

        # Atualizacao que falha tem de carimbar assim mesmo: sem isso, uma
        # falha persistente vira uma tentativa de download por hora.
        if os.path.exists(carimbo):
            os.remove(carimbo)
        guardado_fn = ag.atualizar_agente
        guardado_pasta, guardado_abrir = ag.PASTA, ag.abrir_condicional
        pasta_verif = tempfile.mkdtemp()
        ag.PASTA = pasta_verif
        try:
            def explodir(_config):
                raise RuntimeError('sem rede')
            ag.atualizar_agente = explodir
            ag.atualizar_sozinho({})
            conferir('atualizacao que falha ainda carimba', os.path.exists(carimbo))
            conferir('e carimbada, nao tenta de novo na volta seguinte',
                     os.path.exists(carimbo) and not ag.hora_da_atualizacao()[1])
            falha = ag.ler_json_local(ag.ARQUIVO_RESULTADO_ATUALIZACAO)
            conferir('a falha da atualizacao fica guardada para a aba Servidor',
                     falha.get('ok') is False and 'sem rede' in falha.get('mensagem', '')
                     and ag.versao_do_agente().get('ultimaAtualizacao') == falha, falha)

            conferir('a falha da atualizacao automatica adia a verificacao, sem etag',
                     'tentar_depois_de' in ag.ler_json_local(ag.ARQUIVO_VERIFICACAO))
            os.remove(os.path.join(pasta_verif, ag.ARQUIVO_VERIFICACAO))

            # verificacao leve: 304 nao baixa nada; arquivo novo dispara a troca
            with open(ag.__file__, encoding='utf-8') as f:
                proprio = f.read()
            pedidos_v = []
            def abrir_com(status, corpo):
                def abrir(url, etag):
                    pedidos_v.append(etag)
                    return status, '"e2"', corpo
                return abrir
            agora_v = datetime.datetime(2026, 10, 16, 20, 0)
            conferir('verificacao: 304 nao e versao nova',
                     not ag.versao_nova_no_github({}, abrir_com(304, None), agora_v))
            conferir('verificacao: nao pergunta de novo antes de 10 minutos',
                     not ag.versao_nova_no_github({}, abrir_com(200, 'novo'),
                                                  agora_v + datetime.timedelta(minutes=5))
                     and len(pedidos_v) == 1, pedidos_v)
            depois = agora_v + datetime.timedelta(minutes=11)
            conferir('verificacao: manda o etag guardado e o mesmo arquivo nao e versao nova',
                     not ag.versao_nova_no_github({}, abrir_com(200, proprio.replace('\n', '\r\n')), depois)
                     and pedidos_v[-1] == '"e2"', pedidos_v)
            conferir('verificacao: arquivo diferente no GitHub e versao nova',
                     ag.versao_nova_no_github({}, abrir_com(200, proprio + '# novo\n'),
                                              depois + datetime.timedelta(minutes=11)))
            def sem_rede(url, etag):
                raise OSError('sem rede')
            conferir('verificacao: erro de rede nao dispara troca',
                     not ag.versao_nova_no_github({}, sem_rede, depois + datetime.timedelta(minutes=30)))

            # carimbo de agora + versao nova no GitHub: troca ja, e publica
            open(carimbo, 'w', encoding='utf-8').write(
                datetime.datetime.now().isoformat(timespec='seconds'))
            if os.path.exists(os.path.join(pasta_verif, ag.ARQUIVO_VERIFICACAO)):
                os.remove(os.path.join(pasta_verif, ag.ARQUIVO_VERIFICACAO))
            ag.abrir_condicional = abrir_com(200, proprio + '# novo\n')
            trocas, gravados_v = [], {}
            ag.atualizar_agente = lambda _config: trocas.append(1) or 'Agente atualizado: a -> b.'
            class RefV:
                def __init__(self, caminho):
                    self.caminho = caminho
                def update(self, valor):
                    gravados_v[self.caminho] = valor
            class DbV:
                def reference(self, caminho):
                    return RefV(caminho)
            ag.atualizar_sozinho({}, DbV())
            publicado = gravados_v.get('farmacia/inventario/agente', {})
            conferir('versao nova no GitHub e trocada sem esperar o dia, e a aba Servidor ve',
                     trocas == [1] and publicado.get('bytes')
                     and publicado.get('ultimaAtualizacao', {}).get('ok') is True
                     and publicado['ultimaAtualizacao'].get('como') == 'automática', gravados_v)
            trocas.clear()
            ag.atualizar_sozinho({}, DbV())
            conferir('logo depois da troca nao troca de novo', trocas == [], trocas)

            # troca que falha por rede: esquece o etag e tenta de novo em 1 h, nao em 20 h
            base_r = datetime.datetime.now().replace(microsecond=0)
            ag.adiar_verificacao(base_r)
            estado_v = ag.ler_json_local(ag.ARQUIVO_VERIFICACAO)
            conferir('troca que falha esquece o etag e marca nova tentativa',
                     'etag' not in estado_v and estado_v.get('tentar_depois_de') == (base_r + datetime.timedelta(hours=1)).isoformat(),
                     estado_v)
            pedidos_v.clear()
            conferir('antes do recuo nao pergunta ao GitHub',
                     not ag.versao_nova_no_github({}, abrir_com(200, proprio + '# novo\n'),
                                                  base_r + datetime.timedelta(minutes=30))
                     and not pedidos_v, pedidos_v)
            conferir('depois do recuo pergunta sem etag e acha a versao nova',
                     ag.versao_nova_no_github({}, abrir_com(200, proprio + '# novo\n'),
                                              base_r + datetime.timedelta(minutes=61))
                     and pedidos_v == [''], pedidos_v)
        finally:
            ag.atualizar_agente = guardado_fn
            ag.PASTA, ag.abrir_condicional = guardado_pasta, guardado_abrir
            shutil.rmtree(pasta_verif, ignore_errors=True)
    finally:
        if guardado is None:
            if os.path.exists(carimbo):
                os.remove(carimbo)
        else:
            open(carimbo, 'w', encoding='utf-8').write(guardado)

    # --- sugestao de ponteiro: o ultimo dia do periodo nao vale por data ---
    # Em 10/10 o envio do dia 09 saiu com o dia aberto; as vendas seguintes,
    # tambem de 09/10, nao subiram, e a sugestao por data mandou acertar.
    def dados_ponteiro(vendas, ja_na_anvisa=()):
        return {'envio': {'movimentosAte': '2026-10-09'},
                'pendentes': {'vendas': vendas},
                'inventario': {'lotesJaNaAnvisa': [list(x) for x in ja_na_anvisa]}}

    def venda(n, data, lote):
        return {'id': n, 'data': data, 'ms': '1000000000001', 'lote': lote}

    corte, _, _ = ag.corte_por_data(dados_ponteiro(
        [venda(48252, '2026-10-09', 'A'), venda(48307, '2026-10-09', 'B')]))
    conferir('venda do ultimo dia do periodo, sem lote que confirme, nao vira sugestao',
             corte is None, corte)
    corte, _, quantas = ag.corte_por_data(dados_ponteiro(
        [venda(48200, '2026-10-08', 'A'), venda(48252, '2026-10-09', 'B')]))
    conferir('venda de dia ja fechado ainda vira sugestao, so ate ela',
             corte == 48200 and quantas == 1, (corte, quantas))
    corte, _, _ = ag.corte_por_data(dados_ponteiro(
        [venda(48252, '2026-10-09', 'A'), venda(48253, '2026-10-09', 'B')],
        ja_na_anvisa=[('1000000000001', 'A')]))
    conferir('ultimo dia entra quando os lotes confirmam, e so ate onde confirmam',
             corte == 48252, corte)

    # --- vistoEm sai mesmo quando o quadro do balcao falha ---
    # Em 10/10 a gravacao em farmacia/publico falhava e levava junto o
    # carimbo de passagem: o app dizia "agente nao publicou" com ele vivo.
    gravados = []

    class RefQuadro:
        def __init__(self, caminho):
            self.caminho = caminho

        def set(self, valor):
            if self.caminho.startswith('farmacia/publico'):
                raise RuntimeError('Permission denied')
            gravados.append(self.caminho)

    class DbQuadro:
        def reference(self, caminho):
            return RefQuadro(caminho)

    nomes = ('conectar_firebird', 'fechar', 'vendas_recentes', 'vendas_sem_receita_pendentes',
             'snapshot_diagnostico', 'entradas_recentes', 'retorno_sngpc', 'mudou',
             'vendas_publicas', 'notas_publicas', 'atualizar_envios_publicos', 'registrar',
             'listar_controlados', 'detectar_coluna_saldo')
    guardadas = {n: getattr(ag, n) for n in nomes}
    try:
        ag.conectar_firebird = lambda _c: None
        ag.fechar = lambda _c: None
        ag.vendas_recentes = lambda _c: [{'venda': 1}]
        ag.vendas_sem_receita_pendentes = lambda _c, _cfg: []
        ag.snapshot_diagnostico = lambda _c: {}
        ag.entradas_recentes = lambda _c, _p, config=None: []
        ag.retorno_sngpc = lambda _c: {}
        ag.mudou = lambda _caminho, _valor: True
        ag.vendas_publicas = lambda linhas: linhas
        ag.notas_publicas = lambda e: e
        ag.atualizar_envios_publicos = lambda _db: False
        ag.registrar = lambda _t: None
        ag.detectar_coluna_saldo = lambda _c, _cfg=None: {'coluna': 'SALDO', 'modo': 'saldo', 'campos': ()}
        ag.listar_controlados = lambda _c, _info: [{'codigo': '7', 'descricao': 'SOMALIUM 3MG'}]
        ag.publicar_vendas_recentes({}, DbQuadro())
    finally:
        for n, f in guardadas.items():
            setattr(ag, n, f)
    conferir('a passagem do agente fica registrada mesmo com o quadro do balcao falhando',
             'farmacia/inventario/vistoEm' in gravados, gravados)
    conferir('as vendas recentes continuam sendo publicadas',
             'farmacia/inventario/vendasRecentes' in gravados, gravados)
    conferir('a lista de controlados sobe junto com as vendas, sem esperar a hora cheia',
             'farmacia/inventario/controlados' in gravados, gravados)

    # --- busca nos XML: acha entrada por M.S., lote escrito diferente e outro M.S. ---
    pasta_busca = tempfile.mkdtemp()
    os.makedirs(os.path.join(pasta_busca, 'enviados'))
    exemplo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'exemplo_SNGPC.XML')
    shutil.copy(exemplo, os.path.join(pasta_busca, 'enviados', 'sngpc_2026-08-05.xml'))
    cfg_busca = dict(ag.CONFIG_PADRAO, pasta_xml=pasta_busca)

    def busca(alvo, itens=None):
        guardado_fb = ag.conectar_firebase

        class RefItens:
            def get(self):
                return itens

        class DbItens:
            def reference(self, _caminho):
                return RefItens()
        saida_busca = io.StringIO()
        try:
            ag.conectar_firebase = lambda _c: DbItens()
            with contextlib.redirect_stdout(saida_busca):
                ag.modo_buscar_xml(cfg_busca, alvo)
        finally:
            ag.conectar_firebase = guardado_fb
        return saida_busca.getvalue()

    achado = busca('1052500680092')
    conferir('busca no XML acha a entrada pelo M.S.',
             'entrada' in achado and 'CLV4N003' in achado and 'sngpc_2026-08-05.xml' in achado, achado)
    conferir('busca no XML diz quando nao acha',
             'não aparece em nenhum dos 1 XML' in busca('9999999999999'))
    auto = busca('', itens=[
        {'ms': '1052500680092', 'lote': 'CLV4N003A', 'descricao': 'TESTE', 'diferenca': 3},
        {'ms': '1999999999999', 'lote': 'BRM6N009', 'descricao': 'OUTRO', 'diferenca': -1},
        {'ms': '1052500680092', 'lote': 'XYZ', 'descricao': 'BATE', 'diferenca': 0}])
    conferir('sem alvo, procura os lotes com divergencia e aponta lote escrito diferente',
             'lote escrito diferente' in auto and 'CLV4N003' in auto, auto)
    conferir('sem alvo, aponta o mesmo lote com outro M.S.',
             'mesmo lote, OUTRO M.S.' in auto, auto)
    conferir('sem alvo, lote sem divergencia fica de fora', 'BATE' not in auto, auto)
    saida_lote = io.StringIO()
    with contextlib.redirect_stdout(saida_lote):
        ag.modo_buscar_xml(cfg_busca, '1052500680092', so_lote=True)
    conferir('lote so de digitos, vindo da investigacao, e procurado como lote',
             'lote 1052500680092' in saida_lote.getvalue()
             and 'CLV4N003' not in saida_lote.getvalue(), saida_lote.getvalue())
    guardadas_ficha = (ag.conectar_firebird, ag.fechar, ag.ficha_do_lote)
    saida_ficha = io.StringIO()
    try:
        ag.conectar_firebird = lambda _c: object()
        ag.fechar = lambda _c: None
        ag.ficha_do_lote = lambda _c, lote: [
            {'data': '2026-08-01', 'tipo': 'entrada', 'qtd': 2, 'doc': 7,
             'nota': '123', 'ms': '1052500680092', 'transmitido': True}] if lote == 'CLV4N003' else []
        with contextlib.redirect_stdout(saida_ficha):
            ag.modo_buscar_xml(cfg_busca, 'CLV4N003', so_lote=True)
    finally:
        ag.conectar_firebird, ag.fechar, ag.ficha_do_lote = guardadas_ficha
    conferir('busca por lote traz a ficha do lote lida do Digifarma',
             'FICHA DO LOTE NO DIGIFARMA' in saida_ficha.getvalue()
             and 'saldo pelo Digifarma: 2' in saida_ficha.getvalue(), saida_ficha.getvalue())
    conferir('sem o banco, a busca por lote segue sem a ficha',
             'FICHA DO LOTE' not in saida_lote.getvalue()
             and 'lote 1052500680092' in saida_lote.getvalue(), saida_lote.getvalue())
    conferir('a busca nos XML nao imprime CPF nem CNPJ do cabecalho',
             '00000000191' not in achado + auto, achado)
    shutil.rmtree(pasta_busca, ignore_errors=True)

    # --teste imprimia a linha inteira da tabela SNGPC - EMAIL, SENHA e CPF
    # do responsavel - na tela do INSTALAR_AGENTE.bat.
    class RefFalsa:
        def set(self, _valor):
            pass

    class DbFalso:
        def reference(self, _caminho):
            return RefFalsa()

    guardados = (ag.conectar_firebird, ag.fechar, ag.conectar_firebase, ag.consultar)
    saida = io.StringIO()
    try:
        ag.conectar_firebird = lambda _config: None
        ag.fechar = lambda _conexao: None
        ag.conectar_firebase = lambda _config: DbFalso()
        ag.consultar = lambda _conexao, _sql, _parametros=(): [{
            'ULT_SAIDA_VENDA_NOTA_ID': 8821, 'EMAIL': 'fulano@teste.invalid',
            'SENHA': 'segredo-de-teste', 'CPF_RESPONSAVEL_SNGPC': '00000000191'}]
        with contextlib.redirect_stdout(saida):
            ag.modo_teste(dict(ag.CONFIG_PADRAO))
    finally:
        ag.conectar_firebird, ag.fechar, ag.conectar_firebase, ag.consultar = guardados
    impresso = saida.getvalue()
    conferir('o --teste nao imprime senha, e-mail nem CPF da tabela SNGPC',
             not any(x in impresso for x in ('segredo-de-teste', 'fulano@teste.invalid',
                                             '00000000191')))
    conferir('o --teste ainda mostra os ponteiros', 'ULT_SAIDA_VENDA_NOTA_ID' in impresso)

    # --- foto do inventario gravada ANTES do envio da manha (10/10) ---
    dt = datetime.datetime
    xml_09 = {'cabecalho': {'dataInicio': '2026-10-09'}, 'datas': ['2026-10-09']}
    xml_10 = {'cabecalho': {'dataInicio': '2026-10-10'}, 'datas': ['2026-10-10']}
    foto_hora = dt(2026, 10, 10, 7, 18, 40)
    conferir('foto 07:18 e envio 07:21: o movimento falta desde o dia anterior ao XML',
             ag.foto_sem_o_ultimo_envio('2026-10-10', foto_hora,
                                        [(dt(2026, 10, 10, 7, 21), xml_09)]) == '2026-10-08')
    conferir('Anvisa.exe sem rodar no dia seguinte: conta desde o XML MAIS ANTIGO apos a foto',
             ag.foto_sem_o_ultimo_envio('2026-10-10', foto_hora,
                                        [(dt(2026, 10, 11, 7, 21), xml_10),
                                         (dt(2026, 10, 10, 7, 21), xml_09)]) == '2026-10-08')
    conferir('entrada com data atrasada no XML nao recua o inicio: vale o cabecalho',
             ag.foto_sem_o_ultimo_envio('2026-10-10', foto_hora, [(
                 dt(2026, 10, 10, 7, 21),
                 {'cabecalho': {'dataInicio': '2026-10-09'},
                  'datas': ['2026-10-05', '2026-10-09']})]) == '2026-10-08')
    conferir('XML gerado antes da foto: a foto ja tem o envio',
             ag.foto_sem_o_ultimo_envio('2026-10-10', foto_hora,
                                        [(dt(2026, 10, 10, 7, 10), xml_09)]) is None)
    conferir('hora do log de outro dia que nao o da foto: nao afirma nada',
             ag.foto_sem_o_ultimo_envio('2026-10-10', dt(2026, 10, 9, 16, 33, 59),
                                        [(dt(2026, 10, 10, 7, 21), xml_09)]) is None)
    conferir('sem hora da foto ou sem data no XML: nao afirma nada',
             ag.foto_sem_o_ultimo_envio('2026-10-10', None, [(dt(2026, 10, 10, 7, 21), xml_09)])
             is None and ag.foto_sem_o_ultimo_envio(
                 '2026-10-10', foto_hora, [(dt(2026, 10, 10, 7, 21), {})]) is None)

    pedidos = []
    original_desde = ag.movimento_desde_a_foto
    try:
        ag.movimento_desde_a_foto = lambda _c, desde: (pedidos.append(desde)
                                                       or {('1642500090024', '26CQ145'): 1.0})
        correcao, base = ag.correcao_do_saldo(None, '2026-10-10', {('X', 'Y'): -1.0},
                                              '2026-10-09', '2026-10-08')
    finally:
        ag.movimento_desde_a_foto = original_desde
    conferir('foto antes do envio: a correcao conta desde a data certa, nao a fila',
             base == 'foto' and pedidos == ['2026-10-08']
             and correcao == {('1642500090024', '26CQ145'): 1.0},
             '%r %r %r' % (base, pedidos, correcao))
    correcao, base = ag.correcao_do_saldo(None, '2026-10-10', {('X', 'Y'): -1.0}, '2026-10-09')
    conferir('sem a hora, a foto em dia continua usando a fila', base == 'fila'
             and correcao == {('X', 'Y'): -1.0})
    try:
        ag.movimento_desde_a_foto = lambda _c, _desde: {}
        correcao, base = ag.correcao_do_saldo(None, '2026-10-10', {('X', 'Y'): -1.0},
                                              '2026-10-09', '2026-10-08')
    finally:
        ag.movimento_desde_a_foto = original_desde
    conferir('foto antes do envio sem movimento lido: nao volta para a fila errada',
             base == 'foto' and correcao == {})

    # xml_depois_da_foto com arquivos de verdade: so entra o gerado depois
    pasta_xml = os.path.join(pasta, 'xml_foto')
    os.makedirs(os.path.join(pasta_xml, 'enviados'))
    antes = os.path.join(pasta_xml, 'enviados', 'sngpc_2026-10-09.xml')
    depois = os.path.join(pasta_xml, 'SNGPC.XML')
    for caminho, quando in ((antes, dt(2026, 10, 9, 7, 21)), (depois, dt(2026, 10, 10, 7, 21))):
        shutil.copy('exemplo_SNGPC.XML', caminho)
        os.utime(caminho, (quando.timestamp(), quando.timestamp()))
    achados = ag.xml_depois_da_foto({'pasta_xml': pasta_xml}, foto_hora)
    conferir('so o XML gerado depois da foto entra na conta',
             [h for h, _ in achados] == [dt(2026, 10, 10, 7, 21)]
             and achados[0][1].get('cabecalho', {}).get('dataInicio') == '2026-08-04',
             repr([h for h, _ in achados]))

    # --- Log do Anvisa: Latin-1 e conclusao pela ultima execucao ---
    log = os.path.join(pasta, 'anvisa.log')
    with open(log, 'w', encoding='latin-1') as f:
        f.write('09/10/2026 16:33:26 - ============================Aplicação iniciada'
                '============================\n'
                '09/10/2026 16:33:31 - Site do SNGPC carregado, aguardando login\n'
                '10/10/2026 07:17:38 - ============================Aplicação iniciada'
                '============================\n'
                '10/10/2026 07:17:43 - Site do SNGPC carregado, aguardando login\n'
                '10/10/2026 07:18:35 - Listando o inventário\n'
                '10/10/2026 07:18:40 - Processo de sincronização finalizado, encerrando a aplicação\n'
                '10/10/2026 07:18:40 - processo finalizado - 07:18:40\n')
    linhas = ag.ler_log_anvisa(log)
    conclusao = ' '.join(ag.conclusao_log_anvisa(linhas))
    conferir('log em Latin-1 lido com acento', any('sincronização' in l for l in linhas))
    conferir('execucao que baixou o inventario nao vira "parou no login"',
             'terminou' in conclusao and '10/10/2026 07:18:40' in conclusao
             and 'PAROU' not in conclusao, conclusao)
    parada = linhas[:4]
    conferir('execucao que parou no site continua sendo dita como parada no login',
             'PAROU' in ' '.join(ag.conclusao_log_anvisa(parada)))
    original_achar = ag.achar_log_anvisa
    try:
        ag.achar_log_anvisa = lambda _config: log
        conferir('hora da foto sai do ultimo "sincronizacao finalizado"',
                 ag.hora_da_foto({}) == dt(2026, 10, 10, 7, 18, 40))
    finally:
        ag.achar_log_anvisa = original_achar

    # --- o laboratorio de cada medicamento, descoberto pelo esquema ---
    def banco_com_laboratorio(colunas_produtos, laboratorios=None):
        def falso(_conexao, sql, _parametros=()):
            if 'RDB$RELATION_FIELDS' in sql:
                tabelas = {'PRODUTOS': colunas_produtos}
                if laboratorios is not None:
                    tabelas['LABORATORIOS'] = ('LABORATORIO_ID', 'NOME_FANTASIA')
                return [{'TABELA': t, 'CAMPO': c}
                        for t, cs in tabelas.items() for c in cs]
            if 'RDB$RELATION_CONSTRAINTS' in sql:
                return []
            if 'FROM LABORATORIOS' in sql:
                return [{'CODIGO': k, 'NOME': v} for k, v in (laboratorios or {}).items()]
            if 'FROM PRODUTOS' in sql:
                return [{'PRODUTO_ID': 13139, 'REGISTRO_MS': '1.0573.0642.003-0',
                         'LABORATORIO': 7 if laboratorios is not None else 'EMS'}]
            raise AssertionError('consulta não simulada:\n' + sql[:120])
        return falso

    guardado = ag.consultar
    try:
        ag.consultar = banco_com_laboratorio(('PRODUTO_ID', 'REGISTRO_MS', 'LABORATORIO_ID'),
                                             {7: 'Aché'})
        por_produto, por_ms = ag.laboratorios_por_medicamento(None)
        conferir('laboratorio traduzido pelo cadastro de apoio',
                 por_produto.get('13139') == 'Aché' and por_ms.get('1057306420030') == 'Aché',
                 (por_produto, por_ms))
        itens = [{'codigo': 13139, 'ms': '1057306420030'},
                 {'codigo': '', 'ms': '1.0573.0642.003-0'},
                 {'codigo': 99, 'ms': '1111111111111'}]
        ag.anotar_laboratorio(itens, por_produto, por_ms)
        conferir('o laboratorio vai para o item pelo codigo ou pelo M.S.',
                 [i.get('laboratorio') for i in itens] == ['Aché', 'Aché', None], itens)

        ag.consultar = banco_com_laboratorio(('PRODUTO_ID', 'REGISTRO_MS', 'LABORATORIO'))
        conferir('laboratorio guardado por extenso no PRODUTOS sai como esta',
                 ag.laboratorios_por_medicamento(None)[0].get('13139') == 'EMS')

        # Digifarma: colunas da PRODUTOS com PROD_ na frente
        mapa = {'PRODUTOS': {'PRODUTO_ID', 'PROD_LABORATORIO_ID'},
                'LABORATORIOS': {'LABORATORIO_ID', 'NOME_FANTASIA'}}
        conferir('coluna com PROD_ na frente acha o cadastro de laboratorios',
                 ag.coluna_de_laboratorio(mapa) == ('PROD_LABORATORIO_ID', 'LABORATORIOS',
                                                    'NOME_FANTASIA', 'LABORATORIO_ID'),
                 ag.coluna_de_laboratorio(mapa))

        ag.consultar = banco_com_laboratorio(('PRODUTO_ID', 'REGISTRO_MS',
                                              'DATA_FABRICACAO'))
        conferir('sem coluna de laboratorio, nada e inventado',
                 ag.laboratorios_por_medicamento(None) == ({}, {}))
    finally:
        ag.consultar = guardado

    # --- nome do medicamento que veio só no XML (o XML não traz nome) ---
    guardado = ag.consultar
    try:
        ag.consultar = lambda _c, sql, _p=(): (
            [{'REGISTRO_MS': '1.0370.0540.005-2', 'PRODUTO': 'CLONAZEPAM 2MG TEUTO'},
             {'REGISTRO_MS': None, 'PRODUTO': 'SEM REGISTRO'}]
            if 'FROM PRODUTOS' in sql else [])
        ag.DESCRICOES.clear()
        ag.DESCRICOES[('1052500830027', 'OUTRO')] = 'SERTRALINA 50MG'
        itens = [{'ms': '1037005400052', 'lote': '5118223', 'descricao': ''},
                 {'ms': '1052500830027', 'lote': 'CLP3L028', 'descricao': ''},
                 {'ms': '1999999999999', 'lote': 'X', 'descricao': ''},
                 {'ms': '1037005400052', 'lote': 'Y', 'descricao': 'NOME DO BANCO'}]
        ag.descrever_pelo_cadastro(None, itens)
        conferir('item só no XML ganha o nome pelo M.S. (cadastro, depois ANVISA)',
                 [i['descricao'] for i in itens] == ['CLONAZEPAM 2MG TEUTO', 'SERTRALINA 50MG',
                                                     '', 'NOME DO BANCO'], itens)

        def banco_quebrado(_c, _sql, _p=()):
            raise RuntimeError('sem conexão')
        ag.consultar = banco_quebrado
        itens = [{'ms': '1052500830027', 'descricao': ''}]
        ag.descrever_pelo_cadastro(None, itens)
        conferir('falha no cadastro não derruba: usa o nome do inventário da ANVISA',
                 itens[0]['descricao'] == 'SERTRALINA 50MG', itens)
    finally:
        ag.consultar = guardado
        ag.DESCRICOES.clear()

    # --- arquivos de retorno da ANVISA (VerificaXML\retorno_sngpc) ---
    pasta_xml = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(pasta_xml, 'retorno_sngpc'))
        os.makedirs(os.path.join(pasta_xml, 'enviados'))

        def escrever(rel, conteudo, quando, codificacao='utf-8'):
            caminho = os.path.join(pasta_xml, rel)
            with open(caminho, 'w', encoding=codificacao) as f:
                f.write(conteudo)
            os.utime(caminho, (quando, quando))

        escrever('retorno_sngpc/retorno_anvisa_2026_10_15_43.txt',
                 'Periodo 13/10/2026 a 13/10/2026\nERRO: lote 5R7387 inválido\n'
                 'Responsável CPF 123.456.789-09 fulano@farmacia.com\nSenha: segredo\n',
                 1760467000)
        escrever('retorno_sngpc/retorno_anvisa_2026_10_14_42.txt',
                 'Movimentação validada com sucesso', 1760380000, 'cp1252')
        escrever('enviados/retorno_que_nao_e.txt', 'não deveria aparecer', 1760500000)
        escrever('retorno_sngpc/outra_coisa.txt', 'não é retorno', 1760500000)

        retornos = ag.retornos_em_arquivo({'pasta_xml': pasta_xml})
        conferir('retornos da ANVISA: só os arquivos retorno*, fora da pasta enviados, do mais novo ao mais velho',
                 [r['arquivo'] for r in retornos]
                 == ['retorno_anvisa_2026_10_15_43.txt', 'retorno_anvisa_2026_10_14_42.txt'],
                 [r['arquivo'] for r in retornos])
        primeiro = retornos[0] if retornos else {}
        conferir('retorno publicado sem CPF, e-mail nem linha de senha',
                 '123.456.789-09' not in primeiro.get('texto', '')
                 and 'fulano@' not in primeiro.get('texto', '')
                 and 'segredo' not in primeiro.get('texto', '')
                 and 'lote 5R7387' in primeiro.get('texto', ''), primeiro)
        conferir('retorno separa as linhas que falam de erro',
                 primeiro.get('linhasDeErro') == ['ERRO: lote 5R7387 inválido'], primeiro)
        conferir('retorno gravado em cp1252 é lido com acento',
                 len(retornos) > 1 and retornos[1]['texto'] == 'Movimentação validada com sucesso'
                 and retornos[1]['linhasDeErro'] == [], retornos[1:])
        conferir('sem pasta do XML, nenhum retorno e nenhum erro',
                 ag.retornos_em_arquivo({'pasta_xml': '/nao/existe'}) == [])
    finally:
        shutil.rmtree(pasta_xml, ignore_errors=True)

    # --- histórico do dia: as mesmas contas do placar do app ---
    resumo = ag.resumo_do_dia({
        'atualizadoEm': '2026-10-13T10:00:00',
        'itens': [{'diferenca': 2, 'motivo': 'quantidade'}, {'diferenca': 0.0},
                  {'diferenca': -1, 'motivo': 'negativo'}, {'diferenca': 0.0004}],
        'resumoSaldo': {'quantidade': 1, 'negativo': 1},
        'conferencia_xml': [{'situacao': 'ok'}, {'situacao': 'fora_do_xml'}],
        'vendas_problema': [{'venda': 1}, {'venda': 2}, {'venda': 3}],
        'inventario': {'confianca': {'confiavel': False}},
    })
    conferir('o histórico conta como o placar (diferença ≠ 0, XML fora de ok, vendas)',
             (resumo['divergencias'], resumo['xml'], resumo['vendasProblema'])
             == (2, 1, 3), resumo)
    conferir('o histórico marca o dia de comparação prejudicada',
             resumo['confiavel'] is False and resumo['porMotivo'] == {'quantidade': 1, 'negativo': 1},
             resumo)
    conferir('dia sem nada publicado vira zeros, não erro',
             ag.resumo_do_dia({})['divergencias'] == 0 and ag.resumo_do_dia({})['confiavel'] is True)

    gravados = {}

    class RefHistorico:
        def __init__(self, caminho):
            self.caminho = caminho

        def set(self, valor):
            gravados[self.caminho] = valor

    class DbHistorico:
        def reference(self, caminho):
            return RefHistorico(caminho)

    ag.publicar_historico(DbHistorico(), {'itens': [{'diferenca': 1}]})
    hoje_hist = 'farmacia/historico/%s' % datetime.date.today().isoformat()
    conferir('um nó por dia em farmacia/historico/<data>',
             list(gravados) == [hoje_hist] and gravados[hoje_hist]['divergencias'] == 1,
             gravados)

    # --- avisos no celular (FCM simulado) ---
    enviados = []

    class TokenMorto(Exception):
        pass
    TokenMorto.__name__ = 'UnregisteredError'

    class MessagingFalso:
        class Message:
            def __init__(self, token, data, webpush):
                self.token, self.data, self.webpush = token, data, webpush

        def WebpushConfig(self, **k):
            return k

        def WebpushNotification(self, **k):
            return k

        def WebpushFCMOptions(self, **k):
            return k

        def send(self, mensagem):
            if mensagem.token == 'morto':
                raise TokenMorto('Requested entity was not found.')
            enviados.append((mensagem.token, mensagem.data['titulo'], mensagem.data['texto']))

    apagados = []

    class DbAvisos:
        def __init__(self, cadastro):
            self.cadastro = cadastro

        def reference(self, caminho):
            db = self

            class Ref:
                def get(self):
                    return db.cadastro

                def delete(self):
                    apagados.append(caminho)
            return Ref()

    pasta_avisos = tempfile.mkdtemp()
    guardados = (ag._messaging, ag.PASTA)
    try:
        ag._messaging = lambda: MessagingFalso()
        ag.PASTA = pasta_avisos
        celulares = DbAvisos({'a1': {'token': 'tok-1', 'em': 'x'}, 'a2': {'token': 'morto', 'em': 'x'}})
        venda = [{'venda': 46505, 'descricao': 'OLANZAPINA 10MG', 'ms': '1'}]

        ag.avisar_vendas_sem_receita(DbAvisos({}), venda)
        conferir('sem celular cadastrado, a venda não conta como avisada',
                 not enviados and not ag.ler_avisos().get('vendas'), ag.ler_avisos())

        ag.avisar_vendas_sem_receita(celulares, venda)
        conferir('venda sem receita nova vira aviso com o número da venda',
                 enviados == [('tok-1', 'Venda sem receita',
                               'Venda 46505: OLANZAPINA 10MG sem receita. Lance antes do próximo envio.')],
                 enviados)
        conferir('celular que desinstalou sai da lista', apagados == ['farmacia/notificacoes/a2'], apagados)

        enviados.clear()
        ag.avisar_vendas_sem_receita(celulares, venda)
        conferir('a mesma venda não é avisada de novo a cada 5 minutos', not enviados, enviados)

        ag.avisar_vendas_sem_receita(celulares, venda + [
            {'venda': 46510, 'descricao': 'A'}, {'venda': 46511, 'descricao': 'B'}])
        conferir('várias vendas novas viram um aviso só',
                 len(enviados) == 1 and '2 vendas' in enviados[0][2] and '46510, 46511' in enviados[0][2],
                 enviados)
        ag.avisar_vendas_sem_receita(celulares, [{'venda': 46511, 'descricao': 'B'}])
        conferir('venda corrigida sai da memória dos avisos',
                 ag.ler_avisos()['vendas'] == ['46511'], ag.ler_avisos())

        # a sincronização grava o resumo enquanto a fila trabalha nas vendas
        ag.gravar_avisos('resumo', '2026-10-14')
        ag.gravar_avisos('vendas', ['46511'])
        conferir('uma gravação dos avisos não apaga a chave da outra',
                 ag.ler_avisos() == {'resumo': '2026-10-14', 'vendas': ['46511']}, ag.ler_avisos())
        with open(os.path.join(pasta_avisos, ag.ARQUIVO_AVISOS), 'w') as f:
            f.write('[]')
        enviados.clear()
        ag.avisar_vendas_sem_receita(celulares, [{'venda': 50000, 'descricao': 'X'}])
        conferir('memória de avisos estragada não trava os avisos',
                 len(enviados) == 1 and ag.ler_avisos().get('vendas') == ['50000'], ag.ler_avisos())
        with open(os.path.join(pasta_avisos, ag.ARQUIVO_AVISOS), 'w') as f:
            f.write('{}')

        enviados.clear()
        com_pendencia = {'itens': [{'diferenca': 1}], 'vendas_problema': [], 'vendasSemReceita': [1]}
        cedo = datetime.datetime(2026, 10, 14, 7, 30)
        ag.avisar_resumo_do_dia(celulares, com_pendencia, cedo)
        conferir('o resumo do dia não sai de madrugada', not enviados)
        manha = datetime.datetime(2026, 10, 14, 8, 5)
        ag.avisar_resumo_do_dia(celulares, com_pendencia, manha)
        ag.avisar_resumo_do_dia(celulares, com_pendencia, manha + datetime.timedelta(hours=1))
        conferir('o resumo sai uma vez por dia, com os números',
                 len(enviados) == 1 and enviados[0][2].startswith('1 divergência(s) de saldo, 0 venda(s)'),
                 enviados)
        enviados.clear()
        ag.avisar_resumo_do_dia(celulares, {'itens': []}, datetime.datetime(2026, 10, 15, 9))
        conferir('dia sem pendência não manda resumo', not enviados, enviados)

        enviados.clear()
        recado = ag.atender_pedido({}, DbAvisos({'a1': {'token': 'tok-1', 'em': 'x'}}),
                                   {'acao': 'testar_aviso'})
        conferir('o botão de teste manda um aviso e diz quantos receberam',
                 len(enviados) == 1 and '1 de 1' in recado, recado)
        recado = ag.atender_pedido({}, DbAvisos({}), {'acao': 'testar_aviso'})
        conferir('teste sem celular cadastrado explica como ligar', 'Nenhum celular' in recado, recado)

        publicados = {}
        class RefVersao:
            def __init__(self, caminho):
                self.caminho = caminho
            def update(self, valor):
                publicados[self.caminho] = valor
        class DbVersao:
            def reference(self, caminho):
                return RefVersao(caminho)
        guardado_atualizar = ag.atualizar_agente
        ag.atualizar_agente = lambda _config: 'Agente atualizado: a -> b.'
        try:
            recado = ag.atender_pedido({}, DbVersao(), {'acao': 'atualizar_agente'})
        finally:
            ag.atualizar_agente = guardado_atualizar
        conferir('o botão Atualizar o agente publica a versão nova na hora, sem esperar a sincronização',
                 recado.startswith('Agente atualizado')
                 and publicados.get('farmacia/inventario/agente', {}).get('bytes')
                 == ag.versao_do_agente().get('bytes'), publicados)
    finally:
        ag._messaging, ag.PASTA = guardados
        shutil.rmtree(pasta_avisos, ignore_errors=True)

    # --- aviso de aceite marcado no app e de retorno de verdade da ANVISA ---
    class DbMemoria:
        """Firebase em memória: caminho 'a/b/c' sobre um dict aninhado."""

        def __init__(self, arvore, travar=()):
            self.arvore, self.travar = arvore, travar

        def reference(self, caminho):
            db = self
            partes = caminho.split('/')

            class Ref:
                def get(self):
                    no = db.arvore
                    for p in partes:
                        if not isinstance(no, dict) or p not in no:
                            return None
                        no = no[p]
                    return no

                def set(self, valor):
                    if any(caminho.startswith(t) for t in db.travar):
                        raise RuntimeError('Permission denied')
                    no = db.arvore
                    for p in partes[:-1]:
                        no = no.setdefault(p, {})
                    no[partes[-1]] = valor

                def delete(self):
                    no = db.arvore
                    for p in partes[:-1]:
                        no = no.get(p, {})
                    no.pop(partes[-1], None)

                def update(self, valores):
                    no = db.arvore
                    for p in partes:
                        no = no.setdefault(p, {})
                    for k, v in valores.items():
                        if v is None:
                            no.pop(k, None)
                        else:
                            no[k] = v
            return Ref()

    def girar_fila(db):
        ag.conectar_firebase = lambda _config: db
        ag.modo_fila({})

    pasta_avisos = tempfile.mkdtemp()
    guardados = (ag._messaging, ag.PASTA, ag.conectar_firebase, ag.atualizar_sozinho,
                 ag.publicar_vendas_recentes, ag.registrar)
    try:
        ag._messaging = lambda: MessagingFalso()
        ag.PASTA = pasta_avisos
        ag.atualizar_sozinho = lambda _config, _db=None: None
        ag.publicar_vendas_recentes = lambda _config, _db: None
        ag.registrar = lambda _msg: None
        celular = {'a1': {'token': 'tok-1', 'em': 'x'}}
        antigo = {'status': 'aceito', 'por': 'Ana', 'em': '2026-10-01T10:00:00'}
        arvore = {'farmacia': {'notificacoes': celular, 'aceites': {'2026-09-30': antigo}}}
        db = DbMemoria(arvore)

        enviados.clear()
        girar_fila(db)
        conferir('aceite que já existia antes da atualização não vira aviso',
                 not enviados and arvore['farmacia']['avisado']['aceites'].get('2026-09-30')
                 == antigo['em'], (enviados, arvore['farmacia'].get('avisado')))

        arvore['farmacia']['aceites']['2026-10-14'] = {
            'status': 'aceito', 'por': 'Bia', 'em': '2026-10-15T09:00:00'}
        enviados.clear()
        girar_fila(db)
        girar_fila(db)
        conferir('a fila rodando duas vezes com o mesmo aceite avisa uma vez só',
                 enviados == [('tok-1', 'Envio aceito',
                               'Envio de 14/10/2026 marcado como ACEITO por Bia')], enviados)

        arvore['farmacia']['aceites']['2026-10-14'] = {
            'status': 'recusado', 'por': 'Bia', 'em': '2026-10-15T09:30:00',
            'erro': 'Quantidade vendida maior que o estoque. CPF 123.456.789-09'}
        enviados.clear()
        girar_fila(db)
        girar_fila(db)
        conferir('remarcar como recusado avisa de novo, uma vez, com o erro colado',
                 len(enviados) == 1 and enviados[0][1] == 'Envio recusado'
                 and enviados[0][2].startswith('Envio de 14/10/2026 marcado como RECUSADO por Bia — '
                                               'Quantidade vendida maior')
                 and '123.456' not in enviados[0][2], enviados)

        # a senha do compartilhamento sai do pedido antes de qualquer coisa
        recebido = []
        guardado_rede = ag.guardar_pasta_rede
        ag.guardar_pasta_rede = lambda _c, pc, senha: recebido.append((pc, senha)) or 'CAIXA cadastrado'
        try:
            arvore['farmacia']['comando'] = {'acao': 'pasta_rede', 'texto': 'CAIXA',
                                            'senha': 'Abc12-Def34', 'estado': 'pendente'}
            girar_fila(db)
        finally:
            ag.guardar_pasta_rede = guardado_rede
        comando = arvore['farmacia']['comando']
        conferir('pedido do XML de outro computador: o agente recebe a senha e a apaga do Firebase',
                 recebido == [('CAIXA', 'Abc12-Def34')] and 'senha' not in comando
                 and comando.get('estado') == 'concluido', (recebido, comando))
        arvore['farmacia'].pop('comando', None)

        # os hashes colados também saem do pedido antes de atender
        guardado_hashes = ag.atender_pedido
        vistos = []
        ag.atender_pedido = lambda _c, _db, pedido: vistos.append(pedido.get('texto')) or 'ok'
        try:
            arvore['farmacia']['comando'] = {'acao': 'hashes_anvisa', 'texto': 'ABC ' + 'F' * 32,
                                            'estado': 'pendente'}
            girar_fila(db)
        finally:
            ag.atender_pedido = guardado_hashes
        conferir('hashes colados: o agente lê e apaga o texto do Firebase antes de atender',
                 vistos == ['ABC ' + 'F' * 32] and 'texto' not in arvore['farmacia']['comando'],
                 (vistos, arvore['farmacia']['comando']))
        arvore['farmacia'].pop('comando', None)

        # sem conseguir apagar a senha do Firebase, não atende
        recebido.clear()
        class DbSemApagar(DbMemoria):
            def reference(self, caminho):
                ref = DbMemoria.reference(self, caminho)
                if caminho == 'farmacia/comando':
                    def recusar(_valores):
                        raise RuntimeError('Permission denied')
                    ref.update = recusar
                return ref
        teimoso = DbSemApagar({'farmacia': {'comando': {'acao': 'pasta_rede', 'texto': 'CAIXA',
                                                       'senha': 'Abc12-Def34', 'estado': 'pendente'}}})
        ag.guardar_pasta_rede = lambda _c, pc, senha: recebido.append((pc, senha)) or 'ok'
        try:
            girar_fila(teimoso)
        finally:
            ag.guardar_pasta_rede = guardado_rede
        conferir('sem conseguir apagar a senha do pedido, o agente não atende e tenta na próxima volta',
                 not recebido and teimoso.arvore['farmacia']['comando']['estado'] == 'pendente',
                 (recebido, teimoso.arvore['farmacia']['comando']))

        sem_celular = DbMemoria({'farmacia': {'aceites': {'2026-10-13': antigo},
                                              'avisado': {'aceites': {'_desde': 'x'}}}})
        enviados.clear()
        girar_fila(sem_celular)
        conferir('sem celular cadastrado, o aceite não conta como avisado',
                 not enviados and '2026-10-13' not in sem_celular.arvore['farmacia']['avisado']['aceites'],
                 sem_celular.arvore['farmacia']['avisado'])
        sem_celular.arvore['farmacia']['notificacoes'] = dict(celular)
        girar_fila(sem_celular)
        conferir('quem liga os avisos depois recebe o aceite que esperava', len(enviados) == 1, enviados)

        travado = DbMemoria({'farmacia': {'notificacoes': dict(celular),
                                          'aceites': {'2026-10-12': antigo},
                                          'avisado': {'aceites': {'_desde': 'x'}}}},
                            travar=('farmacia/avisado',))
        enviados.clear()
        girar_fila(travado)
        girar_fila(travado)
        conferir('sem conseguir gravar o "já avisei", não avisa (senão seria a cada minuto)',
                 not enviados, enviados)

        def sem_fcm():
            raise ImportError('firebase_admin.messaging')
        quebrado = DbMemoria({'farmacia': {'notificacoes': dict(celular),
                                           'aceites': {'2026-10-11': antigo},
                                           'avisado': {'aceites': {'_desde': 'x'}}}})
        ag._messaging = sem_fcm
        try:
            ag.avisar_aceites(quebrado)
        except ImportError:
            pass
        ag._messaging = lambda: MessagingFalso()
        conferir('envio que estoura desfaz a marca: o aceite não se perde calado',
                 '2026-10-11' not in quebrado.arvore['farmacia']['avisado']['aceites'],
                 quebrado.arvore['farmacia']['avisado'])

        vazio = {'arquivo': 'retorno_anvisa_2026_10_15_43.txt', 'linhasDeErro': [],
                 'texto': 'HASH: \nDATA TRANSMISSÃO: 30/12/1899\nDATA VALIDAÇÃO: 30/12/1899\n'
                          'INICIO PERIODO: 30/12/1899\nFIM DO PERIODO: 30/12/1899\nMSG DE RETORNO: \n'}
        so_data_zero = dict(vazio, texto=vazio['texto'].replace('HASH: ', 'HASH: 92606BDD')
                            .replace('MSG DE RETORNO: ', 'MSG DE RETORNO: Arquivo recebido'))
        real = dict(vazio, texto='HASH: 92606BDD\nDATA TRANSMISSÃO: 15/10/2026 08:01\n'
                                 'INICIO PERIODO: 13/10/2026\nFIM DO PERIODO: 14/10/2026\n'
                                 'MSG DE RETORNO: Arquivo com ERRO:\nlote L1 sem saldo\n')
        conferir('arquivo vazio do Digifarma não é retorno de verdade',
                 ag.retorno_de_verdade(vazio) is None)
        conferir('hash e mensagem com data 30/12/1899 não é retorno de verdade',
                 ag.retorno_de_verdade(so_data_zero) is None)
        conferir('a identidade do retorno vem do conteúdo (hash + data), não do nome',
                 ag.retorno_de_verdade(real)[0] == '92606BDD_151020260801'
                 and ag.retorno_de_verdade(dict(real, arquivo='outro.txt'))[0]
                 == ag.retorno_de_verdade(real)[0])

        arvore = {'farmacia': {'notificacoes': dict(celular)}}
        db = DbMemoria(arvore)
        ag.avisar_retornos(db, [vazio])
        enviados.clear()
        ag.avisar_retornos(db, [real, vazio])
        ag.avisar_retornos(db, [dict(real, arquivo='retorno_anvisa_2026_10_16_44.txt'), vazio])
        conferir('o mesmo retorno de verdade, visto em duas voltas e com outro nome, avisa uma vez',
                 enviados == [('tok-1', 'Resposta da ANVISA com erro',
                               'Período 13/10/2026 a 14/10/2026: Arquivo com ERRO: lote L1 sem saldo')],
                 enviados)
        enviados.clear()
        ag.avisar_retornos(DbMemoria({'farmacia': {'notificacoes': dict(celular)}}), [real])
        conferir('retorno que já estava na pasta antes da atualização não vira aviso', not enviados, enviados)

        # pasta do XML fora do ar na 1ª volta: não pode virar semente vazia
        pasta_xml = os.path.join(pasta_avisos, 'VerificaXML')
        arvore = {'farmacia': {'notificacoes': dict(celular)}}
        db = DbMemoria(arvore)
        nomes = ('conectar_firebird', 'fechar', 'vendas_recentes', 'vendas_sem_receita_pendentes',
                 'snapshot_diagnostico', 'entradas_recentes', 'retorno_sngpc', 'mudou',
                 'atualizar_envios_publicos', 'publicar_publico')
        guardadas = {n: getattr(ag, n) for n in nomes}
        try:
            ag.conectar_firebird = lambda _c: None
            ag.fechar = lambda _c: None
            ag.vendas_recentes = lambda _c: []
            ag.vendas_sem_receita_pendentes = lambda _c, _cfg: []
            ag.snapshot_diagnostico = lambda _c: {}
            ag.entradas_recentes = lambda _c, _p, config=None: []
            ag.retorno_sngpc = lambda _c: None
            ag.mudou = lambda _caminho, _valor: False
            ag.atualizar_envios_publicos = lambda _db: False
            ag.publicar_publico = lambda *_a, **_k: None
            enviados.clear()
            publicar_de_verdade = guardados[4]
            publicar_de_verdade({'pasta_xml': pasta_xml}, db)
            conferir('pasta do XML fora do ar não vira semente vazia de retornos',
                     'retorno' not in arvore['farmacia'].get('avisado', {}),
                     arvore['farmacia'].get('avisado'))
            os.makedirs(os.path.join(pasta_xml, 'retorno_sngpc'))
            with open(os.path.join(pasta_xml, 'retorno_sngpc', 'retorno_anvisa_2026_10_15_43.txt'),
                      'w', encoding='utf-8') as f:
                f.write(real['texto'])
            publicar_de_verdade({'pasta_xml': pasta_xml}, db)
            publicar_de_verdade({'pasta_xml': pasta_xml}, db)
            conferir('pasta que volta: o retorno que já estava lá entra como avisado, calado',
                     not enviados and list(arvore['farmacia']['avisado']['retorno'])
                     == ['92606BDD_151020260801', '_desde'], (enviados, arvore['farmacia'].get('avisado')))
        finally:
            for n, f in guardadas.items():
                setattr(ag, n, f)
    finally:
        (ag._messaging, ag.PASTA, ag.conectar_firebase, ag.atualizar_sozinho,
         ag.publicar_vendas_recentes, ag.registrar) = guardados
        shutil.rmtree(pasta_avisos, ignore_errors=True)

    # --- atualizador de vários arquivos, com volta atrás ---
    import json
    import urllib.error

    def agente_falso(extra=''):
        return 'CONSULTAS = {}\n%s\ndef principal():\n    pass\n' % extra + '#' * 20000

    def montar_servidor(arquivos_no_disco):
        pasta_srv = tempfile.mkdtemp()
        for nome, conteudo in arquivos_no_disco.items():
            with open(os.path.join(pasta_srv, nome), 'w', encoding='utf-8') as f:
                f.write(conteudo)
        return pasta_srv

    def ler(pasta_srv, nome):
        with open(os.path.join(pasta_srv, nome), encoding='utf-8') as f:
            return f.read()

    repositorio = {}

    def baixar_falso(url):
        nome = url.rsplit('/', 1)[1]
        if nome not in repositorio:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, None)
        return repositorio[nome]

    antigo_agente, antigo_mapa = agente_falso('VERSAO = 1'), 'def comparar():\n    return 1\n'
    guardados = (ag.PASTA, ag.baixar_texto, ag.publicar_regras)
    pastas = []
    try:
        ag.baixar_texto = baixar_falso
        ag.publicar_regras = lambda _config: 'regras ok'

        # 1. lista nova com um módulo novo: tudo chega, backups ficam
        ag.PASTA = montar_servidor({'agente_auto.py': antigo_agente, 'mapa_xml.py': antigo_mapa})
        pastas.append(ag.PASTA)
        repositorio.clear()
        repositorio.update({
            'arquivos.json': json.dumps({'arquivos': {'agente_auto.py': 'def principal(',
                                                      'mapa_xml.py': 'def comparar(',
                                                      'coleta.py': 'def coletar('}}),
            'agente_auto.py': agente_falso('import coleta\nVERSAO = 2'),
            'mapa_xml.py': 'def comparar():\n    return 2\n',
            'coleta.py': 'def coletar():\n    return 2\n',
        })
        recado = ag.atualizar_agente({})
        conferir('atualizador baixa a lista do repositório, inclusive módulo novo',
                 'VERSAO = 2' in ler(ag.PASTA, 'agente_auto.py')
                 and ler(ag.PASTA, 'coleta.py').startswith('def coletar')
                 and 'return 2' in ler(ag.PASTA, 'mapa_xml.py'), recado)
        backups = sorted(n for n in os.listdir(ag.PASTA) if '_antes_de_' in n)
        conferir('cada arquivo trocado deixa backup com o nome de sempre',
                 [b.split('_antes_de_')[0] for b in backups] == ['agente_auto', 'mapa_xml'], backups)

        # 2. o principal novo importa um módulo que não veio: tudo volta
        ag.PASTA = montar_servidor({'agente_auto.py': antigo_agente, 'mapa_xml.py': antigo_mapa})
        pastas.append(ag.PASTA)
        repositorio.clear()
        repositorio.update({
            'arquivos.json': json.dumps({'arquivos': {'agente_auto.py': 'def principal(',
                                                      'mapa_xml.py': 'def comparar(',
                                                      'leitura.py': 'def ler('}}),
            'agente_auto.py': agente_falso('import modulo_que_nao_veio\nVERSAO = 3'),
            'mapa_xml.py': 'def comparar():\n    return 3\n',
            'leitura.py': 'def ler():\n    return 3\n',
        })
        try:
            ag.atualizar_agente({})
            conferir('agente novo que não carrega volta TODOS os arquivos', False)
        except RuntimeError as e:
            conferir('agente novo que não carrega volta TODOS os arquivos',
                     ler(ag.PASTA, 'agente_auto.py') == antigo_agente
                     and ler(ag.PASTA, 'mapa_xml.py') == antigo_mapa
                     and not os.path.exists(os.path.join(ag.PASTA, 'leitura.py'))
                     and 'voltou à versão anterior' in str(e)
                     and 'modulo_que_nao_veio' in str(e), e)

        # 3. lista com caminho para fora da pasta: recusada antes de tocar no disco
        repositorio['arquivos.json'] = json.dumps(
            {'arquivos': {'agente_auto.py': 'def principal(', '../fora.py': 'x'}})
        try:
            ag.atualizar_agente({})
            conferir('arquivos.json com caminho estranho é recusado', False)
        except RuntimeError as e:
            conferir('arquivos.json com caminho estranho é recusado',
                     'nome inválido' in str(e) and ler(ag.PASTA, 'agente_auto.py') == antigo_agente, e)

        # 4. sem arquivos.json no repositório: vale a lista fixa
        del repositorio['arquivos.json']
        repositorio.update({'agente_auto.py': agente_falso('VERSAO = 4'),
                            'mapa_xml.py': 'def comparar():\n    return 4\n'})
        ag.atualizar_agente({})
        conferir('sem arquivos.json, atualiza o agente e o mapa_xml',
                 'VERSAO = 4' in ler(ag.PASTA, 'agente_auto.py')
                 and 'return 4' in ler(ag.PASTA, 'mapa_xml.py'))

        # 5. erro de sintaxe em um arquivo: nada é trocado
        antes_do_erro = ler(ag.PASTA, 'agente_auto.py')
        repositorio.update({'agente_auto.py': agente_falso('VERSAO = 5'),
                            'mapa_xml.py': 'def comparar(:\n'})
        try:
            ag.atualizar_agente({})
            conferir('erro de sintaxe em qualquer arquivo: nada é trocado', False)
        except SyntaxError:
            conferir('erro de sintaxe em qualquer arquivo: nada é trocado',
                     ler(ag.PASTA, 'agente_auto.py') == antes_do_erro)

        # 6. nada mudou
        repositorio.update({'agente_auto.py': antes_do_erro,
                            'mapa_xml.py': 'def comparar():\n    return 4\n'})
        conferir('repositório igual ao servidor: diz que já está na mais nova',
                 'já estava' in ag.atualizar_agente({}))
    finally:
        ag.PASTA, ag.baixar_texto, ag.publicar_regras = guardados
        for p in pastas:
            shutil.rmtree(p, ignore_errors=True)

    # a lista de verdade, do repositório: passa na validação, e cada arquivo
    # listado existe aqui e tem o trecho que o atualizador vai exigir dele
    aqui = os.path.dirname(os.path.abspath(__file__))
    guardado = ag.baixar_texto
    try:
        ag.baixar_texto = lambda url: open(os.path.join(aqui, url.rsplit('/', 1)[1]),
                                           encoding='utf-8').read()
        lista = ag.lista_de_arquivos('repo')
        sem_marca = [n for n, marca in lista.items()
                     if marca not in open(os.path.join(aqui, n), encoding='utf-8').read()]
        conferir('o arquivos.json do repositório passa no atualizador e bate com os arquivos',
                 'agente_auto.py' in lista and not sem_marca, (lista, sem_marca))
    finally:
        ag.baixar_texto = guardado

    # --- desmarcar controlado pelo app ---
    escritos, ajustes = [], []

    def banco_desmarcar(psico='S', anti='N', tem_n=True):
        def falso(_conexao, sql, parametros=()):
            if 'WHERE PRODUTO_ID = ?' in sql:
                return [{'PRODUTO_ID': 13139, 'PRODUTO': 'OLANZAPINA 2,5MG',
                         'REGISTRO_MS': '1.0573.0642.003-0',
                         'PSICOTROPICO': psico, 'ANTIMICROBIANO': anti}]
            if "= 'N'" in sql:
                return [{'PRODUTO_ID': 1}] if tem_n else []
            if sql == ag.CONSULTAS['produtos_controlados']:
                return [{'PRODUTO_ID': 13139, 'PRODUTO': 'OLANZAPINA 2,5MG',
                         'REGISTRO_MS': '1057306420030', 'PSICOTROPICO': psico,
                         'ANTIMICROBIANO': anti},
                        {'PRODUTO_ID': 777, 'PRODUTO': 'OLANZAPINA 2,5MG GENERICO',
                         'REGISTRO_MS': '1057306420030', 'PSICOTROPICO': 'S',
                         'ANTIMICROBIANO': 'N'}]
            raise AssertionError('consulta não simulada:\n' + sql[:120])
        return falso

    guardados = (ag.consultar, ag.executar, ag.conectar_firebird, ag.fechar,
                 ag.modo_auto, ag.registrar_ajuste)
    ligada = {'permitir_ajuste_estoque': True}
    pedido = {'produtoId': '13139', 'desmarcar': 'ambos', 'pedidoPor': 'jefferson'}
    try:
        ag.executar = lambda _c, sql, p=(): escritos.append((sql, p)) or 1
        ag.conectar_firebird = lambda _config: None
        ag.fechar = lambda _c: None
        ag.modo_auto = lambda _config: None
        ag.registrar_ajuste = lambda _db, dados: ajustes.append(dados)

        ag.consultar = banco_desmarcar()
        try:
            ag.desmarcar_controlado({}, None, pedido)
            conferir('desmarcar com a escrita desligada é recusado', False)
        except RuntimeError as e:
            conferir('desmarcar com a escrita desligada é recusado',
                     'desligada' in str(e) and not escritos, e)

        recado = ag.desmarcar_controlado(ligada, None, pedido)
        conferir('desmarca só a coluna que estava marcada, só naquele produto',
                 len(escritos) == 1
                 and escritos[0][0].startswith("UPDATE PRODUTOS SET PSICOTROPICO = 'N' WHERE PRODUTO_ID = ?")
                 and 'ANTIMICROBIANO' not in escritos[0][0] and escritos[0][1] == (13139,),
                 escritos)
        conferir('o desmarcar fica registrado com o antes e o depois',
                 ajustes and ajustes[0]['tipo'] == 'desmarcar_controlado'
                 and ajustes[0]['colunas'] == [{'coluna': 'PSICOTROPICO', 'de': 'S', 'para': 'N'}]
                 and ajustes[0]['por'] == 'jefferson', ajustes)
        conferir('a resposta diz como voltar', 'marque a caixa de novo' in recado, recado)

        escritos.clear()
        ag.consultar = banco_desmarcar(psico='N', anti='N')
        recado = ag.desmarcar_controlado(ligada, None, pedido)
        conferir('produto já desmarcado não é alterado', not escritos and 'já não' in recado, recado)
        conferir('diz qual outro cadastro com o mesmo M.S. continua marcado',
                 'código 777' in recado, recado)

        ag.consultar = banco_desmarcar()

        def sincronizacao_quebrada(_config):
            raise RuntimeError('firebird caiu')
        ag.modo_auto = sincronizacao_quebrada
        recado = ag.desmarcar_controlado(ligada, None, pedido)
        conferir('sincronização falhando depois de desmarcar avisa que a lista demora',
                 'próxima sincronização' in recado and len(escritos) == 1, recado)
        escritos.clear()
        ag.modo_auto = lambda _config: None

        ag.consultar = banco_desmarcar(tem_n=False)
        try:
            ag.desmarcar_controlado(ligada, None, pedido)
            conferir('sem N no cadastro, não inventa o valor de desmarcado', False)
        except RuntimeError as e:
            conferir('sem N no cadastro, não inventa o valor de desmarcado',
                     not escritos and 'Desmarque no Digifarma' in str(e), e)

        try:
            ag.desmarcar_controlado(ligada, None, dict(pedido, desmarcar='tudo'))
            conferir('o que desmarcar inválido é recusado', False)
        except RuntimeError:
            conferir('o que desmarcar inválido é recusado', not escritos)

        for ruim in ('13139 OR 1=1', '', 'abc'):
            try:
                ag.desmarcar_controlado(ligada, None, dict(pedido, produtoId=ruim))
                conferir('código de produto inválido é recusado (%r)' % ruim, False)
            except RuntimeError:
                conferir('código de produto inválido é recusado (%r)' % ruim, not escritos)

        # --- vários produtos num pedido (aba Controlados, "Desmarcar vários") ---
        def banco_varios(_conexao, sql, parametros=()):
            if 'WHERE PRODUTO_ID = ?' in sql:
                cod = parametros[0]
                if cod == 404:
                    return []
                return [{'PRODUTO_ID': cod, 'PRODUTO': 'PRODUTO %d' % cod,
                         'REGISTRO_MS': '', 'PSICOTROPICO': 'N' if cod == 3 else 'S',
                         'ANTIMICROBIANO': 'N'}]
            if "= 'N'" in sql:
                return [{'PRODUTO_ID': 1}]
            raise AssertionError('consulta não simulada:\n' + sql[:120])
        ag.consultar = banco_varios
        escritos.clear(); ajustes.clear()
        sincronizou = []
        ag.modo_auto = lambda _config: sincronizou.append(1)
        recado = ag.desmarcar_controlado(ligada, None, {
            'produtoIds': '1,2,3,404,2', 'desmarcar': 'psicotropico', 'pedidoPor': 'jefferson'})
        conferir('vários: desmarca cada produto marcado, uma vez cada',
                 [p for _s, p in escritos] == [(1,), (2,)], escritos)
        conferir('vários: cada produto fica registrado no histórico de ajustes',
                 [a['produtoId'] for a in ajustes] == ['1', '2'], ajustes)
        conferir('vários: a resposta conta e diz quem ficou de fora',
                 'Desmarcados 2 de 4' in recado and '404' in recado
                 and 'Já estavam desmarcados: 3' in recado, recado)
        conferir('vários: sincroniza uma vez só, no fim', sincronizou == [1], sincronizou)

        def trava(_c, sql, p=()):
            if p == (2,):
                raise Exception('lock conflict on no wait transaction')
            escritos.append((sql, p))
            return 1
        ag.executar = trava
        escritos.clear()
        recado = ag.desmarcar_controlado(ligada, None, {
            'produtoIds': ['1', '2'], 'desmarcar': 'ambos'})
        conferir('vários: produto em uso em outro caixa não derruba os outros',
                 [p for _s, p in escritos] == [(1,)] and 'lock conflict' in recado
                 and 'Desmarcados 1 de 2' in recado, recado)
        ag.executar = lambda _c, sql, p=(): escritos.append((sql, p)) or 1

        for ruim in ('1,abc', '1 OR 1=1', ','.join(str(n) for n in range(400))):
            escritos.clear()
            try:
                ag.desmarcar_controlado(ligada, None, {'produtoIds': ruim})
                conferir('lista de produtos inválida é recusada inteira (%r)' % ruim[:20], False)
            except RuntimeError:
                conferir('lista de produtos inválida é recusada inteira (%r)' % ruim[:20],
                         not escritos)
    finally:
        (ag.consultar, ag.executar, ag.conectar_firebird, ag.fechar,
         ag.modo_auto, ag.registrar_ajuste) = guardados

    # --- zerar negativos e ajustar lote: as outras escritas no Digifarma ---
    # Junto com o desmarcar, são as únicas que mudam o banco da farmácia.
    # O que se prova: só com a escrita liberada, só na coluna de saldo, só
    # nos lotes pedidos, e sempre com o antes e o depois registrados.
    escritos, ajustes = [], []
    saldo = {'coluna': 'QTD_ESTOQUE', 'modo': 'saldo', 'campos': []}
    movimento = {'coluna': 'QTD_MOV', 'modo': 'movimento', 'campos': []}
    negativos = [
        {'LOTE_ID': 11, 'PRODUTO_ID': 1, 'PRODUTO': 'CLONAZEPAM 2MG',
         'REGISTRO_MS': '1.0000.0001.001-1', 'NUM_LOTE': 'A1', 'SALDO': -3},
        {'LOTE_ID': 12, 'PRODUTO_ID': 2, 'PRODUTO': 'AMOXICILINA 500MG',
         'REGISTRO_MS': '1.0000.0002.001-1', 'NUM_LOTE': 'B2', 'SALDO': -1.5},
    ]
    um_lote = [{'LOTE_ID': 21, 'PRODUTO_ID': 3, 'PRODUTO': 'SERTRALINA 50MG',
                'REGISTRO_MS': '1.0000.0003.001-1', 'NUM_LOTE': 'C3', 'SALDO': 4}]
    guardados = (ag.consultar, ag.executar, ag.conectar_firebird, ag.fechar,
                 ag.registrar_ajuste, ag.detectar_coluna_saldo,
                 ag.linhas_do_lote_para_ajuste, ag.saldo_anvisa_do_ms)

    def recusa(titulo, chamada, trecho=''):
        try:
            chamada()
            conferir(titulo, False)
        except RuntimeError as e:
            conferir(titulo, not escritos and trecho in str(e), e)

    try:
        ag.executar = lambda _c, sql, p=(): escritos.append((sql, p)) or 1
        ag.conectar_firebird = lambda _config: None
        ag.fechar = lambda _c: None
        ag.registrar_ajuste = lambda _db, dados: ajustes.append(dados)
        ag.consultar = lambda _c, sql, p=(): [dict(l) for l in negativos]
        ag.detectar_coluna_saldo = lambda _c, _config=None: saldo
        pedido = {'pedidoPor': 'jefferson'}

        recusa('zerar negativos com a escrita desligada é recusado',
               lambda: ag.zerar_negativos({}, None, pedido), 'desligada')
        ag.detectar_coluna_saldo = lambda _c, _config=None: movimento
        recusa('zerar negativos em coluna de movimento é recusado',
               lambda: ag.zerar_negativos(ligada, None, pedido), 'movimento')
        ag.detectar_coluna_saldo = lambda _c, _config=None: saldo

        recado = ag.zerar_negativos(ligada, None, pedido)
        conferir('zera cada lote negativo, só se ainda estiver negativo',
                 [p for _s, p in escritos] == [(11,), (12,)]
                 and all(s == 'UPDATE LOTES SET QTD_ESTOQUE = 0 '
                              'WHERE LOTE_ID = ? AND QTD_ESTOQUE < 0' for s, _p in escritos),
                 escritos)
        conferir('o zerar fica registrado com o antes e o depois de cada lote',
                 len(ajustes) == 1 and ajustes[0]['tipo'] == 'zerar_negativos'
                 and [(l['loteId'], l['de'], l['para']) for l in ajustes[0]['lotes']]
                 == [(11, -3, 0), (12, -1.5, 0)]
                 and ajustes[0]['unidades'] == -4.5 and ajustes[0]['por'] == 'jefferson',
                 ajustes)
        conferir('a resposta avisa que o acerto não vai ao SNGPC',
                 '2 lote(s)' in recado and 'NÃO pode ser transmitido' in recado, recado)

        escritos.clear()
        ajustes.clear()
        ag.zerar_negativos(ligada, None, dict(pedido, texto='amoxi'))
        conferir('com filtro, zera só o lote do produto pedido',
                 [p for _s, p in escritos] == [(12,)], escritos)

        escritos.clear()
        ajustes.clear()
        guardado_neg = negativos[:]
        negativos.append({'LOTE_ID': 13, 'PRODUTO_ID': 4, 'PRODUTO': 'BUPROPIONA 150MG',
                          'REGISTRO_MS': '1.6773.0585.005-0', 'NUM_LOTE': '5O7408', 'SALDO': -1})
        negativos.append({'LOTE_ID': 14, 'PRODUTO_ID': 5, 'PRODUTO': 'OUTRO',
                          'REGISTRO_MS': '1.0000.0005.001-1', 'NUM_LOTE': '5O74081', 'SALDO': -2})
        recado = ag.zerar_negativos(ligada, None, dict(pedido, ms='1677305850050', lote='5o7408 '))
        conferir('pelo lote, zera só a linha daquele M.S. + lote, sem pegar lote parecido',
                 [p for _s, p in escritos] == [(13,)] and ajustes[0]['filtro'] == 'lote 5o7408'
                 and '1 lote(s)' in recado, (escritos, ajustes, recado))
        escritos.clear()
        ajustes.clear()
        recado = ag.zerar_negativos(ligada, None, dict(pedido, ms='1000000010011', lote='5O7408'))
        conferir('pelo lote, M.S. diferente não zera nada',
                 escritos == [] and 'Nenhum lote negativo' in recado, (escritos, recado))
        recusa('pelo lote, sem M.S. é recusado (zeraria o lote de outro produto)',
               lambda: ag.zerar_negativos(ligada, None, dict(pedido, lote='5O7408')), 'M.S.')
        negativos[:] = guardado_neg

        escritos.clear()
        ajustes.clear()
        ag.executar = lambda _c, sql, p=(): escritos.append((sql, p)) or 0
        ag.zerar_negativos(ligada, None, pedido)
        conferir('lote que deixou de ser negativo no meio não entra no registro',
                 ajustes and ajustes[0]['lotes'] == [] and ajustes[0]['unidades'] == 0,
                 ajustes)
        ag.executar = lambda _c, sql, p=(): escritos.append((sql, p)) or 1

        escritos.clear()
        ajustes.clear()
        ag.linhas_do_lote_para_ajuste = lambda _c, _i, _ms, _l: [dict(l) for l in um_lote]
        ag.saldo_anvisa_do_ms = lambda _c, _ms: {}
        pedido = {'ms': '1000000030011', 'lote': 'C3', 'quantidade': 2,
                  'pedidoPor': 'jefferson'}

        recusa('ajustar lote com a escrita desligada é recusado',
               lambda: ag.ajustar_lote({}, None, pedido), 'desligada')
        recusa('ajustar lote para quantidade negativa é recusado',
               lambda: ag.ajustar_lote(ligada, None, dict(pedido, quantidade=-1)),
               'negativa')
        recusa('ajustar sem dizer o lote é recusado',
               lambda: ag.ajustar_lote(ligada, None, dict(pedido, lote='')), 'lote')

        ag.linhas_do_lote_para_ajuste = lambda _c, _i, _ms, _l: um_lote * 2
        recusa('lote com duas linhas em LOTES é recusado, sem chutar qual',
               lambda: ag.ajustar_lote(ligada, None, pedido), '2 linhas')
        ag.linhas_do_lote_para_ajuste = lambda _c, _i, _ms, _l: []
        recusa('lote que não existe é recusado',
               lambda: ag.ajustar_lote(ligada, None, pedido), 'não encontrado')
        ag.linhas_do_lote_para_ajuste = lambda _c, _i, _ms, _l: [dict(l) for l in um_lote]

        recado = ag.ajustar_lote(ligada, None, dict(pedido, quantidade=4))
        conferir('lote já com o valor contado não é alterado',
                 not escritos and 'Nada a fazer' in recado, recado)

        recado = ag.ajustar_lote(ligada, None, pedido)
        conferir('ajusta só aquele lote, com o valor contado',
                 escritos == [('UPDATE LOTES SET QTD_ESTOQUE = ? WHERE LOTE_ID = ?', (2.0, 21))],
                 escritos)
        conferir('o ajuste fica registrado com o antes e o depois',
                 len(ajustes) == 1 and ajustes[0]['tipo'] == 'ajustar_lote'
                 and [(l['loteId'], l['de'], l['para']) for l in ajustes[0]['lotes']]
                 == [(21, 4, 2.0)] and ajustes[0]['por'] == 'jefferson', ajustes)

        escritos.clear()
        ag.saldo_anvisa_do_ms = lambda _c, _ms: {'C3': 2.0}
        recusa('zerar lote que a ANVISA ainda tem é recusado (o certo é PERDA)',
               lambda: ag.ajustar_lote(ligada, None, dict(pedido, quantidade=0)),
               'PERDA')

        def anvisa_ilegivel(_c, _ms):
            raise RuntimeError('tabela do inventário sumiu')
        ag.saldo_anvisa_do_ms = anvisa_ilegivel
        ag.ajustar_lote(ligada, None, dict(pedido, quantidade=0))
        conferir('inventário da ANVISA ilegível não trava a zeragem do lote',
                 [p for _s, p in escritos] == [(0.0, 21)], escritos)
    finally:
        (ag.consultar, ag.executar, ag.conectar_firebird, ag.fechar,
         ag.registrar_ajuste, ag.detectar_coluna_saldo,
         ag.linhas_do_lote_para_ajuste, ag.saldo_anvisa_do_ms) = guardados

    # ------------------------------------------------------------
    # investigar um lote: Digifarma igual ao SNGPC e o app acusando
    # ------------------------------------------------------------
    ms = '1234567890123'

    def dados_lote(vendas):
        return {
            'baseDaCorrecao': 'fila',
            'envio': {'ULT_SAIDA_VENDA_NOTA_ID': 90},
            'inventario': {'data': '2026-10-15', 'lotesJaNaAnvisa': [[ms, 'A1']]},
            'pendentes': {'vendas': vendas},
            'itens': [{'descricao': 'CLONAZEPAM 2MG', 'ms': ms, 'lote': 'A1',
                       'saldoDigifarma': 10.0, 'saldoSngpc': 10.0,
                       'movimentoDesdeEnvio': -2.0, 'esperadoSngpc': 8.0,
                       'diferenca': 2.0, 'motivo': 'quantidade'}],
        }

    def explicar(dados, filtro):
        balde = io.StringIO()
        with contextlib.redirect_stdout(balde):
            ag.explicar_lote(dados, filtro)
        return balde.getvalue()

    venda_a = {'id': 100, 'data': '2026-10-15', 'ms': ms, 'lote': 'a1', 'quantidade': 2}
    venda_b = {'id': 101, 'data': '2026-10-15', 'ms': '999999999999', 'lote': 'B', 'quantidade': 1}
    saida = explicar(dados_lote([venda_a, venda_b]), 'A1')
    conferir('lote igual dos dois lados com a venda no começo da fila: aviso falso',
             'aviso FALSO' in saida and 'nº 100' in saida and 'para 100' in saida, saida)

    saida = explicar(dados_lote([dict(venda_b, id=99), venda_a]), ms + ' A1')
    conferir('lote igual com a venda no meio da fila: erro compensado por acaso',
             'compensado por acaso' in saida and 'aviso FALSO' not in saida, saida)

    saida = explicar(dados_lote([venda_a]), 'ZZ9')
    conferir('lote fora da lista do Saldo é dito, não inventado',
             'não está na lista do Saldo' in saida, saida)
    foto = dict(dados_lote([venda_a, venda_b]), baseDaCorrecao='foto')
    saida = explicar(foto, ms + '|A1')
    conferir('conta pela foto não manda acertar o ponteiro',
             'aviso FALSO' not in saida and 'busca nos XML' in saida, saida)
    entrada = {'id': 7, 'data': '2026-10-15', 'ms': ms, 'lote': 'A1', 'quantidade': 1}
    mista = dados_lote([venda_a, venda_b])
    mista['pendentes']['entradas'] = [entrada]
    saida = explicar(mista, 'A1')
    conferir('entrada do lote na fila: não afirma aviso falso pela sequência de vendas',
             'aviso FALSO' not in saida, saida)
    numerico = dados_lote([])
    numerico['itens'][0]['lote'] = '000123456789'
    conferir('lote só de dígitos vindo do app (MS|LOTE) é lote, não M.S.',
             ag.lote_procurado(numerico['itens'][0], ms + '|123456789')
             and ag.lote_procurado(numerico['itens'][0], '000123456789'), numerico['itens'][0])
    conferir('lote com zeros à esquerda casa sem eles',
             ag.lote_procurado({'ms': ms, 'lote': '00036467'}, '36467'))
    saida = explicar(dict(dados_lote([]), itens=[]), 'A1')
    conferir('Saldo vazio não vira "o lote bate"',
             'apuração falhou' in saida and 'o lote bate' not in saida, saida)
    anotado = dados_lote([venda_a, venda_b])
    ag.anotar_vereditos(anotado)
    conferir('toda sincronização grava o veredito no lote: aviso falso e o corte',
             anotado['itens'][0].get('veredito') == 'aviso_falso'
             and anotado['itens'][0].get('vereditoCorte') == 100, anotado['itens'][0])
    anotado = dados_lote([dict(venda_b, id=99), venda_a])
    ag.anotar_vereditos(anotado)
    conferir('veredito gravado no lote: compensado por acaso, sem corte',
             anotado['itens'][0].get('veredito') == 'acaso'
             and 'vereditoCorte' not in anotado['itens'][0], anotado['itens'][0])
    comum = dados_lote([venda_a])
    comum['itens'][0].update(saldoDigifarma=7.0, saldoSngpc=5.0)
    ag.anotar_vereditos(comum)
    conferir('lote com saldos diferentes não ganha veredito de "iguais"',
             'veredito' not in comum['itens'][0], comum['itens'][0])
    conferir('o resumo de pendentes mantém os próprios rótulos',
             ag.NOME_PENDENTE.get('saidas') == 'VENDAS')
    # Pendentes: as vendas aparecem na lista, e venda que o último XML
    # já levou é apontada (17/10: envio aceito, ponteiro parado em 48513)
    hoje_p = datetime.date.today()
    ontem_p = (hoje_p - datetime.timedelta(days=1)).isoformat()
    dados_p = {
        'envio': {'ULT_SAIDA_VENDA_NOTA_ID': 48513, 'ULT_ENTRADA_CAB_NOTA_ID': 1686,
                  'data': (hoje_p - datetime.timedelta(days=1)).isoformat()},
        'pendentes': {'vendas': [
            {'id': 48514, 'data': ontem_p, 'hora': '15:10', 'descricao': 'CLONAZEPAM 2MG',
             'lote': 'A1', 'quantidade': 1},
            {'id': 48600, 'data': hoje_p.isoformat(), 'hora': '09:00', 'descricao': 'ZOLPIDEM',
             'lote': 'Z9', 'quantidade': 2}], 'entradas': [], 'perdas': [], 'transferencias': []},
        'conferenciaXmlResumo': {'temXml': True, 'arquivo': 'C:\\x\\enviados\\sngpc_hoje.xml',
                                 'periodoDe': ontem_p, 'periodoAte': ontem_p, 'fimNoXml': ontem_p},
    }
    guardados_p = (ag.conectar_firebird, ag.fechar, ag.montar_inventario)
    try:
        ag.conectar_firebird = lambda _c: object()
        ag.fechar = lambda _c: None
        ag.montar_inventario = lambda _c, _cfg: dados_p
        balde_p = io.StringIO()
        with contextlib.redirect_stdout(balde_p):
            ag.modo_pendentes({})
        saida_p = balde_p.getvalue()
        # XML sem data no cabeçalho: periodoAte vira o último envio, e isso não é prova
        dados_p['conferenciaXmlResumo'] = {'temXml': True, 'periodoAte': ontem_p, 'fimNoXml': ''}
        balde_p = io.StringIO()
        with contextlib.redirect_stdout(balde_p):
            ag.modo_pendentes({})
        saida_p2 = balde_p.getvalue()
    finally:
        ag.conectar_firebird, ag.fechar, ag.montar_inventario = guardados_p
    conferir('Pendentes lista as vendas, não só o total',
             'VENDAS — 2' in saida_p and '48514' in saida_p and 'ZOLPIDEM' in saida_p
             and '[JÁ NO ÚLTIMO XML]' in saida_p and '[sobe amanhã]' in saida_p, saida_p)
    conferir('Pendentes aponta venda que o último XML já levou e o período certo do próximo envio',
             'ATENÇÃO: 1 venda(s)' in saida_p and 'sngpc_hoje.xml' in saida_p
             and 'começar em %s' % ag.br(hoje_p.isoformat()) in saida_p
             and 'Nada atrasado' not in saida_p, saida_p)
    conferir('Pendentes sem o fim do período escrito no XML não acusa nada',
             'Nada atrasado' in saida_p2 and 'ATENÇÃO' not in saida_p2, saida_p2)
    conferir('M.S. errado com o lote certo não casa',
             not ag.lote_procurado({'ms': ms, 'lote': 'A1'}, '1111111111111|A1')
             and ag.lote_procurado({'ms': ms, 'lote': 'A1'}, 'a1'))

    # ------------------------------------------------------------
    # API oficial do SNGPC: só consulta, nada de segredo na saída
    # ------------------------------------------------------------
    SENHA, EMAIL, HASH, CNPJ = 'S3nh@Secreta', 'rt@farmacia.com.br', 'A1B2C3D4E5F6', '12345678000199'
    TOKEN = 'eyJtoken.muito.secreto'
    ag.ARQUIVO_TESTE_API = os.path.join(pasta, 'api_sngpc_ultimo_teste.txt')

    def tabela_sngpc(link='https://sngpc-api.anvisa.gov.br/', senha=SENHA, cnpj_na_config=False):
        def consultar_sngpc(conexao, sql, parametros=()):
            if 'RDB$RELATION_FIELDS' in sql:
                return [{'CAMPO': c} for c in ('EMAIL', 'SENHA', 'LINK_API')
                        + (() if cnpj_na_config else ('CNPJ',))
                        + ('HASH_MOVIMENTACAO', 'HASH_INVENTARIO')]
            if sql == ag.CONSULTAS['ponteiros']:
                return [{'CNPJ': CNPJ}]
            if 'FROM SNGPC' in sql:
                return [{'EMAIL': EMAIL, 'SENHA': senha, 'LINK_API': link, 'CNPJ': CNPJ,
                         'HASH_MOVIMENTACAO': HASH, 'HASH_INVENTARIO': ''}]
            raise AssertionError(sql)
        return consultar_sngpc

    def rodar_api(respostas, carimbo_antigo=True, **kw):
        pedidos = []
        if carimbo_antigo and os.path.exists(ag.ARQUIVO_TESTE_API):
            os.remove(ag.ARQUIVO_TESTE_API)

        def chamar(metodo, url, corpo=None, token=None, timeout=30):
            pedidos.append((metodo, url, corpo, token))
            return respostas.pop(0) if respostas else (None, 'URLError: sem rede')
        guardado = ag.consultar
        ag.consultar = tabela_sngpc(**kw)
        balde = io.StringIO()
        try:
            with contextlib.redirect_stdout(balde):
                ag.testar_api_sngpc(None, chamar=chamar)
        finally:
            ag.consultar = guardado
        return balde.getvalue(), pedidos

    def sem_segredo(saida):
        return not any(x in saida for x in (SENHA, EMAIL, HASH, CNPJ, TOKEN))

    resposta_ok = json.dumps({'hash': HASH, 'dataTransmissao': '2026-10-15T07:21:00',
                              'dataValidacao': '2026-10-15T09:42:00', 'situacao': 'Aceito',
                              'mensagemValidacao': 'Paciente Maria da Silva CPF 123.456.789-09, ' + EMAIL,
                              'retorno': {'chave': 'Q2hhdmVTZWNyZXRhRGFBTlZJU0E='}})
    saida, pedidos = rodar_api([(200, json.dumps(TOKEN)), (200, resposta_ok)])
    conferir('API: com token, consulta o envio e mostra situação e datas',
             'token (POST /v1/Authentication/GetToken): recebido' in saida
             and 'Aceito' in saida and '2026-10-15T09:42:00' in saida, saida)
    conferir('API: senha, token, e-mail, CNPJ, hash e CPF não aparecem na saída',
             sem_segredo(saida) and '123.456.789-09' not in saida, saida)
    conferir('API: texto livre e objeto aninhado não são publicados (nome de paciente)',
             'Maria da Silva' not in saida and 'Q2hhdmVTZWNyZXRh' not in saida
             and 'não publicado' in saida, saida)
    conferir('API: a consulta vai com o token e ao endereço da ANVISA',
             len([p for p in pedidos if '/swagger' not in p[1]]) == 2 and pedidos[1][3] == TOKEN
             and all(u.startswith('https://sngpc-api.anvisa.gov.br/') for _, u, _, _ in pedidos), pedidos)

    saida, pedidos = rodar_api([(200, json.dumps(TOKEN))], carimbo_antigo=False)
    conferir('API: segundo teste em menos de 10 minutos não faz login de novo',
             not pedidos and 'Espere' in saida, saida)

    saida, pedidos = rodar_api([(403, json.dumps({'title': 'Forbidden ' + SENHA}))])
    conferir('API: recusa do login é dita, sem consultar e sem vazar a senha',
             'NÃO veio — HTTP 403' in saida and len(pedidos) == 1 and sem_segredo(saida), saida)

    saida, pedidos = rodar_api([])
    conferir('API: sem rede não quebra o relatório',
             'sem resposta' in saida and sem_segredo(saida), saida)

    saida, pedidos = rodar_api([(200, json.dumps({'token': TOKEN})), (404, '')],
                               link='https://sngpc.anvisa.gov.br.exemplo.com/roubo')
    conferir('API: LINK_API fora da ANVISA não recebe o login',
             all(u.startswith('https://sngpc-api.anvisa.gov.br/') for _, u, _, _ in pedidos)
             and 'outro endereço' in saida, pedidos)
    conferir('API: só o host exato da API recebe o login',
             ag.base_da_api('https://outro.anvisa.gov.br') == ag.API_SNGPC_PADRAO
             and ag.base_da_api('https://x@evil.com') == ag.API_SNGPC_PADRAO
             and ag.base_da_api('https://SNGPC-API.anvisa.gov.br:8443/v1') == ag.API_SNGPC_PADRAO)
    conferir('API: não segue redirecionamento (o token não vai para outro host)',
             'SemRedirecionar' in open(ag.__file__, encoding='utf-8').read())

    saida, pedidos = rodar_api([(200, json.dumps(TOKEN)), (200, resposta_ok)], cnpj_na_config=True)
    conferir('API: sem CNPJ na tabela SNGPC, usa o da CONFIG e consulta o envio',
             'CONFIG.CNPJ' in saida and len([p for p in pedidos if '/swagger' not in p[1]]) == 2 and CNPJ in pedidos[1][1]
             and sem_segredo(saida), saida)

    duplo = json.dumps(resposta_ok)   # objeto serializado dentro de uma string JSON
    saida, pedidos = rodar_api([(200, json.dumps(TOKEN)), (200, duplo)])
    conferir('API: objeto dentro de texto JSON é lido, com o mesmo filtro',
             'objeto JSON (dentro de texto JSON)' in saida and 'Aceito' in saida
             and 'Maria da Silva' not in saida and sem_segredo(saida), saida)
    xml_resp = ('<retorno><situacao>Aceito</situacao><dataValidacao>2026-10-15T09:42:00</dataValidacao>'
                '<mensagemValidacao>Paciente Maria da Silva</mensagemValidacao><hash>%s</hash></retorno>' % HASH)
    saida, pedidos = rodar_api([(200, json.dumps(TOKEN)), (200, xml_resp)])
    conferir('API: resposta em XML é lida, sem publicar texto livre nem hash',
             'XML (raiz retorno)' in saida and 'Aceito' in saida
             and 'Maria da Silva' not in saida and sem_segredo(saida), saida)
    solto = json.dumps('Arquivo nao encontrado para o paciente Maria da Silva')
    saida, pedidos = rodar_api([(200, json.dumps(TOKEN)), (200, solto)])
    conferir('API: mensagem solta vira palavras-chave, nunca o texto',
             'palavras: ' in saida and 'nao encontrad' in saida and 'arquivo' in saida
             and 'Maria' not in saida, saida)

    # --- etapa 2: consulta automática, no formato que o servidor viu em 16/10 ---
    def resposta_real(de, ate, transm, valid, msg=''):
        return json.dumps(json.dumps({'DataInicioReferencia': de, 'DataFimReferencia': ate,
                                      'DataTransmissao': transm, 'DataValidacao': valid,
                                      'Hash': 'X', 'MensagemValidacao': msg}))
    envio = ag.envio_da_resposta(resposta_real('07/10/2026 00:00:00', '07/10/2026 00:00:00',
                                               '08/10/2026 17:00:07', '08/10/2026 23:00:02'))
    conferir('API: resposta real vira período, datas e "validado"',
             envio == {'de': '2026-10-07', 'ate': '2026-10-07', 'transmissao': '2026-10-08T17:00:07',
                       'validacao': '2026-10-08T23:00:02', 'situacao': 'validado',
                       'temMensagem': False}, envio)
    conferir('API: com mensagem é "com_erro", sem validação é "processando"',
             ag.envio_da_resposta(resposta_real('13/10/2026 00:00:00', '14/10/2026 00:00:00', '',
                                                '15/10/2026 09:00:00', 'CID10 x'))['situacao'] == 'com_erro'
             and ag.envio_da_resposta(resposta_real('', '', '15/10/2026 07:00:00', ''))['situacao'] == 'processando')

    # 02/12: a consulta passou a vir embrulhada em {"sucess": true, "result": {...}}
    def resposta_nova(dentro, sucesso=True):
        return json.dumps({'sucess': sucesso, 'result': dentro})
    datas_ok = {'DataInicioReferencia': '2026-11-27T00:00:00', 'DataFimReferencia': '2026-11-30T00:00:00',
                'DataTransmissao': '2026-12-01T17:12:00', 'DataValidacao': '2026-12-01T23:07:00'}

    def situacao_nova(dentro, sucesso=True, fora=None):
        corpo = {'sucess': sucesso, 'result': dentro}
        corpo.update(fora or {})
        e = ag.envio_da_resposta(json.dumps(corpo))
        return e and e['situacao']
    envio = ag.envio_da_resposta(resposta_nova({'dadosArquivo': dict(datas_ok), 'Mensagens': [],
                                                'mensagem': 'Arquivo validado com sucesso'}))
    conferir('API: formato novo, campos dentro de "result": lê as datas',
             envio == {'de': '2026-11-27', 'ate': '2026-11-30', 'transmissao': '2026-12-01T17:12:00',
                       'validacao': '2026-12-01T23:07:00', 'situacao': 'desconhecida',
                       'temMensagem': False}, envio)
    envio = ag.envio_da_resposta(resposta_nova({
        'dataInicial': '26/11/2026 09:05:00', 'dataFinal': '26/11/2026 09:05:00',
        'dataRecebimento': '27/11/2026 09:05:00', 'foiAceito': 'SIM'}))
    conferir('API: formato novo com rótulos do site e sem validação é processando',
             envio and envio['de'] == '2026-11-26' and envio['transmissao'] == '2026-11-27T09:05:00'
             and envio['situacao'] == 'processando', envio)
    # revisões de 02/12: nenhuma combinação do formato novo, ainda não visto,
    # pode decidir aceito OU recusado por palpite
    casos = [dict(datas_ok, mensagem='Arquivo validado com sucesso'), dict(datas_ok, status='Validado'),
             dict(datas_ok, temErro=True, mensagem='Consulta realizada com sucesso'),
             dict(datas_ok, success=False, status='Validado'), dict(datas_ok, aceito=0),
             dict(datas_ok, pendencias=['x']), dict(datas_ok, Mensagens=['Tag invalida']),
             dict(datas_ok, situacao='Recusado'), dict(datas_ok, foiAceito='SIM')]
    decididos = [(c, situacao_nova(c, ok)) for c in casos for ok in (True, False)
                 if situacao_nova(c, ok) not in ('desconhecida', 'processando')]
    conferir('API: formato novo nunca decide aceito nem recusado por palpite', not decididos, decididos)
    # formato real visto no servidor em 02/12 (Login SNGPC), com valores trocados
    def resposta_servidor(msg_validacao='', validacao='08/10/2026 23:00:02', sucesso=True, codigo=200):
        return json.dumps({'sucess': sucesso, 'result': {
            'message': 'Consulta realizada com sucesso', 'statusCode': codigo,
            'retorno': {'DataFimReferencia': '07/10/2026 00:00:00', 'DataInicioReferencia': '07/10/2026 00:00:00',
                        'DataTransmissao': '08/10/2026 17:00:07', 'DataValidacao': validacao,
                        'Hash': 'E' * 32, 'MensagemValidacao': msg_validacao}}})
    envio = ag.envio_da_resposta(resposta_servidor())
    conferir('API: formato do servidor (result.retorno) sem mensagem e com validação é validado',
             envio == {'de': '2026-10-07', 'ate': '2026-10-07', 'transmissao': '2026-10-08T17:00:07',
                       'validacao': '2026-10-08T23:00:02', 'situacao': 'validado', 'temMensagem': False}, envio)
    conferir('API: formato do servidor com MensagemValidacao é recusado',
             ag.envio_da_resposta(resposta_servidor('CID10 inválido'))['situacao'] == 'com_erro')
    conferir('API: formato do servidor sem validação é processando',
             ag.envio_da_resposta(resposta_servidor(validacao=''))['situacao'] == 'processando')
    conferir('API: formato do servidor com sucess false ou statusCode diferente de 200 não vira envio',
             ag.envio_da_resposta(resposta_servidor(sucesso=False)) is None
             and ag.envio_da_resposta(resposta_servidor(codigo=404)) is None)
    conferir('API: formato do servidor dentro de texto JSON também é lido',
             (ag.envio_da_resposta(json.dumps(resposta_servidor())) or {}).get('situacao') == 'validado')
    # 07/12 (revisão): os dois caminhos de falso aceite achados no leitor
    conferir('API: data vazia do .NET (01/01/0001) não é validação',
             ag.envio_da_resposta(resposta_servidor(validacao='01/01/0001 00:00:00'))['situacao'] == 'processando'
             and ag.envio_da_resposta(resposta_servidor(validacao='0001-01-01T00:00:00'))['situacao'] == 'processando'
             and ag.data_da_api('01/01/1900') == '')
    com_outra = json.loads(resposta_servidor())
    com_outra['result']['retorno']['MensagemErro'] = 'Arquivo recusado'
    conferir('API: qualquer campo de mensagem preenchido é recusa, não só o primeiro',
             ag.envio_da_resposta(json.dumps(com_outra))['situacao'] == 'com_erro')
    com_outra['result']['retorno'].update(MensagemValidacao=None, MensagemErro='', Mensagem='CID10 inválido')
    conferir('API: mensagem nula seguida de outra preenchida também é recusa',
             ag.envio_da_resposta(json.dumps(com_outra))['situacao'] == 'com_erro')
    sem_texto = json.loads(resposta_servidor())
    sem_texto['result']['retorno'].update(TemMensagem=False, QtdMensagens=0)
    conferir('API: campo de mensagem sim/não ou número não é recusa',
             ag.envio_da_resposta(json.dumps(sem_texto))['situacao'] == 'validado')

    conferir('API: formato antigo com lista vazia continua no formato antigo',
             ag.envio_da_resposta(json.dumps({'DataInicioReferencia': '27/11/2026',
                                              'DataTransmissao': '01/12/2026 17:12:00',
                                              'DataValidacao': '01/12/2026 23:07:00',
                                              'MensagemValidacao': '', 'Mensagens': []}))['situacao']
             == 'validado')
    conferir('API: formato antigo continua igual (sem mensagem e com validação é validado)',
             ag.envio_da_resposta(json.dumps({'DataInicioReferencia': '27/11/2026', 'DataTransmissao': '01/12/2026 17:12:00',
                                              'DataValidacao': '01/12/2026 23:07:00', 'MensagemValidacao': ''}))['situacao']
             == 'validado')
    conferir('API: formato novo sem datas (hash não achado) não vira envio',
             ag.envio_da_resposta(resposta_nova({'mensagem': 'Hash não encontrado'}, False)) is None)

    conferir('API: "hash não encontrado" não vira envio',
             ag.envio_da_resposta(json.dumps({'mensagem': 'Arquivo nao encontrado'})) is None)

    pasta_api = tempfile.mkdtemp()
    os.makedirs(os.path.join(pasta_api, 'enviados'))
    for nome, corpo in (('sngpc_2026-10-08.xml', b'<xml>07</xml>'), ('sngpc_2026-10-15.xml', b'<xml>13-14</xml>')):
        with open(os.path.join(pasta_api, 'enviados', nome), 'wb') as f:
            f.write(corpo)
    arquivados = ag.xml_arquivados(pasta_api)
    import hashlib
    hash_digifarma = hashlib.md5(b'<xml>07</xml>').hexdigest().upper()
    hash_15 = hashlib.md5(b'<xml>13-14</xml>').hexdigest().upper()
    formula, achado = ag.descobrir_formula_do_hash(hash_digifarma.lower(), arquivados)
    conferir('API: descobre a fórmula do hash pelo XML arquivado',
             formula == 'md5' and achado.endswith('sngpc_2026-10-08.xml'), (formula, achado))

    def consultar_tabela(conexao, sql, parametros=()):
        if 'RDB$RELATION_FIELDS' in sql:
            return [{'CAMPO': c} for c in ('EMAIL', 'SENHA', 'HASH_ULT_ENVIO', 'HASH_ULTIMO_INVENTARIO')]
        if sql == ag.CONSULTAS['ponteiros']:
            return [{'CNPJ': CNPJ}]
        return [{'EMAIL': EMAIL, 'SENHA': SENHA, 'HASH_ULT_ENVIO': hash_digifarma,
                 'HASH_ULTIMO_INVENTARIO': 'INV123'}]
    respostas_api = {hash_digifarma: resposta_real('07/10/2026 00:00:00', '07/10/2026 00:00:00',
                                                   '08/10/2026 17:00:07', '08/10/2026 23:00:02'),
                     hash_15: resposta_real('13/10/2026 00:00:00', '14/10/2026 00:00:00',
                                            '15/10/2026 07:21:00', '15/10/2026 09:42:00')}
    chamadas = []

    def chamar_auto(metodo, url, corpo=None, token=None, timeout=30):
        chamadas.append(url)
        if metodo == 'POST':
            return 200, json.dumps(TOKEN)
        for h, r in respostas_api.items():
            if url.endswith('/' + h):
                return 200, r
        return 404, ''
    guardado = ag.consultar
    ag.consultar = consultar_tabela
    try:
        if os.path.exists(ag.ARQUIVO_CACHE_API):
            os.remove(ag.ARQUIVO_CACHE_API)
        cfg_api = dict(ag.CONFIG_PADRAO, pasta_xml=pasta_api)
        agora_api = datetime.datetime(2026, 10, 16, 14, 0)
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api)
        publicado = ag.envios_da_api_em_cache()
        conferir('API: consulta sozinha o último envio e os arquivados pela fórmula',
                 [e['arquivo'] for e in publicado['envios']] == ['2026-10-08', '2026-10-15']
                 and all(e['situacao'] == 'validado' for e in publicado['envios'])
                 and publicado['formulaDoHash'] == 'MD5 do XML', publicado)
        conferir('API: publica o envio do hash do Digifarma, sem o hash',
                 publicado['envioDoDigifarma'] == {'de': '2026-10-07', 'ate': '2026-10-07',
                                                   'transmissao': '2026-10-08T17:00:07',
                                                   'situacao': 'validado'}
                 and hash_digifarma not in json.dumps(publicado), publicado['envioDoDigifarma'])
        conferir('API: o que sobe para o app não leva hash nem segredo',
                 not any(x in json.dumps(publicado) for x in (hash_digifarma, hash_15, SENHA, EMAIL, CNPJ, TOKEN)),
                 publicado)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto,
                               agora=agora_api + datetime.timedelta(minutes=30))
        conferir('API: menos de uma hora depois não chama de novo', not chamadas, chamadas)
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto,
                               agora=agora_api + datetime.timedelta(hours=2))
        conferir('API: envio já validado não é consultado de novo', not chamadas, chamadas)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, dict(cfg_api, consultar_api_sngpc=False), chamar=chamar_auto,
                               agora=agora_api + datetime.timedelta(hours=5))
        conferir('API: consultar_api_sngpc false desliga a consulta', not chamadas, chamadas)

        # hash que a API não acha espera um dia; API fora do ar para a rodada
        os.remove(ag.ARQUIVO_CACHE_API)
        respostas_api.pop(hash_15)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api + datetime.timedelta(hours=2))
        conferir('API: hash sem resposta válida espera 24 h para nova tentativa', not chamadas, chamadas)
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api + datetime.timedelta(hours=25))
        conferir('API: depois de 24 h tenta de novo', any(hash_15 in u for u in chamadas), chamadas)

        os.remove(ag.ARQUIVO_CACHE_API)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, agora=agora_api,
                               chamar=lambda m, u, c=None, token=None, timeout=30: (chamadas.append(u), (401, ''))[1])
        ag.atualizar_api_sngpc(None, cfg_api, agora=agora_api + datetime.timedelta(hours=2),
                               chamar=lambda m, u, c=None, token=None, timeout=30: (chamadas.append(u), (401, ''))[1])
        conferir('API: login recusado espera 6 h (não trava a conta)', len(chamadas) == 1, chamadas)

        os.remove(ag.ARQUIVO_CACHE_API)
        respostas_api[hash_15] = 'x'
        lentas = []

        def chamar_lenta(metodo, url, corpo=None, token=None, timeout=30):
            lentas.append(url)
            return (200, json.dumps(TOKEN)) if metodo == 'POST' else (None, 'timeout')
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_lenta, agora=agora_api)
        conferir('API: sem resposta na consulta para a rodada (não segura a sincronização)',
                 len(lentas) == 2, lentas)

        # 'desconhecida' não é repetida toda hora nem passa na frente de envio novo
        os.remove(ag.ARQUIVO_CACHE_API)
        respostas_api[hash_15] = resposta_nova({'dadosArquivo': dict(datas_ok)})
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api)
        conferir('API: formato que o leitor não decide fica "desconhecida"',
                 any(e['situacao'] == 'desconhecida' for e in ag.envios_da_api_em_cache()['envios']))
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api + datetime.timedelta(hours=2))
        conferir('API: "desconhecida" espera um dia, não é consultada de hora em hora',
                 not any(hash_15 in u for u in chamadas), chamadas)
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api + datetime.timedelta(hours=25))
        conferir('API: "desconhecida" é consultada de novo depois de um dia',
                 any(hash_15 in u for u in chamadas), chamadas)

        # aceite falso gravado pelo leitor anterior (data 01/01/0001) sai do
        # cache na troca de versão e é consultado de novo
        with open(ag.ARQUIVO_CACHE_API, encoding='utf-8') as f:
            velho = json.load(f)
        velho['_leitor'] = 2
        velho['_falhas'] = {}
        velho['envios'][hash_15] = {'de': '2026-10-13', 'transmissao': '2026-10-15T07:21:00',
                                    'validacao': '0001-01-01T00:00:00', 'situacao': 'validado'}
        with open(ag.ARQUIVO_CACHE_API, 'w', encoding='utf-8') as f:
            json.dump(velho, f)
        chamadas.clear()
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api + datetime.timedelta(hours=30))
        conferir('API: "validado" sem validação de verdade do leitor anterior é consultado de novo',
                 any(hash_15 in u for u in chamadas), chamadas)
        os.remove(ag.ARQUIVO_CACHE_API)
        respostas_api[hash_15] = resposta_real('13/10/2026 00:00:00', '14/10/2026 00:00:00',
                                               '15/10/2026 07:21:00', '15/10/2026 09:42:00')
        ag.atualizar_api_sngpc(None, cfg_api, chamar=chamar_auto, agora=agora_api)
    finally:
        ag.consultar = guardado

    envios_api = ag.envios_da_api_em_cache()['envios']
    foto_hora = datetime.datetime(2026, 10, 15, 7, 18, 40)
    conferir('Saldo: envio validado depois da foto conta o movimento desde o início dele',
             ag.foto_sem_envio_validado('2026-10-15', foto_hora, envios_api) == '2026-10-12',
             ag.foto_sem_envio_validado('2026-10-15', foto_hora, envios_api))
    conferir('Saldo: foto tirada depois da validação não muda a conta',
             ag.foto_sem_envio_validado('2026-10-15', datetime.datetime(2026, 10, 15, 10, 0), envios_api) is None
             and ag.foto_sem_envio_validado('2026-10-16', None, envios_api) is None)
    conferir('Saldo: sem a hora da foto, validação em dia seguinte à foto também conta',
             ag.foto_sem_envio_validado('2026-10-14', None, envios_api) == '2026-10-12')
    antigo = [{'de': '2026-09-01', 'ate': '2026-09-02', 'situacao': 'validado',
               'validacao': '2026-10-15T20:00:00'}]
    conferir('Saldo: período antigo revalidado depois da foto não mexe na conta',
             ag.foto_sem_envio_validado('2026-10-15', foto_hora, antigo) is None)

    # 04/11: o Digifarma troca o HASH_ULT_ENVIO a cada envio; o envio de
    # ontem, já validado, saía do cache e o aceite voltava a "Pendente"
    cache_antes, cred_antes = ag.ARQUIVO_CACHE_API, ag.credenciais_sngpc
    ag.ARQUIVO_CACHE_API = os.path.join(pasta_api, 'cache_troca.json')
    hash_ontem, hash_hoje = 'A' * 32, 'B' * 32
    hash_atual = [hash_ontem]
    ag.credenciais_sngpc = lambda conexao: (
        {'email': EMAIL, 'senha': SENHA, 'cnpj': CNPJ, 'hashes': [('HASH_ULT_ENVIO', hash_atual[0])]},
        ['HASH_ULT_ENVIO'])
    respostas_api.clear()
    respostas_api[hash_ontem] = resposta_real('20/10/2026 00:00:00', '20/10/2026 00:00:00',
                                              '21/10/2026 07:00:00', '21/10/2026 08:00:00')
    respostas_api[hash_hoje] = resposta_real('21/10/2026 00:00:00', '21/10/2026 00:00:00',
                                             '22/10/2026 07:00:00', '22/10/2026 08:00:00')
    sem_xml = dict(ag.CONFIG_PADRAO, pasta_xml=os.path.join(pasta_api, 'nao_existe'))
    try:
        ag.atualizar_api_sngpc(None, sem_xml, chamar=chamar_auto, agora=agora_api)
        hash_atual[0] = hash_hoje
        chamadas.clear()
        ag.atualizar_api_sngpc(None, sem_xml, chamar=chamar_auto,
                               agora=agora_api + datetime.timedelta(days=1))
        trocado = ag.envios_da_api_em_cache()['envios']
        conferir('API: envio validado continua publicado depois que o Digifarma troca o hash',
                 [(e['de'], e['situacao']) for e in trocado]
                 == [('2026-10-20', 'validado'), ('2026-10-21', 'validado')], trocado)
        conferir('API: o envio que saiu dos alvos não é consultado de novo',
                 not any(hash_ontem in u for u in chamadas), chamadas)
    finally:
        ag.ARQUIVO_CACHE_API, ag.credenciais_sngpc = cache_antes, cred_antes
    shutil.rmtree(pasta_api, ignore_errors=True)

    # conta do lote pelos XML: o caso do BQ37M006 (13/10)
    movs = [('2026-08-25', '2026-08-25', 'entrada', 'M', 18),
            ('2026-08-26', '2026-08-26', 'entrada', 'M', 18),
            ('2026-08-26', '2026-08-26', 'venda', 'M', 21),
            ('2026-10-07', '2026-10-07', 'venda', 'M', 14),
            ('2026-10-13', '2026-10-13', 'venda', 'M', 3),
            ('2026-10-13', '2026-10-13', 'venda', 'M', 3)]  # mesmo período em dois XML
    linhas_c, repetidos_c = ag.conta_do_lote(movs)
    conferir('conta do lote: soma em ordem, tira o período repetido e chega ao saldo',
             [l[4] for l in linhas_c] == [18, 15, 1, -2] and repetidos_c == 1, (linhas_c, repetidos_c))
    # o caso do 5O7408 (06/11): o envio de 30/10 não validou e o Digifarma
    # refez o período esticando o fim; cada reenvio leva o mesmo movimento
    movs_r = [('2026-08-20', '2026-08-21', 'entrada', 'M', 8),
              ('2026-09-03', '2026-09-03', 'venda', 'M', 2),
              ('2026-09-04', '2026-09-08', 'venda', 'M', 1),
              ('2026-10-19', '2026-10-19', 'entrada', 'M', 6),
              ('2026-10-23', '2026-10-25', 'venda', 'M', 3),
              ('2026-10-30', '2026-11-02', 'entrada', 'M', 6),
              ('2026-10-30', '2026-11-03', 'entrada', 'M', 6),
              ('2026-10-30', '2026-11-03', 'venda', 'M', 1),
              ('2026-10-30', '2026-11-04', 'entrada', 'M', 6),
              ('2026-10-30', '2026-11-04', 'venda', 'M', 1),
              ('2026-10-30', '2026-11-05', 'entrada', 'M', 6),
              ('2026-10-30', '2026-11-05', 'venda', 'M', 1),
              ('2026-10-30', '2026-11-05', 'entrada', 'M', 6),  # SNGPC.XML
              ('2026-10-30', '2026-11-05', 'venda', 'M', 1)]
    linhas_r, repetidos_r = ag.conta_do_lote(movs_r)
    conferir('conta do lote: reenvio que estica o fim substitui o menor, não soma de novo',
             [l[4] for l in linhas_r] == [8, 6, 5, 11, 8, 13] and linhas_r[-1][:2] == ('2026-10-30', '2026-11-05')
             and repetidos_r == 7, (linhas_r, repetidos_r))
    # o reenvio maior sem o lote (venda cancelada antes de refazer) também manda
    linhas_v, _ = ag.conta_do_lote([('2026-10-30', '2026-11-02', 'venda', 'M', 1)],
                                   [('2026-10-30', '2026-11-02'), ('2026-10-30', '2026-11-05')])
    conferir('conta do lote: período coberto por reenvio maior em que o lote não aparece sai',
             linhas_v == [], linhas_v)
    balde_c = io.StringIO()
    with contextlib.redirect_stdout(balde_c):
        ag.imprimir_conta_do_lote(movs)
    conferir('conta do lote: marca o período em que ficou negativo',
             '13/10/2026 a 13/10/2026' in balde_c.getvalue()
             and 'NEGATIVO aqui pelos XML lidos' in balde_c.getvalue()
             and balde_c.getvalue().count('NEGATIVO') == 1, balde_c.getvalue())

    # ficha do lote no Digifarma: as consultas do SNGPC com o lote no WHERE
    sqls_ficha = []
    def banco_ficha(conexao, sql, parametros=()):
        sqls_ficha.append((sql, parametros))
        if sql == ag.CONSULTAS['ponteiros']:
            return [{'ULT_SAIDA_VENDA_NOTA_ID': 500, 'ULT_ENTRADA_CAB_NOTA_ID': 90,
                     'SENHA': 'nao-pode-sair', 'EMAIL': 'x@y'}]
        if 'CAB_VENDAS' in sql:
            return [{'VENDA_NOTA_ID': 400, 'DATA': '2026-08-26', 'REGISTRO_MS': '1052500450038', 'QUANTIDADE': 21},
                    {'VENDA_NOTA_ID': 600, 'DATA': '2026-10-13', 'REGISTRO_MS': '1052500450038', 'QUANTIDADE': 2}]
        if 'CAB_NOTAS' in sql and "ENTRADA_SAIDA = 'E'" in sql:
            return [{'CAB_NOTA_ID': 80, 'NOTA_FISCAL': '123', 'DATA_RECEBIMENTO': '2026-08-25', 'REGISTRO_MS': '1052500450038', 'QUANTIDADE': 18},
                    {'CAB_NOTA_ID': 81, 'NOTA_FISCAL': '124', 'DATA_RECEBIMENTO': '2026-08-26', 'REGISTRO_MS': '1052500450038', 'QUANTIDADE': 18}]
        return []
    guardado = ag.consultar
    ag.consultar = banco_ficha
    try:
        ficha_t = ag.ficha_do_lote(None, ' bq37m006 ')
    finally:
        ag.consultar = guardado
    conferir('ficha do lote: lê do Digifarma com o lote no WHERE, em ordem, e marca o que passou do ponteiro',
             [(m['data'], m['tipo'], m['qtd'], m['transmitido']) for m in ficha_t] ==
             [('2026-08-25', 'entrada', 18, True), ('2026-08-26', 'entrada', 18, True),
              ('2026-08-26', 'venda', 21, True), ('2026-10-13', 'venda', 2, False)]
             and all(par[-1] == 'BQ37M006' for q, par in sqls_ficha if q != ag.CONSULTAS['ponteiros'])
             and all('UPPER(TRIM(' in q for q, par in sqls_ficha if q != ag.CONSULTAS['ponteiros']),
             ficha_t)
    balde_f = io.StringIO()
    with contextlib.redirect_stdout(balde_f):
        ag.imprimir_ficha_do_lote(ficha_t,
                                  [('2026-08-25', '2026-08-25', 'entrada', 'M', 18),
                                   ('2026-08-26', '2026-08-26', 'entrada', 'M', 18),
                                   ('2026-08-26', '2026-08-26', 'venda', 'M', 20)],
                                  [('2026-08-25', '2026-08-25'), ('2026-08-26', '2026-08-26')])
    saida_f = balde_f.getvalue()
    conferir('ficha do lote: aponta o período em que Digifarma e XML diferem, e o que não tem XML',
             '26/08/2026 a 26/08/2026' in saida_f and 'Digifarma 18/21  XML 18/20  <- DIFERENTE' in saida_f
             and '1 movimento(s) em dias sem XML' in saida_f and 'saldo pelo Digifarma: 13' in saida_f
             and 'nao-pode-sair' not in saida_f and 'x@y' not in saida_f, saida_f)

    # log do agente: o dia do envio, se ele rodou e se arquivou o XML
    pasta_log = tempfile.mkdtemp()
    log_t = os.path.join(pasta_log, 'agente.log')
    with open(log_t, 'w', encoding='utf-8') as f:
        f.write('[13/10/2026 23:55:00] Fila vazia.\n'
                '[14/10/2026 00:00:00] Fila vazia.\n'
                '[14/10/2026 00:05:00] Agente 441506 pronto. fulano@teste.invalid senha=segredo 00000000191\n'
                '[14/10/2026 01:05:00] Agente 441506 pronto. fulano@teste.invalid senha=segredo 00000000191\n'
                '[14/10/2026 01:10:00] CNPJ 44.744.950/0001-04 hash 92606BDDC24BDD28D3E264BAAA0B2455 M.S. 1052500450038\n'
                'Traceback (most recent call last):\n'
                '[16/10/2026 01:00:00] Fila vazia.\n')
    balde_log = io.StringIO()
    with contextlib.redirect_stdout(balde_log):
        ag.modo_log_agente({}, '14/10 15/10/2026 2026-10-16', caminho=log_t,
                           agora=datetime.datetime(2026, 10, 17, 10, 0))
    saida_log = balde_log.getvalue()
    conferir('log do agente: dia sem linha diz que o agente não rodou, e as horas paradas',
             '15/10/2026  NENHUMA linha' in saida_log and 'SEM NADA: 02h às 23h' in saida_log
             and '13/10/2026' not in saida_log, saida_log)
    conferir('log do agente: tira as "Fila vazia." e junta a mesma mensagem do dia',
             saida_log.count('Agente 441506 pronto') == 1 and '(+1 vez(es) no dia)' in saida_log
             and 'Traceback' in saida_log and '[14/10/2026 00:00:00]' not in saida_log, saida_log)
    conferir('log do agente: não deixa sair e-mail, senha, CPF, CNPJ nem hash',
             all(x not in saida_log for x in ('fulano@', 'segredo', '00000000191', '44.744.950',
                                              '92606BDDC24BDD28D3E264BAAA0B2455'))
             and '1052500450038' in saida_log, saida_log)
    conferir('log do agente: máscara pega senha entre aspas, token solto e hash colado em _',
             ag.mascarar_log('{"senha": "abc123"} token 12345 ?auth=XYZ sngpc_92606BDDC24BDD28D3E264BAAA0B2455.xml')
             == '{"senha": "[oculto]"} token [oculto] ?auth=[oculto] sngpc_[hash].xml')
    with open(log_t, 'w', encoding='utf-8') as f:
        f.write('[14/10/2026 08:00:00] XML de envio arquivado: sngpc_2026-10-14.xml\n')
        for i in range(300):
            f.write('[14/10/2026 09:%02d:00] Publicado: %d itens\n' % (i % 60, i))
        for causa in ('KeyError: a', 'KeyError: b'):
            f.write('[15/10/2026 09:00:00] Falha na sincronização:\nTraceback (most recent call last):\n'
                    '  File "x", line 1\n%s\n' % causa)
        f.write('[17/10/2026 10:01:00] Fila vazia.\n' + 'x' * 500 + '\n')
    balde_log = io.StringIO()
    with contextlib.redirect_stdout(balde_log):
        ag.modo_log_agente({}, '14/10 15/10 17/10', caminho=log_t,
                           agora=datetime.datetime(2026, 10, 17, 10, 5))
    saida_log = balde_log.getvalue()
    conferir('log do agente: o limite é por dia e a linha de arquivado não some',
             'sngpc_2026-10-14.xml' in saida_log and 'Publicado: 299 itens' in saida_log
             and 'Publicado: 0 itens' not in saida_log and 'ficaram de fora' in saida_log, saida_log)
    conferir('log do agente: dois tracebacks com causas diferentes saem inteiros',
             'KeyError: a' in saida_log and 'KeyError: b' in saida_log, saida_log)
    conferir('log do agente: a hora corrente, sem tempo de passagem, não conta como parada',
             'SEM NADA: 00h às 09h' in saida_log and len(saida_log) < 40000, saida_log[-300:])
    conferir('log do agente: sem data são os últimos 7 dias',
             len(ag.datas_do_alvo('', datetime.date(2026, 10, 17))) == 7
             and datetime.date(2026, 10, 11) in ag.datas_do_alvo('', datetime.date(2026, 10, 17)))
    conferir('log do agente: é relatório que o app pode pedir', 'log_agente' in ag.RELATORIOS)
    origem_log = os.path.join(pasta_log, 'digifarma')
    os.makedirs(origem_log)
    with open(os.path.join(origem_log, 'SNGPC.XML'), 'w') as f:
        f.write('<x/>')
    contados, guardado_reg = [], ag.registrar
    try:
        ag.registrar = contados.append
        ag.arquivar_de(origem_log, os.path.join(pasta_log, 'enviados'))
        ag.arquivar_de(origem_log, os.path.join(pasta_log, 'enviados'))
    finally:
        ag.registrar = guardado_reg
    conferir('XML novo arquivado fica no log, uma vez só',
             len([c for c in contados if 'XML de envio arquivado: sngpc_' in c]) == 1, contados)
    shutil.rmtree(pasta_log, ignore_errors=True)

    # hashes colados do Relatório Status de Transmissão do site
    H_OK, H_ERRO, H_FILA = 'B06314E6E830A47EF0D8AB26252DB38C', '92606BDDC24BDD28D3E264BAAA0B2455', 'F191FB8D9B9B4415F7AE3891348B1D48'
    colado = ('RELATÓRIO STATUS DE TRANSMISSÃO Empresa: X CNPJ: 44.744.950/0001-04\n'
              'Hash Identificação ' + H_FILA.lower() + ' 13/10/2026 14/10/2026 NÃO NÃO\n'
              + H_ERRO + ' 13/10/2026 SIM NÃO MEDICAMENTO - SAÍDA POR VENDA: A quantidade vendida\n'
              + H_OK + ' 10/10/2026 SIM SIM ' + H_OK + ' repetido 0123456789ABCDEF0123456789ABCDEF0 (33)')
    if os.path.exists(ag.ARQUIVO_CACHE_API):
        os.remove(ag.ARQUIVO_CACHE_API)
    recebidos = ag.receber_hashes_do_site(colado)
    conferir('site: tira do relatório colado só os hashes de 32, sem repetir e sem o CNPJ',
             recebidos == [H_FILA, H_ERRO, H_OK]
             and ag.ler_cache_api().get('_informados') == recebidos
             and ag.ler_cache_api().get('_em') == '', recebidos)
    respostas_site = {
        H_OK: resposta_real('10/10/2026 14:55:00', '12/10/2026 14:55:00', '13/10/2026 14:55:00', '13/10/2026 21:42:00'),
        H_ERRO: resposta_real('13/10/2026 16:26:00', '13/10/2026 16:26:00', '14/10/2026 16:26:00',
                              '14/10/2026 21:22:00', 'A quantidade vendida (1) do lote BQ37M006 é maior'),
        H_FILA: resposta_real('13/10/2026 16:46:00', '14/10/2026 16:46:00', '15/10/2026 16:46:00', ''),
    }
    def chamar_site(metodo, url, corpo=None, token=None, timeout=30):
        if metodo == 'POST':
            return 200, json.dumps(TOKEN)
        for h, r in respostas_site.items():
            if url.endswith('/' + h):
                return 200, r
        return 404, ''
    def tabela_site(conexao, sql, parametros=()):
        if 'RDB$RELATION_FIELDS' in sql:
            return [{'CAMPO': c} for c in ('EMAIL', 'SENHA', 'HASH_ULT_ENVIO')]
        if sql == ag.CONSULTAS['ponteiros']:
            return [{'CNPJ': CNPJ}]
        return [{'EMAIL': EMAIL, 'SENHA': SENHA, 'HASH_ULT_ENVIO': 'A' * 32}]
    guardado = ag.consultar
    ag.consultar = tabela_site
    try:
        ag.atualizar_api_sngpc(None, dict(ag.CONFIG_PADRAO, pasta_xml=pasta),
                               chamar=chamar_site, agora=datetime.datetime(2026, 10, 17, 20, 0))
    finally:
        ag.consultar = guardado
    publicado = ag.envios_da_api_em_cache()
    por_transmissao = {e['transmissao'][:10]: e['situacao'] for e in publicado['envios']}
    conferir('site: cada hash colado é consultado na API e publicado sem o hash',
             por_transmissao == {'2026-10-13': 'validado', '2026-10-14': 'com_erro', '2026-10-15': 'processando'}
             and not any(h in json.dumps(publicado) for h in (H_OK, H_ERRO, H_FILA)), publicado)
    resumo = ag.resumo_dos_hashes(recebidos)
    conferir('site: o recado conta validados, recusados e na fila, sem mostrar hash',
             '1 validado(s) sem erro' in resumo and '1 RECUSADO(S) com erro' in resumo
             and '1 ainda sem validação' in resumo and H_OK not in resumo, resumo)
    conferir('site: texto sem hash não vira consulta', ag.receber_hashes_do_site('CNPJ 44744950000104') == [])
    # 23/12: com mais de 30 envios a resposta dos antigos parava de subir
    muitos = {'%032X' % i: {'de': '2026-10-13', 'ate': '2026-10-13', 'situacao': 'validado',
                            'transmissao': '2026-10-14T%02d:%02d:00' % (i // 60, i % 60)} for i in range(50)}
    conferir('Aceites: a API publica tantos envios quantos a tela mostra',
             len(ag.envios_da_api_em_cache({'envios': muitos})['envios']) == 50)
    resumo = ag.resumo_dos_hashes(['A' * 32, 'B' * 32, 'C' * 32],
                                  {'envios': {'A' * 32: {'situacao': 'validado'}}, '_falhas': {'B' * 32: 'x'}})
    conferir('site: hash ainda não consultado é "na fila", não "sem resposta"',
             '1 na fila' in resumo and '1 sem resposta da API' in resumo and '1 validado' in resumo, resumo)
    # a sincronização de hora em hora não pode pular a consulta por segundos
    cache_h = ag.ler_cache_api()
    cache_h['_em'] = '2026-10-17T13:05:01'
    ag.gravar_cache_api(cache_h)
    chamadas_h = []
    def chamar_conta(metodo, url, corpo=None, token=None, timeout=30):
        chamadas_h.append(metodo)
        return chamar_site(metodo, url, corpo, token, timeout)
    ag.consultar = tabela_site
    try:
        ag.atualizar_api_sngpc(None, dict(ag.CONFIG_PADRAO, pasta_xml=pasta),
                               chamar=chamar_conta, agora=datetime.datetime(2026, 10, 17, 14, 5, 0))
    finally:
        ag.consultar = guardado
    conferir('API: a volta da hora seguinte consulta, mesmo chegando segundos antes dos 60 min',
             'GET' in chamadas_h, chamadas_h)

    swagger = json.dumps({'paths': {
        '/v1/Authentication/GetToken': {'post': {}},
        '/v1/FileXml/ConsultaDadosArquivoXml/{email}/{cnpj}/{hash}': {'get': {}},
        '/v1/FileXml/ListarArquivos/{cnpj}': {'get': {}, 'parameters': []}}})
    balde_sw = io.StringIO()
    pedidos_sw = []
    with contextlib.redirect_stdout(balde_sw):
        rotas = ag.listar_rotas_da_api(ag.API_SNGPC_PADRAO, chamar=lambda m, u, c=None, token=None, timeout=30:
                                       (pedidos_sw.append((m, u, c, token)), (200, swagger))[1])
    conferir('API: lista os endereços da documentação pública, sem login',
             ('GET', '/v1/FileXml/ListarArquivos/{cnpj}') in rotas and len(rotas) == 3
             and 'ListarArquivos' in balde_sw.getvalue()
             and all(c is None and t is None for _, _, c, t in pedidos_sw), balde_sw.getvalue())
    balde_sw = io.StringIO()
    with contextlib.redirect_stdout(balde_sw):
        ag.listar_rotas_da_api(ag.API_SNGPC_PADRAO, chamar=lambda *a, **k: (403, '<html>'))
    conferir('API: documentação bloqueada é dita, sem quebrar',
             'não respondeu (último HTTP 403)' in balde_sw.getvalue(), balde_sw.getvalue())

    # procura de hash nas outras tabelas: só contagens, nunca o valor
    pedidos_hash = []
    def banco_com_hashes(conexao, sql, parametros=()):
        pedidos_hash.append((sql, parametros))
        if 'RDB$RELATION_FIELDS' in sql:
            return [{'TABELA': 'SNGPC', 'CAMPO': 'HASH_ULT_ENVIO'},
                    {'TABELA': 'LOG_ENVIO_SNGPC', 'CAMPO': 'HASH'},
                    {'TABELA': 'NOTAS', 'CAMPO': 'HASH_XML'},
                    {'TABELA': 'X; DROP', 'CAMPO': 'HASH'}]
        if 'COUNT(DISTINCT' in sql and '"NOTAS"' in sql:
            raise RuntimeError('blob')
        if 'COUNT(DISTINCT' in sql:
            return [{'LINHAS': 9, 'PREENCHIDAS': 9, 'DISTINTOS': 9 if 'LOG_' in sql else 1}]
        if 'WHERE TRIM' in sql:
            return [{'N': 1}]
        raise AssertionError(sql)
    guardado = ag.consultar
    ag.consultar = banco_com_hashes
    balde_h = io.StringIO()
    try:
        with contextlib.redirect_stdout(balde_h):
            achados = ag.procurar_hashes_no_banco(None, HASH)
    finally:
        ag.consultar = guardado
    saida_h = balde_h.getvalue()
    conferir('hash no banco: acha a tabela com histórico e diz se tem o hash conhecido',
             ('LOG_ENVIO_SNGPC', 'HASH', 9, 9, 9, True) in achados
             and 'colunas com HASH nas tabelas do Digifarma: 3' in saida_h
             and 'pode ser o histórico dos envios' in saida_h
             and 'NOTAS.HASH_XML: não deu para contar' in saida_h, saida_h)
    conferir('hash no banco: nome fora do padrão não entra no SQL e o valor não sai',
             not any('DROP' in q for q, _ in pedidos_hash) and HASH not in saida_h
             and all(HASH not in q for q, _ in pedidos_hash), saida_h)
    saida, _ = rodar_api([(200, json.dumps(TOKEN)), (200, resposta_ok), (200, resposta_ok)])
    conferir('API: o relatório Login SNGPC procura hash nas outras tabelas, sem segredo',
             'colunas com HASH nas tabelas do Digifarma' in saida and sem_segredo(saida), saida)

    # ------------------------------------------------------------
    # XML dos outros computadores: só leitura, senha nunca na saída
    # ------------------------------------------------------------
    pasta_rede = tempfile.mkdtemp()
    origem_pc = os.path.join(pasta_rede, 'caixa_compartilhado')
    os.makedirs(origem_pc)
    xml_pc = os.path.join(origem_pc, 'SNGPC.XML')
    with open(xml_pc, 'w', encoding='utf-8') as f:
        f.write('<mensagemSNGPC/>')
    hora_pc = datetime.datetime(2026, 10, 15, 8, 1).timestamp()
    os.utime(xml_pc, (hora_pc, hora_pc))
    enviados_srv = os.path.join(pasta_rede, 'enviados')
    arquivado = ag.arquivar_de(origem_pc, enviados_srv, '_CAIXA')
    conferir('XML do caixa cai no enviados do servidor com a data do envio e o nome do computador',
             os.path.basename(arquivado) == 'sngpc_2026-10-15_CAIXA.xml'
             and abs(os.path.getmtime(arquivado) - hora_pc) < 2, arquivado)
    conferir('pasta sem XML de envio não arquiva nada',
             ag.arquivar_de(enviados_srv, os.path.join(pasta_rede, 'x')) is False)

    SENHA_REDE = 'Kq7m2-X9fp3-Hh4tw-Pz8ra'
    chamadas_net = []
    class SaidaNet:
        def __init__(self, codigo, texto_):
            self.returncode, self.stdout, self.stderr = codigo, texto_, ''
    def net_que(conecta):
        def rodar(argumentos, **_k):
            chamadas_net.append(argumentos)
            if SENHA_REDE in argumentos:
                return SaidaNet(0 if conecta else 86, 'Erro de sistema 86. senha ' + SENHA_REDE)
            return SaidaNet(0, '')
        return rodar
    guardado_arquivar = ag.arquivar_de
    ag.arquivar_de = lambda pasta, destino, sufixo='': (chamadas_net.append(['ARQUIVAR', pasta, sufixo])
                                                         or os.path.join(destino, 'sngpc_2026-10-15%s.xml' % sufixo))
    try:
        trazido = ag.xml_de_um_computador('CAIXA', SENHA_REDE, enviados_srv, net_que(True))
        conferir('rede: desconecta, conecta sem gravar credencial, arquiva e desconecta',
                 [c[:2] for c in chamadas_net] == [['net', 'use'], ['net', 'use'], ['ARQUIVAR', '\\\\CAIXA\\SNGPC_XML$'], ['net', 'use']]
                 and chamadas_net[1][-2:] == ['/user:CAIXA\\leitor_sngpc', '/persistent:no']
                 and chamadas_net[3][-2:] == ['/delete', '/y']
                 and trazido.endswith('_CAIXA.xml'), chamadas_net)
        chamadas_net.clear()
        try:
            ag.xml_de_um_computador('CAIXA', SENHA_REDE, enviados_srv, net_que(False))
            erro_net = ''
        except RuntimeError as e:
            erro_net = str(e)
        conferir('rede: senha errada vira erro sem a senha e sem tentar ler',
                 'não conectei em CAIXA' in erro_net and SENHA_REDE not in erro_net
                 and not any(c[0] == 'ARQUIVAR' for c in chamadas_net), erro_net)
        try:
            ag.xml_de_um_computador('CAIXA & del', SENHA_REDE, enviados_srv, net_que(True))
            invalido = False
        except RuntimeError:
            invalido = True
        conferir('rede: nome de computador estranho não vira comando', invalido)

        import subprocess as _sp
        import traceback as _tb
        def net_lento(argumentos, **_k):
            raise _sp.TimeoutExpired(['net'] + list(argumentos), 20)
        try:
            ag.rodar_net(['use', '\\\\CAIXA\\SNGPC_XML$', SENHA_REDE], [SENHA_REDE], net_lento)
            rastro = ''
        except RuntimeError:
            rastro = _tb.format_exc()
        conferir('rede: computador que não responde não põe a senha no traceback do log',
                 'não respondeu' in rastro and SENHA_REDE not in rastro, rastro)
        guardado_cfg0 = ag.ARQUIVO_CONFIG
        ag.ARQUIVO_CONFIG = os.path.join(pasta_rede, 'cfg_lento.json')
        try:
            def testar_lento(pc, senha, destino):
                ag.rodar_net(['use', 'x', senha], [senha], net_lento)
            try:
                ag.guardar_pasta_rede({'pasta_xml': pasta_rede}, 'CAIXA', SENHA_REDE, testar=testar_lento)
                rastro = ''
            except RuntimeError:
                rastro = _tb.format_exc()
        finally:
            ag.ARQUIVO_CONFIG = guardado_cfg0
        conferir('cadastro: falha no meio não encadeia a exceção com a senha',
                 rastro and SENHA_REDE not in rastro, rastro)
        conferir('rede: IP não serve de nome (conta local precisa do nome do computador)',
                 not ag.NOME_DE_COMPUTADOR.match('192.168.100.20'))

        situacoes = []
        guardado_net = ag.rodar_net
        def net_por_pc(argumentos, segredos=(), rodar=None):
            if 'FARMA' in argumentos[1] and len(argumentos) > 3 and argumentos[2] != '/delete':
                return 2, 'O nome da rede não foi encontrado. ' + ' '.join(segredos)
            return 0, ''
        ag.rodar_net = net_por_pc
        try:
            trazidos, situacoes = ag.copiar_xml_da_rede({
                'pasta_xml': pasta_rede,
                'pastas_xml_rede': [{'computador': 'caixa', 'senha': SENHA_REDE},
                                    {'computador': 'FARMA', 'senha': 'Outra-Senha-123'}]})
        finally:
            ag.rodar_net = guardado_net
        conferir('rede: um computador desligado não impede o outro, e nada de senha na situação',
                 len(trazidos) == 1 and [l['computador'] for l in situacoes] == ['CAIXA', 'FARMA']
                 and situacoes[0]['ok'] and not situacoes[1]['ok']
                 and SENHA_REDE not in json.dumps(situacoes) and 'Outra-Senha' not in json.dumps(situacoes),
                 situacoes)
    finally:
        ag.arquivar_de = guardado_arquivar

    guardado_cfg = ag.ARQUIVO_CONFIG
    ag.ARQUIVO_CONFIG = os.path.join(pasta_rede, 'agente_config.json')
    try:
        with open(ag.ARQUIVO_CONFIG, 'w', encoding='utf-8') as f:
            json.dump({'pasta_xml': pasta_rede, 'outra': 1}, f)
        cfg = {'pasta_xml': pasta_rede}
        def nao_le(pc, senha, destino):
            raise RuntimeError('não conectei em %s (senha %s)' % (pc, senha))
        try:
            ag.guardar_pasta_rede(cfg, 'caixa', SENHA_REDE, testar=nao_le)
            recusado = ''
        except RuntimeError as e:
            recusado = str(e)
        gravado = json.load(open(ag.ARQUIVO_CONFIG, encoding='utf-8'))
        conferir('cadastro: só grava depois de conseguir ler, e o erro não mostra a senha',
                 recusado and SENHA_REDE not in recusado and 'pastas_xml_rede' not in gravado, recusado)
        recado = ag.guardar_pasta_rede(cfg, 'caixa', SENHA_REDE,
                                       testar=lambda pc, senha, destino: os.path.join(destino, 'sngpc_2026-10-15_CAIXA.xml'))
        gravado = json.load(open(ag.ARQUIVO_CONFIG, encoding='utf-8'))
        conferir('cadastro: grava o computador no config sem apagar o resto, e o recado não tem a senha',
                 gravado.get('pastas_xml_rede') == [{'computador': 'CAIXA', 'senha': SENHA_REDE}]
                 and gravado.get('outra') == 1 and SENHA_REDE not in recado
                 and 'sngpc_2026-10-15_CAIXA.xml' in recado, (gravado, recado))
        ag.guardar_pasta_rede(cfg, 'CAIXA', '')
        gravado = json.load(open(ag.ARQUIVO_CONFIG, encoding='utf-8'))
        conferir('cadastro: senha em branco tira o computador da lista',
                 gravado.get('pastas_xml_rede') == [] and cfg['pastas_xml_rede'] == [], gravado)
    finally:
        ag.ARQUIVO_CONFIG = guardado_cfg
        shutil.rmtree(pasta_rede, ignore_errors=True)

    saida, pedidos = rodar_api([], senha='')
    conferir('API: sem senha guardada não chama nada', not pedidos and 'nada a testar' in saida, saida)

    # --- aba Controlados: o cadastro inteiro, nao so quem diverge ---
    controlados = dados.get('controlados') or []
    codigos = [c['codigo'] for c in controlados]
    conferir('lista os controlados do cadastro, com saldo',
             len(controlados) == 3, codigos)
    somalium = next((c for c in controlados if c['codigo'] == '104'), {})
    conferir('cadastro inativo entra na lista, marcado como inativo',
             somalium.get('inativo') is True and psico_ativo(controlados), somalium)
    conferir('produto sem marca nenhuma fica de fora',
             '103' not in codigos, codigos)
    psico = next((c for c in controlados if c['codigo'] == '101'), {})
    conferir('separa psicotropico de antimicrobiano',
             psico.get('psicotropico') is True and psico.get('antimicrobiano') is False, psico)
    conferir('traz os dois saldos que o Digifarma guarda',
             psico.get('saldo') == 10 and psico.get('saldoProduto') == 12, psico)
    conferir('o M.S. vai so com digitos, como no resto do app',
             psico.get('ms') == '1003301220019', psico)

    # --- 20/10: lote com número diferente e resto na tabela de lotes ---
    amox = {'ms': '1235202730086', 'lote': 'DFG3073A', 'codigo': '68752',
            'saldoDigifarma': 3.0, 'saldoSngpc': 0.0, 'diferenca': 3.0,
            'motivo': 'anvisa_zerada_lote'}
    amox_la = {'ms': '1235202730086', 'lote': 'DFG6142A', 'codigo': '',
               'saldoDigifarma': 0.0, 'saldoSngpc': 3.0, 'diferenca': -3.0,
               'motivo': 'so_na_anvisa'}
    outro = {'ms': '1235202730086', 'lote': 'X1', 'codigo': '68752',
             'saldoDigifarma': 2.0, 'saldoSngpc': 0.0, 'diferenca': 2.0,
             'motivo': 'anvisa_zerada_lote'}
    conferir('lote trocado: mesmo M.S. e mesma quantidade viram par',
             ag.parear_lote_trocado([amox, amox_la, outro]) == 1
             and amox['motivo'] == amox_la['motivo'] == 'lote_trocado'
             and amox['loteParceiro'] == 'DFG6142A' and amox_la['loteParceiro'] == 'DFG3073A'
             and outro['motivo'] == 'anvisa_zerada_lote', [amox, amox_la, outro])
    pendente = dict(amox, motivo='anvisa_zerada_lote', movimentoDesdeEnvio=-1)
    pendente.pop('loteParceiro', None)
    la = dict(amox_la, motivo='so_na_anvisa')
    la.pop('loteParceiro', None)
    conferir('lote trocado: com movimento pendente não pareia',
             ag.parear_lote_trocado([pendente, la]) == 0 and la['motivo'] == 'so_na_anvisa')
    dois = [dict(amox, motivo='anvisa_zerada_lote', lote='A'), dict(amox, motivo='anvisa_zerada_lote', lote='B'),
            dict(amox_la, motivo='so_na_anvisa')]
    conferir('lote trocado: dois candidatos iguais não viram par por sorteio',
             ag.parear_lote_trocado(dois) == 0, dois)

    quetros = {'ms': '1057304040109', 'lote': '2515965', 'codigo': '67751',
               'saldoDigifarma': 1.0, 'saldoSngpc': 0.0, 'diferenca': 1.0,
               'motivo': 'anvisa_zerada_produto'}
    escit = {'ms': '1052500450038', 'lote': 'BQ37M006', 'codigo': '27481',
             'saldoDigifarma': 1.0, 'saldoSngpc': 0.0, 'diferenca': 1.0,
             'motivo': 'anvisa_zerada_produto'}
    na_anvisa = {'ms': '1', 'lote': 'L', 'codigo': '5', 'saldoDigifarma': 2.0,
                 'saldoSngpc': 1.0, 'diferenca': 1.0, 'motivo': 'quantidade'}
    controlados_teste = [{'codigo': '67751', 'saldoProduto': 0.0},
                         {'codigo': '27481', 'saldoProduto': 1.0},
                         {'codigo': '5', 'saldoProduto': 0.0}]
    conferir('resto no lote: produto zerado no balcão e na ANVISA',
             ag.marcar_resto_no_lote([quetros, escit, na_anvisa], controlados_teste) == 1
             and quetros['motivo'] == 'resto_no_lote'
             and escit['motivo'] == 'anvisa_zerada_produto'
             and na_anvisa['motivo'] == 'quantidade', [quetros, escit, na_anvisa])
    sem_lista = dict(quetros, motivo='anvisa_zerada_produto')
    conferir('resto no lote: sem a lista de controlados não classifica',
             ag.marcar_resto_no_lote([sem_lista], None) == 0
             and sem_lista['motivo'] == 'anvisa_zerada_produto')

    # --- 20/10: a venda vai para a ANVISA com o M.S. da linha de lote ---
    # a suíte troca ag.consultar por um banco falso: aqui só as colunas importam
    guardada = ag.colunas_da_tabela

    def ColunasFalsas(colunas):
        ag.colunas_da_tabela = lambda _conexao, _tabela: list(colunas)
        return None
    originais = {n: ag.CONSULTAS[n] for n in ('saidas_pendentes', 'saidas_periodo')}
    try:
        conferir('M.S. da venda: com a coluna na linha de lote, usa a da linha',
                 ag.usar_ms_do_lote_da_venda(ColunasFalsas(['VENDA_NOTA_ID', 'REGISTRO_MS', 'NUM_LOTE']))
                 and all('NULLIF(TRIM(IVL.REGISTRO_MS)' in ag.CONSULTAS[n] for n in originais)
                 and all('WHERE C.VENDA_NOTA_ID > ?' in ag.CONSULTAS['saidas_pendentes'] for _ in [0]),
                 ag.CONSULTAS['saidas_pendentes'][:300])
        conferir('M.S. da venda: sem a coluna, volta ao M.S. do produto',
                 not ag.usar_ms_do_lote_da_venda(ColunasFalsas(['VENDA_NOTA_ID', 'NUM_LOTE']))
                 and all(ag.CONSULTAS[n] == originais[n] for n in originais))
        ag.usar_ms_do_lote_da_venda(ColunasFalsas(['REGISTRO_MS']))
        ag.usar_ms_do_lote_da_venda(ColunasFalsas(['REGISTRO_MS']))
        conferir('M.S. da venda: trocar duas vezes não duplica',
                 ag.CONSULTAS['saidas_pendentes'].count('ms da venda') == 1)
    finally:
        ag.CONSULTAS.update(originais)
        ag.colunas_da_tabela = guardada

    # --- 23/10: a fórmula do hash sai dos hashes colados e do sngpc.zip ---
    import hashlib
    pasta_zip = tempfile.mkdtemp()
    enviados_zip = os.path.join(pasta_zip, 'enviados')
    os.makedirs(enviados_zip)
    for nome, corpo in (('sngpc_2026-10-19.xml', b'<xml>17-18</xml>'), ('sngpc_2026-10-19.zip', b'PK zip 19'),
                        ('sngpc_2026-10-22.xml', b'<xml>21</xml>'), ('sngpc_2026-10-22.zip', b'PK zip 22')):
        with open(os.path.join(enviados_zip, nome), 'wb') as f:
            f.write(corpo)
    arquivados_zip = ag.xml_arquivados(pasta_zip)
    conferir('hash: o zip arquivado entra na lista junto com o XML',
             [os.path.basename(c) for _, c in arquivados_zip]
             == ['sngpc_2026-10-19.xml', 'sngpc_2026-10-19.zip', 'sngpc_2026-10-22.xml', 'sngpc_2026-10-22.zip']
             and arquivados_zip[1][0] == '2026-10-19', arquivados_zip)
    colado_zip = hashlib.md5(b'PK zip 19').hexdigest().upper()
    formula, achado = ag.descobrir_formula_do_hash(['', 'HASHVELHODE0810', colado_zip], arquivados_zip)
    conferir('hash: o hash colado do site acha a fórmula no sngpc.zip',
             formula == 'zip_md5' and achado.endswith('sngpc_2026-10-19.zip'), (formula, achado))
    colado_xml = hashlib.md5(b'<xml>17-18</xml>').hexdigest().upper()
    formula, achado = ag.descobrir_formula_do_hash([colado_xml], arquivados_zip)
    conferir('hash: o hash colado do site acha a fórmula no XML',
             formula == 'md5' and achado.endswith('sngpc_2026-10-19.xml'), (formula, achado))
    conferir('hash: sem hash conhecido não chuta fórmula',
             ag.descobrir_formula_do_hash([], arquivados_zip) == (None, None)
             and ag.descobrir_formula_do_hash(['NAOBATE'], arquivados_zip) == (None, None))

    origem_zip = tempfile.mkdtemp()
    with open(os.path.join(origem_zip, 'SNGPC.XML'), 'wb') as f:
        f.write(b'<xml>novo</xml>')
    with open(os.path.join(origem_zip, 'sngpc.zip'), 'wb') as f:
        f.write(b'PK novo')
    destino_zip = os.path.join(origem_zip, 'enviados')
    ag.arquivar_de(origem_zip, destino_zip)
    guardados_zip = sorted(n for n in os.listdir(destino_zip) if n.endswith('.zip'))
    conferir('hash: o sngpc.zip do envio fica guardado ao lado do XML',
             len(guardados_zip) == 1 and open(os.path.join(destino_zip, guardados_zip[0]), 'rb').read() == b'PK novo',
             guardados_zip)
    shutil.rmtree(pasta_zip, ignore_errors=True)
    shutil.rmtree(origem_zip, ignore_errors=True)

    # --- 22/10: vendas recentes só de hoje e de ontem ---
    guardadas_v = (ag.consultar, ag.campos_por_tabela, ag.descobrir_quem,
                   ag.chaves_estrangeiras, ag.laboratorios_por_medicamento)
    cortes = []
    try:
        ag.campos_por_tabela = lambda _c: {}
        ag.descobrir_quem = lambda *_a: (None, None, None, None)
        ag.chaves_estrangeiras = lambda _c: {}
        ag.laboratorios_por_medicamento = lambda _c: ({}, {})
        ag.consultar = lambda _c, _sql, parametros=(): cortes.append(parametros) or []
        ag.vendas_recentes(None)
    finally:
        (ag.consultar, ag.campos_por_tabela, ag.descobrir_quem,
         ag.chaves_estrangeiras, ag.laboratorios_por_medicamento) = guardadas_v
    ontem = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    conferir('vendas recentes: só de ontem para cá', cortes == [(ontem,)], cortes)

    # --- 21/10: a fila da conta começa no ponteiro da hora da foto ---
    if os.path.exists(ag.ARQUIVO_PONTEIROS):
        os.remove(ag.ARQUIVO_PONTEIROS)
    t = datetime.datetime
    ag.guardar_ponteiros(48600, 900, t(2026, 10, 21, 7, 0))
    conferir('histórico: ponteiro igual não grava de novo',
             not ag.guardar_ponteiros(48600, 900, t(2026, 10, 21, 8, 0)))
    ag.guardar_ponteiros(48720, 900, t(2026, 10, 21, 9, 0))
    na_foto = ag.ponteiros_na_hora(t(2026, 10, 21, 8, 30))
    conferir('histórico: o ponteiro da hora da foto é o último antes dela',
             na_foto and na_foto['venda'] == 48600, na_foto)
    conferir('histórico: foto anterior a todo registro não chuta',
             ag.ponteiros_na_hora(t(2026, 10, 20, 8, 0)) is None
             and ag.ponteiros_na_hora(None) is None)

    guardado_consultar = ag.consultar
    pedidos = []

    def banco_da_foto(_conexao, sql, parametros=()):
        pedidos.append(parametros)
        if 'VENDA_NOTA_ID > ?' in sql:
            return [{'VENDA_NOTA_ID': 48702, 'PRODUTO': 'OLANZAPINA', 'REGISTRO_MS': '1.1213.0443.003-4',
                     'NUM_LOTE': '2508169', 'QUANTIDADE': 2}]
        return []
    ag.consultar = banco_da_foto
    try:
        atuais = {'vendas': [], 'entradas': [], 'perdas': [{'ms': '1', 'lote': 'P', 'quantidade': 1}],
                  'transferencias': []}
        da_foto = ag.fila_desde_a_foto(None, na_foto, 48720, 900, atuais)
        movimento, _ = ag.movimento_por_lote(da_foto)
        conferir('venda transmitida depois da foto volta para a conta, no M.S. da linha',
                 movimento.get(('1121304430034', '2508169')) == -2.0
                 and movimento.get(('1', 'P')) == -1.0
                 and (48600,) in pedidos, (movimento, pedidos))
        conferir('ponteiro parado desde a foto: nada muda',
                 ag.fila_desde_a_foto(None, {'venda': 48720, 'entrada': 900}, 48720, 900, atuais) is None)
        conferir('sem registro da hora da foto: nada muda',
                 ag.fila_desde_a_foto(None, None, 48720, 900, atuais) is None)
    finally:
        ag.consultar = guardado_consultar

    # --- inventário com PRODUTO_ID em branco: casa pelo M.S. (29/10) ---
    guardado_consultar = ag.consultar
    inv_sem_id = [
        # mesmo M.S. do cadastro
        {'PRODUTO_ID': None, 'REGISTRO_MS': '1.0573.0551.017-6', 'NUM_LOTE': 'A',
         'SALDO_LOTE': 7, 'DATA_INVENTARIO': '2026-10-29'},
        # outra apresentação do mesmo remédio: casa pelos 9 primeiros dígitos
        {'PRODUTO_ID': '', 'REGISTRO_MS': '1057305510999', 'NUM_LOTE': 'B',
         'SALDO_LOTE': 1, 'DATA_INVENTARIO': '2026-10-29'},
        {'PRODUTO_ID': None, 'REGISTRO_MS': '1023506630034', 'NUM_LOTE': 'C',
         'SALDO_LOTE': 10, 'DATA_INVENTARIO': '2026-10-29'},
        {'PRODUTO_ID': None, 'REGISTRO_MS': '1999999990001', 'NUM_LOTE': 'D',
         'SALDO_LOTE': 2, 'DATA_INVENTARIO': '2026-10-29'},
    ] + [{'PRODUTO_ID': None, 'REGISTRO_MS': '1888888880001', 'NUM_LOTE': 'L%d' % i,
          'SALDO_LOTE': 1, 'DATA_INVENTARIO': '2026-10-29'} for i in range(50)]
    cadastro = [
        {'PRODUTO_ID': 10, 'PRODUTO': 'CLONAZEPAM', 'REGISTRO_MS': '1057305510176',
         'PSICOTROPICO': 'S', 'ANTIMICROBIANO': 'N'},
        {'PRODUTO_ID': 20, 'PRODUTO': 'DIPIRONA', 'REGISTRO_MS': '1023506630034',
         'PSICOTROPICO': 'N', 'ANTIMICROBIANO': 'N'},
    ]
    ag.consultar = lambda _c, sql, _p=(): (
        inv_sem_id if sql == ag.CONSULTAS['inventario_sngpc'] else cadastro)
    try:
        grupos = ag.classificar_inventario_anvisa(None)
        conferir('inventário sem PRODUTO_ID: controlado casa pelo M.S., inteiro ou 9 dígitos',
                 [p for p, _ in grupos['entram']] == ['10', '10'], grupos['entram'])
        conferir('inventário sem PRODUTO_ID: não controlado do cadastro fica de fora',
                 [p for p, _ in grupos['fora']] == ['20'], grupos['fora'])
        conferir('inventário sem PRODUTO_ID: M.S. desconhecido segue sem cadastro',
                 len(grupos['semCadastro']) == 51, len(grupos['semCadastro']))
        saldo, _, _, descartados = ag.ler_inventario_anvisa(None)
        conferir('comparação: o não controlado sai também quando casa pelo M.S.',
                 descartados == 1 and ('1023506630034', 'C') not in saldo, saldo)
        ag.conectar_firebird, guardado_conectar = (lambda _cfg: None), ag.conectar_firebird
        ag.fechar, guardado_fechar = (lambda _c: None), ag.fechar
        try:
            saida = ag.texto_do_modo(ag.modo_inventario, {})
        finally:
            ag.conectar_firebird, ag.fechar = guardado_conectar, guardado_fechar
        conferir('relatório do inventário lista todas as linhas, sem "e mais"',
                 'e mais' not in saida and saida.count('lote L') == 50
                 and 'CLONAZEPAM' in saida, saida[-300:])
    finally:
        ag.consultar = guardado_consultar

    # --- folha de comparação: vendas de hoje na conta e botão de PDF (29/10) ---
    hoje_iso = datetime.date.today().isoformat()
    dados_folha = {
        'inventario': {'data': hoje_iso, 'colunaSaldo': 'SALDO'},
        'envio': {'data': hoje_iso},
        'itens': [{'ms': '1057305510176', 'descricao': 'ALPRAZOLAM 2MG', 'lote': 'A1',
                   'validade': '', 'classe': 'psicotropico', 'saldoDigifarma': 5,
                   'saldoSngpc': 7, 'movimentoDesdeEnvio': -2, 'esperadoSngpc': 5,
                   'diferenca': 0, 'motivo': ''},
                  {'ms': '1057305510176', 'descricao': 'ALPRAZOLAM 2MG', 'lote': 'A2',
                   'validade': '', 'classe': 'psicotropico', 'saldoDigifarma': 3,
                   'saldoSngpc': 4, 'diferenca': -1, 'motivo': 'quantidade'}],
        'pendentes': {'vendas': [
            {'id': 9001, 'data': hoje_iso, 'hora': '10:15', 'descricao': 'ALPRAZOLAM 2MG',
             'ms': '1057305510176', 'lote': 'A1', 'quantidade': 2},
            {'id': 8999, 'data': '2026-01-02', 'hora': '18:00', 'descricao': 'ALPRAZOLAM 2MG',
             'ms': '1057305510176', 'lote': 'A1', 'quantidade': 1}]},
    }
    pasta_folha = tempfile.mkdtemp()
    guardados_f = (ag.conectar_firebird, ag.fechar, ag.montar_inventario, ag.PASTA)
    ag.conectar_firebird, ag.fechar = (lambda _cfg: None), (lambda _c: None)
    ag.montar_inventario = lambda _c, _cfg: dados_folha
    ag.PASTA = pasta_folha
    try:
        ag.texto_do_modo(ag.modo_comparacao, {})
        with open(os.path.join(pasta_folha, 'comparacao_%s.html' % hoje_iso),
                  encoding='utf-8') as f:
            folha = f.read()
    finally:
        ag.conectar_firebird, ag.fechar, ag.montar_inventario, ag.PASTA = guardados_f
        shutil.rmtree(pasta_folha, ignore_errors=True)
    conferir('folha: diz quantas vendas de hoje já estão descontadas no Esperado',
             '2 lançamento(s) desde o último envio, 1 de hoje (2 unidade(s) hoje)' in folha,
             folha[:600])
    conferir('folha: tem o botão de imprimir/salvar PDF, que some na impressão',
             'onclick="window.print()"' in folha and 'class="naoimprime"' in folha
             and '.naoimprime { display: none; }' in folha)
    conferir('folha: a venda de hoje aparece no movimento, com hora',
             '9001' in folha and '10:15' in folha)
    conferir('folha: sem venda pendente, diz que a foto vale como está',
             ag.resumo_vendas_do_dia([]).startswith('Nenhuma venda'))
    shutil.rmtree(pasta_ponteiros, ignore_errors=True)

    # --- relatório --saldo lista as linhas cruas e acha as duas grafias (06/11) ---
    conferir('filtro: procura 5O7408 também como 507408',
             ag.variantes_do_filtro('5o7408') == ['5O7408', '507408', '5O74O8'],
             ag.variantes_do_filtro('5o7408'))
    linhas_s = {
        '%5O7408%': [{'PRODUTO': 'BUPROPIONA', 'REGISTRO_MS': '1677305850050', 'NUM_LOTE': '5O7408',
                      'LOTE_QUANTIDADE': 3, 'QUANTIDADE_COMPRA': 8, 'ENTRADA_SAIDA': 'E',
                      'LOTE_ID': 11, 'PRODUTO_ID': 6466, 'CANCELADO': None}],
        '%507408%': [{'PRODUTO': 'BUPROPIONA', 'REGISTRO_MS': '1677305850050', 'NUM_LOTE': '507408',
                      'LOTE_QUANTIDADE': 6, 'QUANTIDADE_COMPRA': 6, 'ENTRADA_SAIDA': 'E',
                      'LOTE_ID': 12, 'PRODUTO_ID': 6466, 'CANCELADO': 'N'}],
    }
    guardados_s = (ag.conectar_firebird, ag.fechar, ag.consultar, ag.colunas_da_tabela,
                   ag.baixas_por_lote, ag.ler_inventario_anvisa)
    try:
        ag.conectar_firebird = lambda _c: None
        ag.fechar = lambda _c: None
        ag.colunas_da_tabela = lambda _c, _t: ['LOTE_ID', 'PRODUTO_ID', 'NUM_LOTE', 'LOTE_QUANTIDADE',
                                                'QUANTIDADE_COMPRA', 'ENTRADA_SAIDA', 'CANCELADO']
        ag.consultar = lambda _c, _sql, p=(): [dict(l) for l in linhas_s.get(p[0], [])]
        ag.baixas_por_lote = lambda _c: {}
        ag.ler_inventario_anvisa = lambda _c: ({}, '2026-11-06', {}, 0)
        saida_s = io.StringIO()
        with contextlib.redirect_stdout(saida_s):
            ag.modo_conferir_saldo({}, '5O7408')
        texto_s = saida_s.getvalue()
    finally:
        (ag.conectar_firebird, ag.fechar, ag.consultar, ag.colunas_da_tabela,
         ag.baixas_por_lote, ag.ler_inventario_anvisa) = guardados_s
    conferir('--saldo: mostra cada linha crua de LOTES com o LOTE_ID',
             'LOTE_ID=11' in texto_s and 'LOTE_QUANTIDADE=3' in texto_s, texto_s)
    conferir('--saldo: a grafia com zero aparece separada, não some',
             'lote 507408' in texto_s and 'LOTE_ID=12' in texto_s, texto_s)

    # --- vigia da ponte: criado pelo agente, uma vez por dia ---
    import types
    pv = tempfile.mkdtemp()
    chamadas = []

    def rodar_vigia(existe, saida=b'  ok: tarefa PonteCotacao_Vigia - ao entrar e de 5 em 5 minutos\r\n'):
        def rodar(cmd, **kw):
            chamadas.append(list(cmd))
            if cmd[0] == 'schtasks':
                return types.SimpleNamespace(returncode=0 if existe else 1, stdout=b'', stderr=b'')
            conferir('vigia: o .bat existe na hora de rodar, com CRLF',
                     open(cmd[2], 'rb').read().count(b'\r\n') > 0
                     and b'\n' not in open(cmd[2], 'rb').read().replace(b'\r\n', b''))
            conferir('vigia: a saída vai para arquivo, sem pipe que trave o agente',
                     hasattr(kw.get('stdout'), 'write') and 'capture_output' not in kw, kw)
            kw['stdout'].write(saida)
            return types.SimpleNamespace(returncode=0, stdout=None, stderr=None)
        return rodar
    bat_falso = '@echo off\nrem x\n#== POWERSHELL ==\nWrite-Host oi\n'
    r1 = ag.garantir_vigia_ponte(pasta=pv, rodar=rodar_vigia(False), baixar=lambda u: bat_falso, hoje='2026-11-06')
    conferir('vigia: sem a tarefa, baixa e roda o SEMPRE_LIGADO.bat /vigia',
             any(c[:2] == ['cmd', '/c'] and c[-1] == '/vigia' for c in chamadas), chamadas)
    conferir('vigia: o recado traz o que o .bat disse', r1 and 'ok: tarefa PonteCotacao_Vigia' in r1, r1)
    conferir('vigia: o .bat baixado é apagado depois', not os.path.exists(os.path.join(pv, 'SEMPRE_LIGADO.bat')))
    del chamadas[:]
    r2 = ag.garantir_vigia_ponte(pasta=pv, rodar=rodar_vigia(False), baixar=lambda u: bat_falso, hoje='2026-11-06')
    conferir('vigia: no mesmo dia não tenta de novo', r2 is None and not chamadas, chamadas)
    r3 = ag.garantir_vigia_ponte(pasta=pv, rodar=rodar_vigia(True), baixar=lambda u: 1 / 0, hoje='2026-11-07')
    conferir('vigia: com a tarefa já criada, não baixa nada', r3 is None and chamadas == [['schtasks', '/Query', '/TN', 'PonteCotacao_Vigia']], chamadas)
    try:
        ag.garantir_vigia_ponte(pasta=pv, rodar=rodar_vigia(False), baixar=lambda u: '<html>404</html>', hoje='2026-11-08')
        conferir('vigia: página de erro no lugar do .bat é recusada', False)
    except RuntimeError:
        conferir('vigia: página de erro no lugar do .bat é recusada', True)
    r_seg = ag.garantir_vigia_ponte(pasta=pv, rodar=rodar_vigia(False, b'  ponte: "x.exe" --token SEGREDO\r\n  ok: tarefa PonteCotacao_Vigia\r\n'),
                                    baixar=lambda u: bat_falso, hoje='2026-11-09')
    conferir('vigia: o comando da ponte, que pode ter chave, não vai para o log', r_seg and 'SEGREDO' not in r_seg, r_seg)
    conferir('vigia: fora do Windows, sem rodar injetado, não faz nada',
             os.name == 'nt' or ag.garantir_vigia_ponte(pasta=pv) is None)
    conferir('vigia: a URL é a do SEMPRE_LIGADO.bat do repositório',
             ag.URL_SEMPRE_LIGADO.endswith('/agente/SEMPRE_LIGADO.bat'), ag.URL_SEMPRE_LIGADO)
    shutil.rmtree(pv, ignore_errors=True)

    # --- relatório --inventario mostra o código de barras de cada linha ---
    def banco_inventario(_conexao, sql, parametros=()):
        if sql == ag.CONSULTAS['inventario_sngpc']:
            return [{'PRODUTO_ID': 13139, 'REGISTRO_MS': '1057306420030',
                     'NUM_LOTE': 'L1', 'QUANTIDADE': 3}]
        if sql == ag.CONSULTAS['produtos_controlados']:
            return [{'PRODUTO_ID': 13139, 'PRODUTO': 'OLANZAPINA 2,5MG',
                     'COD_BARRAS': '7896004700151', 'PSICOTROPICO': 'S',
                     'ANTIMICROBIANO': 'N'}]
        raise AssertionError('consulta não simulada:\n' + sql[:120])
    guardados_inv = (ag.consultar, ag.conectar_firebird, ag.fechar)
    try:
        ag.consultar = banco_inventario
        ag.conectar_firebird = lambda _config: None
        ag.fechar = lambda _c: None
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            ag.modo_inventario({})
        conferir('--inventario mostra o EAN de cada produto',
                 'EAN 7896004700151' in saida.getvalue(), saida.getvalue())
    finally:
        ag.consultar, ag.conectar_firebird, ag.fechar = guardados_inv

    # --- sessão do site do SNGPC (etapa 1 da spec de 02/12, só leitura) ---
    perfil = os.path.join(pasta, 'scoped_dir1_2')
    os.makedirs(perfil, exist_ok=True)
    with open(os.path.join(perfil, 'DevToolsActivePort'), 'w', encoding='utf-8') as f:
        f.write('51234\n/devtools/browser/x\n')

    class Rodado:
        stdout = ('chrome.exe\t"C:\\chrome.exe" --type=renderer --remote-debugging-port=0\n'
                  'chrome.exe\t"C:\\chrome.exe" --remote-debugging-port=0 --user-data-dir="%s" data:,\n'
                  'chrome.exe\t"C:\\chrome.exe" --remote-debugging-port=9333\n'
                  'chrome.exe\t"C:\\chrome.exe" --no-first-run\n'
                  'chromedriver.exe\t\n'
                  'Anvisa.exe\t"C:\\Digifarma\\Anvisa.exe"\n' % perfil).encode('utf-8')
    portas = ag.portas_do_chrome(rodar=lambda *a, **k: Rodado(), temp_glob=[])
    conferir('sessão: porta pela linha do Chrome e pelo DevToolsActivePort, sem processo filho',
             [p for p, _ in portas] == [51234, 9333], portas)
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida):
        ag.diagnostico_sem_porta()
    conferir('sessão: sem porta, diz o que roda e o processo de outro usuário',
             'chrome.exe' in saida.getvalue() and '4 processo(s)' in saida.getvalue()
             and 'chromedriver.exe' in saida.getvalue() and 'outro usuário' in saida.getvalue()
             and 'Digifarma' not in saida.getvalue(), saida.getvalue())

    def sem_ps(*a, **k):
        raise OSError('sem powershell')
    portas = ag.portas_do_chrome(rodar=sem_ps, temp_glob=[os.path.join(pasta, 'scoped_dir*')])
    conferir('sessão: sem PowerShell acha a porta no perfil temporário',
             [p for p, _ in portas] == [51234], portas)

    import socket
    a_lado, b_lado = socket.socketpair()
    try:
        quadro = ag.ws_quadro('{"id": 1}', mascara=b'\x01\x02\x03\x04')
        conferir('sessão: quadro WebSocket do cliente sai mascarado',
                 quadro[:2] == b'\x81\x89' and quadro[2:6] == b'\x01\x02\x03\x04'
                 and quadro[6:] != b'{"id": 1}', quadro)
        longo = 'x' * 70000
        # servidor: ping, depois a mensagem em dois pedaços (texto + continuação)
        b_lado.sendall(b'\x89\x00' + b'\x01\x7e' + (35000).to_bytes(2, 'big') + longo[:35000].encode()
                       + b'\x80\x7e' + (35000).to_bytes(2, 'big') + longo[35000:].encode())
        recebido = ag.ws_receber(a_lado)
        b_lado.settimeout(2)
        pong = b_lado.recv(6)
        conferir('sessão: WebSocket junta continuação e responde o ping',
                 recebido == longo and pong[:2] == b'\x8a\x80', (len(recebido), pong))
    finally:
        a_lado.close()
        b_lado.close()
    try:
        ag.cdp_avaliar('ws://10.0.0.5:9222/devtools/page/1', '1')
        fora = False
    except RuntimeError:
        fora = True
    conferir('sessão: só conversa com Chrome deste computador', fora)

    # 02/12: resposta que o agente não lê aparece como erro, não calada
    guardados_api = (ag.credenciais_sngpc, ag.ARQUIVO_CACHE_API)
    try:
        ag.ARQUIVO_CACHE_API = os.path.join(pasta, 'cache_formato.json')
        ag.credenciais_sngpc = lambda _c: ({'email': 'a@b', 'senha': 's', 'cnpj': '1',
                                           'hashes': [('HASH_ULT_ENVIO', 'C' * 32)]}, ['HASH_ULT_ENVIO'])

        def chamar_estranha(metodo, url, corpo=None, token=None, timeout=30):
            if metodo == 'POST':
                return 200, json.dumps('tok')
            return 200, json.dumps({'sucess': True, 'result': {'x': 1, 'y': 2, 'z': 3}})
        ag.atualizar_api_sngpc(None, dict(ag.CONFIG_PADRAO, pasta_xml=pasta), chamar=chamar_estranha,
                               agora=datetime.datetime(2026, 12, 2, 10, 0))
        publicado = ag.envios_da_api_em_cache()
        conferir('API: resposta em formato que o agente não lê vira erro na tela',
                 'formato que o agente não lê' in publicado['erro'], publicado)
    finally:
        ag.credenciais_sngpc, ag.ARQUIVO_CACHE_API = guardados_api
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida):
        ag.imprimir_campos_da_api({'sucess': True, 'result': {'DataValidacao': '01/12/2026',
                                                              'Hash': 'D' * 32}}, [])
    conferir('Login SNGPC: mostra os campos de dentro de "result", sem o hash',
             'DataValidacao' in saida.getvalue() and 'D' * 32 not in saida.getvalue()
             and 'Hash' in saida.getvalue(), saida.getvalue())

    hash_a, hash_b = 'A' * 32, 'B' * 32
    abas = json.dumps([
        {'type': 'page', 'url': 'https://sngpc.anvisa.gov.br/Menu.asp?token=SEGREDO1',
         'title': 'SNGPC', 'webSocketDebuggerUrl': 'ws://127.0.0.1:51234/devtools/page/1'},
        {'type': 'service_worker', 'url': 'https://x'}])

    def rodar_sessao(valor, portas=((51234, 'teste'),), lista=abas):
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            r = ag.sessao_do_site(portas=list(portas), get=lambda url: (200, lista),
                                  avaliar=lambda ws, js: json.dumps(valor))
        return r, saida.getvalue()
    r, texto_saida = rodar_sessao(None, portas=())
    conferir('sessão: sem Chrome de depuração manda rodar com o Anvisa.exe aberto',
             r['portas'] == 0 and 'Anvisa.exe ABERTO' in texto_saida, texto_saida)
    r, texto_saida = rodar_sessao(None, lista=json.dumps([{'type': 'page', 'url': 'https://www.google.com/'}]))
    conferir('sessão: aba de outro site não é lida',
             not r['abaDoSite'] and 'Nenhuma aba aberta' in texto_saida, texto_saida)
    r, texto_saida = rodar_sessao({'frames': 2, 'linksStatus': 1, 'linkJavascript': True,
                                   'hashesNaTela': 0, 'relatorio': None})
    conferir('sessão: link por javascript diz que a etapa 2 teria de ser diferente',
             'comando javascript' in texto_saida, texto_saida)
    r, texto_saida = rodar_sessao({'frames': 3, 'linksStatus': 1, 'hashesNaTela': 0,
                                   'relatorio': {'http': 200, 'caminho': '/Status.asp?x=' + hash_a,
                                                 'hashes': 6, 'ultimaData': '2026-12-01'}})
    conferir('sessão: relatório lido pela sessão mostra contagem e data, sem hash nem consulta',
             '6 envio(s) com hash' in texto_saida and '01/12/2026' in texto_saida
             and 'Deu certo' in texto_saida and hash_a not in texto_saida
             and 'SEGREDO1' not in texto_saida and 'https://sngpc.anvisa.gov.br/Menu.asp ·' in texto_saida
             and '1 aba(s)' in texto_saida, texto_saida)
    r, texto_saida = rodar_sessao({'frames': 1, 'linksStatus': 1, 'hashesNaTela': 0,
                                   'relatorio': {'http': 200, 'caminho': '/Detalhe/' + hash_b,
                                                 'hashes': 1, 'ultimaData': ''}})
    conferir('sessão: hash no caminho do relatório também é escondido',
             hash_b not in texto_saida and '/Detalhe/***' in texto_saida, texto_saida)
    r, texto_saida = rodar_sessao(None, lista=json.dumps([
        {'type': 'page', 'url': 'https://xsngpc.anvisa.gov.br/', 'webSocketDebuggerUrl': 'ws://127.0.0.1:1/x'}]))
    conferir('sessão: domínio parecido não passa por aba do site', not r['abaDoSite'], texto_saida)
    conferir('sessão: o JavaScript só lê (fetch GET, sem clique nem navegação)',
             'fetch(' in ag.JS_SESSAO and '.click(' not in ag.JS_SESSAO
             and 'location.href =' not in ag.JS_SESSAO and 'method' not in ag.JS_SESSAO
             and 'cookie' not in ag.JS_SESSAO.lower())
    erro = ag.limpar_texto_erro(RuntimeError('falhou ' + hash_b))
    conferir('sessão: erro não mostra hash', hash_b not in erro, erro)

    # ---------- 23/12: hash nos arquivos do Digifarma ----------
    import base64 as b64
    import contextlib as ctx
    import hashlib as hl
    import io as io_
    import re
    import time
    raiz = os.path.join(pasta, 'Digifarma')
    xmls = os.path.join(raiz, 'Aplicativos', 'VerificaXML')
    os.makedirs(xmls)
    h1, h2, h3, h4 = ('%032X' % (0xA1B2C3D4E5 * n) for n in (3, 5, 7, 11))
    enviado = b'<mensagemSNGPC>x</mensagemSNGPC>'
    h5 = hl.md5(enviado).hexdigest().upper()

    def grava(rel, conteudo, dias=0):
        c = os.path.join(raiz, *rel.split('/'))
        os.makedirs(os.path.dirname(c), exist_ok=True)
        with open(c, 'wb') as f:
            f.write(conteudo)
        if dias:
            velho = time.time() - dias * 86400
            os.utime(c, (velho, velho))
    grava('Logs/envio.log', ('ok hash=%s fim' % h1.lower()).encode())
    grava('Logs/utf16.txt', ('hash ' + h2).encode('utf-16'))
    grava('Logs/guid.txt', ('%s-%s-%s-%s-%s' % (h3[:8], h3[8:12], h3[12:16], h3[16:20], h3[20:])).encode())
    grava('Logs/%s_12345678901.txt' % h4, b'nada')
    grava('Aplicativos/copia.bin', enviado)
    grava('Aplicativos/Temp/sngpc.zip', b'PK-envio')
    h6 = hl.md5(b64.b64encode(b'PK-envio')).hexdigest().upper()
    grava('Logs/anvisa.log', b'E' * 32)
    grava('Logs/MARIA SOUZA.log', b'D' * 32)
    grava('Logs/MARIA SILVA.txt', b'F' * 32)
    grava('Logs/r_123.456.789-01.txt', h1.encode())
    grava('Logs/longo.txt', b'A' * 64)
    grava('Logs/velho.log', h1.encode(), dias=200)
    grava('Dados/BANCO.FDB', h1.encode())
    grava('Agente/api_sngpc_cache.json', h1.encode())

    def procura(conhecidos, **k):
        balde, antes = io_.StringIO(), ag.PASTA
        ag.PASTA = os.path.join(raiz, 'Agente')
        try:
            with ctx.redirect_stdout(balde):
                r = ag.procurar_hash_nos_arquivos(xmls, conhecidos, **k)
        finally:
            ag.PASTA = antes
        return {c.replace(os.sep, '/'): v for c, v in r.items()}, balde.getvalue()
    todos = [h1, h2, h3, h4, h5, h6]
    r, saida_h = procura(todos)
    certos = {c for c, v in r.items() if v['dentro'] or v['md5']}
    conferir('hash nos arquivos: acha em texto, UTF-16, GUID, nome e MD5 do arquivo',
             certos == {'Logs/envio.log', 'Logs/utf16.txt', 'Logs/guid.txt',
                        'Logs/%s_12345678901.txt' % h4, 'Aplicativos/copia.bin',
                        'Aplicativos/Temp/sngpc.zip', 'Logs/r_123.456.789-01.txt'}
             and r['Aplicativos/copia.bin']['md5'] and r['Aplicativos/Temp/sngpc.zip']['md5'], r)
    conferir('hash nos arquivos: pula arquivo velho, banco e a pasta do agente',
             not any(p in c for c in r for p in ('velho', 'BANCO', 'Agente')), r)
    conferir('hash nos arquivos: código desconhecido fica à parte e o longo não conta',
             r['Logs/MARIA SILVA.txt'] == dict(r['Logs/MARIA SILVA.txt'], dentro=0, md5=False, outros=1)
             and 'Logs/longo.txt' not in r, r)
    conferir('hash nos arquivos: não imprime hash, CPF nem nome de paciente',
             not any(h in saida_h.upper() for h in todos + ['F' * 32])
             and '12345678901' not in saida_h and '456.789' not in saida_h
             and 'MARIA' not in saida_h and 'Logs: *.txt — 1' in saida_h and 'ACHEI: 7' in saida_h
             and 'Logs: anvisa.log' in saida_h, saida_h)
    r, saida_h = procura([h1])
    conferir('hash nos arquivos: com um hash só, pede para colar o relatório',
             r == {} and 'Colar relatório da ANVISA' in saida_h, saida_h)
    r, saida_h = procura(todos, segundos=-1)
    conferir('hash nos arquivos: sem tempo, avisa que não terminou', 'PARCIAL' in saida_h, saida_h)
    if hasattr(os, 'symlink') and os.name != 'nt':
        os.symlink(raiz, os.path.join(raiz, 'volta'))
        r, saida_h = procura(todos)
        conferir('hash nos arquivos: não entra em atalho de pasta que dá volta',
                 not any(c.startswith('volta') for c in r) and 'ACHEI: 7' in saida_h
                 and 'PARCIAL' not in saida_h, r)
    conferir('hash nos arquivos: prazo vencido para a listagem na hora',
             list(ag.arquivos_de(raiz, 0)) == [None])
    conferir('hash nos arquivos: a raiz é a pasta Digifarma, nunca o disco todo',
             ag.raiz_do_digifarma(xmls) == raiz
             and ag.raiz_do_digifarma(os.path.join(pasta, 'xml')) == os.path.join(pasta, 'xml'))

    os.makedirs(os.path.join(xmls, 'enviados'))
    for nome, dia in (('SNGPC.XML', 22), ('sngpc.zip', 8), ('enviados/sngpc_2026-12-22.xml', 22),
                      ('enviados/sngpc_2026-10-08.zip', 8)):
        grava('Aplicativos/VerificaXML/' + nome, b'x')
        quando = datetime.datetime(2026, 12 if dia == 22 else 10, dia, 17).timestamp()
        os.utime(os.path.join(xmls, *nome.split('/')), (quando, quando))
    balde = io_.StringIO()
    with ctx.redirect_stdout(balde):
        ag.situacao_dos_xml(xmls)
    saida_h = balde.getvalue()
    conferir('situação dos XML: mostra que o zip parou e o XML seguiu',
             re.search(r'SNGPC.XML +22/12/2026 17:00', saida_h)
             and re.search(r'sngpc.zip +08/10/2026 17:00', saida_h)
             and re.search(r'MOVIMENTACAO.XML +não existe', saida_h)
             and '.xml: 1, o mais novo de 22/12/2026' in saida_h
             and '.zip: 1, o mais novo de 08/10/2026' in saida_h, saida_h)

    texto_xml = 'ação\r\nfim'
    alvo_xml, alvo_zip = os.path.join(pasta, 'f.xml'), os.path.join(pasta, 'f.zip')
    for c in (alvo_xml, alvo_zip):
        with open(c, 'wb') as f:
            f.write(texto_xml.encode('latin-1'))
    contas, contas_zip = ag.hashes_do_arquivo(alvo_xml), ag.hashes_do_arquivo(alvo_zip)

    def md5_(b):
        return hl.md5(b).hexdigest().upper()
    conferir('fórmula: XML em outra codificação, quebra de linha e base64',
             contas['md5_utf8'] == md5_(texto_xml.encode('utf-8'))
             and contas['md5_utf16'] == md5_(texto_xml.encode('utf-16-le'))
             and contas['md5_lf'] == md5_('ação\nfim'.encode('latin-1'))
             and contas['md5_sem_quebras'] == md5_('açãofim'.encode('latin-1'))
             and contas_zip['zip_md5_b64'] == md5_(b64.b64encode(texto_xml.encode('latin-1')))
             and set(contas) | set(contas_zip) == set(ag.NOME_FORMULA), contas)

    shutil.rmtree(pasta, ignore_errors=True)
    print('\n%s\n' % ('%d falha(s)' % len(falhas) if falhas else 'Tudo passou.'))
    return 1 if falhas else 0


if __name__ == '__main__':
    raise SystemExit(principal())
