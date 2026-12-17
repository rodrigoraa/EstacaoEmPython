"""Fan-out compartilhado; a transação pertence ao chamador. Sem HTTP."""
import logging
import re
import sqlite3

from unsubscribe_tokens import telefone_com_codigo_pais

logger = logging.getLogger(__name__)
MOTIVO_NIVEL_SUPERIOR = "Substituído por alerta de nível superior do mesmo episódio."
NIVEIS = {"calor": 2, "frio": 3, "umidade": 2, "vento": 3}


def enfileirar_alerta_usuario(
    conn,
    usuario,
    telefone,
    mensagem,
    evento_id=None,
    prioridade=50,
):
    conn.execute(
        """
        INSERT INTO alertas_fila (
            usuario_id,
            nome,
            telefone,
            mensagem,
            status,
            tentativas,
            evento_id,
            prioridade
        ) VALUES (?, ?, ?, ?, 'pendente', 0, ?, ?)
        """,
        (
            usuario["id"],
            usuario["nome"],
            telefone,
            mensagem,
            evento_id,
            prioridade,
        ),
    )


def enfileirar_alerta(conn, mensagem, evento=None, *, montar_mensagem_alerta,
                      enfileirar_alerta_usuario=enfileirar_alerta_usuario, atomico=True,
                      destinatarios_permitidos=None):
    enfileirados = falhas = 0
    evento_id = evento.get("evento_id") if evento else None
    if evento:
        cursor_evento = conn.execute(
            """
            INSERT OR IGNORE INTO alertas_eventos (
                evento_id, data_referencia, tipo, nivel, valor, unidade,
                ocorrido_em_local, fonte, mensagem
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evento_id,
                evento["data_referencia"],
                evento["tipo"],
                evento["nivel"],
                evento.get("valor"),
                evento.get("unidade"),
                evento.get("ocorrido_em_local"),
                evento.get("fonte"),
                mensagem,
            ),
        )
        if cursor_evento.rowcount == 0:
            return {
                "total": 0,
                "enfileirados": 0,
                "falhas": 0,
                "duplicado": True,
            }

    usuarios = conn.execute(
        """
        SELECT id, nome, telefone
        FROM usuarios
        WHERE (ativo = 1 OR ativo IS NULL)
        AND receber_whatsapp = 1
        AND (status_cadastro = 'ativo' OR status_cadastro IS NULL)
        ORDER BY id
        """
    ).fetchall()

    for usuario in usuarios:
        telefone = telefone_com_codigo_pais(usuario["telefone"])
        if destinatarios_permitidos is not None and (usuario["id"], telefone) not in destinatarios_permitidos:
            continue
        mensagem_final = montar_mensagem_alerta(usuario, mensagem)

        try:
            enfileirar_alerta_usuario(
                conn,
                usuario,
                telefone,
                mensagem_final,
                evento_id=evento_id,
                prioridade=evento.get("prioridade", 50) if evento else 50,
            )
            enfileirados += 1
        except Exception as e:
            if atomico:
                raise
            if evento_id:
                if not conn.in_transaction:
                    raise  # O próprio SQLite desfez a transação do evento.
                erro = type(e).__name__
                conn.execute("""
                    INSERT INTO alertas_inclusoes
                        (evento_id, usuario_id, nome, telefone, mensagem, prioridade, erro)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (evento_id, usuario["id"], usuario["nome"], telefone, mensagem_final,
                      evento.get("prioridade", 50), erro))
                conn.execute("""
                    INSERT INTO alertas_envios (evento_id, usuario_id, nome, telefone, mensagem, status, erro)
                    VALUES (?, ?, ?, ?, ?, 'falha_inclusao', ?)
                """, (evento_id, usuario["id"], usuario["nome"], telefone, mensagem_final,
                      f"Inclusão na fila pendente de nova tentativa ({erro})."))
            falhas += 1
            logger.warning("Falha ao enfileirar alerta (%s)", type(e).__name__)

    if evento:
        status = "processando" if falhas else ("enfileirado" if enfileirados else "sem_destinatarios")
        conn.execute(
            """
            UPDATE alertas_eventos
            SET status = ?, destinatarios = ?, enfileirados = ?,
                falhas = ?, atualizado_em = CURRENT_TIMESTAMP
            WHERE evento_id = ?
            """,
            (status, enfileirados + falhas, enfileirados, falhas, evento_id),
        )
    return {"total": enfileirados + falhas, "enfileirados": enfileirados, "falhas": falhas}


