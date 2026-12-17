"""Estado e avisos de chuva por evento, independentes do acumulado do painel."""

import json
import math
from datetime import timedelta

import database
from services import alert_queue_service
from time_utils import para_local


CHAVE_ESTADO = "chuva_evento_alertas"
PREFIXO_EVENTO = "chuva-evento:"
TEMPO_SECO = timedelta(hours=1)
LACUNA_MAXIMA = timedelta(minutes=10)
PREFIXO_FIM = "chuva-fim:"
MOTIVO_LACUNA = "Coleta interrompida. Não foi possível confirmar a continuidade da chuva."
MOTIVO_NOVA_CHUVA = "Encerramento cancelado porque começou uma nova chuva."
MOTIVO_FIM = "Chuva encerrada após uma hora sem precipitação registrada."
AVISOS = (
    ("🟡", "ATENÇÃO", "CHUVA FORTE", "Fique atento às condições do tempo e redobre os cuidados ao dirigir.", 50),
    ("🟠", "ALERTA", "CHUVA INTENSA", "Atenção a possíveis alagamentos. Evite atravessar vias alagadas.", 80),
    ("🔴", "ALERTA ELEVADO", "CHUVA VOLUMOSA", "Evite áreas sujeitas a alagamentos e mantenha distância de córregos e enxurradas.", 100),
    ("🔴", "ALERTA SEVERO", "CHUVA VOLUMOSA", "Evite deslocamentos desnecessários e procure um local seguro em caso de alagamento.", 120),
    ("🟣", "ALERTA EXTREMO", "CHUVA VOLUMOSA", "Não atravesse áreas alagadas. Siga as orientações da Defesa Civil.", 140),
)
MOTIVO_SUBSTITUICAO = "Substituído por um alerta mais grave da mesma chuva."


def incremento_do_contador(estado, horario, leitura, reset_confirmado):
    contador = estado.get("contador")
    dia = horario.date().isoformat()
    if estado.get("data_contador") != dia:
        estado["data_contador"] = dia
        if reset_confirmado and contador is not None:
            # A mínima diária comprova o reset mesmo quando já choveu mais que ontem.
            contador = 0
        estado["aguardando_reset"] = bool(contador)
        estado.pop("contador_menor", None)

    menor = estado.pop("contador_menor", None)
    if contador is None:
        # O primeiro contador pode incluir chuva anterior à ativação dos alertas.
        incremento = None
    elif leitura >= contador:
        incremento = leitura - contador
    elif estado.get("aguardando_reset"):
        # A estação pode demorar para zerar o contador após a meia-noite.
        estado["aguardando_reset"] = False
        incremento = leitura
    elif menor is not None and leitura >= menor:
        # Duas leituras no contador menor confirmam a nova referência.
        incremento = leitura - menor
    else:
        # Fora da virada do dia, uma oscilação isolada não representa chuva.
        estado["contador_menor"] = leitura
        return None

    estado["contador"] = leitura
    return round(incremento, 1) if incremento is not None else None


