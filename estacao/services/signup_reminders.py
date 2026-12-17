"""Confirmação de WhatsApp e expiração de cadastros pendentes."""
import logging
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import database
import time_utils
from config import public_url
from services.subscriber_security import reservar_envio
from signup_tokens import PRAZO_CADASTRO, emitir_link_curto, validade_segundos

try:
    CUIABA = ZoneInfo("America/Cuiaba")
except ZoneInfoNotFoundError:
    CUIABA = timezone(timedelta(hours=-4))

logger = logging.getLogger(__name__)
DIA = 86400


class Confirmacao(NamedTuple):
    numero: str
    link: str
    expira: int
    limite: int
    etapa: int
    nome: str


def excluir_expirados(conn, agora, telefone=None):
    """Executar em transação de escrita, inclusive antes de um novo cadastro."""
    expirados = conn.execute("""
        SELECT id, telefone_canonico FROM usuarios
        WHERE status_cadastro = 'pendente' AND confirmado_em IS NULL
          AND CAST(strftime('%s', criado_em) AS INTEGER) <= ?
          AND (? IS NULL OR telefone_canonico = ?)
    """, (agora - PRAZO_CADASTRO, telefone, telefone)).fetchall()
    for usuario in expirados:
        conn.execute("DELETE FROM cadastro_eventos WHERE usuario_id = ?", (usuario["id"],))
        conn.execute("""DELETE FROM usuarios WHERE id = ? AND status_cadastro = 'pendente'
                        AND confirmado_em IS NULL""", (usuario["id"],))
        conn.execute("""DELETE FROM cadastro_mensagens_controle WHERE telefone = ?
                        AND NOT EXISTS (SELECT 1 FROM usuarios WHERE telefone_canonico = ?
                                        AND duplicado_de IS NULL)""",
                     (usuario["telefone_canonico"], usuario["telefone_canonico"]))
        database.registrar_cadastro_evento(conn, "cadastro_expirado")
    return len(expirados)


def preparar_confirmacao(conn, usuario_id, agora, *, automatico=False):
    """Reservar e trocar o token na mesma transação, antes de chamar a rede."""
    usuario = conn.execute("""
        SELECT id, nome, telefone_canonico, criado_em, lembrete_etapa,
               confirmacao_expira FROM usuarios
        WHERE id = ? AND status_cadastro = 'pendente' AND confirmado_em IS NULL
          AND ativo = 1 AND duplicado_de IS NULL AND telefone_canonico IS NOT NULL
    """, (usuario_id,)).fetchone()
    if not usuario:
        return None
    criado = time_utils.parse_datetime(usuario["criado_em"])
    if not criado:
        return None
    inicio = int(criado.timestamp())
    limite = inicio + PRAZO_CADASTRO
    if agora >= limite:
        return None
    etapa = max(0, (agora - inicio) // DIA)
    if automatico and (etapa <= usuario["lembrete_etapa"]
                       or (usuario["confirmacao_expira"] or 0) > agora):
        return None
    numero = usuario["telefone_canonico"]
    if not reservar_envio(conn, numero, "confirmacao", agora=agora):
        return None
    expira = min(agora + validade_segundos(), limite)
    token = emitir_link_curto(conn, usuario_id, expira, etapa)
    if automatico:
        database.registrar_cadastro_evento(
            conn, f"lembrete_{etapa}_reservado", usuario_id=usuario_id,
        )
    return Confirmacao(numero, public_url(f"c/{token}"), expira, limite, etapa, usuario["nome"])


def enviar_link_confirmacao_whatsapp(numero, link, expira, limite, etapa, nome):
    from services.whatsapp_service import enviar_whatsapp

    prazo = datetime.fromtimestamp(expira, CUIABA).strftime("%d/%m às %H:%M")
    texto = "Confirme seu cadastro para receber nossos alertas meteorológicos."
    if etapa:
        primeiro = nome.split()[0] if nome.strip() else ""
        saudacao = f"Olá, {primeiro}! " if primeiro.isalpha() and len(primeiro) <= 32 else "Olá! "
        texto = saudacao + ("Você ainda não confirmou seu cadastro nos alertas meteorológicos."
                            if etapa == 1 else
                            "Este é o último lembrete para confirmar seu cadastro nos alertas meteorológicos.")
    aviso = ""
    if etapa == 2:
        fim = datetime.fromtimestamp(limite, CUIABA).strftime("%d/%m às %H:%M")
        aviso = (f"⚠️ Sem confirmação, seu cadastro será excluído automaticamente em {fim}. "
                 "Você poderá se cadastrar novamente.\n\n")
    enviar_whatsapp(numero, (
        "🌦️ *Estação Meteorológica EE São José*\n\n"
        f"{texto}\n\n👇 *Confirme seu cadastro*\n{link}\n\n"
        f"⏳ Link válido até {prazo} (horário de Cuiabá).\n\n"
        f"{aviso}Se você não solicitou este cadastro, ignore esta mensagem."
    ))


def processar_pendencias(pronta=True):
    """No máximo um envio por ciclo para não bloquear a fila de alertas."""
    with closing(database.get_db()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        instante = time_utils.agora_utc()
        agora = int(instante.timestamp())
        total = excluir_expirados(conn, agora)
        envio = None
        if pronta and 8 <= instante.astimezone(CUIABA).hour < 18:
            candidato = conn.execute("""
                SELECT id FROM usuarios
                WHERE status_cadastro = 'pendente' AND confirmado_em IS NULL
                  AND ativo = 1 AND duplicado_de IS NULL AND telefone_canonico IS NOT NULL
                  AND coalesce(confirmacao_expira, 0) <= ?
                  AND CAST(strftime('%s', criado_em) AS INTEGER) + (lembrete_etapa + 1) * ? <= ?
                ORDER BY criado_em, id LIMIT 1
            """, (agora, DIA, agora)).fetchone()
            if candidato:
                envio = preparar_confirmacao(conn, candidato["id"], agora, automatico=True)
        conn.commit()
        if total:
            logger.info("Cadastros pendentes excluídos após 72 horas: %d", total)
        if not envio:
            return
        # Uma confirmação ou edição pode ter ocorrido após a reserva.
        if not conn.execute("""
            SELECT 1 FROM usuarios WHERE id = ? AND status_cadastro = 'pendente'
              AND confirmado_em IS NULL AND ativo = 1 AND confirmacao_nonce = cadastro_nonce
              AND confirmacao_expira = ?
        """, (candidato["id"], envio.expira)).fetchone():
            return
        try:
            enviar_link_confirmacao_whatsapp(*envio)
            resultado = "enviado"
        except Exception:
            resultado = "falhou"
            logger.warning("Falha no envio do lembrete de confirmação")
        conn.execute("""
            INSERT INTO cadastro_eventos (acao, usuario_id)
            SELECT ?, id FROM usuarios WHERE id = ?
        """, (f"lembrete_{envio.etapa}_{resultado}", candidato["id"]))
        conn.commit()
