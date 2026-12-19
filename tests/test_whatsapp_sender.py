import importlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest import mock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ESTACAO_DIR = PROJECT_ROOT / "estacao"
sys.path.insert(0, str(ESTACAO_DIR))


class WhatsAppSenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["ESTACAO_DB"] = str(Path(self.tmp.name) / "estacao_teste.db")
        os.environ["EVOLUTION_URL"] = "http://localhost"
        os.environ["EVOLUTION_API_KEY"] = "fake"
        os.environ["EVOLUTION_INSTANCE"] = "fake"
        os.environ["SECRET_KEY"] = "segredo-teste"

        import database

        self.database = importlib.reload(database)
        self.database.init_db()

        import workers.whatsapp_sender

        self.sender = importlib.reload(workers.whatsapp_sender)
        self.sender.log = lambda mensagem: None
        self.now = datetime(2026, 10, 3, 12, tzinfo=timezone.utc)
        self.clock = mock.patch.object(self.sender, "agora_utc", return_value=self.now)
        self.agora_mock = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.nowcasting_env = mock.patch.dict(os.environ, {
            "NOWCASTING_ENABLED": "true", "NOWCASTING_ALERTS_ENABLED": "true",
            "NOWCASTING_ALERT_DELIVERY_MAX_AGE_MINUTES": "15",
        })
        self.nowcasting_env.start()
        self.addCleanup(self.nowcasting_env.stop)
        self.previsoes = 0

    def tearDown(self):
        for chave in (
            "ESTACAO_DB",
            "EVOLUTION_URL",
            "EVOLUTION_API_KEY",
            "EVOLUTION_INSTANCE",
            "SECRET_KEY",
        ):
            os.environ.pop(chave, None)

    def test_worker_processa_expiracao_mesmo_sem_evolution(self):
        with mock.patch.object(self.sender, "verificar_prontidao_evolution",
                               return_value=(False, "offline")), \
             mock.patch.object(self.sender, "processar_pendencias") as rotina, \
             mock.patch.object(self.sender.time, "sleep", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.sender.rodar_continuamente()
        rotina.assert_called_once_with(pronta=False)

    def abrir_banco(self):
        conn = sqlite3.connect(os.environ["ESTACAO_DB"])
        conn.row_factory = sqlite3.Row
        return conn

    def enfileirar(self, usuarios):
        conn = self.abrir_banco()
        conn.executemany(
            """INSERT OR IGNORE INTO usuarios
                (id, nome, telefone, ativo, receber_whatsapp, status_cadastro)
                VALUES (?, ?, ?, 1, 1, 'ativo')""",
            [(usuario_id, nome, telefone) for usuario_id, nome, telefone, _ in usuarios
             if usuario_id is not None],
        )
        conn.executemany(
            """
            INSERT INTO alertas_fila (
                usuario_id,
                nome,
                telefone,
                mensagem,
                status
            ) VALUES (?, ?, ?, ?, 'pendente')
            """,
            usuarios,
        )
        conn.commit()
        conn.close()

    def snapshot(self):
        return {
            "gerado_em_utc": self.now.isoformat(),
            "escola": {"rain_rate": 0, "stale": False},
            "radar": {"stale": False, "operacional": True, "frame_id": 70,
                      "data_frame": self.now.isoformat()},
            "alerta_preventivo": {
                "nivel": "LARANJA", "distance_km": 60,
                "front_pixels_low": 0, "front_pixels_medium": 0,
                "front_pixels_high": 100, "front_pixels_very_high": 0,
                "track_id": 27, "tracking_valid": True, "approaching": True,
                "trajectory_compatible": True, "trajectory_frames_used": 5,
                "trajectory_duration_minutes": 20,
                "trajectory_method": "linear_xy_6_pixel_runs",
                "trajectory_confidence": "ALTA", "projected_impact": True,
                "projected_impact_eta_minutes": 40,
                "projected_impact_min_distance_km": 3,
                "projected_impact_horizon_minutes": 120,
                "clutter": False,
            },
        }

    def enfileirar_previsao(self, *, idade_minutos=0, nivel=2, status="pendente"):
        from services.nowcasting_public_alerts import estado_padrao, salvar_estado
        from time_utils import iso_local

        self.previsoes += 1
        episode_id = f"{self.previsoes:032x}"
        nivel_texto = {1: "INFORMATIVO", 2: "ATENCAO", 3: "ALERTA"}[nivel]
        evento_id = f"nowcasting:{episode_id}:{nivel_texto.lower()}"
        momento = self.now - timedelta(minutes=idade_minutos)
        conn = self.abrir_banco()
        conn.execute(
            """INSERT OR IGNORE INTO usuarios
                (id, nome, telefone, ativo, receber_whatsapp, status_cadastro)
                VALUES (1, 'Maria', '5567999999999', 1, 1, 'ativo')"""
        )
        conn.execute(
            """INSERT INTO alertas_eventos
                (evento_id, data_referencia, tipo, nivel, ocorrido_em_local,
                 status, enfileirados, destinatarios)
                VALUES (?, '2026-10-03', 'nowcasting_radar', ?, ?, 'enfileirado', 1, 1)""",
            (evento_id, nivel, iso_local(momento)),
        )
        conn.execute(
            """INSERT INTO alertas_fila
                (usuario_id, nome, telefone, mensagem, evento_id, status)
                VALUES (1, 'Maria', '5567999999999', 'Previsao de chuva', ?, ?)""",
            (evento_id, status),
        )
        estado = {**estado_padrao(), "active": True, "episode_id": episode_id,
                  "episode_started_at": momento.isoformat(),
                  "highest_enqueued_severity": nivel,
                  "last_enqueued_alert_level": nivel_texto,
                  "last_enqueued_radar_intensity": {1: "MEDIUM", 2: "HIGH", 3: "VERY_HIGH"}[nivel],
                  "last_enqueued_at": momento.isoformat(),
                  "pending_tracking_track_id": 27, "pending_tracking_frame_id": 70,
                  "pending_tracking_count": 2,
                  "pending_tracking_observed_at": self.now.isoformat()}
        salvar_estado(conn, estado)
        conn.execute(
            """INSERT INTO nowcasting_snapshots
                (calculado_em_utc, calculado_em_local, status, nivel_evidencia,
                 indice_evidencia, estacoes_relevantes_json, evidencias_json,
                 dados_escola_json, estado_json, input_fingerprint, versao_algoritmo)
                VALUES (?, ?, 'SISTEMA_SE_APROXIMANDO', 'ELEVADA', 50,
                        '[]', '[]', '{}', ?, ?, '1.7')""",
            (self.now.isoformat(), iso_local(self.now), json.dumps(self.snapshot()), evento_id),
        )
        conn.commit()
        conn.close()
        return evento_id

    def atualizar_snapshot(self, snapshot):
        conn = self.abrir_banco()
        conn.execute("UPDATE nowcasting_snapshots SET estado_json=?", (json.dumps(snapshot),))
        conn.commit()
        conn.close()

    def assert_previsao_cancelada(self, *, retry_failed=False, motivo=None):
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(retry_failed=retry_failed), "cancelado")
            enviar.assert_not_called()
        conn = self.abrir_banco()
        fila = conn.execute("SELECT * FROM alertas_fila ORDER BY id DESC LIMIT 1").fetchone()
        historico = conn.execute("SELECT * FROM alertas_envios ORDER BY id DESC LIMIT 1").fetchone()
        evento = conn.execute("SELECT status FROM alertas_eventos WHERE evento_id=?",
                              (fila["evento_id"],)).fetchone()
        conn.close()
        self.assertEqual(fila["status"], "cancelado")
        self.assertIsNone(fila["proxima_tentativa_em"])
        self.assertIsNone(fila["enviado_em"])
        self.assertEqual(historico["status"], "cancelado")
        self.assertEqual(historico["erro"], fila["erro"])
        if evento:
            self.assertEqual(evento["status"], "cancelado")
        if motivo:
            self.assertIn(motivo, fila["erro"])

    def test_migracao_11_preserva_fila_e_isola_envio_legado_sem_confirmacao(self):
        self.enfileirar([(1, "Ana", "5567999999991", "Pendente"), (2, "Bia", "5567999999992", "Legado")])
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        conn.execute("DROP TABLE alertas_inclusoes")
        conn.execute("UPDATE schema_version SET versao=11")
        conn.execute("UPDATE alertas_fila SET status='enviando', atualizado_em=datetime('now','-1 hour') WHERE usuario_id=2")
        conn.commit()
        self.database.init_db()
        self.database.init_db()
        self.assertEqual(conn.execute("SELECT versao FROM schema_version").fetchone()[0], 12)
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.sender.processar_fila(intervalo=0)
            enviar.assert_called_once_with("5567999999991", "Pendente")
        self.assertEqual([tuple(r) for r in conn.execute("SELECT mensagem,status FROM alertas_fila ORDER BY id")],
                         [("Pendente", "enviado"), ("Legado", "incerto")])

    def test_tempo_esgotado_aguarda_prazo_e_reenvia_sem_admin(self):
        from services import whatsapp_service
        self.enfileirar([(1, "Ana", "5567999999991", "Aviso")])
        with mock.patch.object(whatsapp_service.requests, "post",
                               side_effect=whatsapp_service.requests.ReadTimeout("segredo")) as post:
            self.assertEqual(self.sender.processar_um_envio(), "incerto")
            self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
            post.assert_called_once()
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        self.assertNotIn("segredo", conn.execute("SELECT erro FROM alertas_fila").fetchone()[0])
        self.assertEqual(conn.execute("SELECT status FROM alertas_fila").fetchone()[0], "pendente")
        conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=CURRENT_TIMESTAMP")
        conn.commit()
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            enviar.assert_called_once_with("5567999999991", "Aviso")

    def test_falhas_voltam_ao_fim_da_mesma_prioridade(self):
        for erro in (RuntimeError("HTTP 503"), self.sender.EnvioIncerto("sem resposta")):
            with self.subTest(erro=erro):
                self.enfileirar([(1, "Ana", "5567999999991", "A"), (2, "Bia", "5567999999992", "B")])
                conn = self.abrir_banco()
                self.addCleanup(conn.close)
                with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=[erro, None, None]) as enviar:
                    self.sender.processar_um_envio()
                    conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=CURRENT_TIMESTAMP WHERE tentativas=1 AND status='pendente'")
                    conn.commit()
                    self.sender.processar_fila(intervalo=0)
                    self.assertEqual([chamada.args[1] for chamada in enviar.call_args_list], ["A", "B", "A"])

    def test_sem_confirmacao_no_limite_exige_conferencia(self):
        self.enfileirar([(1, "Ana", "5567999999991", "Aviso")])
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        conn.execute("UPDATE alertas_fila SET max_tentativas=2")
        conn.commit()
        with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=self.sender.EnvioIncerto("sem resposta")) as enviar:
            for _ in range(2):
                self.assertEqual(self.sender.processar_um_envio(), "incerto")
                conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=CURRENT_TIMESTAMP WHERE status='pendente'")
                conn.commit()
            self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
            self.assertEqual(enviar.call_count, 2)
        self.assertEqual(tuple(conn.execute("SELECT status, tentativas, proxima_tentativa_em FROM alertas_fila").fetchone()),
                         ("incerto", 2, None))

    def test_falha_total_reagenda_e_revalida_consentimento(self):
        from workers import updater
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO usuarios(nome, telefone, receber_whatsapp) VALUES ('Ana','67999999991',1)")
        conn.execute("""CREATE TRIGGER falha BEFORE INSERT ON alertas_fila
                        BEGIN SELECT RAISE(ABORT, 'indisponivel'); END""")
        conn.commit()
        estado = updater.estado_alertas_padrao("2026-07-19")
        with mock.patch.object(updater, "STATE_FILE", str(Path(self.tmp.name) / "estado.json")):
            self.assertTrue(updater.marcar_alerta_enviado(estado, "nivel_calor", 2, "Calor"))
        self.assertEqual(estado["nivel_calor"], 2)
        self.assertIsNone(self.sender.processar_um_envio())
        self.assertIsNone(self.sender.processar_um_envio())
        self.assertEqual(conn.execute("SELECT tentativas FROM alertas_inclusoes").fetchone()[0], 2)
        conn.execute("DROP TRIGGER falha")
        conn.execute("UPDATE usuarios SET receber_whatsapp=0")
        conn.execute("UPDATE alertas_inclusoes SET proxima_tentativa_em=CURRENT_TIMESTAMP")
        conn.commit()
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "cancelado")
            enviar.assert_not_called()
        self.assertEqual(conn.execute("SELECT status FROM alertas_eventos").fetchone()[0], "cancelado")

    def test_queda_durante_envio_reagenda_sem_repetir_imediatamente(self):
        self.enfileirar([(1, "Ana", "5567999999991", "Aviso")])
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            with mock.patch.object(self.sender, "marcar_enviado", side_effect=sqlite3.OperationalError("queda")):
                with self.assertRaises(sqlite3.OperationalError):
                    self.sender.processar_um_envio()
            conn = self.abrir_banco()
            self.addCleanup(conn.close)
            conn.execute("UPDATE alertas_fila SET atualizado_em=datetime('now', '-1 hour')")
            conn.commit()
            self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
            self.assertIsNone(self.sender.processar_um_envio())
            enviar.assert_called_once()
            self.assertEqual(conn.execute("SELECT status FROM alertas_fila").fetchone()[0], "pendente")
            self.assertEqual(conn.execute("SELECT status FROM alertas_envios").fetchone()[0], "incerto")
            conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=CURRENT_TIMESTAMP")
            conn.commit()
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            self.assertEqual(enviar.call_count, 2)

    def test_resposta_atrasada_nao_sobrescreve_tentativa_seguinte(self):
        self.enfileirar([(1, "Ana", "5567999999991", "Aviso")])
        conn = self.abrir_banco()
        self.addCleanup(conn.close)

        def simular_outra_tentativa(numero, mensagem):
            conn.execute("UPDATE alertas_fila SET atualizado_em=datetime('now', '-1 hour')")
            conn.commit()
            self.assertIsNone(self.sender.reivindicar_proximo_envio(conn))
            conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=CURRENT_TIMESTAMP")
            conn.commit()
            nova = self.sender.reivindicar_proximo_envio(conn)
            self.assertTrue(self.sender.iniciar_transmissao(conn, nova))

        with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=simular_outra_tentativa):
            self.assertEqual(self.sender.processar_um_envio(), "incerto")
        fila = conn.execute("SELECT status, tentativas FROM alertas_fila").fetchone()
        self.assertEqual(tuple(fila), ("enviando", 2))

    def test_reserva_interrompida_antes_do_envio_e_recuperada(self):
        self.enfileirar([(1, "Ana", "5567999999991", "Aviso")])
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        anterior = self.sender.reivindicar_proximo_envio(conn)
        conn.execute("UPDATE alertas_fila SET atualizado_em=datetime('now', '-1 hour')")
        conn.commit()
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            self.assertFalse(self.sender.iniciar_transmissao(conn, anterior))
            enviar.assert_called_once()

    def test_recupera_apenas_faltantes_apos_falha_parcial_sem_incluir_novos_inscritos(self):
        from workers import updater
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        conn.executemany("INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
                         [("Ana", "67999999991"), ("Bia", "67999999992")])
        conn.execute("""CREATE TRIGGER falha BEFORE INSERT ON alertas_fila WHEN NEW.nome='Bia'
                        BEGIN SELECT RAISE(ABORT, 'indisponivel'); END""")
        conn.commit()
        evento = dict(evento_id="2026-07-19:calor:2:0", tipo="calor", nivel=2, prioridade=80,
                      data_referencia="2026-07-19", ocorrido_em_local="2026-07-19T13:00:00-04:00")
        resultado = updater.enviar_alerta("Registro às 13h00", evento)
        self.assertEqual(resultado["falhas"], 1)
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            self.assertEqual(conn.execute("SELECT falhas FROM alertas_eventos").fetchone()[0], 1)
            conn.execute("DROP TRIGGER falha")
            conn.execute("INSERT INTO usuarios(nome, telefone, receber_whatsapp) VALUES ('Caio','67999999993',1)")
            conn.execute("UPDATE alertas_inclusoes SET proxima_tentativa_em=CURRENT_TIMESTAMP")
            conn.commit()
            self.assertTrue(updater.enviar_alerta("Outro texto", evento)["duplicado"])
            self.assertEqual(self.sender.processar_lote_paralelo(workers=3), ["enviado"])
            self.assertIsNone(self.sender.processar_um_envio())
            self.assertEqual([c.args[0] for c in enviar.call_args_list], ["5567999999991", "5567999999992"])
            self.assertEqual(enviar.call_args_list[0].args[1], enviar.call_args_list[1].args[1])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alertas_inclusoes").fetchone()[0], 0)
        self.assertEqual(tuple(conn.execute(
            "SELECT destinatarios, enfileirados, enviados, falhas, status FROM alertas_eventos"
        ).fetchone()), (2, 2, 2, 0, "concluido"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alertas_envios WHERE status='falha_inclusao'").fetchone()[0], 1)

    def test_processa_item_pendente_e_registra_historico(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
        envios = []
        self.sender.enviar_whatsapp = lambda numero, mensagem: envios.append(
            (numero, mensagem)
        )

        resultado = self.sender.processar_fila(limite=1, intervalo=0)

        self.assertEqual(resultado, {"processados": 1, "enviados": 1, "falhas": 0})
        self.assertEqual(envios, [("5567999999999", "Alerta de teste")])

        conn = self.abrir_banco()
        fila = conn.execute(
            "SELECT status, tentativas, erro, enviado_em FROM alertas_fila"
        ).fetchone()
        envio = conn.execute(
            "SELECT nome, telefone, status, mensagem, erro FROM alertas_envios"
        ).fetchone()
        conn.close()

        self.assertEqual(fila["status"], "enviado")
        self.assertEqual(fila["tentativas"], 1)
        self.assertIsNone(fila["erro"])
        self.assertIsNotNone(fila["enviado_em"])
        self.assertEqual(envio["nome"], "Maria")
        self.assertEqual(envio["telefone"], "5567999999999")
        self.assertEqual(envio["status"], "enviado")
        self.assertEqual(envio["mensagem"], "Alerta de teste")
        self.assertIsNone(envio["erro"])

    def enfileirar_tipos(self, tipos):
        conn = self.abrir_banco()
        self.addCleanup(conn.close)
        for posicao, tipo in enumerate(tipos):
            evento = f"teste-{posicao}-{tipo}" if tipo else None
            if evento:
                conn.execute("""INSERT OR IGNORE INTO alertas_eventos
                    (evento_id, data_referencia, tipo, nivel) VALUES (?, '2026-12-19', ?, 1)""",
                    (evento, tipo))
            conn.execute("""INSERT INTO alertas_fila (telefone, mensagem, evento_id)
                VALUES ('5567999999999', 'Alerta', ?)""", (evento,))
        conn.commit()

    def test_intervalo_continuo_so_acelera_lote_exclusivo_de_vento(self):
        for tipos, espera in [(("vento",) * 3, 10), (("vento",), 10),
                              (("vento", "chuva", "vento"), 20),
                              (("calor", "frio", "umidade"), 20), ((None,), 20)]:
            with self.subTest(tipos=tipos), \
                 mock.patch.object(self.sender, "verificar_prontidao_evolution", return_value=(True, "")), \
                 mock.patch.object(self.sender, "processar_pendencias"), \
                 mock.patch.object(self.sender, "enviar_whatsapp") as enviar, \
                 mock.patch.object(self.sender.time, "sleep", side_effect=InterruptedError) as pausa:
                self.enfileirar_tipos(tipos)
                with self.assertRaises(InterruptedError):
                    self.sender.rodar_continuamente()
                self.assertEqual(enviar.call_count, len(tipos))
                pausa.assert_called_once_with(espera)

    def test_intervalo_sequencial_por_tipo_inclusive_apos_falha(self):
        self.enfileirar_tipos(["vento", "chuva", "calor"])
        with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=[RuntimeError("503"), None, None]), \
             mock.patch.object(self.sender.time, "sleep") as pausa:
            self.sender.processar_fila(limite=3)
            self.assertEqual(pausa.call_args_list, [mock.call(10), mock.call(20)])

    def test_processa_fila_respeita_intervalo_entre_envios(self):
        self.enfileirar(
            [
                (1, "Maria", "5567999999999", "Alerta 1"),
                (2, "Joao", "5567888888888", "Alerta 2"),
            ]
        )
        envios = []
        pausas = []
        self.sender.enviar_whatsapp = lambda numero, mensagem: envios.append(
            (numero, mensagem)
        )
        self.sender.time.sleep = lambda segundos: pausas.append(segundos)

        resultado = self.sender.processar_fila(limite=2, intervalo=20)

        self.assertEqual(resultado, {"processados": 2, "enviados": 2, "falhas": 0})
        self.assertEqual(len(envios), 2)
        self.assertEqual(pausas, [20])

    def test_falha_da_evolution_fica_na_fila_e_no_historico(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])

        def falhar(numero, mensagem):
            raise Exception("Evolution fora")

        self.sender.enviar_whatsapp = falhar

        resultado = self.sender.processar_fila(limite=1, intervalo=0)

        self.assertEqual(resultado, {"processados": 1, "enviados": 0, "falhas": 1})

        conn = self.abrir_banco()
        fila = conn.execute("SELECT status, tentativas, erro FROM alertas_fila").fetchone()
        envio = conn.execute("SELECT status, erro FROM alertas_envios").fetchone()
        conn.close()

        self.assertEqual(fila["status"], "pendente")
        self.assertEqual(fila["tentativas"], 1)
        self.assertIn("Evolution fora", fila["erro"])
        self.assertEqual(envio["status"], "falhou")
        self.assertIn("Evolution fora", envio["erro"])

    def test_falha_permanente_nao_e_retentada(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
        self.sender.enviar_whatsapp = lambda numero, mensagem: (_ for _ in ()).throw(
            Exception("Erro Evolution API 400: telefone inválido")
        )

        self.sender.processar_fila(limite=1, intervalo=0)

        conn = self.abrir_banco()
        fila = conn.execute(
            "SELECT status, erro_permanente, proxima_tentativa_em FROM alertas_fila"
        ).fetchone()
        conn.close()
        self.assertEqual(fila["status"], "falhou")
        self.assertEqual(fila["erro_permanente"], 1)
        self.assertIsNone(fila["proxima_tentativa_em"])

    def test_prioridade_critica_e_processada_primeiro(self):
        self.enfileirar(
            [
                (1, "Normal", "5567111111111", "Normal"),
                (2, "Critico", "5567222222222", "Critico"),
            ]
        )
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_fila SET prioridade = 100 WHERE nome = 'Critico'")
        conn.commit()
        conn.close()
        envios = []
        self.sender.enviar_whatsapp = lambda numero, mensagem: envios.append(mensagem)

        self.sender.processar_fila(limite=1, intervalo=0)

        self.assertEqual(envios, ["Critico"])

    def test_http_permanente_real_da_evolution_nao_reenvia_nem_com_retry_failed(self):
        for codigo in (400, 401, 403, 404):
            with self.subTest(codigo=codigo):
                self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
                with mock.patch.object(
                    self.sender, "enviar_whatsapp",
                    side_effect=RuntimeError(f"Erro HTTP {codigo} na Evolution API"),
                ) as enviar:
                    self.assertEqual(self.sender.processar_um_envio(), "falhou")
                    self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
                    enviar.assert_called_once()
                conn = self.abrir_banco()
                fila = conn.execute("SELECT * FROM alertas_fila ORDER BY id DESC LIMIT 1").fetchone()
                conn.close()
                self.assertEqual(fila["status"], "falhou")
                self.assertEqual(fila["erro_permanente"], 1)
                self.assertIsNone(fila["proxima_tentativa_em"])

    def test_http_temporario_da_evolution_mantem_backoff(self):
        for codigo in (408, 429, 500, 503):
            with self.subTest(codigo=codigo):
                self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
                with mock.patch.object(
                    self.sender, "enviar_whatsapp",
                    side_effect=RuntimeError(f"Erro HTTP {codigo} na Evolution API"),
                ) as enviar:
                    self.assertEqual(self.sender.processar_um_envio(), "falhou")
                    self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
                    enviar.assert_called_once()
                conn = self.abrir_banco()
                fila = conn.execute("SELECT * FROM alertas_fila ORDER BY id DESC LIMIT 1").fetchone()
                conn.close()
                self.assertEqual(fila["status"], "pendente")
                self.assertEqual(fila["erro_permanente"], 0)
                self.assertIsNotNone(fila["proxima_tentativa_em"])

    def test_retry_failed_recupera_falha_temporaria_abaixo_do_limite(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_fila SET status='falhou', tentativas=2, max_tentativas=4")
        conn.commit()
        conn.close()
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(retry_failed=True), "enviado")
            enviar.assert_called_once()

    def test_retry_failed_nao_ultrapassa_limite_ou_cria_loop_de_falhas(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_fila SET status='falhou', tentativas=3, max_tentativas=4")
        conn.commit()
        conn.close()
        with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=RuntimeError("offline")) as enviar:
            self.assertEqual(
                self.sender.processar_fila(intervalo=0, retry_failed=True),
                {"processados": 1, "enviados": 0, "falhas": 1},
            )
            enviar.assert_called_once()
            self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))

    def test_destinatario_excluido_ou_sem_consentimento_cancela_item_da_fila(self):
        alteracoes = (
            ("DELETE FROM usuarios WHERE id=1", "excluido"),
            ("UPDATE usuarios SET ativo=0 WHERE id=1", "inativo"),
            ("UPDATE usuarios SET receber_whatsapp=0 WHERE id=1", "consentimento"),
            ("UPDATE usuarios SET status_cadastro='pendente' WHERE id=1", "confirmado"),
            ("UPDATE usuarios SET status_cadastro='cancelado' WHERE id=1", "confirmado"),
        )
        for sql, motivo in alteracoes:
            with self.subTest(sql=sql):
                conn = self.abrir_banco()
                conn.execute("DELETE FROM usuarios")
                conn.commit()
                conn.close()
                self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
                conn = self.abrir_banco()
                conn.execute(sql)
                conn.commit()
                conn.close()
                self.assert_previsao_cancelada(motivo=motivo)
                with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
                    self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
                    enviar.assert_not_called()

    def test_cancelamento_de_assinatura_revalida_tambem_previsao_valida(self):
        self.enfileirar_previsao()
        conn = self.abrir_banco()
        conn.execute("DELETE FROM usuarios WHERE id=1")
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="excluido")

    def test_fila_legada_sem_usuario_id_continua_enviando(self):
        self.enfileirar([(None, "Administrador", "5567999999999", "Alerta legado")])
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            enviar.assert_called_once_with("5567999999999", "Alerta legado")

    def test_assinante_legado_com_ativo_ou_status_nulos_continua_enviando(self):
        for ativo, status in ((None, "ativo"), (1, None), (None, None)):
            with self.subTest(ativo=ativo, status=status):
                self.enfileirar([(1, "Maria", "5567999999999", "Alerta legado")])
                conn = self.abrir_banco()
                conn.execute("UPDATE usuarios SET ativo=?, status_cadastro=? WHERE id=1",
                             (ativo, status))
                conn.commit()
                conn.close()
                with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
                    self.assertEqual(self.sender.processar_um_envio(), "enviado")
                    enviar.assert_called_once_with("5567999999999", "Alerta legado")

    def test_telefone_alterado_depois_do_enfileiramento_cancela_envio_antigo(self):
        self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
        conn = self.abrir_banco()
        conn.execute("UPDATE usuarios SET telefone='5567888888888' WHERE id=1")
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="Telefone do destinatario alterado")

    def test_telefone_equivalente_com_ou_sem_formatacao_e_codigo_do_pais_envia(self):
        for telefone in ("+55 (67) 99999-9999", "(67) 99999-9999"):
            with self.subTest(telefone=telefone):
                self.enfileirar([(1, "Maria", "5567999999999", "Alerta de teste")])
                conn = self.abrir_banco()
                conn.execute("UPDATE usuarios SET telefone=? WHERE id=1", (telefone,))
                conn.commit()
                conn.close()
                with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
                    self.assertEqual(self.sender.processar_um_envio(), "enviado")
                    enviar.assert_called_once_with("5567999999999", "Alerta de teste")

    def test_previsao_expirada_e_cancelada_sem_envio_ou_retentativa(self):
        self.enfileirar_previsao(idade_minutos=16)
        self.assert_previsao_cancelada(motivo="expirada")
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertIsNone(self.sender.processar_um_envio(retry_failed=True))
            enviar.assert_not_called()

    def test_previsao_sem_horario_valido_ou_futuro_e_cancelada(self):
        for horario in (None, "invalido", (self.now + timedelta(minutes=2)).isoformat()):
            with self.subTest(horario=horario):
                evento_id = self.enfileirar_previsao()
                conn = self.abrir_banco()
                conn.execute("UPDATE alertas_eventos SET ocorrido_em_local=? WHERE evento_id=?",
                             (horario, evento_id))
                conn.commit()
                conn.close()
                self.assert_previsao_cancelada()

    def test_previsao_orfa_e_cancelada_sem_imitar_alerta_generico(self):
        evento_id = self.enfileirar_previsao()
        conn = self.abrir_banco()
        conn.execute("DELETE FROM alertas_eventos WHERE evento_id=?", (evento_id,))
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="metadados")

    def test_previsao_atual_com_impacto_confirmado_pode_ser_enviada(self):
        self.enfileirar_previsao(idade_minutos=5)
        snapshot = self.snapshot()
        snapshot["alerta_preventivo"]["projected_impact_eta_minutes"] = 25
        self.atualizar_snapshot(snapshot)
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            enviar.assert_called_once()
            numero, mensagem = enviar.call_args.args
            self.assertEqual(numero, "5567999999999")
            self.assertTrue(mensagem.startswith("⚠️ *ATENÇÃO | POSSIBILIDADE DE CHUVA*\n"))
            self.assertNotIn("Maria", mensagem)
            self.assertIn("⏱️ Entrada na área monitorada: *em cerca de 25 min*", mensagem)
            self.assertNotIn("40 min", mensagem)
        conn = self.abrir_banco()
        fila = conn.execute("SELECT mensagem FROM alertas_fila").fetchone()
        historico = conn.execute("SELECT mensagem FROM alertas_envios").fetchone()
        conn.close()
        self.assertEqual(fila["mensagem"], mensagem)
        self.assertEqual(historico["mensagem"], mensagem)

    def test_revalidacao_corrige_eta_zero_e_pequeno_antes_do_transporte(self):
        for eta, expected in ((0, "já está na área monitorada"),
                              (0.2, "⏱️ Entrada na área monitorada: *em menos de 1 min*")):
            with self.subTest(eta=eta):
                self.enfileirar_previsao()
                snapshot = self.snapshot()
                snapshot["alerta_preventivo"].update(distance_km=0.2,
                                                     projected_impact_eta_minutes=eta)
                self.atualizar_snapshot(snapshot)
                with mock.patch.object(self.sender, "enviar_whatsapp") as send:
                    self.assertEqual(self.sender.processar_um_envio(), "enviado")
                text = send.call_args.args[1]
                self.assertIn(expected, text)
                self.assertIn("menos de 1 km da estação", text)
                self.assertNotIn("0 min", text)
                if eta == 0:
                    self.assertNotIn("se aproximando", text)
                conn = self.abrir_banco()
                try:
                    queued = conn.execute("SELECT mensagem FROM alertas_fila ORDER BY id DESC LIMIT 1").fetchone()[0]
                    history = conn.execute("SELECT mensagem FROM alertas_envios ORDER BY id DESC LIMIT 1").fetchone()[0]
                finally:
                    conn.close()
                self.assertEqual(queued, text)
                self.assertEqual(history, text)

    def test_ttl_e_configuravel_e_horario_local_sem_offset_e_interpretado_corretamente(self):
        evento_id = self.enfileirar_previsao(idade_minutos=20)
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_eventos SET ocorrido_em_local=? WHERE evento_id=?",
                     ("2026-10-03 07:40:00", evento_id))
        conn.commit()
        conn.close()
        with (mock.patch.dict(os.environ, {"NOWCASTING_ALERT_DELIVERY_MAX_AGE_MINUTES": "30"}),
              mock.patch.object(self.sender, "enviar_whatsapp") as enviar):
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            enviar.assert_called_once()

    def test_limites_inclusivos_de_ttl_e_tolerancia_de_relogio(self):
        for idade in (15, -1):
            with self.subTest(idade=idade):
                self.enfileirar_previsao(idade_minutos=idade)
                with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
                    self.assertEqual(self.sender.processar_um_envio(), "enviado")
                    enviar.assert_called_once()

    def test_cancelamento_nao_e_contado_como_falha_de_rede(self):
        self.enfileirar_previsao(idade_minutos=16)
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            resultado = self.sender.processar_fila(limite=1, intervalo=0)
            enviar.assert_not_called()
        self.assertEqual(resultado, {"processados": 1, "enviados": 0, "falhas": 0})

    def test_evento_parcialmente_entregue_registra_cancelamento_dos_restantes(self):
        evento_id = self.enfileirar_previsao(idade_minutos=16)
        self.enfileirar([(2, "Joao", "5567888888888", "Previsao antiga")])
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_fila SET evento_id=?, status='enviado' WHERE usuario_id=2",
                     (evento_id,))
        conn.commit()
        conn.close()
        with mock.patch.object(self.sender, "enviar_whatsapp") as enviar:
            self.assertEqual(self.sender.processar_um_envio(), "cancelado")
            enviar.assert_not_called()
        conn = self.abrir_banco()
        evento = conn.execute("SELECT status, enviados, falhas FROM alertas_eventos").fetchone()
        conn.close()
        self.assertEqual(dict(evento), {"status": "concluido_com_cancelamentos", "enviados": 1, "falhas": 0})

    def test_retentativa_e_retomada_de_envio_revalidam_idade(self):
        for status in ("pendente", "falhou", "reservado"):
            with self.subTest(status=status):
                evento_id = self.enfileirar_previsao(idade_minutos=16, status=status)
                conn = self.abrir_banco()
                conn.execute("UPDATE alertas_fila SET atualizado_em=datetime('now', '-1 hour') "
                             "WHERE evento_id=?", (evento_id,))
                conn.commit()
                conn.close()
                self.assert_previsao_cancelada(retry_failed=True, motivo="expirada")

    def test_retentativa_de_falha_temporaria_nao_envia_previsao_que_expirou(self):
        self.enfileirar_previsao()
        with mock.patch.object(self.sender, "enviar_whatsapp", side_effect=RuntimeError("offline")):
            self.assertEqual(self.sender.processar_um_envio(), "falhou")
        self.agora_mock.return_value = self.now + timedelta(minutes=16)
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_fila SET proxima_tentativa_em=NULL")
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="expirada")

    def test_desativacao_no_painel_cancela_previsao_ja_enfileirada(self):
        from services.runtime_alert_controls import salvar_controle
        self.enfileirar_previsao()
        salvar_controle("public", False)
        self.assert_previsao_cancelada(motivo="desativados")

    def test_previsao_sem_snapshot_valido_e_cancelada(self):
        for snapshot in (None, {}, {"radar": []}):
            with self.subTest(snapshot=snapshot):
                self.enfileirar_previsao()
                self.atualizar_snapshot(snapshot)
                self.assert_previsao_cancelada()

    def test_snapshot_corrompido_ou_desatualizado_cancela_previsao(self):
        self.enfileirar_previsao()
        conn = self.abrir_banco()
        conn.execute("UPDATE nowcasting_snapshots SET estado_json='{json-invalido'")
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="indisponivel")
        self.enfileirar_previsao()
        snapshot = self.snapshot()
        snapshot["gerado_em_utc"] = (self.now - timedelta(minutes=11)).isoformat()
        self.atualizar_snapshot(snapshot)
        self.assert_previsao_cancelada(motivo="snapshot_stale")

    def test_perda_da_trajetoria_ou_interceptacao_cancela_previsao(self):
        for campo, valor in (("approaching", False), ("trajectory_compatible", False),
                             ("projected_impact", False), ("trajectory_frames_used", 3)):
            with self.subTest(campo=campo):
                self.enfileirar_previsao()
                snapshot = self.snapshot()
                snapshot["alerta_preventivo"][campo] = valor
                self.atualizar_snapshot(snapshot)
                self.assert_previsao_cancelada(motivo="revalidacao")

    def test_intensidade_reduzida_cancela_texto_mais_severo(self):
        self.enfileirar_previsao(nivel=3)
        self.assert_previsao_cancelada(motivo="Intensidade atual inferior")

    def test_chuva_local_observada_cancela_previsao_pendente(self):
        self.enfileirar_previsao()
        snapshot = self.snapshot()
        snapshot["escola"]["rain_rate"] = 1
        self.atualizar_snapshot(snapshot)
        self.assert_previsao_cancelada(motivo="local_event_observed")

    def test_outro_episodio_nao_revalida_previsao_antiga(self):
        from services.nowcasting_public_alerts import carregar_estado, salvar_estado
        self.enfileirar_previsao()
        conn = self.abrir_banco()
        estado = carregar_estado(conn)
        estado["episode_id"] = "f" * 32
        salvar_estado(conn, estado)
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="nao esta mais ativo")

    def test_novo_track_sem_confirmacao_nao_autoriza_item_antigo(self):
        self.enfileirar_previsao()
        snapshot = self.snapshot()
        snapshot["alerta_preventivo"]["track_id"] = 28
        self.atualizar_snapshot(snapshot)
        self.assert_previsao_cancelada(motivo="dupla confirmacao")

    def test_perda_de_confirmacao_publica_cancela_item_pendente(self):
        from services.nowcasting_public_alerts import carregar_estado, salvar_estado
        self.enfileirar_previsao()
        conn = self.abrir_banco()
        estado = carregar_estado(conn)
        estado["pending_tracking_count"] = 1
        salvar_estado(conn, estado)
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="dupla confirmacao")

    def test_confirmacao_antiga_futura_ou_sem_horario_nao_revalida_previsao(self):
        from services.nowcasting_public_alerts import carregar_estado, salvar_estado
        for minutos in (None, -16, 1):
            with self.subTest(minutos=minutos):
                self.enfileirar_previsao()
                conn = self.abrir_banco()
                estado = carregar_estado(conn)
                estado["pending_tracking_observed_at"] = (
                    (self.now + timedelta(minutes=minutos)).isoformat()
                    if minutos is not None else None
                )
                salvar_estado(conn, estado)
                conn.commit()
                conn.close()
                self.assert_previsao_cancelada(motivo="dupla confirmacao recente")

    def test_escalonamento_substitui_item_antigo_por_nivel_maior(self):
        from services.nowcasting_public_alerts import carregar_estado, salvar_estado
        self.enfileirar_previsao(nivel=1)
        conn = self.abrir_banco()
        estado = carregar_estado(conn)
        estado.update(highest_enqueued_severity=2, last_enqueued_alert_level="ATENCAO",
                      last_enqueued_radar_intensity="HIGH")
        salvar_estado(conn, estado)
        conn.commit()
        conn.close()
        self.assert_previsao_cancelada(motivo="substituida")

    def test_alerta_de_chuva_observada_nao_usa_ttl_nem_gates_de_previsao(self):
        evento_id = self.enfileirar_previsao(idade_minutos=120)
        conn = self.abrir_banco()
        conn.execute("UPDATE alertas_eventos SET tipo='chuva', evento_id='chuva:observada', "
                     "ocorrido_em_local=NULL WHERE evento_id=?", (evento_id,))
        conn.execute("UPDATE alertas_fila SET evento_id='chuva:observada'")
        conn.commit()
        conn.close()
        with (mock.patch.dict(os.environ, {"NOWCASTING_ENABLED": "false"}),
              mock.patch("services.nowcasting_repository.obter_ultimo_snapshot") as carregar,
              mock.patch.object(self.sender, "enviar_whatsapp") as enviar):
            self.assertEqual(self.sender.processar_um_envio(), "enviado")
            enviar.assert_called_once()
            carregar.assert_not_called()


if __name__ == "__main__":
    unittest.main()
