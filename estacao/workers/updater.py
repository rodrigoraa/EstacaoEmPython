import sys
import os
import sqlite3
import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
import time
import json
import acumulados
import database
from services import alert_queue_service, rain_event_alerts
from acumulados import valor_float
from persistence import salvar_historico_clima
from time_utils import agora_local, data_local, para_local, parse_datetime
from services.weather_service import obter_dados
from config import env_float, env_int, public_base_url
from logging_utils import configurar_logging


STATE_FILE = os.path.join(BASE_DIR, "alert_state.json")
PUBLIC_BASE_URL = public_base_url()
logger = logging.getLogger(__name__)

INTERVALO = 15
INTERVALO_LEITURAS_VENTO_SEGUNDOS = 60  # Cadência dos registros da estação, independente da fila.


def configuracao_alertas():
    chuva_2 = env_float("ALERTA_CHUVA_NIVEL_2", 50)
    chuva_3 = env_float("ALERTA_CHUVA_NIVEL_3", 75)
    chuva_4 = env_float("ALERTA_CHUVA_NIVEL_4", 100)
    # Na configuração antiga, 100 mm era o nível 3. Com dois limites
    # iguais, a seleção do maior nível tornaria o aviso de 75 mm inalcançável.
    if chuva_2 < 75 and chuva_3 == chuva_4 == 100:
        chuva_3 = 75

    return {
        "calor_1": env_float("ALERTA_CALOR_NIVEL_1", 35),
        "calor_2": env_float("ALERTA_CALOR_NIVEL_2", 40),
        "calor_rearme": env_float("ALERTA_CALOR_REARME", 33),
        "frio_1": env_float("ALERTA_FRIO_NIVEL_1", 12.4),
        "frio_2": env_float("ALERTA_FRIO_NIVEL_2", 5),
        "frio_3": env_float("ALERTA_FRIO_NIVEL_3", 2),
        "frio_rearme": env_float("ALERTA_FRIO_REARME", 15),
        "vento_1": env_float("ALERTA_VENTO_NIVEL_1", 40),
        "vento_2": env_float("ALERTA_VENTO_NIVEL_2", 60),
        "vento_3": env_float("ALERTA_VENTO_NIVEL_3", 100),
        "vento_janela_minutos": max(
            0, env_float("ALERTA_VENTO_JANELA_MINUTOS", 3)
        ),
        "chuva_1": env_float("ALERTA_CHUVA_NIVEL_1", 30),
        "chuva_2": chuva_2,
        "chuva_3": chuva_3,
        "chuva_4": chuva_4,
        "chuva_5": env_float("ALERTA_CHUVA_NIVEL_5", 150),
        "umidade_1": env_float("ALERTA_UMIDADE_NIVEL_1", 30),
        "umidade_2": env_float("ALERTA_UMIDADE_NIVEL_2", 20),
        "umidade_rearme": env_float("ALERTA_UMIDADE_REARME", 35),
        "confirmacoes_nivel_1": max(
            1, env_int("ALERTA_CONFIRMACOES_NIVEL_1", 2)
        ),
    }


def limites_chuva(config):
    return [config[f"chuva_{i}"] for i in range(1, len(rain_event_alerts.AVISOS) + 1)]


def log(msg):
    logger.info(msg)


def estado_alertas_padrao(data=""):
    return {
        "data": data,
        "nivel_calor": 0,
        "nivel_frio": 0,
        "nivel_vento": 0,
        "nivel_chuva": 0,
        "nivel_umidade": 0,
        "rajada_max_nuvem": 0.0,
        "chuva_ultima_nuvem": 0.0,
        "aguardando_reset_vento": False,
        "vento_max_dia_anterior": 0.0,
        "vento_observacao_inicio": None,
        "vento_observacao_maxima": 0.0,
        "vento_observacao_maxima_em": None,
        "vento_observacao_retroativa": False,
        "vento_ultima_leitura": None,
        "aguardando_reset_chuva": False,
        "chuva_base_virada": 0.0,
        "confirmacoes": {},
        "ciclo_calor": 0,
        "ciclo_frio": 0,
        "ciclo_vento": 0,
        "ciclo_chuva": 0,
        "ciclo_umidade": 0,
        "frio_rearmado": False,
        "temp_max_apos_alerta_frio": None,
    }