def atualizar_evento_de_chuva(estado, horario, leitura, reset_confirmado):
    anterior = para_local(estado.get("ultima_leitura_em"))
    if anterior and horario <= anterior:
        return False, None, None

    # O estado antigo só registrava o início da pausa. Preservá-lo antes
    # que uma lacuna ou leitura inválida reinicie a contagem de tempo seco.
    if estado.get("inicio") and estado.get("seco_desde"):
        estado.setdefault("ultima_chuva_em", estado["seco_desde"])
    # Uma leitura inválida não pode encurtar o intervalo sem medições válidas.
    estado.setdefault("contador_em", estado.get("ultima_leitura_em"))
    referencia = para_local(estado.get("contador_em"))
    estado["ultima_leitura_em"] = horario.isoformat()
    if leitura is None or not math.isfinite(leitura) or leitura < 0:
        estado["seco_desde"] = None
        estado.pop("contador_menor", None)
        return False, None, None

    primeiro = estado.get("contador") is None
    incremento = incremento_do_contador(estado, horario, leitura, reset_confirmado)
    if primeiro or incremento is not None:
        estado["contador_em"] = horario.isoformat()
    if incremento is None:
        estado["seco_desde"] = None
        return False, None, None

    if referencia and horario - referencia > LACUNA_MAXIMA:
        # O contador informa o volume, mas não a distribuição da chuva no período.
        # Uma hora sem incremento também separa episódios, sem inferir um horário de fim.
        if incremento > 0 or (estado.get("inicio") and horario - referencia >= TEMPO_SECO):
            estado.update(inicio=None, volume=0, nivel=0, seco_desde=None,
                          interrupcao_em=horario.isoformat())
            if incremento > 0:
                estado.update(ultima_chuva_em=None, recuperacao_em=horario.isoformat())
            return False, None, (referencia, incremento)

    encerrado = None
    seco_desde = para_local(estado.get("seco_desde"))
    pausa_observada = seco_desde and anterior and horario - anterior <= LACUNA_MAXIMA
    if estado.get("inicio") and pausa_observada and horario - seco_desde >= TEMPO_SECO:
        encerrado = dict(estado, incremento_seguinte=incremento)
        estado.update(inicio=None, volume=0, nivel=0, seco_desde=None)

    if incremento > 0:
        if not estado.get("inicio"):
            anterior_chuva = para_local(estado.get("ultima_chuva_em") or estado.get("recuperacao_em"))
            estado.update(inicio=horario.isoformat(), volume=0, nivel=0,
                          nova_chuva=bool(anterior_chuva and anterior_chuva.date() == horario.date()))
        estado["ultima_chuva_em"] = horario.isoformat()
        estado["volume"] = round(estado["volume"] + incremento, 1)
        estado["seco_desde"] = horario.isoformat()
    elif estado.get("inicio") and not pausa_observada:
        estado["seco_desde"] = horario.isoformat()

    return bool(estado.get("inicio")), encerrado, None


def motivo_substituicao(conn, evento_id):
    if evento_id and evento_id.startswith(PREFIXO_FIM):
        # Cobre envios que estavam em andamento quando voltou a chover.
        row = conn.execute("""
            SELECT e.ocorrido_em_local, s.valor_json FROM alertas_eventos e
            JOIN estado_alertas s ON s.chave = ? WHERE e.evento_id = ?
        """, (CHAVE_ESTADO, evento_id)).fetchone()
        if row:
            estado = json.loads(row["valor_json"])
            fim = para_local(row["ocorrido_em_local"])
            if fim and any(t and t >= fim for t in (
                para_local(estado.get("ultima_chuva_em")), para_local(estado.get("recuperacao_em"))
            )):
                return MOTIVO_NOVA_CHUVA
        return None
    if not evento_id or not evento_id.startswith(PREFIXO_EVENTO):
        return None

    episodio, _, nivel = evento_id.rpartition(":")
    inicio = episodio[len(PREFIXO_EVENTO):]
    row = conn.execute("SELECT valor_json FROM estado_alertas WHERE chave = ?", (CHAVE_ESTADO,)).fetchone()
    if row:
        retomada = para_local(json.loads(row[0]).get("interrupcao_em"))
        instante = para_local(inicio)
        if retomada and instante and instante < retomada:
            return MOTIVO_LACUNA
    if conn.execute(
        "SELECT 1 FROM alertas_eventos WHERE evento_id = ?", (PREFIXO_FIM + inicio,)
    ).fetchone():
        return MOTIVO_FIM
    for superior in range(int(nivel) + 1, len(AVISOS) + 1):
        if conn.execute(
            "SELECT 1 FROM alertas_eventos WHERE evento_id = ?", (f"{episodio}:{superior}",)
        ).fetchone():
            return MOTIVO_SUBSTITUICAO
    return None


