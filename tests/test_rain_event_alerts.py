import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "estacao"))

import database
from workers import updater, whatsapp_sender


class AlertasChuvaPorEventoTest(unittest.TestCase):
    def setUp(self):
        pasta = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(database, "DATABASE", str(pasta / "estacao.db")))
        self.enterContext(mock.patch.object(updater, "STATE_FILE", str(pasta / "alert_state.json")))
        self.enterContext(mock.patch.dict(os.environ))
        for nivel in range(1, 5):
            os.environ.pop(f"ALERTA_CHUVA_NIVEL_{nivel}", None)
        database.init_db()
        self.conn = database.get_db()
        self.addCleanup(self.conn.close)
        self.conn.executemany(
            "INSERT INTO usuarios (nome, telefone, receber_whatsapp) VALUES (?, ?, 1)",
            [("Ana", "67999999991"), ("Bia", "67999999992"), ("Caio", "67999999993")],
        )
        self.conn.commit()
        self.inicio = datetime(2026, 7, 19, 14, tzinfo=timezone(timedelta(hours=-4)))

    def leitura(self, minutos, chuva, *, valida=True):
        horario = self.inicio + timedelta(minutes=minutos)
        dados = {
            "station_timestamp_ms": int(horario.timestamp() * 1000),
            "station_data_hora_utc": horario.astimezone(timezone.utc).isoformat(),
            "station_data_hora_local": horario.isoformat(),
            "temp": 25.0, "sensacao": 25.0, "umidade": 70.0, "pressao": 1012.0,
            "uv": 0.0, "radiacao": 0.0, "vento": 0.0, "rajada": 0.0,
            "vento_dir": 0.0, "chuva_rate": 60.0, "chuva_evento": 150.0,
            "chuva_hoje": chuva, "validade_alertas": {"chuva": valida},
        }
        with mock.patch.object(updater, "obter_dados", return_value=dados):
            updater.executar()

    def alertas(self):
        return self.conn.execute(
            "SELECT nivel, valor, mensagem FROM alertas_eventos WHERE tipo = 'chuva' ORDER BY id"
        ).fetchall()

    def test_limite_antigo_de_100_nao_suprime_aviso_de_75(self):
        os.environ["ALERTA_CHUVA_NIVEL_3"] = "100"
        for minuto, volume in enumerate((0, 30, 50, 74.9, 75, 75.2, 80)):
            self.leitura(minuto, volume)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [
            (1, 30), (2, 50), (3, 75),
        ])
        aviso = whatsapp_sender.reivindicar_proximo_envio(self.conn)
        self.assertEqual(aviso["evento_nivel"], 3)
        self.leitura(8, 100)
        self.assertEqual([a["nivel"] for a in self.alertas()], [1, 2, 3, 4])

    def test_limites_personalizados_distintos_sao_preservados(self):
        os.environ["ALERTA_CHUVA_NIVEL_3"] = "100"
        os.environ["ALERTA_CHUVA_NIVEL_4"] = "120"
        for minuto, volume in enumerate((0, 50, 75, 100, 120)):
            self.leitura(minuto, volume)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [
            (2, 50), (3, 100), (4, 120),
        ])

    def test_total_diario_de_50_mm_nao_dispara_critico_entre_duas_chuvas(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.leitura(2, 48)
        for minuto in range(12, 63, 10):
            self.leitura(minuto, 48)
        self.leitura(63, 50)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(1, 30)])
        self.leitura(64, 78)
        primeiro, segundo = self.alertas()
        self.assertNotIn("O total de chuva hoje", primeiro["mensagem"])
        self.assertIn("começou às 15h03", segundo["mensagem"])
        self.assertIn("acumula *30 mm*", segundo["mensagem"])
        self.assertIn("O total de chuva hoje é de *78 mm*", segundo["mensagem"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM alertas_fila WHERE status = 'pendente'").fetchone()[0],
            6,
        )

    def test_primeiro_aviso_mostra_chuva_anterior_mesmo_sem_aviso_anterior(self):
        self.leitura(0, 0)
        self.leitura(1, 10)
        for minuto in range(11, 61, 10):
            self.leitura(minuto, 10)
        self.leitura(61, 40)
        alerta, = self.alertas()
        self.assertEqual(alerta["valor"], 30)
        self.assertIn("O total de chuva hoje é de *40 mm*", alerta["mensagem"])

    def test_fila_preserva_envios_em_andamento_e_substitui_os_pendentes(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        primeiro = dict(whatsapp_sender.reivindicar_proximo_envio(self.conn))
        whatsapp_sender.marcar_enviado(self.conn, primeiro)
        em_andamento = dict(whatsapp_sender.reivindicar_proximo_envio(self.conn))
        self.leitura(2, 50)
        self.leitura(3, 74.9)
        self.assertEqual([a["nivel"] for a in self.alertas()], [1, 2])
        self.leitura(4, 75)
        aviso_75 = dict(whatsapp_sender.reivindicar_proximo_envio(self.conn))
        self.assertEqual(aviso_75["evento_nivel"], 3)
        self.leitura(5, 99.9)
        self.assertEqual([a["nivel"] for a in self.alertas()], [1, 2, 3])
        self.leitura(6, 100)
        self.leitura(6, 100)
        self.leitura(7, 101)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [
            (1, 30), (2, 50), (3, 75), (4, 100),
        ])
        filas = self.conn.execute("""
            SELECT evento.nivel, fila.nome, fila.status FROM alertas_fila fila
            JOIN alertas_eventos evento ON evento.evento_id = fila.evento_id
            ORDER BY evento.nivel, fila.nome
        """).fetchall()
        self.assertEqual([tuple(i) for i in filas], [
            (1, "Ana", "enviado"), (1, "Bia", "enviando"), (1, "Caio", "cancelado"),
            (2, "Ana", "cancelado"), (2, "Bia", "cancelado"), (2, "Caio", "cancelado"),
            (3, "Ana", "enviando"), (3, "Bia", "cancelado"), (3, "Caio", "cancelado"),
            (4, "Ana", "pendente"), (4, "Bia", "pendente"), (4, "Caio", "pendente"),
        ])
        for item in (em_andamento, aviso_75):
            whatsapp_sender.marcar_falhou(self.conn, item, "falha temporária")
            self.assertEqual(self.conn.execute(
                "SELECT status FROM alertas_fila WHERE id = ?", (item["id"],),
            ).fetchone()[0], "cancelado")
        self.assertEqual(whatsapp_sender.reivindicar_proximo_envio(self.conn)["evento_nivel"], 4)

    def test_texto_de_cada_nivel_preserva_horario_e_acumulados(self):
        self.leitura(0, 0)
        self.leitura(1, 10)
        for minuto in range(11, 62, 10):
            self.leitura(minuto, 10)
        for minuto, total in enumerate((40, 60, 85, 110), start=62):
            self.leitura(minuto, total)

        textos = [a["mensagem"].splitlines() for a in self.alertas()]
        self.assertEqual(textos, [
            ["*🟡 Atenção*", "A chuva que começou às 15h02 já acumula *30 mm*.",
             "O total de chuva hoje é de *40 mm*.", "Fique atento às condições do tempo."],
            ["*🟠 Alerta*", "A chuva que começou às 15h02 já acumula *50 mm*.",
             "O total de chuva hoje é de *60 mm*.", "Atenção a possíveis alagamentos."],
            ["*🔴 Alerta reforçado*", "A chuva que começou às 15h02 já acumula *75 mm*.",
             "O total de chuva hoje é de *85 mm*.", "Evite áreas de risco e mantenha-se seguro."],
            ["*🔴 Alerta elevado*", "A chuva que começou às 15h02 já acumula *100 mm*.",
             "O total de chuva hoje é de *110 mm*.", "Risco de alagamentos. Priorize sua segurança."],
        ])

    def test_salto_direto_envia_apenas_alerta_de_100_mm(self):
        self.leitura(0, 0)
        self.leitura(1, 105)
        alerta, = self.alertas()
        self.assertEqual((alerta["nivel"], alerta["valor"]), (4, 105))

    def test_lacuna_e_leitura_invalida_nao_confirmam_fim_da_chuva(self):
        self.leitura(0, 0)
        self.leitura(1, 48)
        self.leitura(61, 48)
        self.leitura(62, 0, valida=False)
        self.leitura(63, 50)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(1, 48), (2, 50)])

    def test_mesmo_evento_atravessa_meia_noite_e_reset_do_contador(self):
        self.inicio = self.inicio.replace(hour=23, minute=57)
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.leitura(2, 48)
        self.leitura(3, 48)
        self.leitura(4, 2)
        primeiro, critico = self.alertas()
        self.assertEqual((primeiro["nivel"], critico["nivel"], critico["valor"]), (1, 2, 50))
        self.assertIn("23h58 de 19/07", critico["mensagem"])
        self.assertIn("O total de chuva hoje é de *2 mm*", critico["mensagem"])

    def test_oscilacao_para_baixo_no_contador_nao_vira_chuva_extrema(self):
        self.leitura(0, 0)
        self.leitura(1, 48)
        self.leitura(2, 47)
        self.leitura(3, 48)
        self.leitura(4, 49)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(1, 48)])

    def test_evento_persiste_apos_reiniciar_o_worker(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.leitura(2, 48)
        self.conn.close()
        self.conn = database.get_db()
        self.addCleanup(self.conn.close)
        self.leitura(3, 50)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(1, 30), (2, 50)])

    def test_inicio_do_monitoramento_usa_contador_existente_como_referencia(self):
        self.leitura(0, 80)
        self.leitura(1, 82)
        self.assertEqual(self.alertas(), [])

    def test_falha_no_enfileiramento_preserva_aviso_anterior_e_permite_repetir(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.conn.execute("""
            CREATE TRIGGER falhar_segundo_destinatario BEFORE INSERT ON alertas_fila
            WHEN NEW.prioridade = 80 AND NEW.nome = 'Bia'
            BEGIN SELECT RAISE(ABORT, 'falha de teste'); END
        """)
        self.leitura(2, 50)
        self.assertEqual([a["nivel"] for a in self.alertas()], [1])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM alertas_fila WHERE status = 'pendente'"
        ).fetchone()[0], 3)

        self.conn.execute("DROP TRIGGER falhar_segundo_destinatario")
        self.leitura(3, 50)
        self.assertEqual([a["nivel"] for a in self.alertas()], [1, 2])
        self.assertEqual([tuple(row) for row in self.conn.execute(
            "SELECT status, COUNT(*) FROM alertas_fila GROUP BY status ORDER BY status"
        )], [("cancelado", 3), ("pendente", 3)])


if __name__ == "__main__":
    unittest.main()
