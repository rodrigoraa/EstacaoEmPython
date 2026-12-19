"""Fluxo Ambient Weather, SQLite e fila de WhatsApp sem chamadas externas."""
import importlib
import os
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "estacao"))


class RecuperacaoVentoTest(unittest.TestCase):
    def setUp(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "ESTACAO_DB": str(raiz / "teste.db"), "SECRET_KEY": "teste",
            "ALERTA_VENTO_NIVEL_1": "40", "ALERTA_VENTO_NIVEL_2": "60",
            "ALERTA_VENTO_NIVEL_3": "100", "ALERTA_VENTO_JANELA_MINUTOS": "1",
        }))
        import database
        from workers import updater
        self.db = importlib.reload(database)
        self.db.init_db()
        self.updater = importlib.reload(updater)
        self.enterContext(patch.object(updater, "STATE_FILE", str(raiz / "estado.json")))
        self.resposta = self.enterContext(patch("services.weather_service.requests.get")).return_value
        self.relogio = self.enterContext(patch("workers.updater.agora_local"))
        with closing(self.db.get_db()) as conn:
            conn.execute("""INSERT INTO usuarios (nome,telefone,receber_whatsapp)
                            VALUES ('Maria','67999999999',1)""")
            conn.commit()
        self.base = datetime(2026, 12, 17, tzinfo=timezone(timedelta(hours=-4)))

    def ler(self, hora, atual, maxima, pico=None, valor_pico=None, segundos_pico=0):
        def instante(hhmm):
            return self.base.replace(hour=hhmm // 100, minute=hhmm % 100)

        agora = instante(hora)
        self.relogio.return_value = agora
        raw = {"dateutc": int(agora.timestamp() * 1000), "tempf": 77, "humidity": 70,
               "windgustmph": atual / 1.60934, "maxdailygust": maxima / 1.60934}
        if pico is not None:
            raw["hl"] = {"maxdailygust": {
                "h": (valor_pico if valor_pico is not None else maxima) / 1.60934,
                "ht": int(instante(pico).replace(second=segundos_pico).timestamp() * 1000) if isinstance(pico, int) else pico,
            }}
        self.resposta.json.return_value = {"data": [{"lastData": raw}]}
        with patch("time.time", return_value=agora.timestamp()):
            self.updater.executar()

    def fila(self):
        with closing(self.db.get_db()) as conn:
            return conn.execute("""
                SELECT f.mensagem, e.ocorrido_em_local, e.nivel, e.valor, e.data_referencia,
                       e.evento_id FROM alertas_fila f
                JOIN alertas_eventos e ON e.evento_id=f.evento_id
                WHERE e.tipo='vento' ORDER BY f.id
            """).fetchall()

    def test_pico_de_ontem_sobrevive_reinicio_sem_contaminar_hoje(self):
        self.ler(2359, 105, 105, 2359)
        self.assertEqual(self.fila(), [])
        Path(self.updater.STATE_FILE).unlink()
        self.base += timedelta(days=1)
        self.ler(0, 20, 105)
        aviso, = self.fila()
        self.assertEqual(aviso["evento_id"], "2026-12-17:vento:3:0")
        self.assertEqual(aviso["data_referencia"], "2026-12-17")
        self.assertEqual(aviso["ocorrido_em_local"], "2026-12-17T23:59:00-04:00")
        self.assertEqual(aviso["valor"], 105)
        self.assertIn("ALERTA CRÍTICO", aviso["mensagem"])
        estado = self.updater.carregar_estado()
        self.assertEqual(estado["rajada_max_nuvem"], 20)
        self.assertIsNone(estado["vento_observacao_inicio"])
        self.ler(1, 42, 42, 1)
        self.ler(2, 15, 42, 1)
        self.assertEqual([r["evento_id"] for r in self.fila()],
                         ["2026-12-17:vento:3:0", "2026-12-18:vento:1:0"])

    def test_vento_continuo_na_mesma_faixa_nao_duplica_aviso_na_virada(self):
        self.ler(2359, 85, 85, 2359)
        self.base += timedelta(days=1)
        self.ler(0, 72, 72, 0)
        self.ler(1, 75, 75, 1)
        self.ler(2, 12, 75, 1)
        aviso, = self.fila()
        self.assertEqual(aviso["data_referencia"], "2026-12-17")
        self.assertEqual(aviso["valor"], 85)
        self.assertEqual(self.updater.carregar_estado()["rajada_max_nuvem"], 75)

    def test_escalada_na_virada_reinicia_minuto_e_usa_data_do_novo_pico(self):
        self.ler(2359, 45, 45, 2359)
        self.base += timedelta(days=1)
        self.ler(0, 72, 72, 0)
        self.assertEqual(self.fila(), [])
        self.ler(1, 80, 80, 1)
        self.ler(2, 10, 80, 1)
        aviso, = self.fila()
        self.assertEqual(aviso["evento_id"], "2026-12-18:vento:2:0")
        self.assertEqual(aviso["valor"], 80)

    def test_queda_ate_madrugada_gera_informativo_com_horario_original(self):
        self.ler(2359, 72, 72, 2359)
        self.base += timedelta(days=1)
        self.ler(30, 12, 12, 30)
        aviso, = self.fila()
        self.assertIn("INFORMATIVO", aviso["mensagem"])
        self.assertIn("23h59", aviso["mensagem"])

    def test_cada_nivel_aguarda_um_minuto_e_nao_repete(self):
        for nivel, pico in enumerate((40, 60, 100), start=1):
            inicio = 1200 + 3 * nivel
            self.ler(inicio, pico, pico, inicio)
            self.assertEqual(len(self.fila()), nivel - 1)
            self.ler(inicio + 1, 10, pico, inicio)
            self.ler(inicio + 2, 10, pico, inicio)
            self.assertEqual([r["nivel"] for r in self.fila()], list(range(1, nivel + 1)))
            self.assertEqual(self.fila()[-1]["valor"], pico)

    def test_escalada_antes_do_envio_preserva_so_o_nivel_extremo(self):
        self.ler(1200, 45, 45, 1200)
        self.ler(1201, 72, 72, 1201)
        self.ler(1202, 105, 105, 1202)
        self.assertEqual(self.fila(), [])
        self.ler(1203, 12, 105, 1202)
        aviso, = self.fila()
        self.assertEqual((aviso["nivel"], aviso["valor"]), (3, 105))
        self.assertIn("ALERTA CRÍTICO", aviso["mensagem"])

    def test_queda_retorno_reinicio_e_escalada(self):
        self.ler(959, 10, 15, 930)
        self.ler(1500, 12, 99, 1107)
        self.assertEqual(self.fila(), [])
        self.ler(1501, 9, 99, 1107)
        aviso, = self.fila()
        self.assertEqual(aviso["ocorrido_em_local"], "2026-12-17T11:07:00-04:00")
        self.assertEqual(aviso["nivel"], 2)
        self.assertEqual(aviso["mensagem"], (
            "🌬️ *INFORMATIVO METEOROLÓGICO*\n\n"
            "💨 Rajada de vento: *99 km/h*\n"
            "🕐 Horário: *11h07*\n📊 Classificação: *Vento muito forte*\n\n"
            "📍 Distrito de São José – Vicentina/MS\n\n"
            "Para mais informações, acesse:\n" + self.updater.PUBLIC_BASE_URL
        ))
        Path(self.updater.STATE_FILE).unlink()
        self.ler(1502, 9, 99, 1107)
        self.ler(1600, 105, 105, 1600)
        self.ler(1601, 90, 105, 1600)
        self.ler(1630, 90, 105, 1600)
        self.assertEqual([r["nivel"] for r in self.fila()], [2, 3])
        critica = self.fila()[1]["mensagem"]
        self.assertIn("ALERTA CRÍTICO — VENTO EXTREMO", critica)
        self.assertNotIn("16h00", critica)
        self.assertNotIn("Maria", critica)
        self.assertNotIn("17/12", critica)

    def test_horario_ausente_ou_futuro(self):
        self.ler(1000, 8, 12)
        self.ler(1500, 9, 65)
        self.ler(1501, 9, 65)
        self.ler(1502, 9, 102, 1600)
        self.ler(1503, 9, 102, 1600)
        self.assertEqual(len(self.fila()), 2)
        for aviso in self.fila():
            self.assertIn("INFORMATIVO", aviso["mensagem"])
            self.assertNotIn("Horário", aviso["mensagem"])
            self.assertIsNone(aviso["ocorrido_em_local"])

    def test_metadados_inconsistentes_nao_inventam_horario(self):
        self.ler(1500, 8, 61, 1107, valor_pico=42)
        self.ler(1501, 8, 61, 1107, valor_pico=42)
        self.ler(1502, 8, 104, "invalido")
        self.ler(1503, 8, 104, "invalido")
        self.assertEqual([r["ocorrido_em_local"] for r in self.fila()], [None, None])

    def test_atraso_na_fila_preserva_alerta_original(self):
        from workers import whatsapp_sender
        self.ler(1431, 18, 22, 1200)
        self.ler(1432, 40, 79, 1432)
        self.ler(1433, 15, 79, 1432)
        aviso, = self.fila()
        self.assertIn("ALERTA DE VENTO MUITO FORTE", aviso["mensagem"])
        self.assertNotIn("14h32", aviso["mensagem"])
        self.assertNotIn("Maria", aviso["mensagem"])
        with patch.object(whatsapp_sender, "enviar_whatsapp") as enviar, \
             patch.object(whatsapp_sender, "agora_utc", return_value=self.base + timedelta(hours=18)):
            self.assertEqual(whatsapp_sender.processar_um_envio(), "enviado")
            enviar.assert_called_once_with("5567999999999", aviso["mensagem"])

    def test_janela_preserva_tipo_e_hora_da_maior_rajada(self):
        self.ler(1200, 41, 41, 1200)
        self.ler(1201, 15, 48, 1201)
        self.ler(1202, 8, 48, 1201)
        aviso, = self.fila()
        self.assertIn("ALERTA DE VENTO FORTE", aviso["mensagem"])
        self.assertNotIn("12h01", aviso["mensagem"])

    def test_janela_retroativa_sem_horario_nao_usa_hora_da_retomada(self):
        self.ler(1000, 10, 15)
        self.ler(1500, 10, 48)
        self.ler(1501, 8, 48)
        aviso, = self.fila()
        self.assertIn("INFORMATIVO", aviso["mensagem"])
        self.assertNotIn("Horário", aviso["mensagem"])
        self.assertIsNone(aviso["ocorrido_em_local"])

    def test_queda_durante_janela_preserva_hora_sem_alerta_atual(self):
        self.ler(959, 47, 47, 959)
        self.ler(1500, 8, 47, 959)
        aviso, = self.fila()
        self.assertIn("INFORMATIVO", aviso["mensagem"])
        self.assertIn("Horário: *09h59*", aviso["mensagem"])

    def test_retorno_com_maxima_ja_comunicada_nao_repete(self):
        self.ler(959, 60, 60, 959)
        self.ler(1000, 8, 60, 959)
        self.ler(1500, 8, 99, 1107)
        self.ler(1501, 100, 100, 1501)
        self.ler(1502, 8, 100, 1501)
        self.assertEqual([r["valor"] for r in self.fila()], [60, 100])

    def test_maxima_de_outro_dia_nao_empresta_hora(self):
        from services.weather_service import horario_maxima_vento
        anterior = self.base - timedelta(minutes=1)
        raw = {"dateutc": int(self.base.timestamp() * 1000), "maxdailygust": 45,
               "hl": {"maxdailygust": {"h": 45, "ht": int(anterior.timestamp() * 1000)}}}
        self.assertIsNone(horario_maxima_vento(raw, self.base.isoformat()))

    def test_maxima_entre_duas_coletas_normais(self):
        self.ler(1431, 12, 21, 1100)
        self.ler(1432, 10, 80, 1431, segundos_pico=45)
        self.ler(1433, 10, 80, 1431, segundos_pico=45)
        aviso, = self.fila()
        self.assertIn("ALERTA DE VENTO MUITO FORTE", aviso["mensagem"])
        self.assertEqual(aviso["ocorrido_em_local"], "2026-12-17T14:31:45-04:00")
