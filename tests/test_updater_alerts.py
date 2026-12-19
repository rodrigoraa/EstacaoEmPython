import importlib
from contextlib import closing
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ESTACAO_DIR = PROJECT_ROOT / "estacao"
sys.path.insert(0, str(ESTACAO_DIR))


class AlertasWorkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ESTACAO_DB"] = str(Path(self.tmp.name) / "estacao_teste.db")
        os.environ["SECRET_KEY"] = "segredo-teste"
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "1"
        os.environ["ALERTA_VENTO_JANELA_MINUTOS"] = "3"

        import database

        self.database = importlib.reload(database)
        self.database.init_db()

        import workers.updater

        self.updater = importlib.reload(workers.updater)

    def tearDown(self):
        self.tmp.cleanup()
        for chave in (
            "ESTACAO_DB",
            "SECRET_KEY",
            "ALERTA_CONFIRMACOES_NIVEL_1",
            "ALERTA_VENTO_JANELA_MINUTOS",
        ):
            os.environ.pop(chave, None)

    def abrir_banco(self):
        conn = sqlite3.connect(os.environ["ESTACAO_DB"])
        conn.row_factory = sqlite3.Row
        return conn

    def test_executar_persiste_antes_de_processar_alertas(self):
        dados = {
            "leitura_bruta_id": 321,
            "station_data_hora_local": "2026-07-19T12:00:00-04:00",
            "temp": 25.0,
            "sensacao": 26.0,
            "umidade": 70.0,
            "pressao": 1012.0,
            "uv": 3.0,
            "radiacao": 450.0,
            "vento": 8.0,
            "rajada": 12.0,
            "rajada_max": 15.0,
            "vento_dir": 180.0,
            "chuva_rate": 0.0,
            "chuva_evento": 1.0,
            "chuva_hoje": 2.0,
            "validade_alertas": {
                "temperatura": True,
                "sensacao": True,
                "vento": True,
                "chuva": True,
                "umidade": True,
                "uv": True,
            },
        }
        ordem = []
        persistir = mock.Mock(side_effect=lambda *args, **kwargs: ordem.append("persistir"))
        acumular = mock.Mock(
            side_effect=lambda *args, **kwargs: ordem.append("acumular")
            or {"rajada_max_corrigida": 15.0, "chuva_total_corrigida": 2.0}
        )
        alertar = mock.Mock(side_effect=lambda *args, **kwargs: ordem.append("alertar"))

        with (
            mock.patch.object(self.updater, "obter_dados", return_value=dados),
            mock.patch.object(
                self.updater,
                "preparar_dados_novo_dia",
                return_value=(dados, "2026-07-19"),
            ),
            mock.patch.object(self.updater, "salvar_historico_clima", persistir),
            mock.patch.object(
                self.updater.acumulados,
                "atualizar_acumulado_diario",
                acumular,
            ),
            mock.patch.object(self.updater, "verificar_alertas", alertar),
            mock.patch.object(
                self.updater,
                "carregar_estado",
                return_value={"rajada_max_nuvem": 15.0},
            ),
            mock.patch.object(self.updater, "salvar_estado"),
            mock.patch.object(self.updater, "log"),
        ):
            self.updater.executar()

        self.assertEqual(ordem, ["persistir", "acumular", "alertar"])
        persistir.assert_called_once_with(dados, leitura_bruta_id=321)
        acumular.assert_called_once_with(dados, "2026-07-19")
        alertar.assert_called_once_with(
            25.0,
            26.0,
            15.0,
            2.0,
            70.0,
            3.0,
            data_referencia="2026-07-19",
            ocorrido_em_local="2026-07-19T12:00:00-04:00",
            validade_alertas=dados["validade_alertas"],
            chuva_leitura=2.0,
            dados_vento=dados,
            chuva_zerou_hoje=False,
        )

    def test_enviar_alerta_enfileira_para_usuario_inscrito(self):
        conn = self.abrir_banco()
        conn.execute(
            """
            INSERT INTO usuarios (nome, telefone, receber_whatsapp)
            VALUES (?, ?, ?)
            """,
            ("Maria", "(67) 99999-9999", 1),
        )
        conn.commit()
        conn.close()

        self.updater.log = lambda mensagem: None

        resultado = self.updater.enviar_alerta("Alerta de teste")

        self.assertEqual(resultado, {"total": 1, "enfileirados": 1, "falhas": 0})

        conn = self.abrir_banco()
        row = conn.execute(
            """
            SELECT nome, telefone, status, tentativas, mensagem, erro
            FROM alertas_fila
            """
        ).fetchone()
        total_envios = conn.execute("SELECT COUNT(*) FROM alertas_envios").fetchone()[0]
        conn.close()

        self.assertEqual(row["nome"], "Maria")
        self.assertEqual(row["telefone"], "5567999999999")
        self.assertEqual(row["status"], "pendente")
        self.assertEqual(row["tentativas"], 0)
        self.assertIn("Alerta de teste", row["mensagem"])
        self.assertNotIn("/unsubscribe?token=", row["mensagem"])
        self.assertNotIn("Para cancelar os alertas", row["mensagem"])
        self.assertIsNone(row["erro"])
        self.assertEqual(total_envios, 0)

    def test_enviar_alerta_nao_aguarda_entre_usuarios(self):
        conn = self.abrir_banco()
        conn.executemany(
            """
            INSERT INTO usuarios (nome, telefone, receber_whatsapp)
            VALUES (?, ?, ?)
            """,
            [
                ("Maria", "67999999999", 1),
                ("Joao", "67888888888", 1),
            ],
        )
        conn.commit()
        conn.close()

        pausas = []
        self.updater.log = lambda mensagem: None
        self.updater.time.sleep = lambda segundos: pausas.append(segundos)

        resultado = self.updater.enviar_alerta("Alerta de teste")

        self.assertEqual(resultado, {"total": 2, "enfileirados": 2, "falhas": 0})
        self.assertEqual(pausas, [])

        conn = self.abrir_banco()
        total_fila = conn.execute("SELECT COUNT(*) FROM alertas_fila").fetchone()[0]
        conn.close()
        self.assertEqual(total_fila, 2)

    def test_alerta_omite_registro_mas_preserva_horario_no_evento(self):
        conn = self.abrir_banco()
        conn.execute(
            """
            INSERT INTO usuarios (nome, telefone, receber_whatsapp)
            VALUES (?, ?, ?)
            """,
            ("Rodrigo", "67999999999", 1),
        )
        conn.commit()
        conn.close()

        self.updater.log = lambda mensagem: None
        estado = self.updater.estado_alertas_padrao("2026-07-20")
        ocorrido_em_local = "2026-07-20T07:17:00-04:00"

        with mock.patch.object(self.updater, "salvar_estado"):
            marcado = self.updater.marcar_alerta_enviado(
                estado,
                "nivel_vento",
                1,
                "🌬️ *ALERTA: Vento Forte!*\nRajadas de *42.2 km/h*.",
                valor=42.2,
                unidade="km/h",
                ocorrido_em_local=ocorrido_em_local,
            )

        conn = self.abrir_banco()
        mensagem = conn.execute("SELECT mensagem FROM alertas_fila").fetchone()[0]
        evento = conn.execute(
            "SELECT ocorrido_em_local FROM alertas_eventos"
        ).fetchone()
        conn.close()

        self.assertTrue(marcado)
        self.assertNotIn("Registro:", mensagem)
        self.assertIn("Rajadas de *42.2 km/h*.", mensagem)
        self.assertEqual(evento["ocorrido_em_local"], ocorrido_em_local)

    def test_evento_idempotente_nao_duplica_fila(self):
        self.updater.log = lambda mensagem: None
        conn = self.abrir_banco()
        conn.execute(
            "INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
            ("Maria", "67999999999"),
        )
        conn.commit()
        conn.close()
        evento = {
            "evento_id": "2026-07-19:vento:1:0",
            "data_referencia": "2026-07-19",
            "tipo": "vento",
            "nivel": 1,
            "valor": 45.0,
            "unidade": "km/h",
            "prioridade": 50,
        }

        primeiro = self.updater.enviar_alerta("Vento forte", evento=evento)
        segundo = self.updater.enviar_alerta("Vento forte", evento=evento)

        conn = self.abrir_banco()
        total_fila = conn.execute("SELECT COUNT(*) FROM alertas_fila").fetchone()[0]
        total_eventos = conn.execute("SELECT COUNT(*) FROM alertas_eventos").fetchone()[0]
        conn.close()
        self.assertEqual(primeiro["enfileirados"], 1)
        self.assertTrue(segundo["duplicado"])
        self.assertEqual(total_fila, 1)
        self.assertEqual(total_eventos, 1)

    def test_nivel_1_exige_duas_leituras_consecutivas(self):
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.data_local = lambda: "2026-07-19"
        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(36.0, 36.0, 0, 0, 50, 0)
        self.assertEqual(mensagens, [])
        self.updater.verificar_alertas(36.0, 36.0, 0, 0, 50, 0)
        self.assertEqual(len(mensagens), 1)

    def test_pico_isolado_nao_vira_alerta_extremo_nem_aparece_no_aviso_comum(self):
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            def medir(minuto, temp, umidade):
                self.updater.verificar_alertas(
                    temp, temp, 0, 0, umidade, 0, data_referencia="2026-07-19",
                    ocorrido_em_local=f"2026-07-19T14:{minuto:02d}:00-04:00",
                )

            medir(0, 36, 28)
            medir(1, 43, 17)
            medir(1, 43, 17)
            enviar.assert_not_called()
            medir(2, 36, 28)
            self.assertEqual([(c.kwargs["evento"]["nivel"], c.kwargs["evento"]["valor"])
                              for c in enviar.call_args_list], [(1, 36), (1, 28)])
            medir(3, 40, 20)
            self.assertEqual(enviar.call_count, 2)
            medir(4, 41, 18)
            medir(5, 42, 17)
            self.assertEqual([(c.kwargs["evento"]["nivel"], c.kwargs["evento"]["valor"])
                              for c in enviar.call_args_list[2:]], [(2, 41), (2, 18)])

    def test_frio_extremo_e_congelante_exigem_confirmacoes_independentes(self):
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            def medir(minuto, temp, valida=True):
                self.updater.verificar_alertas(
                    temp, 0, 0, 0, 50, 0, data_referencia="2026-07-19",
                    ocorrido_em_local=f"2026-07-19T05:{minuto:02d}:00-04:00",
                    validade_alertas={"temperatura": valida, "sensacao": False},
                )

            medir(0, 5)
            medir(1, 1, False)
            medir(2, 4)
            medir(3, 1)
            enviar.assert_not_called()
            medir(4, 5)
            medir(5, 2)
            medir(18, 1)
            self.assertEqual(enviar.call_count, 1)
            medir(19, 2)
            self.assertEqual([(c.kwargs["evento"]["nivel"], c.kwargs["evento"]["valor"])
                              for c in enviar.call_args_list], [(2, 5), (3, 2)])

    def test_campo_invalido_nao_gera_alerta_critico(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.data_local = lambda: "2026-07-19"
        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(
            25, 25, 0, 0, 0, 0,
            validade_alertas={
                "temperatura": True,
                "sensacao": True,
                "vento": True,
                "chuva": True,
                "umidade": False,
                "uv": True,
            },
        )

        self.assertEqual(mensagens, [])

    def test_alerta_vento_aguarda_janela_e_usa_maior_rajada(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        mensagens = []
        eventos = []
        inicio = datetime(2026, 7, 19, 12, 0, tzinfo=timezone(timedelta(hours=-4)))
        horarios = iter(
            [
                inicio,
                inicio + timedelta(minutes=1),
                inicio + timedelta(minutes=3),
            ]
        )
        self.updater.agora_local = lambda: next(horarios)
        self.updater.enviar_alerta = lambda mensagem, evento=None: (
            mensagens.append(mensagem),
            eventos.append(evento),
        ) and {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(
            25, 25, 40.4, 0, 50, 0,
            data_referencia="2026-07-19",
            ocorrido_em_local="2026-07-19T12:00:00-04:00",
        )
        self.updater.verificar_alertas(
            25, 25, 46.2, 0, 50, 0,
            data_referencia="2026-07-19",
            ocorrido_em_local="2026-07-19T12:01:00-04:00",
        )
        self.assertEqual(mensagens, [])

        self.updater.verificar_alertas(
            25, 25, 46.2, 0, 50, 0,
            data_referencia="2026-07-19",
            ocorrido_em_local="2026-07-19T12:03:00-04:00",
        )

        self.assertEqual(
            mensagens,
            ["🌬️ *ALERTA DE VENTO FORTE*\n\n💨 Rajada: *46,2 km/h*"],
        )
        self.assertEqual(eventos[0]["valor"], 46.2)
        self.assertEqual(
            eventos[0]["ocorrido_em_local"], "2026-07-19T12:01:00-04:00"
        )
        estado = self.updater.carregar_estado()
        self.assertEqual(estado["nivel_vento"], 1)
        self.assertIsNone(estado["vento_observacao_inicio"])

    def test_vento_reinicia_minuto_apenas_ao_subir_de_nivel(self):
        os.environ.pop("ALERTA_VENTO_JANELA_MINUTOS", None)
        self.assertEqual(self.updater.configuracao_alertas()["vento_janela_minutos"], 1)
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        mensagens = []
        inicio = datetime(2026, 7, 19, 12, 0, tzinfo=timezone(timedelta(hours=-4)))
        horarios = iter(inicio + timedelta(seconds=s) for s in (0, 30, 89, 90))
        self.updater.agora_local = lambda: next(horarios)
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(
            25, 25, 40.4, 0, 50, 0, data_referencia="2026-07-19"
        )
        self.updater.verificar_alertas(
            25, 25, 65.0, 0, 50, 0, data_referencia="2026-07-19"
        )
        self.updater.verificar_alertas(25, 25, 72, 0, 50, 0, data_referencia="2026-07-19")
        self.assertEqual(mensagens, [])
        self.updater.verificar_alertas(25, 25, 12, 0, 50, 0, data_referencia="2026-07-19")

        self.assertEqual(
            mensagens,
            ["🌪️ *ALERTA DE VENTO MUITO FORTE*\n\n💨 Rajada: *72 km/h*"],
        )
        estado = self.updater.carregar_estado()
        self.assertEqual(estado["nivel_vento"], 2)
        self.assertIsNone(estado["vento_observacao_inicio"])

    def test_indice_uv_nao_gera_alerta(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.data_local = lambda: "2026-07-19"
        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(25, 25, 0, 0, 50, 30)

        self.assertEqual(mensagens, [])

    def test_calor_so_rearma_abaixo_do_limite_de_histerese(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        estado = self.updater.estado_alertas_padrao("2026-07-19")
        estado["nivel_calor"] = 1

        self.updater.atualizar_rearme_condicoes_instantaneas(estado, 34.0, 50)
        self.assertEqual(estado["nivel_calor"], 1)
        self.updater.atualizar_rearme_condicoes_instantaneas(estado, 32.9, 50)
        self.assertEqual(estado["nivel_calor"], 0)

    def test_confirmacoes_cruzam_meia_noite_sem_ignorar_lacunas(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar, \
             mock.patch.object(self.updater, "salvar_resumo_diario_banco"):
            def medir(dia, hora, temp, umidade):
                instante = f"2026-07-{dia}T{hora}:00-04:00"
                _, data = self.updater.preparar_dados_novo_dia({"station_data_hora_local": instante})
                self.updater.verificar_alertas(temp, temp, 0, 0, umidade, 0,
                    data_referencia=data, ocorrido_em_local=instante)

            medir(19, "23:59", 41, 17)
            medir(20, "00:00", 41, 17)
            medir(20, "23:59", 4, 50)
            medir(21, "00:00", 4, 50)
            self.assertEqual([(c.kwargs["evento"]["tipo"], c.kwargs["evento"]["nivel"])
                              for c in enviar.call_args_list], [("calor", 2), ("umidade", 2), ("frio", 2)])
            medir(21, "23:59", 36, 28)
            medir(22, "00:10", 36, 28)
            self.assertEqual(enviar.call_count, 3)
            medir(22, "00:11", 36, 28)
            self.assertEqual(enviar.call_count, 5)

    def test_pico_isolado_antes_da_meia_noite_nao_dispara_alerta(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        with mock.patch.object(self.updater, "enviar_alerta") as enviar, \
             mock.patch.object(self.updater, "salvar_resumo_diario_banco"):
            self.updater.verificar_alertas(43, 43, 0, 0, 16, 0, data_referencia="2026-07-19",
                ocorrido_em_local="2026-07-19T23:59:00-04:00")
            self.updater.verificar_alertas(26, 26, 0, 0, 55, 0, data_referencia="2026-07-20",
                ocorrido_em_local="2026-07-20T00:00:00-04:00")
            enviar.assert_not_called()
            self.assertEqual(self.updater.carregar_estado()["confirmacoes"], {})

    def test_lacuna_reinicia_confirmacoes_de_calor_frio_e_umidade(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            def medir(hora, temp, umidade):
                self.updater.verificar_alertas(temp, temp, 0, 0, umidade, 0,
                    data_referencia="2026-07-19", ocorrido_em_local=f"2026-07-19T{hora}:00-04:00")

            medir("10:00", 36, 25)
            medir("15:00", 36, 25)
            enviar.assert_not_called()
            medir("15:01", 36, 25)
            medir("16:00", 10, 55)
            medir("19:00", 10, 55)
            self.assertEqual(enviar.call_count, 2)
            medir("19:01", 10, 55)
            self.assertEqual([c.kwargs["evento"]["tipo"] for c in enviar.call_args_list],
                             ["calor", "umidade", "frio"])

    def test_frio_exige_recuperacao_simultanea_sem_impedir_escalada(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            def medir(temp, sensacao, validade=None):
                self.updater.verificar_alertas(temp, sensacao, 0, 0, 50, 0, validade_alertas=validade)

            for _ in range(5):
                medir(15, 12)
            medir(16, 14)
            medir(12, 16)
            medir(17, 18, {"temperatura": True, "sensacao": False})
            medir(15, 12)
            self.assertEqual(enviar.call_count, 1)
            medir(5, 4)
            medir(5, 4)
            medir(2, 1)
            medir(2, 1)
            medir(15, 15)
            medir(11, 11)
            self.assertEqual([c.kwargs["evento"]["nivel"] for c in enviar.call_args_list], [1, 2, 3, 1])

    def test_escalada_cancela_so_inferiores_do_mesmo_ciclo(self):
        from workers import whatsapp_sender
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with closing(self.database.get_db()) as conn:
            conn.executemany("INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
                             [("Ana", "67999999991"), ("Bia", "67999999992"), ("Caio", "67999999993")])
            conn.commit()
            estado = self.updater.estado_alertas_padrao("2026-07-19")
            def alerta(tipo, nivel):
                self.updater.marcar_alerta_enviado(estado, "nivel_" + tipo, nivel, tipo + str(nivel))

            alerta("vento", 2)
            entregue = whatsapp_sender.reivindicar_proximo_envio(conn)
            whatsapp_sender.marcar_enviado(conn, entregue)
            em_envio = whatsapp_sender.reivindicar_proximo_envio(conn)
            alerta("vento", 3)
            whatsapp_sender.marcar_falhou(conn, em_envio, "timeout")
            self.assertEqual([r[0] for r in conn.execute(
                "SELECT status FROM alertas_fila WHERE mensagem LIKE '%vento2%' ORDER BY id"
            )], ["enviado", "cancelado", "cancelado"])
            for tipo in ("calor", "frio", "umidade"):
                alerta(tipo, 1)
                estado["ciclo_" + tipo] += 1
                estado["nivel_" + tipo] = 0
                alerta(tipo, 1)
                alerta(tipo, 2)
                for nivel, ciclo, status in [(1, 0, "pendente"), (1, 1, "cancelado"), (2, 1, "pendente")]:
                    self.assertEqual(conn.execute(
                        "SELECT COUNT(*) FROM alertas_fila WHERE evento_id=? AND status=?",
                        (f"2026-07-19:{tipo}:{nivel}:{ciclo}", status)
                    ).fetchone()[0], 3)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM alertas_fila WHERE status='pendente' AND evento_id LIKE '%:vento:3:%'"
            ).fetchone()[0], 3)

    def test_escalada_parcial_preserva_aviso_se_faltar_substituto_e_revalida_retomada(self):
        from workers import whatsapp_sender
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with closing(self.database.get_db()) as conn:
            conn.executemany("INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
                             [("Ana", "67999999991"), ("Bia", "67999999992")])
            conn.execute("""CREATE TRIGGER falha_parcial BEFORE INSERT ON alertas_fila
                            WHEN NEW.nome='Bia' AND NEW.evento_id LIKE '%:vento:3:%'
                            BEGIN SELECT RAISE(ABORT, 'falha de teste'); END""")
            conn.commit()
            estado = self.updater.estado_alertas_padrao("2026-07-19")
            self.updater.marcar_alerta_enviado(estado, "nivel_vento", 2, "Forte")
            interrompido = whatsapp_sender.reivindicar_proximo_envio(conn)
            self.updater.marcar_alerta_enviado(estado, "nivel_vento", 3, "Crítico")
            conn.execute("UPDATE alertas_fila SET atualizado_em=datetime('now','-1 day') WHERE id=?",
                         (interrompido["id"],))
            conn.commit()
            with mock.patch.object(whatsapp_sender, "enviar_whatsapp") as enviar:
                self.assertEqual(whatsapp_sender.processar_um_envio(), "enviado")
                self.assertEqual(whatsapp_sender.processar_um_envio(), "cancelado")
                self.assertEqual(whatsapp_sender.processar_um_envio(), "enviado")
                self.assertEqual([c.args[0] for c in enviar.call_args_list],
                                 ["5567999999991", "5567999999992"])
                self.assertIn("Crítico", enviar.call_args_list[0].args[1])
                self.assertIn("Forte", enviar.call_args_list[1].args[1])

    def test_escalada_frio_apos_meia_noite_substitui_aviso_da_mesma_noite(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with closing(self.database.get_db()) as conn:
            conn.execute("INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES ('Ana','67999999991',1)")
            conn.commit()
            for dia, temp in [("2026-07-19", 11), ("2026-07-20", 4)]:
                self.updater.verificar_alertas(temp, temp, 0, 0, 50, 0, data_referencia=dia)
            self.updater.verificar_alertas(4, 4, 0, 0, 50, 0, data_referencia="2026-07-20")
            self.assertEqual([r[0] for r in conn.execute("SELECT status FROM alertas_fila ORDER BY id")],
                             ["cancelado", "pendente"])

    def test_todos_recebem_o_registro_original_mesmo_apos_normalizacao(self):
        from workers import whatsapp_sender
        os.environ.pop("ALERTA_CONFIRMACOES_NIVEL_1", None)
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with closing(self.database.get_db()) as conn:
            conn.executemany("INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
                             [("Ana", "67999999991"), ("Bia", "67999999992")])
            conn.commit()

        def medir(hora, temp, umidade, minuto=7):
            self.updater.verificar_alertas(
                temp, temp + 1, 0, 0, umidade, 0, data_referencia="2026-07-19",
                ocorrido_em_local=f"2026-07-19T{hora:02d}:{minuto:02d}:00-04:00",
            )

        casos = [
            (35, 55, "ALERTA DE CALOR", "🌡️ Temperatura: *35 °C*"),
            (40, 55, "ALERTA DE CALOR EXTREMO", "🌡️ Temperatura: *40 °C*"),
            (12, 55, "ALERTA DE FRIO", "🌡️ Temperatura: *12 °C*"),
            (5, 55, "ALERTA DE FRIO EXTREMO", "🌡️ Temperatura: *5 °C*"),
            (2, 55, "FRIO CONGELANTE", "🌡️ Temperatura: *2 °C*"),
            (25, 30, "ALERTA DE UMIDADE BAIXA", "💧 Umidade relativa do ar: *30%*"),
            (25, 20, "ALERTA DE UMIDADE MUITO BAIXA", "💧 Umidade relativa do ar: *20%*"),
        ]
        for i, (temp, umidade, titulo, registro) in enumerate(casos):
            hora = 6 + i * 2
            with self.subTest(titulo=titulo), mock.patch.object(whatsapp_sender, "enviar_whatsapp") as enviar:
                medir(hora, temp, umidade, minuto=6)
                self.assertIsNone(whatsapp_sender.processar_um_envio())
                medir(hora, temp, umidade)
                self.assertEqual(whatsapp_sender.processar_um_envio(), "enviado")
                medir(hora + 1, 25, 55)
                self.assertEqual(whatsapp_sender.processar_um_envio(), "enviado")
                self.assertIsNone(whatsapp_sender.processar_um_envio())
                self.assertEqual({c.args[0] for c in enviar.call_args_list}, {"5567999999991", "5567999999992"})
                primeira, segunda = [c.args[1] for c in enviar.call_args_list]
                self.assertEqual(primeira, segunda)
                self.assertIn(titulo, primeira)
                self.assertIn(registro, primeira)
                self.assertIn(f"\n🕐 Horário: *{hora:02d}h07*\n\n", primeira)
                if temp != 25:
                    icone = "🥵" if temp >= 35 else "🥶"
                    self.assertIn(f"{icone} Sensação térmica: *{temp + 1} °C*\n", primeira)
                self.assertTrue(primeira.endswith(
                    "\n\n📍 Distrito de São José – Vicentina/MS\n\n"
                    f"Para mais informações, acesse:\n{self.updater.PUBLIC_BASE_URL}"
                ))
                self.assertNotIn("19/07", primeira)
                self.assertNotIn("ATENÇÃO,", primeira)

    def test_registro_de_frio_usa_apenas_medicoes_validas(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            self.updater.verificar_alertas(
                0, 11, 0, 0, 50, 0, data_referencia="2026-07-19",
                ocorrido_em_local="2026-07-19T17:00:00+00:00",
                validade_alertas={"temperatura": False, "sensacao": True},
            )
            texto = enviar.call_args.args[0]
            self.assertIn("🥶 Sensação térmica: *11 °C*\n🕐 Horário: *13h00*", texto)
            self.assertNotIn("*0 °C*", texto)
            self.assertEqual(enviar.call_args.kwargs["evento"]["valor"], 11)

    def test_alerta_calor_omite_sensacao_invalida_e_usa_hora_da_confirmacao(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        os.environ["ALERTA_CONFIRMACOES_NIVEL_1"] = "2"
        with mock.patch.object(self.updater, "enviar_alerta", return_value={"enfileirados": 1}) as enviar:
            for minuto in (10, 11):
                self.updater.verificar_alertas(
                    36, 0, 0, 0, 50, 0, data_referencia="2026-07-19",
                    ocorrido_em_local=f"2026-07-19T14:{minuto}:00-04:00",
                    validade_alertas={"temperatura": True, "sensacao": False},
                )
            enviar.assert_called_once()
            texto = enviar.call_args.args[0]
            self.assertIn("🌡️ Temperatura: *36 °C*\n🕐 Horário: *14h11*", texto)
            self.assertNotIn("Sensação", texto)

    def test_alerta_frio_rearmado_usa_mesma_mensagem_do_alerta_normal(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.data_local = lambda: "2026-06-25"
        self.updater.salvar_resumo_diario_banco = lambda data: None

        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(12.0, 12.0, 0, 0, 50, 0)
        self.updater.verificar_alertas(25.0, 25.0, 0, 0, 50, 0)
        self.updater.verificar_alertas(12.0, 12.0, 0, 0, 50, 0)

        self.assertEqual(len(mensagens), 2)
        self.assertEqual(mensagens[0], mensagens[1])
        self.assertIn("ALERTA DE FRIO*", mensagens[0])
        self.assertIn("🌡️ Temperatura: *12 °C*", mensagens[0])
        self.assertNotIn("novamente", mensagens[1])
        self.assertNotIn("subiu até", mensagens[1])

    def test_alerta_formata_temperatura_sem_casas_decimais(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.data_local = lambda: "2026-06-25"
        self.updater.salvar_resumo_diario_banco = lambda data: None

        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(12.5, 12.4, 0, 0, 50, 0)

        self.assertEqual(len(mensagens), 1)
        self.assertIn("🌡️ Temperatura: *13 °C*", mensagens[0])
        self.assertIn("🥶 Sensação térmica: *12 °C*", mensagens[0])
        self.assertNotIn("12.5°C", mensagens[0])
        self.assertNotIn("12.4°C", mensagens[0])

    def test_alerta_frio_nao_repete_na_virada_do_dia_sem_rearme(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.salvar_resumo_diario_banco = lambda data: None

        datas = iter(["2026-06-25", "2026-06-26"])
        self.updater.data_local = lambda: next(datas)

        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(12.0, 12.0, 0, 0, 50, 0)
        self.updater.verificar_alertas(11.8, 11.8, 0, 0, 50, 0)

        estado = self.updater.carregar_estado()

        self.assertEqual(len(mensagens), 1)
        self.assertEqual(estado["data"], "2026-06-26")
        self.assertEqual(estado["nivel_frio"], 1)
        self.assertFalse(estado["frio_rearmado"])
        self.assertEqual(estado["temp_max_apos_alerta_frio"], 12.0)

    def test_virada_ignora_contadores_diarios_que_a_estacao_ainda_nao_zerou(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.salvar_resumo_diario_banco = lambda data: None
        self.database.salvar_estado_alertas(
            {
                "data": "2026-07-18",
                "nivel_calor": 1,
                "nivel_vento": 1,
                "nivel_chuva": 1,
                "nivel_umidade": 1,
                "rajada_max_nuvem": 40.4,
                "chuva_ultima_nuvem": 60.0,
            }
        )

        dados, data_leitura = self.updater.preparar_dados_novo_dia(
            {
                "station_data_hora_local": "2026-07-19T00:00:10-04:00",
                "rajada": 8.0,
                "rajada_max": 40.4,
                "chuva_hoje": 60.0,
            }
        )
        estado = self.updater.carregar_estado()

        self.assertEqual(data_leitura, "2026-07-19")
        self.assertEqual(dados["rajada_max"], 8.0)
        self.assertEqual(dados["chuva_hoje"], 0.0)
        self.assertTrue(estado["aguardando_reset_vento"])
        self.assertTrue(estado["aguardando_reset_chuva"])
        self.assertEqual(estado["nivel_vento"], 0)
        self.assertEqual(estado["nivel_chuva"], 0)
        self.assertEqual(estado["nivel_calor"], 1)
        self.assertEqual(estado["nivel_umidade"], 1)

    def test_contadores_voltam_a_ser_aceitos_depois_do_reset_da_estacao(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.database.salvar_estado_alertas(
            {
                "data": "2026-07-19",
                "aguardando_reset_vento": True,
                "vento_max_dia_anterior": 40.4,
                "aguardando_reset_chuva": True,
                "chuva_base_virada": 60.0,
            }
        )

        dados, _ = self.updater.preparar_dados_novo_dia(
            {
                "station_data_hora_local": "2026-07-19T00:00:25-04:00",
                "rajada": 4.0,
                "rajada_max": 4.0,
                "chuva_hoje": 0.0,
            }
        )
        estado = self.updater.carregar_estado()

        self.assertEqual(dados["rajada_max"], 4.0)
        self.assertEqual(dados["chuva_hoje"], 0.0)
        self.assertFalse(estado["aguardando_reset_vento"])
        self.assertFalse(estado["aguardando_reset_chuva"])

    def test_nova_rajada_superior_a_maxima_de_ontem_e_aceita_antes_do_reset(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.database.salvar_estado_alertas(
            {
                "data": "2026-07-19",
                "aguardando_reset_vento": True,
                "vento_max_dia_anterior": 48.0,
            }
        )

        dados, _ = self.updater.preparar_dados_novo_dia(
            {
                "station_data_hora_local": "2026-07-19T00:00:25-04:00",
                "rajada": 12.0,
                "rajada_max": 49.0,
                "chuva_hoje": 0.0,
            }
        )

        self.assertEqual(dados["rajada_max"], 49.0)

    def test_calor_e_umidade_nao_repetem_apenas_pela_mudanca_de_data(self):
        self.updater.STATE_FILE = str(Path(self.tmp.name) / "alert_state.json")
        self.updater.log = lambda mensagem: None
        self.updater.salvar_resumo_diario_banco = lambda data: None
        self.database.salvar_estado_alertas(
            {
                "data": "2026-07-18",
                "nivel_calor": 1,
                "nivel_umidade": 1,
            }
        )
        mensagens = []
        self.updater.enviar_alerta = lambda mensagem, evento=None: mensagens.append(
            mensagem
        ) or {"total": 1, "enfileirados": 1, "falhas": 0}

        self.updater.verificar_alertas(
            36.0,
            36.0,
            0.0,
            0.0,
            25.0,
            0.0,
            data_referencia="2026-07-19",
        )

        self.assertEqual(mensagens, [])

    def test_carregar_estado_migra_arquivo_para_banco(self):
        arquivo_estado = Path(self.tmp.name) / "alert_state.json"
        arquivo_estado.write_text(
            '{"data": "2026-06-25", "nivel_frio": 2, "rajada_max_nuvem": 72.5}',
            encoding="utf-8",
        )
        self.updater.STATE_FILE = str(arquivo_estado)
        self.updater.log = lambda mensagem: None

        estado = self.updater.carregar_estado()
        estado_banco = self.database.obter_estado_alertas()

        self.assertEqual(estado["data"], "2026-06-25")
        self.assertEqual(estado["nivel_frio"], 2)
        self.assertEqual(estado["rajada_max_nuvem"], 72.5)
        self.assertEqual(estado_banco["nivel_frio"], 2)
        self.assertEqual(estado_banco["rajada_max_nuvem"], 72.5)

    def test_api_le_rajada_maxima_do_estado_no_banco(self):
        import routes.api as api_module

        api_module = importlib.reload(api_module)
        self.database.salvar_estado_alertas(
            {"data": "2026-06-25", "rajada_max_nuvem": "81.4"}
        )

        self.assertEqual(api_module.rajada_maxima_estado_alertas(), 81.4)


if __name__ == "__main__":
    unittest.main()