def atualizar_evento(conn, evento_id):
    if not evento_id:
        return
    totais = conn.execute(
        """
        SELECT
            SUM(CASE WHEN status = 'enviado' THEN 1 ELSE 0 END) AS enviados,
            COUNT(*) AS enfileirados,
            SUM(CASE WHEN status = 'falhou' THEN 1 ELSE 0 END) AS falhas,
            SUM(CASE WHEN status = 'incerto' THEN 1 ELSE 0 END) AS incertos,
            SUM(CASE WHEN status = 'cancelado' THEN 1 ELSE 0 END) AS cancelados,
            SUM(CASE WHEN status IN ('pendente', 'reservado', 'enviando') THEN 1 ELSE 0 END) AS abertos
        FROM alertas_fila
        WHERE evento_id = ?
        """,
        (evento_id,),
    ).fetchone()
    enviados = int(totais["enviados"] or 0)
    faltantes = conn.execute(
        "SELECT COUNT(*) FROM alertas_inclusoes WHERE evento_id = ?", (evento_id,)
    ).fetchone()[0]
    falhas = int(totais["falhas"] or 0) + faltantes
    cancelados = int(totais["cancelados"] or 0)
    abertos = int(totais["abertos"] or 0)
    if totais["incertos"]:
        status = "aguardando_conferencia"
    elif abertos or faltantes:
        status = "processando"
    elif falhas:
        status = "concluido_com_falhas"
    elif cancelados:
        status = "concluido_com_cancelamentos" if enviados else "cancelado"
    else:
        status = "concluido"
    conn.execute(
        """
        UPDATE alertas_eventos
        SET enfileirados = ?, enviados = ?, falhas = ?, status = ?, atualizado_em = CURRENT_TIMESTAMP
        WHERE evento_id = ?
        """,
        (totais["enfileirados"], enviados, falhas, status, evento_id),
    )


def recuperar_inclusoes(conn, limite=50):
    """Executar dentro da reserva da fila, com bloqueio de escrita e sem rede."""
    alterados = set()
    linhas = conn.execute("""
        SELECT * FROM alertas_inclusoes WHERE proxima_tentativa_em <= CURRENT_TIMESTAMP
        ORDER BY proxima_tentativa_em, prioridade DESC, rowid LIMIT ?
    """, (limite,)).fetchall()
    for linha in linhas:
        chave = (linha["evento_id"], linha["usuario_id"])
        existe = conn.execute(
            "SELECT 1 FROM alertas_fila WHERE evento_id = ? AND usuario_id = ?", chave
        ).fetchone()
        if not existe:
            try:
                enfileirar_alerta_usuario(
                    conn, {"id": linha["usuario_id"], "nome": linha["nome"]},
                    linha["telefone"], linha["mensagem"], linha["evento_id"], linha["prioridade"],
                )
            except sqlite3.Error as erro:
                if not conn.in_transaction:
                    raise
                atraso = (60, 300, 900, 1800)[min(linha["tentativas"] - 1, 3)]
                conn.execute("""
                    UPDATE alertas_inclusoes SET tentativas = tentativas + 1, erro = ?,
                        proxima_tentativa_em = datetime('now', ?)
                    WHERE evento_id = ? AND usuario_id = ?
                """, (type(erro).__name__, f"+{atraso} seconds", *chave))
                continue
        conn.execute("DELETE FROM alertas_inclusoes WHERE evento_id = ? AND usuario_id = ?", chave)
        alterados.add(linha["evento_id"])
    for evento_id in alterados:
        cancelar_niveis_inferiores(conn, evento_id)
        atualizar_evento(conn, evento_id)


