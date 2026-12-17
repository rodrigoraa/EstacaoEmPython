import logging
import os
import time
from datetime import datetime

import requests

from persistence import (
    dados_tempo_estacao,
    extrair_bateria,
    extrair_sinal,
    salvar_leitura_bruta,
)
from logging_utils import erro_externo_seguro


logger = logging.getLogger(__name__)

DEFAULT_PUBLIC_SLUG = "a535a0b6ff603c1d2376abc99e689f2f"
PUBLIC_SLUG = os.environ.get("AMBIENT_PUBLIC_SLUG", DEFAULT_PUBLIC_SLUG).strip()
PUBLIC_SLUG = PUBLIC_SLUG or DEFAULT_PUBLIC_SLUG

URL = f"https://lightning.ambientweather.net/devices?public.slug={PUBLIC_SLUG}"

HEADERS = {"Origin": "https://ambientweather.net", "User-Agent": "Mozilla/5.0"}
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


def f_to_c(f):
    return round((f - 32) * 5 / 9, 1)


def mph_to_kmh(mph):
    return round(mph * 1.60934, 1)


def in_to_mm(i):
    return round(i * 25.4, 1)


def valor_numerico(raw, chave, padrao=0):
    valor = raw.get(chave, padrao)
    if valor is None:
        return padrao
    try:
        return float(valor)
    except (TypeError, ValueError):
        return padrao


def campo_numerico_valido(raw, chave, minimo, maximo):
    if chave not in raw or raw.get(chave) is None:
        return False
    try:
        valor = float(raw[chave])
    except (TypeError, ValueError):
        return False
    return minimo <= valor <= maximo


def horario_maxima_vento(raw, leitura_local):
    """Aceitar o horário de uma máxima somente se o valor e o dia coincidirem."""
    hl = raw.get("hl")
    pico = hl.get("maxdailygust") if isinstance(hl, dict) else None
    if not isinstance(pico, dict) or not leitura_local:
        return None
    horario = pico.get("ht")
    if (not isinstance(horario, (int, float))
            or not 0 < horario <= raw["dateutc"]
            or not campo_numerico_valido(raw, "maxdailygust", 0, 200)
            or valor_numerico(pico, "h", None) != valor_numerico(raw, "maxdailygust")):
        return None
    _, local = dados_tempo_estacao(horario)
    return local if local[:10] == leitura_local[:10] else None


def chuva_zerou_hoje(raw, leitura_local):
    """Confere se a estação registrou o contador em zero neste dia local."""
    hl = raw.get("hl")
    if not isinstance(hl, dict) or not leitura_local:
        return False
    chuva = hl.get("dailyrainin")
    inicio = hl.get("dateutc")
    if (not isinstance(chuva, dict) or valor_numerico(chuva, "l", None) != 0
            or not isinstance(inicio, (int, float)) or not 0 < inicio <= raw["dateutc"]):
        return False
    _, local = dados_tempo_estacao(inicio)
    return local[:10] == leitura_local[:10]


