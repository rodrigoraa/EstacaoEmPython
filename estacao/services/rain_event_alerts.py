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
MOTIVO_FIM = "Chuva encerrada após uma hora sem precipitação registrada."
AVISOS = (
    ("🟡", "ATENÇÃO", "CHUVA FORTE", "Fique atento às condições do tempo e redobre os cuidados ao dirigir.", 50),
    ("🟠", "ALERTA", "CHUVA INTENSA", "Atenção a possíveis alagamentos. Evite atravessar vias alagadas.", 80),
    ("🔴", "ALERTA ELEVADO", "CHUVA VOLUMOSA", "Evite áreas sujeitas a alagamentos e mantenha distância de córregos e enxurradas.", 100),
    ("🔴", "ALERTA SEVERO", "CHUVA VOLUMOSA", "Evite deslocamentos desnecessários e procure um local seguro em caso de alagamento.", 120),
    ("🟣", "ALERTA EXTREMO", "CHUVA VOLUMOSA", "Não atravesse áreas alagadas. Siga as orientações da Defesa Civil.", 140),
)
MOTIVO_SUBSTITUICAO = "Substituído por um alerta mais grave da mesma chuva."


def incremento_do_contador(estado, horario, leitura):
    contador = estado.get("contador")
    dia = horario.date().isoformat()
    if estado.get("data_contador") != dia:
        estado["data_contador"] = dia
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


def atualizar_evento_de_chuva(estado, horario, leitura):
    anterior = para_local(estado.get("ultima_leitura_em"))
    if anterior and horario <= anterior:
        return False, None

    # O estado antigo só registrava o início da pausa. Preservá-lo antes
    # que uma lacuna ou leitura inválida reinicie a contagem de tempo seco.
    if estado.get("inicio") and estado.get("seco_desde"):
        estado.setdefault("ultima_chuva_em", estado["seco_desde"])
    estado["ultima_leitura_em"] = horario.isoformat()
    if leitura is None or not math.isfinite(leitura) or leitura < 0:
        estado["seco_desde"] = None
        estado.pop("contador_menor", None)
        return False, None

    incremento = incremento_do_contador(estado, horario, leitura)
    if incremento is None:
        estado["seco_desde"] = None
        return False, None

    encerrado = None
    seco_desde = para_local(estado.get("seco_desde"))
    pausa_observada = seco_desde and anterior and horario - anterior <= LACUNA_MAXIMA
    if estado.get("inicio") and pausa_observada and horario - seco_desde >= TEMPO_SECO:
        encerrado = dict(estado, incremento_seguinte=incremento)
        estado.update(inicio=None, volume=0, nivel=0, seco_desde=None)

    if incremento > 0:
        if not estado.get("inicio"):
            anterior_chuva = para_local(estado.get("ultima_chuva_em"))
            estado.update(inicio=horario.isoformat(), volume=0, nivel=0,
                          nova_chuva=bool(anterior_chuva and anterior_chuva.date() == horario.date()))
        estado["ultima_chuva_em"] = horario.isoformat()
        estado["volume"] = round(estado["volume"] + incremento, 1)
        estado["seco_desde"] = horario.isoformat()
    elif estado.get("inicio") and not pausa_observada:
        estado["seco_desde"] = horario.isoformat()

    return bool(estado.get("inicio")), encerrado


def motivo_substituicao(conn, evento_id):
    if not evento_id or not evento_id.startswith(PREFIXO_EVENTO):
        return None

    episodio, _, nivel = evento_id.rpartition(":")
    inicio = episodio[len(PREFIXO_EVENTO):]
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


def cancelar_pendentes(conn, ids, motivo):
    for evento_id in ids:
        conn.execute(
            """
            INSERT INTO alertas_envios (
                usuario_id, nome, telefone, status, mensagem, erro, evento_id
            )
            SELECT usuario_id, nome, telefone, 'cancelado', mensagem, ?, evento_id
            FROM alertas_fila
            WHERE evento_id = ? AND status IN ('pendente', 'falhou')
            """,
            (motivo, evento_id),
        )
        cancelados = conn.execute(
            """
            UPDATE alertas_fila
            SET status = 'cancelado', erro = ?, erro_permanente = 1,
                proxima_tentativa_em = NULL, atualizado_em = CURRENT_TIMESTAMP
            WHERE evento_id = ? AND status IN ('pendente', 'falhou')
            """,
            (motivo, evento_id),
        )
        if cancelados.rowcount:
            alert_queue_service.atualizar_evento(conn, evento_id)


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
    linhas.extend([f"⏱️ Duração: {duracao}", "", texto, "",
                   f"🕒 Atualizado às {horario:%Hh%M}", f"🔗 {link}"])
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
    cancelar_pendentes(conn, ids, MOTIVO_SUBSTITUICAO if nivel else MOTIVO_FIM)


def processar_leitura(leitura, total_hoje, ocorrido_em_local, limites, link):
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
        ativo, encerrado = atualizar_evento_de_chuva(estado, horario, leitura)
        if encerrado and encerrado["nivel"]:
            total_anterior = max(0, total_hoje - encerrado["incremento_seguinte"])
            enfileirar_boletim(conn, encerrado, horario, total_anterior, 0, link)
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
