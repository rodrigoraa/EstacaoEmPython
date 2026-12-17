import importlib
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from flask import Flask
from security_helpers import autenticar_admin


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ESTACAO_DIR = PROJECT_ROOT / "estacao"
sys.path.insert(0, str(ESTACAO_DIR))


class AdminUsuariosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["ESTACAO_DB"] = str(Path(self.tmp.name) / "estacao_teste.db")
        os.environ["ADMIN_PASSWORD"] = "senha-teste"

        import database
        import extensions
        import routes.admin as admin_module

        self.database = importlib.reload(database)
        self.extensions = importlib.reload(extensions)
        self.admin_module = importlib.reload(admin_module)
        self.addCleanup(setattr, self.admin_module, "obter_status_evolution", self.admin_module.obter_status_evolution)
        self.database.init_db()

        self.app = Flask(
            __name__,
            template_folder=str(ESTACAO_DIR / "templates"),
            static_folder=str(ESTACAO_DIR / "static"),
        )
        self.app.config.update(
            SECRET_KEY="teste",
            TESTING=True,
            RATELIMIT_ENABLED=False,
            PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        )
        self.extensions.limiter.init_app(self.app)
        self.app.register_blueprint(self.admin_module.admin_routes)
        self.client = self.app.test_client()

    def tearDown(self):
        os.environ.pop("ESTACAO_DB", None)
        os.environ.pop("ADMIN_PASSWORD", None)

    def abrir_banco(self):
        conn = sqlite3.connect(os.environ["ESTACAO_DB"])
        conn.row_factory = sqlite3.Row
        return conn

    def autenticar_admin(self):
        autenticar_admin(self.client)

    def cadastrar_usuario(self, nome="Maria", telefone="67999999999"):
        conn = self.abrir_banco()
        cursor = conn.execute(
            """
            INSERT INTO usuarios (nome, telefone, endereco, receber_whatsapp, ativo)
            VALUES (?, ?, ?, ?, ?)
            """,
            (nome, telefone, "Linha 1", 0, 1),
        )
        conn.commit()
        usuario_id = cursor.lastrowid
        conn.close()
        return usuario_id

    def test_envio_incerto_exige_admin_csrf_e_decisao_unica(self):
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        conn.executemany("""INSERT INTO alertas_fila (telefone,mensagem,status,tentativas)
                             VALUES ('5567999999999',?,'incerto',1)""", [("Aviso A",), ("Aviso B",)])
        conn.commit()
        url = "/admin/envios/1/conferir"
        dados = {"csrf_token": "csrf-teste", "decisao": "enviado", "tentativas": "1"}
        self.assertEqual(self.client.post(url, data=dados).status_code, 302)
        self.autenticar_admin()
        self.assertEqual(self.client.post(url, data={"decisao": "enviado"}).status_code, 403)
        pagina = self.client.get("/admin?aba=envios").get_data(as_text=True)
        self.assertIn("Aviso A", pagina)
        self.assertIn("Recolocar na fila", pagina)
        self.assertEqual(conn.execute("SELECT status FROM alertas_fila WHERE id=1").fetchone()[0], "incerto")
        self.client.post(url, data=dados)
        dados["decisao"] = "reenviar"
        self.client.post(url, data=dados)
        self.client.post("/admin/envios/2/conferir", data=dados)
        self.assertEqual([r[0] for r in conn.execute("SELECT status FROM alertas_fila ORDER BY id")],
                         ["enviado", "pendente"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alertas_envios").fetchone()[0], 2)

    def test_admin_edita_usuario_e_registra_evento(self):
        usuario_id = self.cadastrar_usuario()
        self.autenticar_admin()

        resposta = self.client.post(
            f"/admin/usuarios/{usuario_id}/editar",
            data={
                "csrf_token": "csrf-teste",
                "nome": "Maria Silva",
                "telefone": "(67) 98888-7777",
                "endereco": "Rua Central",
                "receber_whatsapp": "1",
            },
        )

        self.assertEqual(resposta.status_code, 302)
        self.assertIn("/admin?aba=usuarios", resposta.headers["Location"])

        conn = self.abrir_banco()
        usuario = conn.execute(
            "SELECT nome, telefone, endereco, receber_whatsapp, ativo FROM usuarios WHERE id = ?",
            (usuario_id,),
        ).fetchone()
        evento = conn.execute(
            "SELECT acao, nome, telefone, detalhe FROM cadastro_eventos WHERE usuario_id = ?",
            (usuario_id,),
        ).fetchone()
        conn.close()

        self.assertEqual(usuario["nome"], "Maria Silva")
        self.assertEqual(usuario["telefone"], "5567988887777")
        self.assertEqual(usuario["endereco"], "Rua Central")
        self.assertEqual(usuario["receber_whatsapp"], 1)
        self.assertEqual(usuario["ativo"], 0)
        self.assertEqual(evento["acao"], "edicao_admin")
        self.assertEqual(evento["nome"], "Maria Silva")
        self.assertEqual(evento["telefone"], "5567988887777")
        self.assertIn("painel administrativo", evento["detalhe"])

    def test_admin_renderiza_tabela_de_usuarios(self):
        usuario_id = self.cadastrar_usuario()
        self.admin_module.obter_status_evolution = lambda: {
            "ok": True,
            "estado": "connected",
            "detalhe": "HTTP 200",
        }
        self.autenticar_admin()

        resposta = self.client.get("/admin?aba=usuarios")

        self.assertEqual(resposta.status_code, 200)
        self.assertIn("Usuários cadastrados".encode("utf-8"), resposta.data)
        self.assertIn(f"editar-usuario-{usuario_id}".encode("utf-8"), resposta.data)

        resumo = self.client.get("/admin")
        self.assertIn("Saúde do sistema".encode("utf-8"), resumo.data)
        self.assertIn("Entrega média".encode("utf-8"), resumo.data)
        self.assertIn("Sem leituras".encode("utf-8"), resumo.data)
        self.assertNotIn(b"Operacional", resumo.data)

        eventos = self.client.get("/admin?aba=eventos")
        self.assertIn("Eventos meteorológicos".encode("utf-8"), eventos.data)

    def test_admin_pagina_e_filtra_usuarios(self):
        for indice in range(1, 26):
            self.cadastrar_usuario(
                nome=f"Pessoa {indice:02d}", telefone=f"67{indice:09d}"
            )
        self.admin_module.obter_status_evolution = lambda: {
            "ok": True,
            "estado": "connected",
            "detalhe": "HTTP 200",
        }
        self.autenticar_admin()

        pagina = self.client.get("/admin?aba=usuarios&pagina=2&por_pagina=10")
        self.assertEqual(pagina.status_code, 200)
        self.assertEqual(pagina.data.count(b'id="editar-usuario-'), 10)
        self.assertIn("Exibindo".encode("utf-8"), pagina.data)
        self.assertIn(b"11\xe2\x80\x9320", pagina.data)
        self.assertIn(b"de <strong", pagina.data)
        self.assertIn(b">25</strong> registros", pagina.data)

        filtrada = self.client.get(
            "/admin?aba=usuarios&busca=Pessoa+07&filtro=ativos"
        )
        self.assertEqual(filtrada.status_code, 200)
        self.assertIn(b' value="Pessoa 07"', filtrada.data)
        self.assertNotIn(b' value="Pessoa 08"', filtrada.data)

    def test_admin_pagina_todos_os_historicos(self):
        conn = self.abrir_banco()
        for indice in range(1, 13):
            conn.execute(
                """
                INSERT INTO cadastro_eventos (acao, nome, telefone, detalhe)
                VALUES ('cadastro', ?, ?, ?)
                """,
                (f"Cadastro {indice}", f"67{indice:09d}", f"Detalhe {indice}"),
            )
            conn.execute(
                """
                INSERT INTO alertas_eventos (
                    evento_id, data_referencia, tipo, nivel, status, mensagem
                ) VALUES (?, '2026-08-24', 'chuva', 1, 'concluido', ?)
                """,
                (f"evento-{indice}", f"Mensagem evento {indice}"),
            )
            conn.execute(
                """
                INSERT INTO alertas_envios (nome, telefone, status, mensagem)
                VALUES (?, ?, 'enviado', ?)
                """,
                (f"Envio {indice}", f"67{indice:09d}", f"Mensagem envio {indice}"),
            )
            conn.execute(
                """
                INSERT INTO historico_clima (
                    temp, umidade, data_hora_local, data_hora
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    20 + indice,
                    60 + indice,
                    f"2026-08-{indice:02d}T12:00:00",
                    f"2026-08-{indice:02d}T16:00:00",
                ),
            )
        conn.commit()
        conn.close()
        self.autenticar_admin()

        casos = (
            ("cadastros", "Cadastro 2"),
            ("eventos", "evento-2"),
            ("envios", "Envio 2"),
            ("historico", "02/08/2026"),
        )
        for aba, marcador in casos:
            with self.subTest(aba=aba):
                resposta = self.client.get(
                    f"/admin?aba={aba}&pagina=2&por_pagina=10"
                )
                self.assertEqual(resposta.status_code, 200)
                self.assertIn("11–12".encode("utf-8"), resposta.data)
                self.assertIn(marcador.encode("utf-8"), resposta.data)

    def test_admin_calcula_saude_do_sistema(self):
        conn = self.abrir_banco()
        agora = self.admin_module.agora_local().replace(microsecond=0).isoformat()
        conn.execute(
            """
            INSERT INTO historico_clima (data_hora_local, data_hora, temp)
            VALUES (?, ?, ?)
            """,
            (agora, agora, 22.0),
        )
        conn.execute(
            """
            INSERT INTO alertas_fila (telefone, mensagem, status)
            VALUES (?, ?, ?)
            """,
            ("5567999999999", "Alerta pendente", "pendente"),
        )
        conn.execute(
            """
            INSERT INTO alertas_fila (telefone, mensagem, status)
            VALUES (?, ?, ?)
            """,
            ("5567888888888", "Alerta falhou", "falhou"),
        )
        conn.execute(
            """
            INSERT INTO alertas_envios (telefone, status, mensagem)
            VALUES (?, ?, ?)
            """,
            ("5567777777777", "enviado", "Alerta enviado"),
        )
        conn.commit()

        saude = self.admin_module.obter_saude_sistema_admin(conn)
        conn.close()

        self.assertTrue(saude["coleta_ok"])
        self.assertEqual(saude["fila_pendentes"], 1)
        self.assertEqual(saude["fila_falhou"], 1)
        self.assertEqual(saude["ultimo_envio_status"], "enviado")
        self.assertEqual(saude["status_geral"], "atencao")

    def test_admin_nao_permite_telefone_duplicado(self):
        usuario_id = self.cadastrar_usuario(nome="Maria", telefone="67999999999")
        self.cadastrar_usuario(nome="Joao", telefone="67888888888")
        self.autenticar_admin()

        resposta = self.client.post(
            f"/admin/usuarios/{usuario_id}/editar",
            data={
                "csrf_token": "csrf-teste",
                "nome": "Maria",
                "telefone": "67888888888",
                "endereco": "Linha 1",
                "receber_whatsapp": "1",
                "ativo": "1",
            },
        )

        self.assertEqual(resposta.status_code, 302)

        conn = self.abrir_banco()
        usuario = conn.execute(
            "SELECT telefone FROM usuarios WHERE id = ?",
            (usuario_id,),
        ).fetchone()
        eventos = conn.execute(
            "SELECT COUNT(*) FROM cadastro_eventos WHERE usuario_id = ?",
            (usuario_id,),
        ).fetchone()[0]
        conn.close()

        self.assertEqual(usuario["telefone"], "67999999999")
        self.assertEqual(eventos, 0)


if __name__ == "__main__":
    unittest.main()