def normalizar_estado_alertas(estado):
    padrao = estado_alertas_padrao()
    if not isinstance(estado, dict):
        return padrao

    for chave, valor in padrao.items():
        if chave not in estado:
            estado[chave] = valor
    return estado


def carregar_estado_arquivo():
    padrao = estado_alertas_padrao()

    if not os.path.exists(STATE_FILE):
        return None

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return normalizar_estado_alertas(json.load(f))
    except (OSError, json.JSONDecodeError) as erro:
        log(f"⚠️ Estado de alertas inválido, usando padrão: {erro}")
        return padrao


def carregar_estado():
    try:
        estado_banco = database.obter_estado_alertas()
        if estado_banco is not None:
            return normalizar_estado_alertas(estado_banco)
    except (sqlite3.Error, json.JSONDecodeError, TypeError) as erro:
        log(f"⚠️ Estado de alertas no banco indisponível, usando arquivo: {erro}")

    estado_arquivo = carregar_estado_arquivo()
    if estado_arquivo is not None:
        salvar_estado(estado_arquivo)
        return estado_arquivo

    return estado_alertas_padrao()


def salvar_estado(estado):
    try:
        database.salvar_estado_alertas(estado)
    except (sqlite3.Error, TypeError, ValueError) as erro:
        log(f"⚠️ Não foi possível salvar estado de alertas no banco: {erro}")

    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(estado, f, ensure_ascii=False, sort_keys=True)
    except OSError as erro:
        log(f"⚠️ Não foi possível salvar estado de alertas em arquivo: {erro}")


def montar_mensagem_alerta(usuario, mensagem):
    link_meteo = f"{PUBLIC_BASE_URL}"
    nome_usuario = (usuario["nome"] or "").strip()
    saudacao = f"ATENÇÃO, {nome_usuario}," if nome_usuario else ""

    return (
        f"{saudacao}\n"
        f"{mensagem}\n\n"
        f"📍 _Vicentina MS - Distrito de São José_\n"
        f" Para mais informações, acesse:\n"
        f"{link_meteo}"
    )


def montar_mensagem_estacao(_usuario, mensagem):
    return (
        f"{mensagem}\n\n📍 Distrito de São José – Vicentina/MS\n\n"
        f"Para mais informações, acesse:\n{PUBLIC_BASE_URL}"
    )


def enfileirar_alerta_usuario(conn, usuario, telefone, mensagem, evento_id=None, prioridade=50):
    return alert_queue_service.enfileirar_alerta_usuario(
        conn, usuario, telefone, mensagem, evento_id, prioridade
    )


def enviar_alerta(mensagem, evento=None):
    log("🚨 Enfileirando alerta para usuários...")
    conn = database.get_db()
    database.garantir_tabela_alertas_fila(conn)
    database.garantir_tabela_alertas_eventos(conn)
    database.garantir_tabela_alertas_envios(conn)
    conn.commit()
    try:
        registro_local = evento and evento.get("tipo") in {"vento", "calor", "frio", "umidade"}
        formatar = montar_mensagem_estacao if registro_local else montar_mensagem_alerta
        resultado = alert_queue_service.enfileirar_alerta(
            conn, mensagem, evento, montar_mensagem_alerta=formatar,
            enfileirar_alerta_usuario=enfileirar_alerta_usuario, atomico=False,
        )
        if evento and resultado["enfileirados"]:
            alert_queue_service.cancelar_niveis_inferiores(conn, evento["evento_id"])
        conn.commit()
        return resultado
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def marcar_alerta_enviado(
    estado,
    chave_nivel,
    nivel,
    mensagem,
    atualizacoes=None,
    valor=None,
    unidade=None,
    ocorrido_em_local=None,
    fonte="ambientweather",
):
    tipo = chave_nivel.replace("nivel_", "")
    ciclo = int(estado.get(f"ciclo_{tipo}", 0) or 0)
    data_referencia = estado.get("data") or data_local()
    # Uma escalada após a meia-noite pertence ao mesmo ciclo até o rearme.
    data_ciclo = data_referencia
    if estado.get(chave_nivel, 0) > 0:
        data_ciclo = estado.get(f"data_ciclo_{tipo}") or data_referencia
    evento_id = f"{data_ciclo}:{tipo}:{nivel}:{ciclo}"
    prioridade = 100 if nivel >= 3 else 80 if nivel == 2 else 50

    resultado = enviar_alerta(
        mensagem,
        evento={
            "evento_id": evento_id,
            "data_referencia": data_referencia,
            "tipo": tipo,
            "nivel": nivel,
            "valor": valor,
            "unidade": unidade,
            "ocorrido_em_local": ocorrido_em_local,
            "fonte": fonte,
            "prioridade": prioridade,
        },
    )

    if resultado["enfileirados"] or resultado.get("falhas") or resultado.get("duplicado"):
        estado[chave_nivel] = nivel
        estado[f"data_ciclo_{tipo}"] = data_ciclo
        if atualizacoes:
            estado.update(atualizacoes)
        salvar_estado(estado)
        return True

    log(
        f"Alerta nao marcado como enfileirado: {resultado['falhas']} falhas "
        f"de {resultado['total']} destinatarios."
    )
    return False