def obter_dados(persistir_bruto=True):

    try:
        resposta = requests.get(URL, headers=HEADERS, timeout=20)
        resposta.raise_for_status()
    except requests.Timeout as erro:
        logger.warning("Timeout ao consultar Ambient Weather: %s", erro_externo_seguro(erro))
        return None
    except requests.ConnectionError as erro:
        logger.warning("Falha de conexao/DNS com Ambient Weather: %s", erro_externo_seguro(erro))
        return None
    except requests.HTTPError as erro:
        status = erro.response.status_code if erro.response is not None else "desconhecido"
        logger.warning("Ambient Weather respondeu HTTP %s", status)
        return None
    except requests.RequestException as erro:
        logger.warning("Falha HTTP ao consultar Ambient Weather: %s", erro_externo_seguro(erro))
        return None

    try:
        dados = resposta.json()
    except ValueError:
        logger.warning("Ambient Weather retornou JSON invalido")
        return None

    if not dados.get("data"):
        return None

    raw = dados["data"][0].get("lastData", dados["data"][0])

    timestamp = raw.get("dateutc")

    agora = int(time.time() * 1000)
    if not isinstance(timestamp, (int, float)) or not agora - 600000 <= timestamp <= agora + 60000:
        logger.warning("Leitura Ambient Weather sem horário válido ou fora da janela de coleta")
        return None

    temp_f = valor_numerico(raw, "tempf", 32)
    temp = f_to_c(temp_f)
    sensacao = f_to_c(valor_numerico(raw, "feelsLike", temp_f))
    umidade = valor_numerico(raw, "humidity", 0)

    pressao = round(valor_numerico(raw, "baromrelin", 0) * 33.8639, 1)

    uv = valor_numerico(raw, "uv", 0)
    radiacao = valor_numerico(raw, "solarradiation", 0)

    vento = mph_to_kmh(valor_numerico(raw, "windspeedmph", 0))
    rajada = mph_to_kmh(valor_numerico(raw, "windgustmph", 0))

    rajada_max = mph_to_kmh(valor_numerico(raw, "maxdailygust", valor_numerico(raw, "windgustmph", 0)))

    vento_dir = valor_numerico(raw, "winddir", 0)

    chuva_rate = in_to_mm(valor_numerico(raw, "rainratein", valor_numerico(raw, "hourlyrainin", 0)))
    chuva_evento = in_to_mm(valor_numerico(raw, "eventrainin", 0))
    chuva_hoje = in_to_mm(valor_numerico(raw, "dailyrainin", 0))
    station_data_hora_utc, station_data_hora_local = dados_tempo_estacao(timestamp)

    dados_convertidos = {
        "station_timestamp_ms": timestamp,
        "station_data_hora_utc": station_data_hora_utc,
        "station_data_hora_local": station_data_hora_local,
        "temp": temp,
        "sensacao": sensacao,
        "umidade": umidade,
        "pressao": pressao,
        "uv": uv,
        "radiacao": radiacao,
        "vento": vento,
        "rajada": rajada,
        "rajada_max": rajada_max,
        "rajada_max_em": horario_maxima_vento(raw, station_data_hora_local),
        "vento_dir": vento_dir,
        "chuva_rate": chuva_rate,
        "chuva_evento": chuva_evento,
        "chuva_hoje": chuva_hoje,
        "chuva_zerou_hoje": chuva_zerou_hoje(raw, station_data_hora_local),
        "bateria": extrair_bateria(raw),
        "sinal": extrair_sinal(raw),
        "validade_alertas": {
            "temperatura": campo_numerico_valido(raw, "tempf", -76, 140),
            "sensacao": campo_numerico_valido(raw, "feelsLike", -94, 158),
            "vento": (
                campo_numerico_valido(raw, "windgustmph", 0, 200)
                or campo_numerico_valido(raw, "maxdailygust", 0, 200)
            ),
            "chuva": campo_numerico_valido(raw, "dailyrainin", 0, 100),
            "umidade": campo_numerico_valido(raw, "humidity", 0, 100),
            "uv": campo_numerico_valido(raw, "uv", 0, 30),
        },
    }

    if persistir_bruto:
        leitura_bruta_id, inserida = salvar_leitura_bruta(
            raw, dados_convertidos, retornar_status=True
        )
        dados_convertidos["leitura_bruta_id"] = leitura_bruta_id
        dados_convertidos["leitura_repetida"] = not inserida

    return dados_convertidos


def descricao_weather_code(code):
    descricoes = {
        0: "Céu limpo",
        1: "Principalmente limpo",
        2: "Parcialmente nublado",
        3: "Nublado",
        45: "Neblina",
        48: "Neblina com geada",
        51: "Garoa fraca",
        53: "Garoa moderada",
        55: "Garoa intensa",
        61: "Chuva fraca",
        63: "Chuva moderada",
        65: "Chuva forte",
        71: "Neve fraca",
        73: "Neve moderada",
        75: "Neve forte",
        80: "Pancadas fracas",
        81: "Pancadas moderadas",
        82: "Pancadas fortes",
        95: "Trovoadas",
        96: "Trovoadas com granizo fraco",
        99: "Trovoadas com granizo forte",
    }
    return descricoes.get(code, "Condicao variavel")


def formatar_data_semana(data_iso):
    dias = [
        "Segunda-feira",
        "Terça-feira",
        "Quarta-feira",
        "Quinta-feira",
        "Sexta-feira",
        "Sábado",
        "Domingo",
    ]
    data_obj = datetime.strptime(data_iso, "%Y-%m-%d")
    return {
        "data_formatada": data_obj.strftime("%d/%m/%Y"),
        "dia_semana": dias[data_obj.weekday()],
    }