def formatar_volume(volume):
    return f"{volume:.1f}".replace(".", ",") + " mm"


def formatar_hora(instante, referencia):
    formato = "%Hh%M" if instante.date() == referencia.date() else "%Hh%M de %d/%m"
    return instante.strftime(formato)


def montar_boletim(estado, horario, total_hoje, nivel, link):
    inicio = para_local(estado["inicio"])
    volume = formatar_volume(estado["volume"])
    if nivel:
        cor, titulo, descricao, texto, _ = AVISOS[nivel - 1]
        if estado.get("nova_chuva") and not estado["nivel"]:
            descricao = "NOVA " + descricao
        cabecalho = f"{cor} *{titulo} | {descricao}*"
        fim = horario
    else:
        cabecalho = "🟢 *CHUVA ENCERRADA*"
        fim = para_local(estado["ultima_chuva_em"])
        texto = "A estação confirmou uma hora sem chuva após esse evento."
    minutos = int((fim - inicio).total_seconds() // 60)
    horas, resto = divmod(minutos, 60)
    duracao = f"{horas}h{resto:02d}" if horas else f"{minutos} min"
    if minutos == 0:
        duracao = "menos de 1 min"

    linhas = [cabecalho, "", "📍 Distrito de São José • Vicentina/MS", ""]
    if estado.get("nova_chuva") or inicio.date() != horario.date():
        legenda = "na chuva atual" if nivel else "nesta chuva"
        linhas.append(f"🌧️ *{volume} {legenda}*")
        linhas.append(f"📊 Acumulado do dia: *{formatar_volume(total_hoje)}*")
    else:
        linhas.append(f"🌧️ *{volume} acumulados*")
    linhas.extend(["", f"🕐 Início: {formatar_hora(inicio, horario)}"])
    if not nivel:
        linhas.append(f"🕐 Término: {formatar_hora(fim, horario)}")
    linhas.extend([f"⏱️ Duração: {duracao}", "", texto, "", f"🔗 {link}"])
    return "\n".join(linhas)


def enfileirar_boletim(conn, estado, horario, total_hoje, nivel, link):
    """Nível zero identifica o encerramento, sem alterar os limites de chuva."""
    database.garantir_tabela_alertas_eventos(conn)
    database.garantir_tabela_alertas_fila(conn)
    database.garantir_tabela_alertas_envios(conn)
    episodio = PREFIXO_EVENTO + estado["inicio"]
    ids = [f"{episodio}:{i}" for i in range(1, estado["nivel"] + 1)]
    permitidos = None
    if nivel:
        evento_id = f"{episodio}:{nivel}"
        prioridade = AVISOS[nivel - 1][-1]
    else:
        evento_id = PREFIXO_FIM + estado["inicio"]
        prioridade = 50
        # Apenas números com envio confirmado na própria chuva, ainda inscritos.
        permitidos = set()
        for anterior in ids:
            permitidos.update((r["usuario_id"], r["telefone"]) for r in conn.execute(
                "SELECT usuario_id, telefone FROM alertas_fila WHERE evento_id = ? AND status = 'enviado'",
                (anterior,),
            ))

    mensagem = montar_boletim(estado, horario, total_hoje, nivel, link)
    alert_queue_service.enfileirar_alerta(
        conn, mensagem,
        evento={
            "evento_id": evento_id,
            "data_referencia": horario.date().isoformat(),
            "tipo": "chuva" if nivel else "chuva_encerrada",
            "nivel": nivel,
            "valor": estado["volume"],
            "unidade": "mm",
            "ocorrido_em_local": horario.isoformat(),
            "fonte": "ambientweather",
            "prioridade": prioridade,
        },
        montar_mensagem_alerta=lambda usuario, texto: texto,
        destinatarios_permitidos=permitidos,
    )
    alert_queue_service.cancelar_pendentes(conn, ids, MOTIVO_SUBSTITUICAO if nivel else MOTIVO_FIM)


def enfileirar_informativo(conn, anterior, horario, volume, total_hoje, link):
    if anterior.date() != horario.date():
        # O contador diário não recupera o restante do dia anterior.
        anterior = horario.replace(hour=0, minute=0, second=0, microsecond=0)
    quantidade = f"*{formatar_volume(volume)} de chuva*" if volume != total_hoje else "chuva"
    mensagem = (
        "🌧️ *INFORMATIVO METEOROLÓGICO*\n\n"
        f"A estação meteorológica registrou {quantidade} entre {anterior:%Hh%M} e {horario:%Hh%M}.\n\n"
        f"📊 *Acumulado total do dia: {formatar_volume(total_hoje)}*\n\n"
        "📍 Distrito de São José – Vicentina/MS\n\n"
        f"Para mais informações, acesse:\n{link}"
    )
    alert_queue_service.enfileirar_alerta(
        conn, mensagem,
        evento={
            "evento_id": f"chuva-retomada:{horario.isoformat()}",
            "data_referencia": horario.date().isoformat(),
            "tipo": "chuva_retrospectiva", "nivel": 0,
            "valor": volume, "unidade": "mm", "fonte": "ambientweather",
            "ocorrido_em_local": None, "prioridade": 40,
        },
        montar_mensagem_alerta=lambda usuario, texto: texto,
    )


def processar_leitura(leitura, total_hoje, ocorrido_em_local, limites, link, *, reset_confirmado=False):
    horario = para_local(ocorrido_em_local, assume_utc=False)
    if not horario:
        return

    conn = database.get_db()
    try:
        database.garantir_tabela_estado_alertas(conn)
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT valor_json FROM estado_alertas WHERE chave = ?", (CHAVE_ESTADO,)
        ).fetchone()
        estado = json.loads(row["valor_json"]) if row else {}
        inicio_anterior = estado.get("inicio")
        nivel_anterior = estado.get("nivel", 0)
        ativo, encerrado, recuperacao = atualizar_evento_de_chuva(
            estado, horario, leitura, reset_confirmado
        )
        if recuperacao:
            anterior, volume = recuperacao
            ids = [f"{PREFIXO_EVENTO}{inicio_anterior}:{i}" for i in range(1, nivel_anterior + 1)]
            alert_queue_service.cancelar_pendentes(conn, ids, MOTIVO_LACUNA)
            if volume > 0 and volume >= limites[0]:
                enfileirar_informativo(conn, anterior, horario, volume, total_hoje, link)
        if encerrado and encerrado["nivel"]:
            total_anterior = max(0, total_hoje - encerrado["incremento_seguinte"])
            enfileirar_boletim(conn, encerrado, horario, total_anterior, 0, link)
        if (recuperacao and recuperacao[1] > 0) or (ativo and estado["inicio"] == horario.isoformat()):
            # Basta o primeiro incremento do novo episódio, mesmo abaixo de 30 mm.
            ids = [r[0] for r in conn.execute("""
                SELECT DISTINCT evento_id FROM alertas_fila
                WHERE evento_id LIKE 'chuva-fim:%' AND status IN ('pendente', 'falhou')
            """)]
            alert_queue_service.cancelar_pendentes(conn, ids, MOTIVO_NOVA_CHUVA)
        if ativo:
            nivel = max((i for i, limite in enumerate(limites, 1)
                         if estado["volume"] >= limite), default=0)
            if nivel > estado["nivel"]:
                enfileirar_boletim(conn, estado, horario, total_hoje, nivel, link)
                estado["nivel"] = nivel
        conn.execute(
            """
            INSERT INTO estado_alertas (chave, valor_json) VALUES (?, ?)
            ON CONFLICT(chave) DO UPDATE SET
                valor_json = excluded.valor_json, atualizado_em = CURRENT_TIMESTAMP
            """,
            (CHAVE_ESTADO, json.dumps(estado)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