def atualizar_estado_rearme_frio(estado, temp, sensacao):
    if estado["nivel_frio"] <= 0 and not estado.get("frio_rearmado"):
        return

    temp_max = estado.get("temp_max_apos_alerta_frio")
    alterado = False

    if temp_max is None or temp > temp_max:
        estado["temp_max_apos_alerta_frio"] = temp
        temp_max = temp
        alterado = True

    limite = configuracao_alertas()["frio_rearme"]
    if (estado["nivel_frio"] > 0 and sensacao is not None
            and temp >= limite and sensacao >= limite):
        estado["nivel_frio"] = 0
        estado["frio_rearmado"] = True
        estado["ciclo_frio"] = int(estado.get("ciclo_frio", 0) or 0) + 1
        alterado = True
        log(
            f"Alerta de frio rearmado: temperatura {temp:.1f}°C e sensação {sensacao:.1f}°C."
        )

    if alterado:
        salvar_estado(estado)


def formatar_temperatura_alerta(valor):
    try:
        temperatura = Decimal(str(valor)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError):
        return f"{valor} °C"

    return f"{temperatura} °C"


def mensagem_registro(titulo, registro, ocorrido_em_local):
    instante = para_local(ocorrido_em_local, assume_utc=False)
    horario = ""
    if instante:
        preposicao = "à" if instante.hour == 1 else "às"
        horario = f" {preposicao} *{instante:%Hh%M}*"
    return f"{titulo}\n\nA estação meteorológica registrou {registro}{horario}."


def mensagem_temperatura(titulo, temp, sensacao, ocorrido_em_local):
    if temp is None:
        registro = f"sensação térmica de *{formatar_temperatura_alerta(sensacao)}*"
        return mensagem_registro(titulo, registro, ocorrido_em_local)
    registro = f"uma temperatura de *{formatar_temperatura_alerta(temp)}*"
    mensagem = mensagem_registro(titulo, registro, ocorrido_em_local)
    if sensacao is not None:
        mensagem += f"\nA sensação térmica foi de *{formatar_temperatura_alerta(sensacao)}*."
    return mensagem


def estado_alertas_novo_dia(estado_anterior, hoje):
    estado = estado_alertas_padrao(hoje)

    # Condicoes instantaneas nao devem gerar outro alerta apenas porque a
    # data mudou. O nivel sera rearmado quando a condicao normalizar.
    estado["nivel_calor"] = estado_anterior.get("nivel_calor", 0)
    estado["nivel_umidade"] = estado_anterior.get("nivel_umidade", 0)
    for tipo in ("calor", "frio", "umidade"):
        if estado_anterior.get(f"nivel_{tipo}", 0) > 0:
            estado[f"data_ciclo_{tipo}"] = (
                estado_anterior.get(f"data_ciclo_{tipo}") or estado_anterior.get("data")
            )
        estado[f"ciclo_{tipo}"] = int(
            estado_anterior.get(f"ciclo_{tipo}", 0) or 0
        )

    if (
        estado_anterior.get("nivel_frio", 0) > 0
        or estado_anterior.get("frio_rearmado")
    ):
        estado["nivel_frio"] = estado_anterior.get("nivel_frio", 0)
        estado["frio_rearmado"] = estado_anterior.get("frio_rearmado", False)
        estado["temp_max_apos_alerta_frio"] = estado_anterior.get(
            "temp_max_apos_alerta_frio"
        )

    return estado


