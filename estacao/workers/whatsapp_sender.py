import argparse
import os
import logging
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

load_dotenv(os.path.join(BASE_DIR, ".env"), encoding="utf-8")
load_dotenv(encoding="utf-8")

import database
from services.alert_queue_service import atualizar_evento, motivo_nivel_superior, recuperar_inclusoes
from services.signup_reminders import processar_pendencias
from services.rain_event_alerts import motivo_substituicao
from services.whatsapp_service import EnvioIncerto, enviar_whatsapp, verificar_prontidao_evolution
from time_utils import agora_utc, parse_datetime
from config import env_int, nowcasting_config, numero_alerta_valido
from logging_utils import configurar_logging, mascarar_nome, mascarar_telefone
from unsubscribe_tokens import telefone_com_codigo_pais


INTERVALO_ENVIO_USUARIOS = env_int("INTERVALO_ENVIO_USUARIOS", 20)
INTERVALO_ENVIO_VENTO = env_int("INTERVALO_ENVIO_VENTO", 10)
INTERVALO_SEM_FILA = env_int("INTERVALO_WHATSAPP_SEM_FILA", 5)
ENVIANDO_EXPIRADO_MINUTOS = max(1, env_int("WHATSAPP_ENVIANDO_EXPIRADO_MINUTOS", 10))
WHATSAPP_WORKERS = max(1, env_int("WHATSAPP_WORKERS", 3))
MAX_TENTATIVAS = max(1, env_int("WHATSAPP_MAX_TENTATIVAS", 4))
ATRASOS_RETRY = (60, 300, 900, 1800)
logger = logging.getLogger(__name__)


def log(mensagem):
    logger.info(mensagem)


def garantir_estruturas(conn):
    database.garantir_tabela_alertas_fila(conn)
    database.garantir_tabela_alertas_envios(conn)
    database.garantir_tabela_alertas_eventos(conn)
    conn.commit()


