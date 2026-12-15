import importlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from flask import Flask


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ESTACAO_DIR = PROJECT_ROOT / "estacao"
sys.path.insert(0, str(ESTACAO_DIR))


class AcumuladosDiariosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ESTACAO_DB"] = str(Path(self.tmp.name) / "estacao_teste.db")

        import acumulados
        import database
        import routes.api as api_module

        self.database = importlib.reload(database)
        self.acumulados = importlib.reload(acumulados)
        self.api_module = importlib.reload(api_module)
        self.database.init_db()

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("ESTACAO_DB", None)

    def abrir_banco(self):
        conn = sqlite3.connect(os.environ["ESTACAO_DB"])
        conn.row_factory = sqlite3.Row
        return conn

    def inserir_historico(self, data_hora, chuva_hoje, vento_rajada):
        conn = self.abrir_banco()
        conn.execute(
            """
            INSERT INTO historico_clima (
                data_hora,
                data_hora_local,
                chuva_hoje,
                vento_rajada
            ) VALUES (?, ?, ?, ?)
            """,
            (data_hora.replace("T", " "), data_hora, chuva_hoje, vento_rajada),
        )
        conn.commit()
        conn.close()

    def atualizar(self, chuva, rajada=0.0, rajada_max=0.0, data="2026-06-25"):
        return self.acumulados.atualizar_acumulado_diario(
            {
                "chuva_hoje": chuva,
                "rajada": rajada,
                "rajada_max": rajada_max,
            },
            data,
        )

    def test_incremental_primeira_leitura_crescimento_e_valor_igual(self):
        primeiro = self.atualizar(5.0)
        crescimento = self.atualizar(8.0)
        repetido = self.atualizar(8.0)

        self.assertEqual(primeiro["chuva_total_corrigida"], 5.0)
        self.assertEqual(crescimento["chuva_total_corrigida"], 8.0)
        self.assertEqual(repetido["chuva_total_corrigida"], 8.0)
        self.assertEqual(repetido["chuva_reset_count"], 0)

    def test_incremental_exemplos_de_crescimento_sem_duplicar(self):
        resultados = [self.atualizar(chuva) for chuva in (0.0, 5.0, 10.0)]
        self.assertEqual(resultados[-1]["chuva_total_corrigida"], 10.0)

        outro_dia = [
            self.atualizar(chuva, data="2026-06-26")
            for chuva in (30.0, 30.0, 31.0)
        ]
        self.assertEqual(outro_dia[-1]["chuva_total_corrigida"], 31.0)
        self.assertEqual(outro_dia[-1]["chuva_reset_count"], 0)

    def test_incremental_reset_do_contador(self):
        resultados = [self.atualizar(chuva) for chuva in (30.0, 0.0, 10.0)]

        self.assertEqual(resultados[-1]["chuva_total_corrigida"], 40.0)
        self.assertEqual(resultados[-1]["chuva_ultima_leitura"], 10.0)
        self.assertEqual(resultados[-1]["chuva_reset_count"], 1)

    def test_incremental_multiplos_resets(self):
        resultados = [
            self.atualizar(chuva)
            for chuva in (20.0, 0.0, 5.0, 0.0, 3.0)
        ]

        self.assertEqual(resultados[-1]["chuva_total_corrigida"], 28.0)
        self.assertEqual(resultados[-1]["chuva_reset_count"], 2)

    def test_incremental_reinicia_processo_a_partir_do_sqlite(self):
        self.atualizar(30.0, rajada=45.0)

        self.acumulados = importlib.reload(self.acumulados)
        depois_restart = self.atualizar(35.0, rajada=10.0)

        self.assertEqual(depois_restart["chuva_total_corrigida"], 35.0)
        self.assertEqual(depois_restart["chuva_ultima_leitura"], 35.0)
        self.assertEqual(depois_restart["rajada_max_corrigida"], 45.0)

    def test_incremental_rajada_maxima_persistida_nunca_diminui(self):
        primeiro = self.atualizar(0.0, rajada=12.0, rajada_max=72.5)
        segundo = self.atualizar(0.0, rajada=5.0, rajada_max=8.0)

        self.assertEqual(primeiro["rajada_max_corrigida"], 72.5)
        self.assertEqual(segundo["rajada_max_corrigida"], 72.5)

    def test_bootstrap_ocorre_uma_vez_e_depois_fluxo_e_incremental(self):
        self.inserir_historico("2026-06-25T08:00:00-04:00", 30.0, 45.0)
        self.inserir_historico("2026-06-25T09:00:00-04:00", 0.0, 0.0)
        self.inserir_historico("2026-06-25T10:00:00-04:00", 10.0, 5.0)

        original = self.acumulados.calcular_acumulado_pelo_historico
        with mock.patch.object(
            self.acumulados,
            "calcular_acumulado_pelo_historico",
            wraps=original,
        ) as reconstruir:
            bootstrap = self.atualizar(10.0, rajada=5.0)
            incremental = self.atualizar(12.0, rajada=4.0)

        self.assertEqual(reconstruir.call_count, 1)
        self.assertEqual(bootstrap["chuva_total_corrigida"], 40.0)
        self.assertEqual(incremental["chuva_total_corrigida"], 42.0)
        self.assertEqual(incremental["rajada_max_corrigida"], 45.0)

    def test_estado_existente_nao_consulta_tabelas_historicas(self):
        self.atualizar(5.0)
        comandos = []
        conn = self.database.get_db()
        conn.set_trace_callback(comandos.append)

        with mock.patch.object(
            self.acumulados.database,
            "get_db",
            return_value=conn,
        ):
            acumulado = self.atualizar(8.0)

        sql_executado = "\n".join(comandos).lower()
        self.assertEqual(acumulado["chuva_total_corrigida"], 8.0)
        self.assertNotIn("from historico_clima", sql_executado)
        self.assertNotIn("from leituras_brutas", sql_executado)

    def test_chuva_corrigida_soma_apos_reset_do_contador(self):
        self.inserir_historico("2026-06-25T08:00:00-04:00", 30.0, 45.0)
        self.inserir_historico("2026-06-25T09:00:00-04:00", 0.0, 0.0)
        self.inserir_historico("2026-06-25T10:00:00-04:00", 10.0, 5.0)

        acumulado = self.acumulados.atualizar_acumulado_diario(
            {"chuva_hoje": 10.0, "rajada": 5.0, "rajada_max": 0.0},
            "2026-06-25",
        )

        self.assertEqual(acumulado["chuva_total_corrigida"], 40.0)
        self.assertEqual(acumulado["chuva_ultima_leitura"], 10.0)
        self.assertEqual(acumulado["chuva_reset_count"], 1)
        self.assertEqual(acumulado["rajada_max_corrigida"], 45.0)

    def test_rajada_maxima_nao_diminui_apos_reinicio_da_estacao(self):
        self.inserir_historico("2026-06-25T08:00:00-04:00", 0.0, 12.0)
        primeiro = self.acumulados.atualizar_acumulado_diario(
            {"chuva_hoje": 0.0, "rajada": 12.0, "rajada_max": 72.5},
            "2026-06-25",
        )
        self.assertEqual(primeiro["rajada_max_corrigida"], 72.5)

        self.inserir_historico("2026-06-25T09:00:00-04:00", 0.0, 0.0)
        segundo = self.acumulados.atualizar_acumulado_diario(
            {"chuva_hoje": 0.0, "rajada": 0.0, "rajada_max": 0.0},
            "2026-06-25",
        )

        self.assertEqual(segundo["rajada_max_corrigida"], 72.5)

    def test_maxdailygust_bruto_antigo_nao_contamina_novo_dia(self):
        conn = self.abrir_banco()
        conn.execute(
            """
            INSERT INTO leituras_brutas (
                station_data_hora_local,
                recebido_em,
                payload_json,
                dados_convertidos_json
            ) VALUES (?, ?, ?, ?)
            """,
            (
                "2026-07-19T00:00:10-04:00",
                "2026-07-19 00:00:10",
                "{}",
                '{"rajada": 8.0, "rajada_max": 40.4}',
            ),
        )
        conn.commit()
        conn.close()

        acumulado = self.acumulados.atualizar_acumulado_diario(
            {"chuva_hoje": 0.0, "rajada": 8.0, "rajada_max": 8.0},
            "2026-07-19",
        )

        self.assertEqual(acumulado["rajada_max_corrigida"], 8.0)

    def test_api_clima_exibe_acumulados_corrigidos(self):
        self.inserir_historico("2026-06-25T08:00:00-04:00", 30.0, 45.0)
        self.inserir_historico("2026-06-25T09:00:00-04:00", 0.0, 0.0)
        self.inserir_historico("2026-06-25T10:00:00-04:00", 10.0, 5.0)
        self.acumulados.atualizar_acumulado_diario(
            {"chuva_hoje": 10.0, "rajada": 5.0, "rajada_max": 0.0},
            "2026-06-25",
        )
        self.api_module.data_local = lambda: "2026-06-25"

        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        resposta = app.test_client().get("/api/clima")

        self.assertEqual(resposta.status_code, 200)
        dados = resposta.get_json()
        self.assertEqual(dados["data_leitura"], "2026-06-25")
        self.assertEqual(dados["hora_leitura"], "10:00:00")
        self.assertEqual(dados["chuva_hoje"], 40.0)
        self.assertEqual(dados["vento_rajada_max"], 45.0)

    def test_post_usa_acumulados_do_dia_sem_inferir_alerta_pelo_volume(self):
        self.inserir_historico("2026-06-25T07:00:00-04:00", 80, 91.7)
        self.inserir_historico("2026-06-25T07:30:00-04:00", 0, 0)
        self.inserir_historico("2026-06-25T08:00:00-04:00", 20, 5)
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        with mock.patch.object(self.api_module, "agora_local", return_value=self.api_module.parse_datetime(
            "2026-06-25T08:00:10-04:00"
        )):
            dados = app.test_client().get("/api/clima?post=1").get_json()
        self.assertTrue(dados["leitura_de_hoje"])
        self.assertEqual(dados["alertas"], {"chuva": False, "vento": False, "calor": False, "frio": False})
        self.assertEqual((dados["chuva_hoje"], dados["vento_rajada_max"]), (100, 91.7))

    def consultar_historico(self, hoje):
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        with mock.patch.object(self.api_module, "data_local", return_value=hoje):
            resposta = app.test_client().get("/api/historico_consulta?ano=2026&mes=12")
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_json()

    def test_historico_inclui_parcial_corrigida_sem_gravar_resumo(self):
        with closing(self.abrir_banco()) as conn:
            conn.execute("""
                INSERT INTO historico_diario (data, chuva_total, temp_min, temp_max, vento_rajada_max)
                VALUES ('2026-12-14', 248.2, 20, 30, 50)
            """)
            conn.executemany("""
                INSERT INTO historico_clima
                    (data_hora_local, temp, umidade, pressao, uv, vento_rajada, chuva_hoje)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, [
                ("2026-12-14T23:59:59-04:00", 40, 10, 900, 12, 150, 200),
                ("2026-12-15T00:00:00-04:00", 18, 90, 1000, 0, 40, 80),
                ("2026-12-15T12:00:00-04:00", 33, 55, 1010, 8, 60, 20.8),
            ])
            conn.execute("""
                INSERT INTO acumulados_diarios (data, chuva_total_corrigida, rajada_max_corrigida)
                VALUES ('2026-12-15', 100.8, 91.7)
            """)
            conn.commit()

        dados = self.consultar_historico("2026-12-15")
        self.assertEqual(dados["total_chuva"], 349.0)
        self.assertEqual(dados["dia_parcial"], 15)
        self.assertEqual(dados["chuva"][13:16], [248.2, 100.8, 0])
        self.assertEqual((dados["min_temp"], dados["max_temp"], dados["max_vento"]), (18, 33, 91.7))
        for campo, esperado in {
            "temp_min": 18, "temp_max": 33, "temp_media": 25.5, "vento": 91.7,
            "umidade_min": 55, "umidade_max": 90, "uv": 8,
            "pressao_min": 1000, "pressao_max": 1010,
        }.items():
            self.assertEqual(dados[campo][14], esperado, campo)
        with closing(self.abrir_banco()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM historico_diario").fetchone()[0], 1)

    def test_historico_usa_leituras_sem_acumulado_e_respeita_fechamento(self):
        self.inserir_historico("2026-12-31T20:00:00-04:00", 5, 60)
        self.inserir_historico("2026-12-31T23:59:00-04:00", 8, 45)
        parcial = self.consultar_historico("2026-12-31")
        self.assertEqual((parcial["total_chuva"], parcial["max_vento"]), (8, 60))
        self.assertEqual(parcial["dia_parcial"], 31)
        with closing(self.abrir_banco()) as conn:
            conn.execute("INSERT INTO historico_diario (data, chuva_total) VALUES ('2026-12-31', 9)")
            conn.commit()
        self.inserir_historico("2027-01-01T00:01:00-04:00", 2, 10)
        for hoje in ("2026-12-31", "2027-01-01"):
            fechado = self.consultar_historico(hoje)
            self.assertEqual(fechado["total_chuva"], 9)
            self.assertIsNone(fechado["dia_parcial"])

    def test_historico_distingue_dia_seco_de_dia_sem_leitura(self):
        with closing(self.abrir_banco()) as conn:
            conn.execute("""
                INSERT INTO historico_clima (station_data_hora_local, data_hora_local, chuva_hoje)
                VALUES ('2026-12-14T23:59:00-04:00', '2026-12-15T00:00:05-04:00', 25)
            """)
            conn.commit()
        self.assertIsNone(self.consultar_historico("2026-12-15")["dia_parcial"])
        self.inserir_historico("2026-12-15T01:00:00-04:00", 0, 0)
        dados = self.consultar_historico("2026-12-15")
        self.assertEqual((dados["dia_parcial"], dados["total_chuva"]), (15, 0))

    def boletim_mes(self, hoje):
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        with mock.patch.object(self.api_module, "data_local", return_value=hoje):
            resposta = app.test_client().get("/api/boletim_mes")
        self.assertEqual(resposta.status_code, 200)
        return resposta.get_json()

    def test_boletim_mensal_soma_uma_vez_por_dia_e_usa_rajada_corrigida(self):
        conn = self.abrir_banco()
        try:
            conn.executemany("""
                INSERT INTO historico_clima (data_hora_local, temp, chuva_hoje, vento_rajada, vento_vel)
                VALUES (?, ?, ?, ?, 8)
            """, [
                ("2026-11-30T23:59:59-04:00", 50, 300, 120),
                ("2026-12-01T08:00:00-04:00", 18.2, 20, 40),
                ("2026-12-01T12:00:00-04:00", 30, 36, 52),
                ("2026-12-15T09:00:00-04:00", 32.9, 5, 28),
                ("2026-12-15T10:00:00-04:00", 29, 8.2, 30),
                ("2026-12-16T01:00:00-04:00", 2, 100, 140),
            ])
            conn.executemany("""
                INSERT INTO historico_diario (data, chuva_total, temp_min, temp_max, vento_rajada_max)
                VALUES (?, ?, ?, ?, ?)
            """, [("2026-12-01", 36, 18.2, 30, 52), ("2026-12-02", 10, 20, 31, 45)])
            conn.execute("""
                INSERT INTO acumulados_diarios (data, chuva_total_corrigida, rajada_max_corrigida)
                VALUES ('2026-12-01', 40, 91.7)
            """)
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(self.boletim_mes("2026-12-15"), {
            "mes": "2026-12", "chuva_mes": 58.2, "temp_max": 32.9,
            "temp_min": 18.2, "rajada_max": 91.7,
            "chuva_hoje": 8.2, "data_leitura": "2026-12-15", "hora_leitura": "10:00:00",
        })

    def test_hoje_e_mes_inclui_total_corrigido_so_uma_vez_e_usa_hora_da_estacao(self):
        self.inserir_historico("2026-12-01T18:00:00-04:00", 45.2, 12)
        self.inserir_historico("2026-12-02T14:01:03-04:00", 20, 5)
        conn = self.abrir_banco()
        try:
            conn.execute("UPDATE historico_clima SET station_data_hora_local = ? WHERE id = 2",
                         ("2026-12-02T13:59:58-04:00",))
            conn.execute("INSERT INTO acumulados_diarios (data, chuva_total_corrigida) VALUES (?, ?)",
                         ("2026-12-02", 80))
            conn.commit()
        finally:
            conn.close()
        dados = self.boletim_mes("2026-12-02")
        self.assertEqual((dados["chuva_hoje"], dados["chuva_mes"]), (80, 125.2))
        self.assertEqual(dados["hora_leitura"], "13:59:58")
        seguinte = self.boletim_mes("2026-12-03")
        self.assertEqual(seguinte["chuva_mes"], 125.2)
        self.assertIsNone(seguinte["hora_leitura"])
        self.assertIsNone(seguinte["chuva_hoje"])

    def test_boletim_mensal_distingue_janeiro_seco_de_mes_sem_dados(self):
        self.inserir_historico("2026-12-31T23:59:59-04:00", 80, 60)
        self.assertIn("erro", self.boletim_mes("2027-01-01"))
        self.inserir_historico("2027-01-01T00:01:00-04:00", 0, 0)
        dados = self.boletim_mes("2027-01-01")
        self.assertEqual((dados["mes"], dados["chuva_mes"], dados["rajada_max"]), ("2027-01", 0, 0))
        self.assertIsNone(dados["temp_min"])

    def test_post_de_chuva_distingue_ultima_leitura_de_ontem_e_zero_de_hoje(self):
        self.inserir_historico("2026-06-25T23:59:00-04:00", 83, 12)
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        client = app.test_client()
        agora = self.api_module.parse_datetime("2026-06-26T00:01:00-04:00")
        with mock.patch.object(self.api_module, "agora_local", return_value=agora):
            self.assertFalse(client.get("/api/clima?post=1").get_json()["leitura_de_hoje"])
            self.inserir_historico("2026-06-26T00:00:30-04:00", 0, 0)
            dados = client.get("/api/clima?post=1").get_json()
            self.assertTrue(dados["leitura_de_hoje"])
            self.assertEqual(dados["chuva_hoje"], 0)

    def test_post_segue_chuva_ativa_e_vento_do_dia_e_descarta_leitura_antiga(self):
        instante = "2026-06-25T08:00:00-04:00"
        self.inserir_historico(instante, 80, 91.7)
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        client = app.test_client()
        chuva = {"inicio": instante, "nivel": 3, "ultima_leitura_em": instante}
        self.database.salvar_estado_alertas({"data": "2026-06-25", "nivel_vento": 2})

        def consultar(agora):
            conn = self.abrir_banco()
            try:
                conn.execute("INSERT OR REPLACE INTO estado_alertas (chave, valor_json) VALUES (?, ?)",
                             ("chuva_evento_alertas", json.dumps(chuva)))
                conn.commit()
            finally:
                conn.close()
            with mock.patch.object(self.api_module, "agora_local",
                                   return_value=self.api_module.parse_datetime(agora)):
                return client.get("/api/clima?post=1").get_json()["alertas"]

        sem_alertas = {"chuva": False, "vento": False, "calor": False, "frio": False}
        self.assertEqual(consultar(instante), dict(sem_alertas, chuva=True, vento=True))
        self.assertEqual(consultar("2026-06-26T08:00:00-04:00"), sem_alertas)
        chuva.update(inicio=None, nivel=0)
        self.assertEqual(consultar(instante), dict(sem_alertas, vento=True))
        self.database.salvar_estado_alertas({"data": "2026-06-24", "nivel_vento": 2})
        self.assertEqual(consultar(instante), sem_alertas)

    def test_post_temperatura_exige_aviso_confirmado_do_dia_e_leitura_recente(self):
        instante = "2026-06-25T08:00:00-04:00"
        self.inserir_historico(instante, 0, 0)
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        client = app.test_client()

        def avisos(temp, calor=0, frio=0, data="2026-06-25", agora=instante):
            with closing(self.database.get_db()) as conn, conn:
                conn.execute("UPDATE historico_clima SET temp = ?", (temp,))
            self.database.salvar_estado_alertas({"data": data, "nivel_calor": calor, "nivel_frio": frio})
            with mock.patch.object(self.api_module, "agora_local",
                                   return_value=self.api_module.parse_datetime(agora)):
                alertas = client.get("/api/clima?post=1").get_json()["alertas"]
            return alertas["calor"], alertas["frio"]

        self.assertEqual(avisos(41), (False, False))
        self.assertEqual(avisos(41, calor=2), (True, False))
        self.assertEqual(avisos(11, frio=1), (False, True))
        self.assertEqual(avisos(-1, frio=3), (False, True))
        self.assertEqual(avisos(10, frio=1, data="2026-06-24"), (False, False))
        self.assertEqual(avisos(40, calor=2, agora="2026-06-25T10:00:00-04:00"), (False, False))
        self.assertEqual(avisos(19, calor=1, frio=2), (False, False))

    def test_post_temperatura_extremos_apenas_do_dia_da_estacao(self):
        with closing(self.database.get_db()) as conn, conn:
            conn.executemany("""
                INSERT INTO historico_clima (data_hora_local, station_data_hora_local, temp, sensacao)
                VALUES (?, ?, ?, ?)
            """, [
                ("2026-06-25T00:01:00-04:00", "2026-06-24T23:59:00-04:00", 39, 41),
                ("2026-06-25T03:00:00-04:00", None, 0, -1),
                ("2026-06-25T09:00:00-04:00", None, 16.2, 18),
                ("2026-06-25T10:00:00-04:00", None, 15, 14.7),
            ])
        app = Flask(__name__)
        app.register_blueprint(self.api_module.api_routes)
        client = app.test_client()
        dados = client.get("/api/clima?post=1").get_json()
        self.assertEqual((dados["temp_min_dia"], dados["temp_max_dia"]), (0, 16.2))
        self.assertEqual((dados["temp"], dados["sensacao"]), (15, 14.7))
        self.assertNotIn("temp_max_dia", client.get("/api/clima").get_json())


if __name__ == "__main__":
    unittest.main()