def data_da_leitura(dados):
    data_hora = (dados or {}).get("station_data_hora_local")
    if data_hora:
        return str(data_hora)[:10]
    return data_local()


def preparar_dados_novo_dia(dados):
    """Separa contadores antigos antes de atualizar os acumulados do dia."""
    dados = dict(dados)
    hoje = data_da_leitura(dados)
    estado = carregar_estado()

    rajada_atual = valor_float(dados.get("rajada"))
    rajada_max_nuvem = valor_float(dados.get("rajada_max"), rajada_atual)
    chuva_nuvem = max(valor_float(dados.get("chuva_hoje")), 0.0)
    chuva_valida = (dados.get("validade_alertas") or {}).get("chuva", True)
    if not chuva_valida:
        # Uma falha do pluviômetro não é um reset do contador diário.
        chuva_nuvem = valor_float(estado.get("chuva_ultima_nuvem"))
        dados["chuva_hoje"] = chuva_nuvem

    if estado.get("data") != hoje:
        if estado.get("data"):
            salvar_resumo_diario_banco(estado["data"])

        vento_anterior = max(valor_float(estado.get("rajada_max_nuvem")), 0.0)
        chuva_anterior = max(valor_float(estado.get("chuva_ultima_nuvem")), 0.0)
        estado = estado_alertas_novo_dia(estado, hoje)

        estado["vento_max_dia_anterior"] = vento_anterior
        estado["aguardando_reset_vento"] = (
            vento_anterior > 0 and rajada_max_nuvem >= vento_anterior
        )
        estado["chuva_base_virada"] = chuva_anterior
        estado["aguardando_reset_chuva"] = (
            chuva_anterior > 0 and chuva_nuvem >= chuva_anterior
        )

        log(
            "Novo dia da estacao iniciado; aguardando a virada dos "
            "contadores diarios de vento e chuva."
        )

    if estado.get("aguardando_reset_vento"):
        referencia = valor_float(estado.get("vento_max_dia_anterior"))
        if rajada_max_nuvem < referencia:
            estado["aguardando_reset_vento"] = False
            estado["vento_max_dia_anterior"] = 0.0
            log("Reset diario da rajada maxima confirmado pela estacao.")
        elif rajada_max_nuvem > referencia:
            # Mesmo sem observar o zero, um valor acima do fechamento de ontem
            # representa uma nova maxima registrada depois da virada.
            dados["rajada_max"] = rajada_max_nuvem
        else:
            # maxdailygust ainda pertence ao dia anterior. Enquanto isso,
            # conserva apenas a maior rajada realmente lida no novo dia.
            dados["rajada_max"] = rajada_atual

    if estado.get("aguardando_reset_chuva"):
        base = valor_float(estado.get("chuva_base_virada"))
        if chuva_nuvem < base or (chuva_valida and dados.get("chuva_zerou_hoje")):
            estado["aguardando_reset_chuva"] = False
            estado["chuva_base_virada"] = 0.0
            log("Reset diario da chuva acumulada confirmado pela estacao.")
        else:
            # Se chover antes do reset fisico, contabiliza apenas o incremento
            # posterior a meia-noite, sem carregar o total do dia anterior.
            dados["chuva_hoje"] = round(max(chuva_nuvem - base, 0.0), 1)

    estado["chuva_ultima_nuvem"] = chuva_nuvem
    salvar_estado(estado)
    return dados, hoje


def atualizar_rearme_condicoes_instantaneas(
    estado, temp, umidade, temp_valida=True, umidade_valida=True
):
    config = configuracao_alertas()
    alterado = False

    if temp_valida and estado.get("nivel_calor", 0) > 0 and temp < config["calor_rearme"]:
        estado["nivel_calor"] = 0
        estado["ciclo_calor"] = int(estado.get("ciclo_calor", 0) or 0) + 1
        alterado = True

    if umidade_valida and estado.get("nivel_umidade", 0) > 0 and umidade > config["umidade_rearme"]:
        estado["nivel_umidade"] = 0
        estado["ciclo_umidade"] = int(estado.get("ciclo_umidade", 0) or 0) + 1
        alterado = True

    if alterado:
        salvar_estado(estado)


