import hashlib
import re
import secrets
from contextlib import closing

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

import time_utils
from config import env_int, env_str


SALT = "estacao-signup-confirm-v2"


class TokenConfirmacaoInvalido(ValueError):
    pass


class TokenConfirmacaoExpirado(ValueError):
    pass


def _serializer():
    segredo = env_str("SIGNUP_CONFIRM_SECRET") or env_str("SECRET_KEY")
    if not segredo:
        raise RuntimeError("SIGNUP_CONFIRM_SECRET ou SECRET_KEY não configurado")
    return URLSafeTimedSerializer(segredo, salt=SALT)


def gerar_token_confirmacao(usuario_id, telefone):
    import database
    from services.subscriber_security import buscar_cadastro

    conn = database.get_db()
    try:
        usuario = buscar_cadastro(conn, telefone)
        if not usuario or usuario["id"] != int(usuario_id):
            raise ValueError("Cadastro inexistente para confirmar")
        return _serializer().dumps({
            "usuario_id": int(usuario_id),
            "telefone": usuario["telefone_canonico"],
            "cadastro_nonce": usuario["cadastro_nonce"],
            "nonce": secrets.token_urlsafe(8),
        })
    finally:
        conn.close()


PRAZO_CADASTRO = 72 * 3600


def validade_segundos():
    return min(72, max(1, env_int("SIGNUP_CONFIRM_TOKEN_MAX_AGE_HOURS", 24))) * 3600


def emitir_link_curto(conn, usuario_id, expira, etapa):
    token = secrets.token_urlsafe(16)
    conn.execute("""
        UPDATE usuarios SET confirmacao_hash = ?, confirmacao_nonce = cadastro_nonce,
            confirmacao_expira = ?, lembrete_etapa = ?
        WHERE id = ?
    """, (hashlib.sha256(token.encode()).hexdigest(), expira, etapa, usuario_id))
    return token


def _validar_prazo(usuario):
    agora = time_utils.agora_utc().timestamp()
    criado = time_utils.parse_datetime(usuario["criado_em"])
    if (not criado or agora >= criado.timestamp() + PRAZO_CADASTRO
            or (usuario["confirmacao_expira"] is not None and agora >= usuario["confirmacao_expira"])):
        raise TokenConfirmacaoExpirado


def _validar_curto(conn, token):
    usuario = conn.execute("""
        SELECT id, telefone_canonico, criado_em, confirmacao_expira FROM usuarios
        WHERE confirmacao_hash = ? AND confirmacao_nonce = cadastro_nonce
          AND duplicado_de IS NULL AND status_cadastro IN ('pendente', 'ativo')
    """, (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    if not usuario:
        raise TokenConfirmacaoInvalido
    _validar_prazo(usuario)
    return usuario["id"], usuario["telefone_canonico"]


def validar_token_confirmacao(token, *, conn=None):
    if not isinstance(token, str) or not token or len(token) > 2048:
        raise TokenConfirmacaoInvalido
    if re.fullmatch(r"[A-Za-z0-9_-]{22}", token):
        if conn is not None:
            return _validar_curto(conn, token)
        import database
        with closing(database.get_db()) as banco:
            return _validar_curto(banco, token)
    try:
        dados = _serializer().loads(
            token,
            max_age=validade_segundos(),
        )
    except SignatureExpired as erro:
        raise TokenConfirmacaoExpirado from erro
    except BadSignature as erro:
        raise TokenConfirmacaoInvalido from erro

    if (not isinstance(dados, dict) or not isinstance(dados.get("usuario_id"), int)
            or not isinstance(dados.get("cadastro_nonce"), str)
            or len(dados["cadastro_nonce"]) != 64):
        raise TokenConfirmacaoInvalido
    import database
    from services.subscriber_security import buscar_cadastro

    proprio = conn is None
    conn = conn or database.get_db()
    try:
        try:
            usuario = buscar_cadastro(conn, dados.get("telefone"))
        except ValueError as erro:
            raise TokenConfirmacaoInvalido from erro
        if (not usuario or usuario["id"] != dados["usuario_id"]
                or usuario["cadastro_nonce"] != dados["cadastro_nonce"]):
            raise TokenConfirmacaoInvalido
        estado = conn.execute("""
            SELECT criado_em, confirmacao_hash, confirmacao_expira FROM usuarios WHERE id = ?
        """, (usuario["id"],)).fetchone()
        if estado["confirmacao_hash"] is not None:
            raise TokenConfirmacaoInvalido
        _validar_prazo(estado)
        return usuario["id"], usuario["telefone_canonico"]
    finally:
        if proprio:
            conn.close()