def obter_previsao(
    cidade="Vicentina",
    estado="MS",
    pais="Brasil",
    latitude=None,
    longitude=None,
    nome_exibicao=None,
):
    try:
        local = None

        if latitude is None or longitude is None:
            geo = requests.get(
                GEOCODING_URL,
                params={"name": cidade, "count": 10, "language": "pt", "format": "json"},
                timeout=20,
            )
            geo.raise_for_status()
            geo_data = geo.json()
            resultados = geo_data.get("results") or []

            if not resultados:
                return None

            estado_normalizado = (estado or "").strip().lower()
            pais_normalizado = (pais or "").strip().lower()

            def score_resultado(item):
                score = 0
                nome = (item.get("name") or "").strip().lower()
                admin1 = (item.get("admin1") or "").strip().lower()
                country = (item.get("country") or "").strip().lower()

                if nome == cidade.strip().lower():
                    score += 4
                if estado_normalizado and (
                    admin1 == estado_normalizado
                    or admin1.startswith(estado_normalizado)
                    or estado_normalizado.startswith(admin1)
                ):
                    score += 3
                if pais_normalizado and country == pais_normalizado:
                    score += 2
                return score

            local = max(resultados, key=score_resultado)
            latitude = local["latitude"]
            longitude = local["longitude"]

        forecast = requests.get(
            FORECAST_URL,
            params={
                "latitude": latitude,
                "longitude": longitude,
                "timezone": "auto",
                "forecast_days": 16,
                "current": [
                    "temperature_2m",
                    "relative_humidity_2m",
                    "apparent_temperature",
                    "weather_code",
                    "wind_speed_10m",
                ],
                "daily": [
                    "weather_code",
                    "temperature_2m_max",
                    "temperature_2m_min",
                    "precipitation_probability_max",
                    "precipitation_sum",
                    "wind_speed_10m_max",
                ],
            },
            timeout=20,
        )
        forecast.raise_for_status()
        data = forecast.json()

        current = data.get("current", {})
        daily = data.get("daily", {})
        dias = []

        for i, data_iso in enumerate(daily.get("time", [])):
            data_info = formatar_data_semana(data_iso)
            dias.append(
                {
                    "data": data_iso,
                    "data_formatada": data_info["data_formatada"],
                    "dia_semana": data_info["dia_semana"],
                    "descricao": descricao_weather_code(
                        daily.get("weather_code", [None])[i]
                    ),
                    "temp_max": round(daily.get("temperature_2m_max", [0])[i], 1),
                    "temp_min": round(daily.get("temperature_2m_min", [0])[i], 1),
                    "chuva_prob": round(
                        daily.get("precipitation_probability_max", [0])[i], 1
                    ),
                    "chuva_total": round(daily.get("precipitation_sum", [0])[i], 1),
                    "vento_max": round(daily.get("wind_speed_10m_max", [0])[i], 1),
                }
            )

        return {
            "cidade": nome_exibicao or (local.get("name", cidade) if local else cidade),
            "estado": local.get("admin1", estado) if local else estado,
            "pais": local.get("country", pais) if local else pais,
            "latitude": latitude,
            "longitude": longitude,
            "atual": {
                "temperatura": round(current.get("temperature_2m", 0), 1),
                "sensacao": round(current.get("apparent_temperature", 0), 1),
                "umidade": round(current.get("relative_humidity_2m", 0), 1),
                "vento": round(current.get("wind_speed_10m", 0), 1),
                "descricao": descricao_weather_code(current.get("weather_code")),
            },
            "dias": dias,
        }
    except requests.Timeout as erro:
        logger.warning("Timeout ao consultar Open-Meteo: %s", erro_externo_seguro(erro))
        return None
    except requests.ConnectionError as erro:
        logger.warning("Falha de conexao/DNS com Open-Meteo: %s", erro_externo_seguro(erro))
        return None
    except requests.HTTPError as erro:
        status = erro.response.status_code if erro.response is not None else "desconhecido"
        logger.warning("Open-Meteo respondeu HTTP %s", status)
        return None
    except (ValueError, KeyError, IndexError, TypeError) as erro:
        logger.warning("Payload inesperado do Open-Meteo: %s", erro_externo_seguro(erro))
        return None
    except requests.RequestException as erro:
        logger.warning("Falha HTTP ao consultar Open-Meteo: %s", erro_externo_seguro(erro))
        return None