def confirmar_nivel_1(estado, tipo, condicao):
    confirmacoes = estado.setdefault("confirmacoes", {})
    anterior = int(confirmacoes.get(tipo, 0) or 0)
    necessarias = configuracao_alertas()["confirmacoes_nivel_1"]
    atual = min(anterior + 1, necessarias) if condicao else 0
    confirmacoes[tipo] = atual
    if atual != anterior:
        salvar_estado(estado)
    return condicao and atual >= necessarias


def limpar_observacao_vento(estado):
    estado["vento_observacao_inicio"] = None
    estado["vento_observacao_maxima"] = 0.0
    estado["vento_observacao_maxima_em"] = None
    estado["vento_observacao_retroativa"] = False


def comunicar_vento(estado, nivel, rajada, horario, retrospectivo):
    titulos = {
        1: "🌬️ *ALERTA DE VENTO FORTE*",
        2: "🌪️ *ALERTA DE VENTO MUITO FORTE*",
        3: "🚨 *ALERTA CRÍTICO — VENTO EXTREMO*",
    }
    classes = {1: "Vento forte", 2: "Vento muito forte", 3: "Vento extremo"}
    titulo = "🌬️ *INFORMATIVO METEOROLÓGICO*" if retrospectivo else titulos[nivel]
    velocidade = f"{rajada:.1f}".removesuffix(".0").replace(".", ",")
    descricao = "rajada de vento" if retrospectivo else "rajada"
    partes = [titulo, f"A estação meteorológica registrou uma {descricao} de *{velocidade} km/h*."]
    if retrospectivo:
        instante = parse_datetime(horario, assume_utc=False)
        if instante:
            partes.append(f"🕐 Horário: {instante:%Hh%M}")
        partes.append(f"📊 Classificação: {classes[nivel]}")
    if marcar_alerta_enviado(
        estado, "nivel_vento", nivel, "\n\n".join(partes),
        valor=rajada, unidade="km/h", ocorrido_em_local=horario,
    ):
        limpar_observacao_vento(estado)
        salvar_estado(estado)


def identificar_rajada(dados, rajada, anterior):
    """Uma máxima recuperada não herda o horário da leitura que a revelou."""
    leitura = dados.get("station_data_hora_local")
    if rajada == dados["rajada"]:
        return leitura, False
    pico = dados.get("rajada_max_em") if rajada == dados.get("rajada_max") else None
    if not pico:
        return None, True
    if pico == leitura:
        return pico, False
    # Uma máxima entre leituras consecutivas pertence ao ciclo normal.
    # Se faltaram leituras, o pico anterior à retomada é retrospectivo.
    fim = parse_datetime(leitura, assume_utc=False)
    instante = parse_datetime(pico, assume_utc=False)
    ciclo_normal = (
        anterior is not None and instante is not None and fim is not None
        and anterior < instante <= fim
        and (fim - anterior).total_seconds() <= INTERVALO_LEITURAS_VENTO_SEGUNDOS
    )
    return pico, not ciclo_normal


