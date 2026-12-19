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
        for nivel in range(1, 6):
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

    def informativos(self):
        return self.conn.execute("""
            SELECT valor, mensagem, ocorrido_em_local FROM alertas_eventos
            WHERE tipo='chuva_retrospectiva' ORDER BY id
        """).fetchall()

    def verificar_rodape(self, texto):
        self.assertEqual(texto.count("Distrito de São José"), 1)
        self.assertEqual(texto.count(updater.PUBLIC_BASE_URL), 1)
        self.assertTrue(texto.endswith(
            "\n\n📍 Distrito de São José – Vicentina/MS\n\n"
            f"Para mais informações, acesse:\n{updater.PUBLIC_BASE_URL}"
        ))

    def test_retomada_mostra_intervalo_e_acumulado_sem_anunciar_chuva_atual(self):
        self.inicio = self.inicio.replace(hour=10)
        self.leitura(0, 15)
        self.leitura(300, 70)
        self.leitura(300, 70)
        self.leitura(301, 70)
        aviso, = self.informativos()
        self.verificar_rodape(aviso["mensagem"])
        self.assertEqual(aviso["valor"], 55)
        self.assertIsNone(aviso["ocorrido_em_local"])
        for trecho in ("INFORMATIVO METEOROLÓGICO", "55,0 mm", "Período: *10h00 a 15h00*",
                       "Acumulado do dia: *70,0 mm*", updater.PUBLIC_BASE_URL):
            self.assertIn(trecho, aviso["mensagem"])
        self.assertNotIn("Duração", aviso["mensagem"])
        self.assertNotIn("Início:", aviso["mensagem"])
        self.assertEqual(self.alertas(), [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM alertas_fila").fetchone()[0], 3)
        for minuto in range(311, 372, 10):
            self.leitura(minuto, 70)
        self.assertEqual(self.encerramentos(), [])

    def test_retomada_sem_chuva_anterior_nao_repete_volume_e_respeita_limite(self):
        self.leitura(0, 0)
        self.leitura(11, 30)
        aviso, = self.informativos()
        self.assertEqual(aviso["mensagem"].count("30,0 mm"), 1)
        self.leitura(30, 59.9)
        self.assertEqual(len(self.informativos()), 1)
        self.assertEqual(self.alertas(), [])

    def test_retomada_nao_soma_chuvas_separadas_nem_reenvia_alerta_anterior(self):
        self.leitura(0, 0)
        self.leitura(1, 31)
        reservado = whatsapp_sender.reivindicar_proximo_envio(self.conn)
        self.leitura(301, 86)
        whatsapp_sender.marcar_falhou(self.conn, reservado, "timeout")
        self.assertEqual([a["valor"] for a in self.alertas()], [31])
        self.assertEqual([a["valor"] for a in self.informativos()], [55])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM alertas_fila WHERE status='cancelado'").fetchone()[0], 3)
        self.leitura(302, 101)
        self.leitura(303, 116)
        self.assertEqual([a["valor"] for a in self.alertas()], [31, 30])
        self.assertIn("Acumulado do dia: *116,0 mm*", self.alertas()[-1]["mensagem"])

    def test_retomada_apos_leituras_invalidas_preserva_acumulado(self):
        self.leitura(0, 15)
        self.leitura(8, 0, valida=False)
        self.leitura(16, 0, valida=False)
        self.leitura(20, 70)
        aviso, = self.informativos()
        self.assertIn("Período: *14h00 a 14h20*", aviso["mensagem"])
        self.assertIn("Acumulado do dia: *70,0 mm*", aviso["mensagem"])

    def test_retomada_apos_meia_noite_com_reset_so_conta_o_dia_atual(self):
        self.inicio = self.inicio.replace(hour=23, minute=30)
        self.leitura(0, 90)
        self.leitura(120, 45)
        aviso, = self.informativos()
        self.assertIn("Período: *00h00 a 01h30*", aviso["mensagem"])
        self.assertIn("Acumulado do dia: *45,0 mm*", aviso["mensagem"])
        self.assertEqual(self.alertas(), [])

    def test_retomada_com_minima_zero_no_novo_dia_nao_desconta_ontem(self):
        self.inicio = self.inicio.replace(hour=23, minute=30)
        self.leitura(0, 25)
        retorno = self.inicio + timedelta(hours=2)
        meia_noite = retorno.replace(hour=0, minute=0)
        raw = {
            "dateutc": int(retorno.timestamp() * 1000), "dailyrainin": 45 / 25.4,
            "hl": {"dateutc": int(meia_noite.timestamp() * 1000), "dailyrainin": {"l": 0}},
        }
        with mock.patch("time.time", return_value=retorno.timestamp()), \
                mock.patch("services.weather_service.requests.get") as get:
            get.return_value.json.return_value = {"data": [{"lastData": raw}]}
            updater.executar()
        aviso, = self.informativos()
        self.assertEqual(aviso["valor"], 45)
        self.assertIn("Período: *00h00 a 01h30*", aviso["mensagem"])
        self.assertIn("Acumulado do dia: *45,0 mm*", aviso["mensagem"])
        self.assertEqual(self.alertas(), [])

    def test_retomada_seca_nao_soma_chuva_da_manha_com_a_da_tarde(self):
        self.leitura(0, 0)
        self.leitura(1, 22)
        self.leitura(301, 22)
        self.leitura(302, 37)
        self.assertEqual(self.alertas(), [])
        self.assertEqual(self.informativos(), [])
        self.leitura(303, 52)
        aviso, = self.alertas()
        self.assertEqual(aviso["valor"], 30)
        self.assertIn("Duração: *1 min*", aviso["mensagem"])

    def test_leitura_anterior_nao_modifica_contador_nem_gera_alerta(self):
        self.leitura(0, 5)
        self.leitura(5, 8)
        self.leitura(2, 60)
        self.leitura(20, 43)
        aviso, = self.informativos()
        self.assertIn("Período: *14h05 a 14h20*", aviso["mensagem"])
        self.assertIn("Acumulado do dia: *43,0 mm*", aviso["mensagem"])
        self.assertEqual(self.alertas(), [])

    def test_intervalo_exato_de_dez_minutos_continua_normal(self):
        self.leitura(0, 0)
        self.leitura(10, 35)
        self.assertEqual([a["valor"] for a in self.alertas()], [35])
        self.assertEqual(self.informativos(), [])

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
        self.assertNotIn("Acumulado do dia", primeiro["mensagem"])
        self.assertIn("Início: *15h03*", segundo["mensagem"])
        self.assertIn("Chuva atual: *30,0 mm*", segundo["mensagem"])
        self.assertIn("Acumulado do dia: *78,0 mm*", segundo["mensagem"])
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM alertas_fila WHERE status = 'pendente'").fetchone()[0],
            3,
        )

    def test_primeiro_aviso_mostra_chuva_anterior_mesmo_sem_aviso_anterior(self):
        self.leitura(0, 0)
        self.leitura(1, 10)
        for minuto in range(11, 61, 10):
            self.leitura(minuto, 10)
        self.leitura(61, 40)
        alerta, = self.alertas()
        self.assertEqual(alerta["valor"], 30)
        self.assertIn("Acumulado do dia: *40,0 mm*", alerta["mensagem"])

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
            (1, "Ana", "enviado"), (1, "Bia", "reservado"), (1, "Caio", "cancelado"),
            (2, "Ana", "cancelado"), (2, "Bia", "cancelado"), (2, "Caio", "cancelado"),
            (3, "Ana", "reservado"), (3, "Bia", "cancelado"), (3, "Caio", "cancelado"),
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
        for minuto, total in enumerate((40, 60, 85, 110, 160), start=62):
            self.leitura(minuto, total)

        titulos = [
            "🟡 *ATENÇÃO | NOVA CHUVA FORTE*",
            "🟠 *ALERTA | CHUVA INTENSA*",
            "🔴 *ALERTA ELEVADO | CHUVA VOLUMOSA*",
            "🔴 *ALERTA SEVERO | CHUVA VOLUMOSA*",
            "🟣 *ALERTA EXTREMO | CHUVA VOLUMOSA*",
        ]
        self.assertEqual([a["mensagem"].splitlines()[0] for a in self.alertas()], titulos)
        for aviso in self.alertas():
            texto = aviso["mensagem"]
            self.assertIn(f"Chuva atual: *{int(aviso['valor'])},0 mm*", texto)
            self.assertIn(f"Acumulado do dia: *{int(aviso['valor']) + 10},0 mm*", texto)
            self.assertIn("Início: *15h02*", texto)
            self.assertNotIn("Atualizado às", texto)
            self.verificar_rodape(texto)

    def encerramentos(self):
        return self.conn.execute("""
            SELECT f.nome, f.mensagem FROM alertas_fila f
            JOIN alertas_eventos e USING (evento_id)
            WHERE e.tipo = 'chuva_encerrada' ORDER BY f.id
        """).fetchall()

    def enviar_proximo(self):
        item = dict(whatsapp_sender.reivindicar_proximo_envio(self.conn))
        whatsapp_sender.marcar_enviado(self.conn, item)
        return item

    def test_tres_chuvas_de_40_mm_geram_so_nivel_1_cada_uma(self):
        self.leitura(0, 0)
        for i in range(3):
            inicio = 1 + i * 70
            total = (i + 1) * 40
            self.leitura(inicio, total)
            texto = self.enviar_proximo()["mensagem"]
            self.assertEqual("NOVA CHUVA FORTE" in texto, i > 0)
            self.assertEqual("Acumulado do dia" in texto, i > 0)
            for minuto in range(10, 61, 10):
                self.leitura(inicio + minuto, total)
            self.assertEqual(self.enviar_proximo()["evento_tipo"], "chuva_encerrada")
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(1, 40)] * 3)
        self.assertIn("120,0 mm", self.encerramentos()[-1]["mensagem"])

    def test_encerramento_unico_so_para_inscritos_ativos_com_envio(self):
        self.leitura(0, 0)
        self.leitura(1, 30.2)
        a = self.enviar_proximo()
        self.assertIn("🟡 *ATENÇÃO | CHUVA FORTE*", a["mensagem"])
        self.assertIn("Acumulado: *30,2 mm*", a["mensagem"])
        self.assertNotIn("Ana", a["mensagem"])
        self.assertEqual(a["mensagem"].count(updater.PUBLIC_BASE_URL), 1)
        self.enviar_proximo()
        self.conn.execute("UPDATE usuarios SET receber_whatsapp = 0 WHERE nome = 'Bia'")
        self.conn.commit()
        for minuto in range(11, 96, 10):
            self.leitura(minuto, 30.2 + minuto / 10)
        self.leitura(96, 51.3)
        self.enviar_proximo()
        self.leitura(97, 52.4)
        for minuto in (107, 117, 127, 137, 147, 156):
            self.leitura(minuto, 52.4)
        self.assertEqual(self.encerramentos(), [])
        self.leitura(157, 52.4)
        self.leitura(158, 52.4)
        aviso, = self.encerramentos()
        self.assertEqual(aviso["nome"], "Ana")
        for trecho in ("🟢 *CHUVA ENCERRADA*", "52,4 mm", "Início: *14h01*",
                       "Término: *15h37*", "Duração: *1h36*"):
            self.assertIn(trecho, aviso["mensagem"])
        self.assertNotIn("Atualizado às", aviso["mensagem"])
        self.verificar_rodape(aviso["mensagem"])
        self.assertEqual(self.enviar_proximo()["evento_tipo"], "chuva_encerrada")
        self.assertIsNone(whatsapp_sender.reivindicar_proximo_envio(self.conn))

    def test_pausa_interrompida_preserva_horario_da_ultima_chuva(self):
        self.leitura(0, 0)
        self.leitura(1, 40)
        self.enviar_proximo()
        self.leitura(11, 40, valida=False)
        for minuto in range(21, 72, 10):
            self.leitura(minuto, 40)
        self.assertEqual(self.encerramentos(), [])
        self.leitura(81, 40)
        self.assertIn("Término: *14h01*", self.encerramentos()[0]["mensagem"])

    def test_encerrar_e_reabrir_na_mesma_leitura_sem_misturar_eventos(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.enviar_proximo()
        for minuto in range(11, 61, 10):
            self.leitura(minuto, 30)
        self.leitura(61, 60)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM alertas_fila WHERE evento_id LIKE 'chuva-fim:%'"
        ).fetchone()[0], "cancelado")
        novo = self.enviar_proximo()
        self.assertIn("NOVA CHUVA FORTE", novo["mensagem"])
        self.assertIn("Chuva atual: *30,0 mm*", novo["mensagem"])
        self.assertIn("Acumulado do dia: *60,0 mm*", novo["mensagem"])
        self.assertEqual(novo["evento_nivel"], 1)

    def test_garoa_cancela_encerramento_pendente_e_retentativa_mas_preserva_enviado(self):
        self.leitura(0, 0)
        self.leitura(1, 30)
        for _ in range(3):
            self.enviar_proximo()
        for minuto in range(11, 62, 10):
            self.leitura(minuto, 30)
        self.enviar_proximo()
        em_envio = whatsapp_sender.reivindicar_proximo_envio(self.conn)
        self.leitura(62, 30.2)
        self.assertIsNone(whatsapp_sender.reivindicar_proximo_envio(self.conn))
        whatsapp_sender.marcar_falhou(self.conn, em_envio, "timeout")
        self.assertEqual([r[0] for r in self.conn.execute(
            "SELECT status FROM alertas_fila WHERE evento_id LIKE 'chuva-fim:%' ORDER BY id"
        )], ["enviado", "cancelado", "cancelado"])
        self.assertEqual(len(self.alertas()), 1)

    def test_encerramento_apos_meia_noite_nao_reinicia_niveis(self):
        self.inicio = self.inicio.replace(hour=23, minute=40)
        self.leitura(0, 0)
        self.leitura(1, 30)
        self.enviar_proximo()
        for minuto in range(11, 62, 10):
            self.leitura(minuto, 30 if minuto < 20 else 0)
        aviso, = self.encerramentos()
        self.assertIn("Término: *23h41 de 19/07*", aviso["mensagem"])
        self.assertNotIn("Atualizado às", aviso["mensagem"])
        self.leitura(62, 30)
        self.assertNotIn("NOVA CHUVA", self.alertas()[-1]["mensagem"])
        self.assertEqual([a["nivel"] for a in self.alertas()], [1, 1])

    def test_quatro_chuvas_de_25_sem_alertas_ou_encerramentos(self):
        self.leitura(0, 0)
        for i in range(4):
            for minuto in range(0, 61, 10):
                self.leitura(1 + 70 * i + minuto, 25 * (i + 1))
        self.assertEqual(self.alertas(), [])
        self.assertEqual(self.encerramentos(), [])

    def test_150_mm_substitui_pendentes_e_encerra_para_quem_recebeu(self):
        for minuto, total in enumerate((0, 100, 135, 149.9, 150, 150, 160)):
            self.leitura(minuto, total)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [
            (4, 100), (5, 150),
        ])
        filas = self.conn.execute("""
            SELECT evento.nivel, fila.status, COUNT(*) FROM alertas_fila fila
            JOIN alertas_eventos evento ON evento.evento_id = fila.evento_id
            GROUP BY evento.nivel, fila.status ORDER BY evento.nivel
        """)
        self.assertEqual([tuple(row) for row in filas], [
            (4, "cancelado", 3), (5, "pendente", 3),
        ])
        recebido = self.enviar_proximo()
        for minuto in range(16, 67, 10):
            self.leitura(minuto, 160)
        encerramento, = self.encerramentos()
        self.assertEqual(encerramento["nome"], recebido["nome"])
        self.assertIn("160,0 mm", encerramento["mensagem"])

    def test_salto_direto_acima_de_150_mm_envia_apenas_o_nivel_5(self):
        self.leitura(0, 0)
        self.leitura(1, 162)
        self.assertEqual([(a["nivel"], a["valor"]) for a in self.alertas()], [(5, 162)])

    def test_salto_direto_envia_apenas_alerta_de_100_mm(self):
        self.leitura(0, 0)
        self.leitura(1, 105)
        alerta, = self.alertas()
        self.assertEqual((alerta["nivel"], alerta["valor"]), (4, 105))

    def test_lacuna_e_leitura_invalida_nao_confirmam_fim_da_chuva(self):
        self.leitura(0, 0)
        self.leitura(1, 48)
        self.leitura(11, 48)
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
        self.assertIn("Acumulado do dia: *2,0 mm*", critico["mensagem"])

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
