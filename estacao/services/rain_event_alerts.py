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
AVISOS = (
    ("🟡 Atenção", "Fique atento às condições do tempo.", 50),
    ("🟠 Alerta", "Atenção a possíveis alagamentos.", 80),
    ("🔴 Alerta reforçado", "Evite áreas de risco e mantenha-se seguro.", 100),
    ("🔴 Alerta elevado", "Risco de alagamentos. Priorize sua segurança.", 120),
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
        return False

    estado["ultima_leitura_em"] = horario.isoformat()
    if leitura is None or not math.isfinite(leitura) or leitura < 0:
        estado["seco_desde"] = None
        estado.pop("contador_menor", None)
        return False

    incremento = incremento_do_contador(estado, horario, leitura)
    if incremento is None:
        estado["seco_desde"] = None
        return False

    seco_desde = para_local(estado.get("seco_desde"))
    pausa_observada = seco_desde and anterior and horario - anterior <= LACUNA_MAXIMA
    if estado.get("inicio") and pausa_observada and horario - seco_desde >= TEMPO_SECO:
        estado.update(inicio=None, volume=0, nivel=0, seco_desde=None)

    if incremento > 0:
        if not estado.get("inicio"):
            estado.update(inicio=horario.isoformat(), volume=0, nivel=0)
        estado["volume"] = round(estado["volume"] + incremento, 1)
        estado["seco_desde"] = horario.isoformat()
    elif estado.get("inicio") and not pausa_observada:
        estado["seco_desde"] = horario.isoformat()

    return bool(estado.get("inicio"))


def motivo_substituicao(conn, evento_id):
    if not evento_id or not evento_id.startswith(PREFIXO_EVENTO):
        return None

    episodio, _, nivel = evento_id.rpartition(":")
    for superior in range(int(nivel) + 1, len(AVISOS) + 1):
        if conn.execute(
            "SELECT 1 FROM alertas_eventos WHERE evento_id = ?", (f"{episodio}:{superior}",)
        ).fetchone():
            return MOTIVO_SUBSTITUICAO
    return None


def cancelar_inferiores(conn, evento_id, nivel):
    episodio = evento_id.rsplit(":", 1)[0]
    for anterior in range(1, nivel):
        inferior = f"{episodio}:{anterior}"
        conn.execute(
            """
            INSERT INTO alertas_envios (
                usuario_id, nome, telefone, status, mensagem, erro, evento_id
            )
            SELECT usuario_id, nome, telefone, 'cancelado', mensagem, ?, evento_id
            FROM alertas_fila
            WHERE evento_id = ? AND status IN ('pendente', 'falhou')
            """,
            (MOTIVO_SUBSTITUICAO, inferior),
        )
        cancelados = conn.execute(
            """
            UPDATE alertas_fila
            SET status = 'cancelado', erro = ?, erro_permanente = 1,
                proxima_tentativa_em = NULL, atualizado_em = CURRENT_TIMESTAMP
            WHERE evento_id = ? AND status IN ('pendente', 'falhou')
            """,
            (MOTIVO_SUBSTITUICAO, inferior),
        )
        if cancelados.rowcount:
            alert_queue_service.atualizar_evento(conn, inferior)


def enfileirar_aviso(conn, estado, horario, total_hoje, limites, montar_mensagem_alerta):
    volume = estado["volume"]
    nivel = max((indice for indice, limite in enumerate(limites, 1) if volume >= limite), default=0)
    if nivel <= estado["nivel"]:
        return

    database.garantir_tabela_alertas_eventos(conn)
    database.garantir_tabela_alertas_fila(conn)
    database.garantir_tabela_alertas_envios(conn)

    inicio = para_local(estado["inicio"])
    desde = inicio.strftime("%Hh%M")
    if inicio.date() != horario.date():
        desde += inicio.strftime(" de %d/%m")
    titulo, orientacao, prioridade = AVISOS[nivel - 1]
    mensagem = (
        f"*{titulo}*\n"
        f"A chuva que começou às {desde} já acumula *{volume:g} mm*."
    )
    if round(total_hoje, 1) != volume:
        mensagem += f"\nO total de chuva hoje é de *{total_hoje:g} mm*."
    mensagem += f"\n{orientacao}"

    evento_id = f"{PREFIXO_EVENTO}{estado['inicio']}:{nivel}"
    alert_queue_service.enfileirar_alerta(
        conn,
        mensagem,
        evento={
            "evento_id": evento_id,
            "data_referencia": horario.date().isoformat(),
            "tipo": "chuva",
            "nivel": nivel,
            "valor": volume,
            "unidade": "mm",
            "ocorrido_em_local": horario.isoformat(),
            "fonte": "ambientweather",
            "prioridade": prioridade,
        },
        montar_mensagem_alerta=montar_mensagem_alerta,
    )
    cancelar_inferiores(conn, evento_id, nivel)
    estado["nivel"] = nivel


def processar_leitura(leitura, total_hoje, ocorrido_em_local, limites, montar_mensagem_alerta):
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
        if atualizar_evento_de_chuva(estado, horario, leitura):
            enfileirar_aviso(conn, estado, horario, total_hoje, limites, montar_mensagem_alerta)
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