def processar_alerta_vento(
    estado,
    rajada,
    ocorrido_em_local,
    vento_valido,
    config,
    dados_vento=None,
):
    if not vento_valido:
        return

    retrospectivo = False
    anterior = parse_datetime(estado.get("vento_ultima_leitura"), assume_utc=False)
    leitura = parse_datetime(ocorrido_em_local, assume_utc=False)
    if dados_vento is not None:
        ocorrido_em_local, retrospectivo = identificar_rajada(dados_vento, rajada, anterior)

    for nivel in (3, 2):
        if rajada >= config[f"vento_{nivel}"] and estado["nivel_vento"] < nivel:
            comunicar_vento(estado, nivel, rajada, ocorrido_em_local, retrospectivo)
            return

    if estado["nivel_vento"] >= 1:
        if estado.get("vento_observacao_inicio"):
            limpar_observacao_vento(estado)
            salvar_estado(estado)
        return

    if rajada < config["vento_1"]:
        return

    agora = agora_local()
    inicio = parse_datetime(
        estado.get("vento_observacao_inicio"), assume_utc=False
    )
    alterado = False

    if inicio is None:
        inicio = agora
        estado["vento_observacao_inicio"] = agora.replace(
            microsecond=0
        ).isoformat()
        estado["vento_observacao_maxima"] = rajada
        estado["vento_observacao_maxima_em"] = ocorrido_em_local
        estado["vento_observacao_retroativa"] = retrospectivo
        alterado = True
        log(
            "Rajada acima do nivel 1; iniciando janela de observacao "
            f"de {config['vento_janela_minutos']:g} minuto(s)."
        )
    elif rajada > valor_float(estado.get("vento_observacao_maxima")):
        estado["vento_observacao_maxima"] = rajada
        estado["vento_observacao_maxima_em"] = ocorrido_em_local
        estado["vento_observacao_retroativa"] = retrospectivo
        alterado = True

    if alterado:
        salvar_estado(estado)

    segundos_observados = max(0.0, (agora - inicio).total_seconds())
    segundos_necessarios = config["vento_janela_minutos"] * 60
    if segundos_observados < segundos_necessarios:
        return

    rajada_maxima = valor_float(estado.get("vento_observacao_maxima"), rajada)
    # Uma janela interrompida não deve gerar um alerta atual horas depois.
    janela_interrompida = (
        anterior is not None and leitura is not None and segundos_necessarios > 0
        and (leitura - anterior).total_seconds() > segundos_necessarios
        and retrospectivo
    )
    comunicar_vento(
        estado, 1, rajada_maxima, estado.get("vento_observacao_maxima_em"),
        estado.get("vento_observacao_retroativa", False) or janela_interrompida,
    )