def reivindicar_proximo_envio(conn, retry_failed=False):
    garantir_estruturas(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        recuperar_inclusoes(conn)
        # O processo pode cair depois do aceite remoto e antes do commit local.
        # Registre a incerteza antes de reagendar uma transmissão interrompida.
        expiracao = f"-{ENVIANDO_EXPIRADO_MINUTOS} minutes"
        interrompidos = conn.execute("""
            SELECT * FROM alertas_fila WHERE status = 'enviando'
            AND atualizado_em <= datetime('now', ?) LIMIT 50
        """, (expiracao,)).fetchall()
        for item in interrompidos:
            marcar_incerto(conn, item, "Envio interrompido sem confirmação local.")
        condicoes = [
            "(alertas_fila.status = 'pendente' AND (proxima_tentativa_em IS NULL "
            "OR proxima_tentativa_em <= CURRENT_TIMESTAMP))",
            "(alertas_fila.status = 'reservado' "
            "AND alertas_fila.atualizado_em <= datetime('now', ?))",
        ]
        parametros = [expiracao]
        if retry_failed:
            condicoes.append(
                "(alertas_fila.status = 'falhou' "
                "AND COALESCE(alertas_fila.erro_permanente, 0) = 0 "
                "AND COALESCE(alertas_fila.tentativas, 0) "
                "< COALESCE(alertas_fila.max_tentativas, ?))"
            )
            parametros.append(MAX_TENTATIVAS)

        row = conn.execute(
            f"""
            SELECT alertas_fila.*,
                   evento.tipo AS evento_tipo,
                   evento.nivel AS evento_nivel,
                   evento.ocorrido_em_local AS evento_ocorrido_em_local
            FROM alertas_fila
            LEFT JOIN alertas_eventos evento
              ON evento.evento_id = alertas_fila.evento_id
            WHERE {" OR ".join(condicoes)}
            ORDER BY COALESCE(prioridade, 50) DESC,
                     alertas_fila.atualizado_em,
                     COALESCE(alertas_fila.tentativas, 0) > 0,
                     alertas_fila.id
            LIMIT 1
            """,
            parametros,
        ).fetchone()

        if not row:
            conn.commit()
            return None

        conn.execute(
            """
            UPDATE alertas_fila
            SET status = 'reservado',
                tentativas = COALESCE(tentativas, 0) + 1,
                erro = NULL,
                atualizado_em = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (row["id"],),
        )
        conn.commit()
        return row
    except Exception:
        conn.rollback()
        raise


def iniciar_transmissao(conn, item):
    """Só o dono da tentativa atual pode atravessar a fronteira de envio."""
    atualizado = conn.execute("""
        UPDATE alertas_fila SET status='enviando', atualizado_em=CURRENT_TIMESTAMP
        WHERE id=? AND status='reservado' AND tentativas=?
    """, (item["id"], (item["tentativas"] or 0) + 1))
    conn.commit()
    return atualizado.rowcount == 1


def reagendar(conn, item, erro, tentativas):
    atraso = ATRASOS_RETRY[min(tentativas - 1, len(ATRASOS_RETRY) - 1)]
    conn.execute("""
        UPDATE alertas_fila
        SET status = 'pendente', erro = ?, erro_permanente = 0,
            proxima_tentativa_em = datetime('now', ?),
            atualizado_em = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (erro, f"+{atraso} seconds", item["id"]))


def marcar_incerto(conn, item, motivo):
    registrar_envio_alerta(conn, item, "incerto", motivo)
    tentativas = int(item["tentativas"] or 0)
    # Envios legados sem contador não devem disparar alertas antigos.
    if 0 < tentativas < int(item["max_tentativas"] or MAX_TENTATIVAS):
        reagendar(conn, item, motivo, tentativas)
    else:
        conn.execute("""
            UPDATE alertas_fila SET status='incerto', erro=?, atualizado_em=CURRENT_TIMESTAMP,
                proxima_tentativa_em=NULL WHERE id=?
        """, (motivo, item["id"]))
    atualizar_evento(conn, item["evento_id"])


def registrar_envio_alerta(conn, item, status, erro=None):
    conn.execute(
        """
        INSERT INTO alertas_envios (
            usuario_id,
            nome,
            telefone,
            status,
            mensagem,
            erro,
            evento_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["usuario_id"],
            item["nome"],
            item["telefone"],
            status,
            item["mensagem"],
            erro,
            item["evento_id"],
        ),
    )


def marcar_enviado(conn, item):
    registrar_envio_alerta(conn, item, "enviado")
    conn.execute(
        """
        UPDATE alertas_fila
        SET status = 'enviado',
            erro = NULL,
            enviado_em = CURRENT_TIMESTAMP,
            atualizado_em = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (item["id"],),
    )
    atualizar_evento(conn, item["evento_id"])
    conn.commit()


def erro_e_permanente(erro):
    texto = str(erro).lower()
    marcadores = (
        "erro evolution api 400",
        "erro evolution api 401",
        "erro evolution api 403",
        "erro evolution api 404",
        "erro http 400 na evolution api",
        "erro http 401 na evolution api",
        "erro http 403 na evolution api",
        "erro http 404 na evolution api",
        "telefone invalido",
        "telefone inválido",
    )
    return any(marcador in texto for marcador in marcadores)


def marcar_falhou(conn, item, erro):
    registrar_envio_alerta(conn, item, "falhou", erro)
    motivo = motivo_substituicao(conn, item["evento_id"]) or motivo_nivel_superior(conn, item)
    if motivo:
        marcar_cancelado(conn, item, motivo)
        return
    tentativas = int(item["tentativas"] or 0) + 1
    max_tentativas = int(item["max_tentativas"] or MAX_TENTATIVAS)
    permanente = erro_e_permanente(erro)
    if permanente or tentativas >= max_tentativas:
        conn.execute(
            """
            UPDATE alertas_fila
            SET status = 'falhou', erro = ?, erro_permanente = ?,
                proxima_tentativa_em = NULL, atualizado_em = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (erro, 1 if permanente else 0, item["id"]),
        )
    else:
        reagendar(conn, item, erro, tentativas)
    atualizar_evento(conn, item["evento_id"])
    conn.commit()


def revalidar_previsao_nowcasting(conn, item, *, now=None):
    """Cancela previsao invalida ou renova seu texto antes de enviar."""
    evento_id = item["evento_id"] or ""
    from services.nowcasting_manual_alerts import (
        EVENT_PREFIX, EVENT_TYPE, revalidar_alerta_manual,
    )
    if item["evento_tipo"] == EVENT_TYPE or evento_id.startswith(EVENT_PREFIX):
        return revalidar_alerta_manual(conn, item, nowcasting_config(), now=now or agora_utc())
    if (item["evento_tipo"] != "nowcasting_radar"
            and not evento_id.startswith("nowcasting:")):
        return None
    if item["evento_tipo"] != "nowcasting_radar":
        return "Previsao de radar sem metadados validos do evento"
    momento = parse_datetime(item["evento_ocorrido_em_local"], assume_utc=False)
    if momento is None:
        return "Previsao de radar sem horario de observacao valido"
    agora = now or agora_utc()
    idade_minutos = (agora - momento).total_seconds() / 60
    if idade_minutos < -1:
        return "Horario de observacao da previsao de radar esta no futuro"

    try:
        from services.runtime_alert_controls import aplicar_controles
        from services.nowcasting_repository import obter_ultimo_snapshot
        from services.nowcasting_alert_evaluation import (
            avaliar_alerta_preventivo_snapshot, montar_mensagem_preventiva,
        )
        from services.nowcasting_public_alerts import (
            _aplicar_politica_publica, carregar_estado,
        )
        from services.preventive_alerts import ALERT_SEVERITY

        config = aplicar_controles(nowcasting_config())
        ttl = numero_alerta_valido(config.get("alert_delivery_max_age_minutes"), 15)
        if idade_minutos > ttl:
            return f"Previsao de radar expirada: observacao com mais de {ttl:g} minutos"
        if config.get("enabled") is not True or config.get("alerts_enabled") is not True:
            return "Alertas publicos de previsao de radar desativados"

        estado = carregar_estado(conn)
        identidade = evento_id.split(":")
        if (len(identidade) != 3 or not estado["active"]
                or estado["episode_id"] != identidade[1]):
            return "Episodio da previsao de radar nao esta mais ativo"
        if estado["suppressed_for_current_episode"]:
            return "Previsao de radar suprimida por chuva ja observada no local"
        if estado["highest_enqueued_severity"] > item["evento_nivel"]:
            return "Previsao de radar substituida por alerta mais severo do mesmo episodio"
        snapshot = obter_ultimo_snapshot()
        avaliacao = _aplicar_politica_publica(
            avaliar_alerta_preventivo_snapshot(snapshot, config, now=agora),
            snapshot, config, agora,
        )
        if not avaliacao["eligible"]:
            return f"Previsao de radar nao confirmada na revalidacao: {avaliacao['reason']}"
        alerta = snapshot.get("alerta_preventivo") or {}
        confirmado_em = parse_datetime(estado["pending_tracking_observed_at"], assume_utc=True)
        imagem_em = parse_datetime((snapshot.get("radar") or {}).get("data_frame"), assume_utc=True)
        gap_confirmacao = ((imagem_em - confirmado_em).total_seconds() / 60
                          if imagem_em and confirmado_em else None)
        if (estado["pending_tracking_count"] < 2
                or estado["pending_tracking_track_id"] != alerta.get("track_id")
                or gap_confirmacao is None or gap_confirmacao < 0
                or gap_confirmacao > numero_alerta_valido(config.get("public_trajectory_max_gap_minutes"), 15)):
            return "Trajetoria atual da previsao de radar sem dupla confirmacao recente"
        decisao = avaliacao.get("decision") or {}
        nivel_atual = ALERT_SEVERITY.get(decisao.get("alert_level"), 0)
        if nivel_atual < item["evento_nivel"]:
            return "Intensidade atual inferior ao alerta de radar enfileirado"
        alerta_atual = {
            **alerta, **decisao,
            "alert_level": {1: "INFORMATIVO", 2: "ATENCAO", 3: "ALERTA"}[item["evento_nivel"]],
            "eta_border_minutes": alerta.get("projected_impact_eta_minutes"),
            "eta_border_quality": "BOA" if alerta.get("trajectory_confidence") == "ALTA" else "MODERADA",
        }
        item["mensagem"] = montar_mensagem_preventiva(
            {**snapshot, "alerta_preventivo": alerta_atual}
        )
        conn.execute("UPDATE alertas_fila SET mensagem=? WHERE id=?",
                     (item["mensagem"], item["id"]))
        conn.commit()
        return None
    except Exception as erro:
        # Indisponibilidade de dados nunca autoriza previsao antiga por omissao.
        return f"Revalidacao da previsao de radar indisponivel ({type(erro).__name__})"


def marcar_cancelado(conn, item, motivo):
    registrar_envio_alerta(conn, item, "cancelado", motivo)
    conn.execute(
        """
        UPDATE alertas_fila
        SET status = 'cancelado', erro = ?, erro_permanente = 1,
            proxima_tentativa_em = NULL, atualizado_em = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (motivo, item["id"]),
    )
    atualizar_evento(conn, item["evento_id"])
    conn.commit()


def revalidar_destinatario(conn, item):
    """Confere o consentimento atual, pois o cadastro pode mudar na fila."""
    if item["usuario_id"] is None:
        # Envios legados e administrativos podem nao pertencer a um cadastro.
        return None
    usuario = conn.execute(
        "SELECT ativo, receber_whatsapp, status_cadastro, telefone FROM usuarios WHERE id = ?",
        (item["usuario_id"],),
    ).fetchone()
    if usuario is None:
        return "Destinatario excluido do cadastro de alertas"
    if usuario["ativo"] not in (1, None):
        return "Destinatario inativo no cadastro de alertas"
    if usuario["receber_whatsapp"] != 1:
        return "Destinatario sem consentimento atual para alertas por WhatsApp"
    if usuario["status_cadastro"] not in ("ativo", None):
        return "Cadastro do destinatario nao esta confirmado e ativo"
    if telefone_com_codigo_pais(usuario["telefone"]) != telefone_com_codigo_pais(item["telefone"]):
        return "Telefone do destinatario alterado depois do enfileiramento"
    return None


def processar_um_envio(retry_failed=False):
    status, _ = _processar_envio_com_tipo(retry_failed)
    return status


def _processar_envio_com_tipo(retry_failed=False):
    conn = database.get_db()
    try:
        item = reivindicar_proximo_envio(conn, retry_failed=retry_failed)
        if item:
            item = dict(item)
            motivo = (motivo_substituicao(conn, item["evento_id"])
                      or motivo_nivel_superior(conn, item)
                      or revalidar_previsao_nowcasting(conn, item)
                      or revalidar_destinatario(conn, item))
            if motivo:
                marcar_cancelado(conn, item, motivo)
                log(f"Alerta cancelado na fila (id={item['id']}): {motivo}")
                return "cancelado", None
            if not iniciar_transmissao(conn, item):
                return None, None
    finally:
        conn.close()

    if not item:
        return None, None

    falha = None
    try:
        enviar_whatsapp(item["telefone"], item["mensagem"])
    except Exception as erro:
        falha = erro

    conn = database.get_db()
    try:
        # Uma resposta tardia não pode sobrescrever uma tentativa posterior.
        conn.execute("BEGIN IMMEDIATE")
        atual = conn.execute("""
            SELECT * FROM alertas_fila WHERE id=? AND status='enviando' AND tentativas=?
        """, (item["id"], (item["tentativas"] or 0) + 1)).fetchone()
        if not atual:
            return "incerto", item["evento_tipo"]
        if isinstance(falha, EnvioIncerto):
            marcar_incerto(conn, atual, str(falha))
            conn.commit()
            log(f"Envio sem confirmação (id={item['id']}).")
            return "incerto", item["evento_tipo"]
        if falha is not None:
            marcar_falhou(conn, item, str(falha))
            log(
                "❌ Falha ao enviar alerta para "
                f"{mascarar_nome(item['nome'])} ({mascarar_telefone(item['telefone'])}): {falha}"
            )
            return "falhou", item["evento_tipo"]
        marcar_enviado(conn, item)
    finally:
        conn.close()
    log(
        "✅ Alerta enviado para "
        f"{mascarar_nome(item['nome'])} ({mascarar_telefone(item['telefone'])})"
    )
    return "enviado", item["evento_tipo"]


def intervalo_do_lote(resultados, intervalo=None):
    if intervalo is not None:
        return intervalo
    tipos = [tipo for status, tipo in resultados if status != "cancelado"]
    if tipos and all(tipo == "vento" for tipo in tipos):
        return INTERVALO_ENVIO_VENTO
    return INTERVALO_ENVIO_USUARIOS


def processar_fila(limite=None, intervalo=None, retry_failed=False):
    enviados = 0
    falhas = 0
    processados = 0

    while limite is None or processados < limite:
        resultado, tipo = _processar_envio_com_tipo(retry_failed)
        if resultado is None:
            break

        processados += 1
        if resultado == "enviado":
            enviados += 1
        elif resultado in ("falhou", "incerto"):
            falhas += 1

        if limite is None or processados < limite:
            time.sleep(intervalo_do_lote([(resultado, tipo)], intervalo))

    return {"processados": processados, "enviados": enviados, "falhas": falhas}


def processar_lote_paralelo(workers=WHATSAPP_WORKERS, retry_failed=False, *, incluir_tipo=False):
    with ThreadPoolExecutor(max_workers=workers) as executor:
        resultados = list(
            executor.map(
                lambda _: _processar_envio_com_tipo(retry_failed=retry_failed),
                range(workers),
            )
        )
    return [(status, tipo) if incluir_tipo else status
            for status, tipo in resultados if status is not None]


def rodar_continuamente(intervalo=None, retry_failed=False):
    log("🚀 Worker de WhatsApp iniciado")
    ultimo_motivo = None
    proxima_verificacao = 0
    while True:
        pronta, motivo = verificar_prontidao_evolution()
        if time.monotonic() >= proxima_verificacao:
            try:
                processar_pendencias(pronta=pronta)
            except Exception:
                logger.exception("Falha ao processar cadastros pendentes")
            proxima_verificacao = time.monotonic() + 30
        if not pronta:
            if motivo != ultimo_motivo:
                log(f"⏳ Fila aguardando Evolution: {motivo}. Tentativas preservadas.")
            ultimo_motivo = motivo
            time.sleep(max(1, INTERVALO_SEM_FILA))
            continue
        if ultimo_motivo is not None:
            log("Evolution pronta; retomando processamento da fila.")
        ultimo_motivo = None
        resultados = processar_lote_paralelo(retry_failed=retry_failed, incluir_tipo=True)
        if not resultados:
            time.sleep(INTERVALO_SEM_FILA)
        else:
            time.sleep(intervalo_do_lote(resultados, intervalo))


def parse_args():
    parser = argparse.ArgumentParser(
        description="Envia alertas pendentes da fila de WhatsApp."
    )
    parser.add_argument("--once", action="store_true", help="Processa apenas um envio pendente.")
    parser.add_argument("--limite", type=int, default=None, help="Processa ate N envios e encerra.")
    parser.add_argument("--intervalo", type=int, help="Substitui os intervalos de todos os tipos de alerta.")
    parser.add_argument(
        "--retry-failed", action="store_true",
        help="Retenta falhas temporarias que ainda nao atingiram o limite de tentativas.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    if args.once or args.limite is not None:
        pronta, motivo = verificar_prontidao_evolution()
        if not pronta:
            log(f"⏳ Fila aguardando Evolution: {motivo}. Nenhuma tentativa consumida.")
            return 1
    if args.once:
        resultado = processar_fila(limite=1, intervalo=args.intervalo, retry_failed=args.retry_failed)
        log(
            "Resultado: "
            f"processados={resultado['processados']}, "
            f"enviados={resultado['enviados']}, "
            f"falhas={resultado['falhas']}"
        )
        return

    if args.limite is not None:
        resultado = processar_fila(
            limite=args.limite,
            intervalo=args.intervalo,
            retry_failed=args.retry_failed,
        )
        log(
            "Resultado: "
            f"processados={resultado['processados']}, "
            f"enviados={resultado['enviados']}, "
            f"falhas={resultado['falhas']}"
        )
        return

    rodar_continuamente(intervalo=args.intervalo, retry_failed=args.retry_failed)


if __name__ == "__main__":
    configurar_logging()
    try:
        sys.exit(main())
    except sqlite3.Error as erro:
        log(f"❌ Erro SQLite no worker de WhatsApp: {erro}")
        raise