def conferir_envio(conn, fila_id, tentativas, decisao):
    """Resolve uma única tentativa incerta, inclusive com duas abas abertas."""
    if decisao not in {"enviado", "reenviar"}:
        return False
    conn.execute("BEGIN IMMEDIATE")
    item = conn.execute("""
        SELECT * FROM alertas_fila WHERE id=? AND status='incerto' AND tentativas=?
    """, (fila_id, tentativas)).fetchone()
    if not item:
        conn.rollback()
        return False
    confirmado = decisao == "enviado"
    conn.execute("""
        UPDATE alertas_fila SET status=?, erro=NULL, erro_permanente=0,
            enviado_em=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE NULL END,
            proxima_tentativa_em=NULL, atualizado_em=CURRENT_TIMESTAMP WHERE id=?
    """, ("enviado" if confirmado else "pendente", confirmado, fila_id))
    conn.execute("""
        INSERT INTO alertas_envios (usuario_id,nome,telefone,mensagem,evento_id,status,erro)
        SELECT usuario_id,nome,telefone,mensagem,evento_id,?,? FROM alertas_fila WHERE id=?
    """, ("enviado" if confirmado else "reenfileirado",
          "Envio confirmado pelo administrador." if confirmado else "Nova tentativa autorizada pelo administrador.",
          fila_id))
    atualizar_evento(conn, item["evento_id"])
    conn.commit()
    return True


def _ciclo(evento_id):
    partes = re.fullmatch(r"(\d{4}-\d{2}-\d{2}):([a-z]+):([1-3]):(\d+)", evento_id or "")
    if partes and partes[2] in NIVEIS:
        return partes[1], partes[2], int(partes[3]), partes[4]


def cancelar_niveis_inferiores(conn, evento_id):
    ciclo = _ciclo(evento_id)
    if not ciclo:
        return
    dia, tipo, nivel, numero = ciclo
    anteriores = [f"{dia}:{tipo}:{n}:{numero}" for n in range(1, nivel)]
    cancelar_pendentes(conn, anteriores, MOTIVO_NIVEL_SUPERIOR, substituto=evento_id)


def motivo_nivel_superior(conn, item):
    """Revalidar também itens recuperados após falha ou reinício do worker."""
    ciclo = _ciclo(item["evento_id"])
    if not ciclo:
        return None
    dia, tipo, nivel, numero = ciclo
    for n in range(nivel + 1, NIVEIS[tipo] + 1):
        if conn.execute("""
            SELECT 1 FROM alertas_fila WHERE evento_id = ? AND usuario_id = ?
        """, (f"{dia}:{tipo}:{n}:{numero}", item["usuario_id"])).fetchone():
            return MOTIVO_NIVEL_SUPERIOR
    return None


def cancelar_pendentes(conn, ids, motivo, *, substituto=None):
    # Uma falha parcial ao criar o aviso superior não deve deixar alguém sem aviso.
    condicao = """evento_id = ? AND (
        status = 'pendente' OR (status = 'falhou' AND COALESCE(erro_permanente, 0) = 0
            AND COALESCE(tentativas, 0) < COALESCE(max_tentativas, 4))
    )"""
    if substituto:
        condicao += """ AND usuario_id IN (
            SELECT usuario_id FROM alertas_fila WHERE evento_id = ?
        )"""
    for evento_id in ids:
        parametros = (motivo, evento_id, substituto) if substituto else (motivo, evento_id)
        conn.execute(
            f"""
            INSERT INTO alertas_envios (
                usuario_id, nome, telefone, status, mensagem, erro, evento_id
            )
            SELECT usuario_id, nome, telefone, 'cancelado', mensagem, ?, evento_id
            FROM alertas_fila
            WHERE {condicao}
            """,
            parametros,
        )
        cancelados = conn.execute(
            f"""
            UPDATE alertas_fila
            SET status = 'cancelado', erro = ?, erro_permanente = 1,
                proxima_tentativa_em = NULL, atualizado_em = CURRENT_TIMESTAMP
            WHERE {condicao}
            """,
            parametros,
        )
        if cancelados.rowcount:
            atualizar_evento(conn, evento_id)