def verificar_alertas(
    temp,
    sensacao,
    rajada,
    chuva_hoje,
    umidade,
    uv,
    data_referencia=None,
    ocorrido_em_local=None,
    validade_alertas=None,
    chuva_leitura=None,
    dados_vento=None,
    chuva_zerou_hoje=False,
):
    estado = carregar_estado()
    hoje = data_referencia or data_local()
    config = configuracao_alertas()
    validade = validade_alertas or {
        "temperatura": True,
        "sensacao": True,
        "vento": True,
        "chuva": True,
        "umidade": True,
        "uv": True,
    }

    leitura = parse_datetime(ocorrido_em_local, assume_utc=False)
    anterior = parse_datetime(estado.get("vento_ultima_leitura"), assume_utc=False)
    if leitura and anterior and leitura - anterior > rain_event_alerts.LACUNA_MAXIMA:
        estado["confirmacoes"] = {}

    # Mudança de dia: salva o resumo e inicia o novo dia preservando frio ativo.
    if estado.get("data") != hoje:
        if estado.get("data") != "":
            salvar_resumo_diario_banco(estado["data"])

        estado = estado_alertas_novo_dia(estado, hoje)
        salvar_estado(estado)

    if validade.get("temperatura"):
        atualizar_estado_rearme_frio(estado, temp, sensacao if validade.get("sensacao") else None)
    atualizar_rearme_condicoes_instantaneas(
        estado,
        temp,
        umidade,
        temp_valida=validade.get("temperatura", False),
        umidade_valida=validade.get("umidade", False),
    )

    calor_confirmado = confirmar_nivel_1(
        estado, "calor", validade.get("temperatura") and temp >= config["calor_1"]
    )
    frio_confirmado = confirmar_nivel_1(
        estado,
        "frio",
        (validade.get("temperatura") and temp <= config["frio_1"])
        or (validade.get("sensacao") and sensacao <= config["frio_1"]),
    )
    umidade_confirmada = confirmar_nivel_1(
        estado, "umidade", validade.get("umidade") and umidade <= config["umidade_1"]
    )

    temperatura_valida = temp if validade.get("temperatura") else None
    sensacao_valida = sensacao if validade.get("sensacao") else None
    if validade.get("temperatura") and temp >= config["calor_2"] and estado["nivel_calor"] < 2:
        msg = mensagem_temperatura("🔥 *ALERTA DE CALOR EXTREMO*", temp, sensacao_valida, ocorrido_em_local)
        marcar_alerta_enviado(estado, "nivel_calor", 2, msg, valor=temp, unidade="°C", ocorrido_em_local=ocorrido_em_local)

    elif calor_confirmado and estado["nivel_calor"] < 1:
        msg = mensagem_temperatura("🌡️ *ALERTA DE CALOR*", temp, sensacao_valida, ocorrido_em_local)
        marcar_alerta_enviado(estado, "nivel_calor", 1, msg, valor=temp, unidade="°C", ocorrido_em_local=ocorrido_em_local)

    nivel_frio = None
    if validade.get("temperatura") and temp <= config["frio_3"] and estado["nivel_frio"] < 3:
        nivel_frio, titulo = 3, "🥶 *ALERTA MÁXIMO — FRIO CONGELANTE*"
    elif validade.get("temperatura") and temp <= config["frio_2"] and estado["nivel_frio"] < 2:
        nivel_frio, titulo = 2, "🧊 *ALERTA DE FRIO EXTREMO*"
    elif frio_confirmado and estado["nivel_frio"] < 1:
        nivel_frio, titulo = 1, "❄️ *ALERTA DE FRIO*"

    if nivel_frio:
        msg = mensagem_temperatura(titulo, temperatura_valida, sensacao_valida, ocorrido_em_local)
        valor_frio = temp
        if nivel_frio == 1:
            valor_frio = min(v for v in (temperatura_valida, sensacao_valida) if v is not None)
        marcar_alerta_enviado(
            estado,
            "nivel_frio",
            nivel_frio,
            msg,
            {"frio_rearmado": False, "temp_max_apos_alerta_frio": temperatura_valida},
            valor=valor_frio,
            unidade="°C",
            ocorrido_em_local=ocorrido_em_local,
        )

    processar_alerta_vento(
        estado,
        rajada,
        ocorrido_em_local,
        validade.get("vento", False),
        config,
        dados_vento,
    )

    if validade.get("umidade") and umidade <= config["umidade_2"] and estado["nivel_umidade"] < 2:
        msg = mensagem_registro(
            "🆘 *ALERTA DE UMIDADE MUITO BAIXA*", f"umidade relativa do ar de *{umidade:g}%*", ocorrido_em_local
        )
        marcar_alerta_enviado(estado, "nivel_umidade", 2, msg, valor=umidade, unidade="%", ocorrido_em_local=ocorrido_em_local)

    elif umidade_confirmada and estado["nivel_umidade"] < 1:
        msg = mensagem_registro(
            "💧 *ALERTA DE UMIDADE BAIXA*", f"umidade relativa do ar de *{umidade:g}%*", ocorrido_em_local
        )
        marcar_alerta_enviado(estado, "nivel_umidade", 1, msg, valor=umidade, unidade="%", ocorrido_em_local=ocorrido_em_local)

    rain_event_alerts.processar_leitura(
        chuva_leitura if validade.get("chuva") else None,
        chuva_hoje,
        ocorrido_em_local,
        limites_chuva(config),
        PUBLIC_BASE_URL,
        reset_confirmado=chuva_zerou_hoje,
    )
    if leitura:
        estado["vento_ultima_leitura"] = leitura.isoformat()
        estado["rajada_max_nuvem"] = rajada
        salvar_estado(estado)


def executar():
    log("🔄 Coletando dados da estação")
    try:
        dados = obter_dados()

        if not dados:
            log("⚠️ Sem dados")
            return

        if dados.get("leitura_repetida"):
            log(
                "Leitura da estacao ja persistida; processamento duplicado ignorado "
                f"(id={dados.get('leitura_bruta_id')})"
            )
            return

        leitura = parse_datetime(dados.get("station_data_hora_local"), assume_utc=False)
        estado = carregar_estado()
        anterior = parse_datetime(estado.get("vento_ultima_leitura"), assume_utc=False)
        if leitura is None or (anterior and leitura <= anterior):
            log("Leitura sem horário ou fora de ordem, ignorada no processamento de alertas.")
            return

        leitura_bruta_id = dados.get("leitura_bruta_id")
        chuva_leitura = dados.get("chuva_hoje")
        dados, data_leitura = preparar_dados_novo_dia(dados)

        temp = dados["temp"]
        sensacao = dados["sensacao"]
        umidade = dados["umidade"]
        uv = dados["uv"]
        rajada = dados["rajada"]
        rajada_max = dados.get("rajada_max", rajada)
        chuva_hoje = dados["chuva_hoje"]

        log(
            f"🌡 {temp}°C | 💧 {umidade}% | 💨 {rajada} km/h (Rajada) | 🌧 {chuva_hoje} mm | ☀️ UV: {uv}"
        )

        log(f"Rajada atual: {rajada} km/h | Rajada máxima do dia: {rajada_max} km/h")

        salvar_historico_clima(dados, leitura_bruta_id=leitura_bruta_id)
        log("💾 Histórico salvo antes de alertas e processamentos")

        acumulado = acumulados.atualizar_acumulado_diario(dados, data_leitura)
        rajada_corrigida = acumulado["rajada_max_corrigida"]
        chuva_corrigida = acumulado["chuva_total_corrigida"]
        log(
            "Acumulados corrigidos do dia: "
            f"rajada máxima {rajada_corrigida} km/h | chuva {chuva_corrigida} mm"
        )

        rajada_alerta = max(rajada, rajada_max, rajada_corrigida)
        if rajada_alerta != rajada:
            log(f"Usando rajada máxima do dia para alertas: {rajada_alerta} km/h")
        verificar_alertas(
            temp,
            sensacao,
            rajada_alerta,
            chuva_corrigida,
            umidade,
            uv,
            data_referencia=data_leitura,
            ocorrido_em_local=dados.get("station_data_hora_local"),
            validade_alertas=dados.get("validade_alertas"),
            chuva_leitura=chuva_leitura,
            dados_vento=dados,
            chuva_zerou_hoje=dados.get("chuva_zerou_hoje", False),
        )

    except Exception as e:
        log(f"❌ Erro {e}")


def salvar_resumo_diario_banco(data_ontem_str):
    log(f"💾 Salvando resumo diário definitivo de {data_ontem_str}...")
    conn = None
    try:
        conn = database.get_db()

        resumo = conn.execute(
            """
            SELECT 
                MIN(temp) as temp_min,
                MAX(temp) as temp_max,
                AVG(temp) as temp_media,
                MIN(umidade) as umidade_min,
                MAX(umidade) as umidade_max,
                MAX(vento_rajada) as vento_rajada_max,
                MAX(chuva_hoje) as chuva_total,
                MIN(pressao) as pressao_min,
                MAX(pressao) as pressao_max,
                MAX(uv) as uv_max
            FROM historico_clima
            WHERE COALESCE(substr(data_hora_local, 1, 10), date(data_hora)) = ?
        """,
            (data_ontem_str,),
        ).fetchone()
        acumulado = acumulados.obter_acumulado_diario(data_ontem_str)

        if resumo and resumo[0] is not None:
            vento_rajada_max = max(
                resumo[5] or 0,
                acumulado.get("rajada_max_corrigida", 0) if acumulado else 0,
            )
            chuva_total = max(
                resumo[6] or 0,
                acumulado.get("chuva_total_corrigida", 0) if acumulado else 0,
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO historico_diario (
                    data, temp_min, temp_max, temp_media, 
                    umidade_min, umidade_max, vento_rajada_max, 
                    chuva_total, pressao_min, pressao_max, uv_max
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    data_ontem_str,
                    resumo[0],
                    resumo[1],
                    round(resumo[2], 1),
                    resumo[3],
                    resumo[4],
                    vento_rajada_max,
                    chuva_total,
                    resumo[7],
                    resumo[8],
                    resumo[9],
                ),
            )
            conn.commit()
            log("✅ Resumo diário salvo com sucesso no banco!")

    except Exception as e:
        if conn:
            conn.rollback()
        log(f"❌ Erro ao salvar resumo no banco: {e}")
    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    configurar_logging()
    log("🚀 Updater iniciado")
    config = configuracao_alertas()
    logger.info("Limites de chuva por evento (mm): %s", limites_chuva(config))
    while True:
        executar()
        time.sleep(INTERVALO)
