# Estação meteorológica EE São José

Aplicação Flask em produção para coletar dados públicos da Ambient Weather, preservar histórico em SQLite, mostrar condições e previsões e distribuir alertas pelo WhatsApp via Evolution API.

## Regras meteorológicas preservadas

| Nível | Chuva acumulada por evento | Aviso |
|---|---:|---|
| 1 | 30 mm | Atenção |
| 2 | 50 mm | Alerta |
| 3 | 75 mm | Alerta elevado |
| 4 | 100 mm | Alerta severo |
| 5 | 150 mm | Alerta extremo |

Se a configuração antiga mantiver `ALERTA_CHUVA_NIVEL_3=100` e o nível 4 também valer 100 mm (inclusive por padrão), o updater usa 75 mm no nível 3 quando o nível 2 está abaixo de 75 mm. Limites personalizados em ordem crescente são preservados. O log de inicialização mostra os cinco limites efetivos.

O updater soma os incrementos medidos pela estação e encerra o evento após uma hora sem chuva observada. Uma leitura inválida ou uma lacuna superior a dez minutos interrompe a confirmação da pausa. O estado persiste no SQLite entre reinícios e na virada do dia. Na primeira execução, a leitura válida inicial serve de referência para evitar alertas retroativos.

Se o contador subir após mais de dez minutos sem medição válida de chuva, o sistema separa os episódios e cancela alertas pendentes da chuva anterior. Se o aumento atingir o primeiro limite configurado (30 mm por padrão), o WhatsApp envia um informativo com o intervalo entre as leituras e o acumulado total do dia. Quando os volumes coincidem, a mensagem mostra a quantidade uma única vez. O intervalo não indica a duração da chuva. Uma hora ou mais sem coleta e sem aumento do contador também separa os episódios, sem gerar aviso de encerramento.

Na retomada após a meia-noite, o informativo cobre apenas o dia atual. Uma queda no contador ou a mínima diária de zero informada pela estação confirma a virada. Sem confirmação, o sistema desconta o último valor de ontem para evitar contar a mesma chuva duas vezes.

A coleta descarta leituras sem horário válido, com mais de dez minutos de atraso ou mais de um minuto no futuro. O processamento ignora leituras repetidas ou fora de ordem. Após mais de dez minutos sem coleta, calor, frio e umidade exigem novas leituras consecutivas para confirmar o nível 1. O tempo na fila do WhatsApp não altera essas regras.

Somente o volume da chuva em andamento dispara alertas. Cada nível gera no máximo um aviso por evento. Se uma leitura ultrapassar vários limites, vale o mais alto. Os avisos mais graves substituem os pendentes da mesma chuva. Três chuvas separadas de 40 mm geram três avisos de nível 1, mesmo que o total do dia chegue a 120 mm.

Os boletins de chuva no WhatsApp mostram a localização, o volume em milímetros, o início e a duração. O boletim de encerramento também mostra o horário de término. O primeiro aviso de outra chuva no mesmo dia destaca “NOVA CHUVA”. O total diário aparece apenas como informação adicional a partir da segunda chuva ou quando o evento atravessa a meia-noite.

Após uma hora confirmada sem novos incrementos, o sistema cancela avisos pendentes do evento encerrado. O boletim “CHUVA ENCERRADA” é enviado uma única vez por evento aos inscritos ainda ativos cujo número teve pelo menos um aviso da mesma chuva marcado como enviado até a confirmação. O término corresponde à última precipitação registrada. A duração exclui a hora de espera. Chuvas abaixo do primeiro limite não geram mensagem de encerramento. Se voltar a chover, o primeiro aumento do contador cancela os encerramentos ainda pendentes, mesmo que a nova chuva não alcance 30 mm.

Os alertas de calor, frio e umidade descrevem o registro no passado e mostram o horário local da leitura que disparou o aviso. A normalização das condições durante o envio preserva as mensagens pendentes. Os destinatários ainda inscritos recebem o mesmo texto, sem nome ou data. Temperatura e sensação térmica aparecem apenas quando as respectivas medições são válidas.

Para vento, calor, frio e umidade, um nível superior substitui os avisos inferiores ainda na fila do mesmo episódio, por destinatário. Quem já recebeu um aviso continua elegível para o nível superior. Para iniciar outro episódio de frio, a temperatura e a sensação térmica precisam atingir juntas o limite de recuperação na mesma leitura válida (15 °C por padrão). A piora do frio continua gerando alertas superiores sem aguardar essa recuperação.

A indicação visual de possível tempestade usa `chuva_rate` atual e rajada atual ou recente na mesma janela temporal. Os padrões são 10 mm/h, 60 km/h e 10 minutos.

## Imagens para Status e Stories

Na página inicial, **Gerar story** abre a prévia. No computador e no celular, use o botão flutuante com ícone de imagem no canto inferior direito. Todos os modelos geram imagens verticais em PNG de **1080 × 1920 pixels (9:16)** com a logo oficial da escola. **Tempo Agora** mostra temperatura, sensação térmica, umidade, vento e chuva do dia.

**Temperatura** mostra a leitura atual, a sensação térmica e as temperaturas mínima e máxima do dia da leitura. O título é **ALERTA DE CALOR** ou **ALERTA DE FRIO** quando o estado de alertas do dia confirma o respectivo aviso e a leitura é recente. Sem confirmação, com estados conflitantes ou com leitura antiga, o título é **BOLETIM DE TEMPERATURA**. Gerar a imagem não altera os limites nem envia avisos.

**Chuva** mostra o **Total de hoje**, somando todas as chuvas desde a meia-noite local. Após a virada do dia, o post aguarda a primeira leitura de hoje. **Vento** mostra a rajada máxima do dia da leitura. O horário indica até quando a estação coletou os dados. A rajada máxima pode ter ocorrido antes desse horário.

**Mês** mostra o acumulado mensal de chuva, as temperaturas máxima e mínima e a maior rajada. Um traço indica um recorde indisponível.

**Hoje + mês** mostra lado a lado a chuva de hoje e o acumulado mensal, que já inclui hoje. A data e o horário são os da última leitura local. O modelo aguarda a primeira leitura do dia, mesmo quando já há dados do mês.

Os modelos **Chuva** e **Vento** exibem **ALERTA** quando a estação registra um nível ativo para a chuva em andamento ou um aviso de vento no dia. Sem aviso, com dados de outro dia ou com leitura mais antiga que `HEALTH_MAX_READING_AGE_SECONDS`, exibem **BOLETIM**. Gerar ou baixar o PNG não dispara avisos. A opção **Compartilhar** aparece quando o navegador aceita compartilhar arquivos.

## Arquitetura

```text
Ambient Weather --------> updater ------------------┐
REDEMET Jaraguari ------> radar_updater ------------┼--> SQLite
PIN-MS (6 estações) --> regional_stations_updater --┘      │
                                                           v
                                                  nowcasting_updater
                                                           │
                                                           v
                                                       snapshots
                                                           │
                                                           v
                                           Flask /admin/monitoramento

Open-Meteo ---------------------------------------> /previsao
updater + fila -----------------------------------> alertas atuais
```

O radar é uma fonte independente, complementar e experimental. O navegador nunca consulta a REDEMET: o worker baixa e analisa os PNGs, persiste o estado e a aplicação lê somente SQLite/arquivos locais. Sua visualização exige a sessão administrativa; visitantes não recebem o painel, a API nem as imagens. Alertas de chuva com passagem projetada sobre São José são avaliados pelo nowcasting e entregues pelo worker de WhatsApp. O coletor não faz envio próprio. `RADAR_ALERTS_ENABLED=false` é o default; quando habilitado, serve de fallback para ativar o motor e o envio público, respeitando as opções explícitas `NOWCASTING_*` e o controle administrativo.

A rede PIN-MS e o nowcasting também são experimentais e visíveis somente no painel administrativo. Dourados A721, Caarapó S706, Juti A749, Naviraí S735, Ivinhema A709 e Culturama S708 complementam a observação local e não são sensores da escola. A rede regional não envia alertas por conta própria; o nowcasting pode enfileirar avisos de chegada provável de chuva pelo radar. Os workers continuam executando em background sem depender de sessão ou navegador autenticado.

O acesso a `/previsao` nunca coleta uma nova leitura oficial nem grava em `leituras_brutas`; a página usa a última leitura persistida pelo updater. Os processos principais são:

- `app.py`: Flask, páginas, APIs, administração e webhooks;
- `workers/updater.py`: coleta, deduplicação, histórico, acumulados e motor de alertas;
- `workers/whatsapp_sender.py`: claim transacional e envio at-least-once da fila;
- `workers/health_check.py`: diagnóstico interno e notificação operacional;
- `workers/maintenance.py`: auditoria, índices e retenção manual;
- `workers/radar_updater.py`: coleta REDEMET, análise de ecos e tracking;
- `workers/regional_stations_updater.py`: coleta atual/horária e tendências PIN-MS;
- `workers/nowcasting_updater.py`: funde somente dados persistidos e grava snapshots;
- `workers/backup_db.py`: backup consistente via API do SQLite.

O estado de alertas mantém a precedência `SQLite -> alert_state.json legado -> default`.

### Topologia pública confiável

```text
Internet
  ↓
Cloudflare
  ↓
cloudflared
  ↓
Nginx
  ↓
Gunicorn
  ↓
Flask
```

Nessa topologia, o Gunicorn permanece em endereço local e não recebe conexões diretas da internet. Use `TRUST_PROXY=true` somente quando esse caminho estiver garantido e o proxy confiável sobrescrever os cabeçalhos `X-Forwarded-*`; caso contrário, mantenha `false` para impedir que o cliente forje esquema, host ou IP.

## Instalação

Requer Python 3.11 ou 3.12 em produção. Python 3.13 também é exercitado localmente, mas confirme a versão do servidor antes de mudá-la.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r estacao/requirements.txt
```

No PowerShell, ative com `./.venv/Scripts/Activate.ps1`.

## Configuração

Use variáveis do processo ou `.env` não versionado. Nenhum segredo real deve entrar no Git.

### Web, sessão e proxy

| Variável | Default | Obrigatória? | Finalidade |
|---|---:|---|---|
| `APP_ENV` | `development` | não | em `production`, habilita validação rígida |
| `SECRET_KEY` | chave somente de desenvolvimento | sim em produção | sessões e fallback de tokens |
| `ADMIN_PASSWORD_HASH` | vazio | uma senha em produção | hash bcrypt preferido |
| `ADMIN_PASSWORD` | vazio | uma senha em produção | fallback de senha administrativa |
| `WEBHOOK_SECRET` | vazio | sim em produção | HMAC SHA-256 dos webhooks |
| `PUBLIC_BASE_URL` | fallback HTTP apenas em desenvolvimento | sim em produção | origem pública absoluta dos links enviados |
| `SESSION_COOKIE_SECURE` | `false` | não | defina `true` somente com HTTPS |
| `SESSION_TIMEOUT_MINUTES` | `30` | não | expiração administrativa |
| `TRUST_PROXY` | `false` | não | confia em um salto de proxy reverso |
| `HSTS_ENABLED` | `false` | não | HSTS; habilite apenas após HTTPS validado |
| `LOG_LEVEL` | `INFO` | não | nível de logging |

Em produção, configure explicitamente `PUBLIC_BASE_URL=https://SEU_DOMINIO` depois de validar o certificado e todo o caminho HTTPS. A aplicação recusa iniciar sem essa variável. Configure também `SESSION_COOKIE_SECURE=true`; enquanto ela permanecer `false`, o startup registra um aviso, sem impedir uma transição operacional controlada.

Ative `TRUST_PROXY=true` somente quando a aplicação aceitar tráfego exclusivamente da cadeia confiável acima, que deve sobrescrever os cabeçalhos encaminhados. Não exponha o Gunicorn diretamente à internet nessa configuração.

### Banco e health

| Variável | Default | Obrigatória? | Finalidade |
|---|---:|---|---|
| `ESTACAO_DB` | `estacao/estacao.db` | não | caminho compartilhado do SQLite |
| `HEALTH_MAX_READING_AGE_SECONDS` | `300` | não | idade crítica da última leitura no `/health` |
| `ADMIN_UPDATER_ATRASO_MINUTOS` | `5` | não | painel administrativo |

### Rate limiter

| Variável | Default | Obrigatória? | Finalidade |
|---|---:|---|---|
| `RATELIMIT_ENABLED` | `true` | não | liga o limiter |
| `RATELIMIT_STORAGE_URI` | `memory://` | não | backend; use Redis se precisar de limite global |
| `RATELIMIT_KEY_PREFIX` | `estacao` | não | namespace das chaves |
| `PUBLIC_CADASTRO_RATE_LIMIT` | `60 per hour` | não | cadastro público |
| `SIGNUP_RESEND_RATE_LIMIT` | `5 per hour` | não | reenvios de confirmação pendente por IP |

`memory://` é adequado ao desenvolvimento. Em múltiplos workers, cada processo tem seu próprio contador; produção em escala deve apontar para Redis já administrado, sem tornar Redis requisito do projeto.

### Meteorologia

| Variável | Default |
|---|---:|
| `AMBIENT_PUBLIC_SLUG` | fallback público compatível |
| `FORECAST_CITY` | `Vicentina` |
| `FORECAST_STATE` | `Mato Grosso do Sul` |
| `FORECAST_COUNTRY` | `Brasil` |
| `FORECAST_LABEL` | `Distrito de São José, Vicentina/MS` |
| `FORECAST_LAT` / `FORECAST_LON` | vazio |
| `TEMPESTADE_CHUVA_RATE_MIN` | `10` mm/h |
| `TEMPESTADE_RAJADA_MIN` | `60` km/h |
| `TEMPESTADE_JANELA_MINUTOS` | `10` |
| `ALERTA_CHUVA_NIVEL_1` | `30` mm |
| `ALERTA_CHUVA_NIVEL_2` | `50` mm |
| `ALERTA_CHUVA_NIVEL_3` | `75` mm |
| `ALERTA_CHUVA_NIVEL_4` | `100` mm |
| `ALERTA_CHUVA_NIVEL_5` | `150` mm |

Também permanecem os limites `ALERTA_CALOR_*`, `ALERTA_FRIO_*`, `ALERTA_VENTO_*`, `ALERTA_UMIDADE_*` e `ALERTA_CONFIRMACOES_NIVEL_1` já usados pelo updater.

Calor, frio e umidade exigem duas leituras válidas consecutivas por limite, inclusive ao subir de nível. O nível 1 mantém o padrão de duas leituras configurável em `ALERTA_CONFIRMACOES_NIVEL_1`. Os níveis superiores sempre exigem duas. O sistema ignora registros repetidos ou fora de ordem. Uma leitura abaixo da gravidade exigida ou inválida para aquele limite interrompe sua contagem. Lacunas superiores a dez minutos reiniciam as contagens.

O aviso usa o valor e o horário da leitura que confirma o nível. Enquanto um pico mais grave aguarda confirmação, o sistema evita divulgá-lo em um aviso inferior. Por exemplo, com 36 °C, 43 °C e 36 °C, o aviso de calor informa 36 °C na terceira leitura. O pico isolado não dispara calor extremo.

Os três níveis de vento aguardam 1 minuto de observação por padrão (`ALERTA_VENTO_JANELA_MINUTOS=1`). Se a rajada atingir um nível superior durante a espera, o sistema reinicia a contagem para esse nível e descarta o aviso inferior em observação. Uma rajada maior no mesmo nível atualiza o pico sem reiniciar a contagem. A primeira leitura válida após o prazo permite enfileirar o aviso da maior rajada observada, mesmo se o vento já diminuiu.

À meia-noite, a estação preserva a observação de vento em andamento, a última leitura e as confirmações de calor, frio e umidade. A data do pico identifica o aviso de vento, sem transferir a rajada para a máxima diária seguinte. O limite de dez minutos entre confirmações de temperatura e umidade continua valendo na virada do dia.

Os avisos de vento usam o horário local da ocorrência. A rajada da leitura atual e as máximas registradas entre duas leituras consecutivas da estação (até 60 segundos entre registros) geram alertas normais. Uma máxima anterior à retomada da coleta gera um informativo com a classificação do vento. A espera na fila do WhatsApp não muda a mensagem.

O horário da máxima vem de `lastData.hl.maxdailygust.ht` quando o valor `h` corresponde a `maxdailygust`, no mesmo dia local e até a hora da leitura. Sem horário confiável, o informativo omite a hora. A recuperação depende da máxima diária disponível na Ambient Weather e não reconstrói dias anteriores. A janela do nível 1 continua em três minutos por padrão. Os níveis 2 e 3 entram na fila imediatamente. Cada nível comunicado, inclusive por informativo, impede a repetição desse nível e dos inferiores no mesmo dia.

### Radar REDEMET Jaraguari

| Variável | Default | Finalidade |
|---|---:|---|
| `REDEMET_API_KEY` | vazio | chave oficial, exigida somente pelo worker |
| `RADAR_ENABLED` | `false` | ativa a coleta independente |
| `RADAR_AREA` | `jr` | código do radar de Jaraguari/MS |
| `RADAR_PRODUCT` | `maxcappi` | produto inicial |
| `RADAR_ANIMA` | `15` | quantidade solicitada à API |
| `RADAR_TARGET_LAT` | `-22.4925326` | latitude da EE São José |
| `RADAR_TARGET_LON` | `-54.4610352` | longitude da EE São José |
| `RADAR_POLL_SECONDS` | `60` | cadência entre inícios de coleta; processamento conta no intervalo, com pausa mínima de 30 s se houver falha ou atraso |
| `RADAR_REQUEST_TIMEOUT_SECONDS` | `30` | timeout HTTP |
| `RADAR_MIN_CLUSTER_PIXELS` | `100` | filtro de componentes pequenos |
| `RADAR_MORPH_CLOSE_ITERATIONS` | `2` | fechamento morfológico 3x3 |
| `RADAR_DILATE_ITERATIONS` | `1` | dilatação 3x3 |
| `RADAR_CLUTTER_RADIUS_KM` | `50` | apenas marca possível eco fixo |
| `RADAR_TRACK_MIN_FRAMES` | `3` | mínimo para movimento/ETA |
| `RADAR_TRACK_MIN_DURATION_MINUTES` | `10` | duração mínima observada para tracking |
| `RADAR_TRACK_MAX_SPEED_KMH` | `150` | limite de associação plausível |
| `RADAR_TRACK_MAX_SIZE_RATIO` | `4` | gating de crescimento/redução entre frames |
| `RADAR_TRACK_MAX_DIRECTION_CHANGE_DEG` | `90` | mudança máxima de trajetória associável |
| `RADAR_TRACK_PREDICTION_WEIGHT` | `0.65` | peso da posição prevista no custo geométrico |
| `RADAR_TRACK_TIMEOUT_MINUTES` | `180` | tempo para manter track sem nova associação |
| `RADAR_INTERCEPT_RADIUS_KM` | `25` | raio de interceptação do tracking e análise geral |
| `RADAR_STALE_MINUTES` | `45` | idade para aviso visual |
| `RADAR_MAX_FUTURE_MINUTES` | `30` | tolerância antes de marcar timestamp futuro como `suspect` |
| `RADAR_DATA_DIR` | `estacao/data/radar` | originais e imagens anotadas |
| `RADAR_ALERTS_ENABLED` | `false` | fallback para `NOWCASTING_ENABLED` e `NOWCASTING_ALERTS_ENABLED`; exige os workers de nowcasting e WhatsApp |

Exemplo de `.env` não versionado:

```dotenv
REDEMET_API_KEY=coloque-a-chave-somente-no-servidor
RADAR_ENABLED=true
RADAR_AREA=jr
RADAR_PRODUCT=maxcappi
RADAR_ANIMA=15
RADAR_TARGET_LAT=-22.4925326
RADAR_TARGET_LON=-54.4610352
RADAR_ALERTS_ENABLED=false
```

A chave não aparece em HTML/JSON/logs e não é necessária para iniciar o Flask. Não a coloque no código, README, unit files versionados ou comandos registrados no histórico do shell; prefira arquivo de ambiente com permissão restrita ou o mecanismo de secrets do serviço.

### Rede regional PIN-MS

| Variável | Default | Finalidade |
|---|---:|---|
| `REGIONAL_STATIONS_ENABLED` | `false` | ativa o worker regional separado |
| `REGIONAL_STATIONS_POLL_SECONDS` | `300` | frequência de consulta |
| `REGIONAL_STATIONS_TIMEOUT_SECONDS` | `30` | timeout HTTP |
| `REGIONAL_STATIONS_BOOTSTRAP_HOURS` | `24` | janela inicial/recorrente limitada |
| `REGIONAL_LAYER2_MAX_AGE_HOURS` | `12` | idade máxima para a camada 2 servir de bootstrap |
| `REGIONAL_LAYER2_POLL_SECONDS` | `3600` | frequência independente e persistente de consulta da camada 2 |
| `REGIONAL_STATION_STALE_MINUTES` | `120` | início do status `ATRASADA` |
| `REGIONAL_STATION_VERY_STALE_MINUTES` | `240` | início de `MUITO_ATRASADA` |
| `REGIONAL_STATION_STAGNANT_MINUTES` | `180` | mesmo fingerprint antes de `DADOS_ESTAGNADOS` (mínimo 60 min) |
| `REGIONAL_STATIONS_ALERTS_ENABLED` | `false` | reservado; não envia alertas nesta versão |
| `REGIONAL_TARGET_LAT` | `-22.4925326` | latitude da EE São José |
| `REGIONAL_TARGET_LON` | `-54.4610352` | longitude da EE São José |

A fonte fixa é o serviço público `Estacoes_CEMADEN_INMET` do PIN-MS. A camada 0 fornece o estado operacional mais recente e forma um histórico próprio por hora. A camada 2 continua persistida para auditoria e bootstrap, mas é consultada em frequência independente, por padrão a cada hora, e só participa de tendências quando possui timestamps confiáveis dentro de `REGIONAL_LAYER2_MAX_AGE_HOURS`. O último poll fica no estado persistido por estação, de modo que reiniciar o worker não antecipa uma nova consulta; a fonte volta a ser usada automaticamente se passar a oferecer dados recentes. Em setembro de 2026 foram observados registros reais da camada 2 ainda em março de 2026; eles permanecem `STALE`, não utilizáveis, e não são corrigidos, reinterpretados nem apagados. A allowlist dos seis códigos impede usar entrada HTTP para construir endpoints ou cláusulas ArcGIS arbitrárias.

A metadata do ArcGIS informa os tipos dos campos, mas não registra unidades nos aliases. O esquema corresponde aos dados automáticos do INMET, cuja documentação oficial define temperatura em °C, umidade em %, pressão no nível da estação em hPa, vento e rajada em m/s, direção em graus, precipitação em mm e radiação global em kJ/m². Por isso vento/rajada são preservados em valor bruto e m/s, com uma coluna derivada em km/h (`m/s × 3,6`). Nenhuma correção de pressão ao nível do mar é feita.

`DT_MEDICAO` e `HR_MEDICAO` são sempre preservados como raw. Na camada 0, `DT_MEDICAO` sem `HR_MEDICAO` representa somente a data operacional, mesmo quando o epoch equivale a 04:00 UTC/00:00 local; portanto recebe `date_only` e nunca vira uma hora oficial inventada. Para o histórico recente, `coletado_em` é copiado para `sample_time` com o tipo explícito `collection_time_proxy`: sabemos quando o servidor recebeu os valores, não o minuto oficial da medição. O fingerprint completo da leitura atual mantém `first_seen` e `last_seen` mesmo quando a observação é deduplicada. Após 180 minutos exatamente iguais, `DADOS_ESTAGNADOS` indica apenas que os valores recebidos podem estar congelados; não afirma que a estação está quebrada. Uma mudança em qualquer valor relevante reinicia o contador. A disponibilidade HTTP continua separada dessa heurística. Na camada 2, datas com hora inequívoca produzem timestamps timezone-aware e uma data ArcGIS à meia-noite combinada com a hora recebe `reconciled`. Hora própria conflitante, futuro incompatível e formatos dia/mês ambíguos ficam `suspect`.

### Nowcasting observacional

| Variável | Default | Finalidade |
|---|---:|---|
| `NOWCASTING_ENABLED` | `false` | ativa o worker de fusão persistida |
| `NOWCASTING_POLL_SECONDS` | `300` | intervalo entre análises |
| `NOWCASTING_ALERTS_ENABLED` | `false` | habilita enfileiramento público preventivo para usuários com opt-in ativo |
| `NOWCASTING_ALERT_COOLDOWN_MINUTES` | `180` | intervalo entre novos episódios; escalonamento no mesmo episódio é imediato |
| `NOWCASTING_ALERT_REARM_MINUTES` | `60` | ausência confirmada contínua necessária para encerrar o episódio |
| `NOWCASTING_TEST_ALERTS_ENABLED` | `false` | envia preventivos elegíveis somente ao administrador |
| `NOWCASTING_TEST_ALERT_COOLDOWN_MINUTES` | `60` | proteção global mínima entre testes enviados |
| `NOWCASTING_TEST_ALERT_REARM_MINUTES` | `30` | tempo contínuo fora do vermelho para encerrar um episódio |
| `NOWCASTING_ALERT_MIN_STRONG_REFLECTIVITY_PERCENT` | `10` | percentual mínimo da frente com refletividade alta + muito alta |
| `NOWCASTING_ALERT_MIN_VERY_HIGH_REFLECTIVITY_PERCENT` | `2` | percentual mínimo da frente com refletividade muito alta |
| `NOWCASTING_UPSTREAM_CORRIDOR_KM` | `50` | largura lateral do corredor a montante |
| `NOWCASTING_RADAR_MAX_AGE_MINUTES` | `15` | idade máxima real da imagem para análise operacional e envio |
| `NOWCASTING_ALERT_DELIVERY_MAX_AGE_MINUTES` | `15` | validade da mensagem na fila a partir do horário da imagem |
| `NOWCASTING_PUBLIC_IMPACT_RADIUS_KM` | `5` | raio ao redor do alvo que os pixels reais projetados devem atingir (1–15 km) |
| `NOWCASTING_PUBLIC_PROJECTION_MINUTES` | `120` | horizonte máximo de chegada projetada (15–120 minutos) |
| `NOWCASTING_PUBLIC_TRAJECTORY_MIN_FRAMES` | `4` | quantidade mínima de imagens distintas para autorizar previsão (4–6) |
| `NOWCASTING_PUBLIC_TRAJECTORY_MAX_GAP_MINUTES` | `15` | intervalo máximo entre observações e confirmações consecutivas |
| `NOWCASTING_REGIONAL_MAX_AGE_MINUTES` | `180` | idade máxima de estação confirmadora |
| `NOWCASTING_REGIONAL_CONFIRM_MIN_SIGNALS` | `2` | sinais independentes mínimos para confirmação |
| `NOWCASTING_REGIONAL_CONFIRM_MIN_STATIONS` | `1` | estações a montante mínimas com sinais |
| `NOWCASTING_ALGORITHM_VERSION` | `1.8` | versão persistida junto ao snapshot |

Nowcasting aqui não é previsão numérica. É fusão observacional de curtíssimo prazo:
o radar acompanha ecos, as estações regionais confirmam alterações em superfície e
a estação local confirma a chegada à escola. O serviço não acessa REDEMET, PIN-MS,
Ambient Weather nem Open-Meteo; lê somente o SQLite preenchido pelos workers
independentes.

O nowcasting salva uma nova avaliação a cada janela de `NOWCASTING_POLL_SECONDS`,
mesmo quando as leituras das fontes se repetem. Execuções com as mesmas entradas
na mesma janela reutilizam a linha e renovam a análise sem regredir o horário;
avaliações de janelas anteriores são preservadas.
Uma análise recém-gerada não torna um radar antigo utilizável: a idade das fontes
continua sendo conferida em cada ciclo. O painel só informa monitoramento atualizado
quando a análise passa na verificação de atualidade.

Estações com `DADOS_ESTAGNADOS` não fornecem confirmação regional, mesmo quando existe tendência histórica anterior. O envio público depende de trajetória consistente, impacto da área de chuva projetado sobre São José e confirmação em imagens distintas; proximidade isolada não autoriza mensagens.

### WhatsApp e double opt-in

| Variável | Default | Obrigatória? | Finalidade |
|---|---:|---|---|
| `EVOLUTION_URL` | vazio | somente para envio | API Evolution |
| `EVOLUTION_API_KEY` | vazio | somente para envio | autenticação |
| `EVOLUTION_INSTANCE` | vazio | somente para envio | instância |
| `SIGNUP_CONFIRM_SECRET` | `SECRET_KEY` | não | segredo separado de confirmação |
| `SIGNUP_CONFIRM_TOKEN_MAX_AGE_HOURS` | `24` | não | validade do opt-in |
| `UNSUBSCRIBE_SECRET` | `SECRET_KEY` | não | segredo separado de cancelamento |
| `UNSUBSCRIBE_TOKEN_MAX_AGE_DAYS` | `90` | não | validade do cancelamento |
| `WHATSAPP_WORKERS` | `3` | não | consumidores concorrentes |
| `INTERVALO_ENVIO_VENTO` | `10` | não | segundos de espera após um lote exclusivo de vento |
| `INTERVALO_ENVIO_USUARIOS` | `20` | não | segundos de espera após os demais lotes, inclusive mistos |
| `WHATSAPP_MAX_TENTATIVAS` | `4` | não | máximo de tentativas |

Novos cadastros com WhatsApp entram como `pendente` e `receber_whatsapp=0`. O link `/c/<token>` usa 128 bits aleatórios. O banco guarda apenas o hash do token. Cada reenvio invalida o link anterior. Links assinados antigos continuam aceitos até expirarem ou serem substituídos. O cancelamento mantém a confirmação em duas etapas.

O processo contínuo `workers/whatsapp_sender.py` verifica pendências a cada 30 segundos, com até um lembrete por ciclo. Configure o mesmo `PUBLIC_BASE_URL` e `ESTACAO_DB` na aplicação e no worker. Os modos `--once` e `--limite` processam apenas a fila de alertas.

- Após 24 e 48 horas, o worker envia um lembrete se o link anterior expirou. A janela vai das 8h até antes das 18h no horário de Mato Grosso do Sul. Após uma interrupção, só a etapa atual pode ser enviada.
- O reenvio manual respeita o intervalo de cinco minutos e substitui o lembrete da etapa atual. Reservas persistem antes do envio. Uma falha ou reinício não dispara nova tentativa automática da mesma etapa.
- Após 72 horas do cadastro original, nenhum link permite ativação. O próximo ciclo exclui pendências sem confirmação, mesmo com a Evolution desconectada. A limpeza remove eventos associados ao cadastro e registra `cadastro_expirado` sem dados pessoais. O mesmo número pode se cadastrar novamente.
- Para atualizar, faça backup, execute `python init_db.py` em `estacao/` e reinicie a aplicação e o worker. A primeira execução também remove pendências antigas com pelo menos 72 horas. Para pendências sem data de criação, o prazo começa na migração.

Cada processo valida apenas a configuração que utiliza; importar a aplicação não exige Evolution configurada. Telefones e nomes são mascarados nos logs e detalhes de erro externos são limitados/sanitizados.

### Recuperação da fila de alertas

O serviço escolhe a pausa pelo tipo dos envios tentados no lote, inclusive em caso de falha. Avisos de rajadas recuperadas também são do tipo vento. Se houver outro tipo ou um envio sem identificação, vale o intervalo geral. No modo sequencial, a regra se aplica a cada envio. A opção explícita `--intervalo` substitui os dois intervalos. Ao atualizar o servidor, confira se o serviço não força um intervalo único e se o ambiente não mantém `INTERVALO_ENVIO_USUARIOS=10`.

Nos avisos de vento, calor, frio e umidade, o sistema grava cada falha de inclusão em `alertas_inclusoes` junto com o evento. A recuperação usa o destinatário, o telefone, o texto e a prioridade originais. Cada reserva de envio tenta recuperar até 50 inclusões vencidas. Se a falha persistir, a próxima tentativa ocorre após 1, 5, 15 e depois 30 minutos, repetindo o último intervalo. O histórico preserva a falha inicial. A etapa de envio ainda verifica o consentimento e se outro aviso substituiu aquele alerta. Chuva e radar preservam suas transações atômicas.

Falhas temporárias e respostas da Evolution que excedem o prazo de leitura voltam automaticamente ao fim da fila da mesma prioridade. Por padrão, são quatro tentativas no total, com esperas mínimas de 1, 5 e 15 minutos. Erros permanentes não geram nova tentativa. Se o provedor aceitou a mensagem antes da perda da resposta, o destinatário pode receber uma cópia.

Uma reserva interrompida antes do envio volta à fila após o prazo de `WHATSAPP_ENVIANDO_EXPIRADO_MINUTOS` (10 minutos por padrão). Se a transmissão já começou e o processo caiu, o serviço registra a tentativa como incerta após esse prazo e aplica as mesmas esperas. Envios sem confirmação no limite de tentativas, registros legados sem contador e casos já marcados como `incerto` ficam para conferência manual.

Em **Admin > Envios de alertas**, abra **Envios para conferir** e verifique a conversa no WhatsApp. Use **Confirmar envio** se a mensagem já aparece ou **Recolocar na fila** se ela faltou. O painel mostra até 20 casos por vez e registra cada decisão. Sem confirmação do provedor, o servidor sozinho não consegue provar se houve entrega. Outros erros de conexão e falhas HTTP temporárias continuam sujeitos a novas tentativas e podem causar duplicidade caso a mensagem tenha sido aceita.

## Banco e migrations

O SQLite usa WAL, `synchronous=FULL`, `busy_timeout` e foreign keys. O schema atual é a versão `12`, registrada na pequena tabela `schema_version`.

Execute a migration leve explicitamente antes de reiniciar os serviços:

```bash
cd estacao
python init_db.py
```

A versão 12 cria a tabela de recuperação de inclusões e seu índice. Preserve o banco e pare os processos da versão anterior antes de trocar o worker de envio. Para reverter, mantenha as tabelas e confira os registros em envio antes de iniciar o código antigo. Ele não conhece as reservas e conferências da versão 12 e pode repetir transmissões interrompidas.

As migrations automáticas são aditivas e idempotentes:

- criação de `schema_version`;
- adição de `usuarios.status_cadastro TEXT DEFAULT 'ativo'`;
- adição de `usuarios.confirmado_em TEXT`;
- criação de tabelas ausentes já suportadas pelo projeto.
- criação de `radar_frames`, `radar_clusters`, `radar_tracks` e `radar_track_points`, com chaves estrangeiras, índices pequenos e `UNIQUE(path_remoto)`.
- criação de `regional_stations`, `regional_station_observations`, `regional_station_samples` e `regional_station_state`, com catálogo idempotente, índices e `UNIQUE(fingerprint)`.
- adição dos estados separados da fonte atual e do histórico externo; criação dos buckets horários locais por proxy de coleta, sem payload JSON duplicado;
- adição do fingerprint atual com primeira/última observação contínua e do último poll da camada 2 ao estado regional;
- adição das colunas UTC/local, timestamp raw, coleta UTC/local, classes relativas de refletividade e diagnóstico de clutter às estruturas de radar;
- criação de `nowcasting_snapshots`, com `UNIQUE(input_fingerprint)` e versão do algoritmo.

Novos frames de radar são armazenados em `data_frame_utc` com offset `+00:00` e
em `data_frame_local` com `America/Campo_Grande`. A [página oficial da API REDEMET](https://ajuda.decea.mil.br/base-de-conhecimento/api-redemet-produtos-radar/)
documenta o formato de `data`, mas não explicita o fuso desse campo. O coletor
interpreta-o operacionalmente como UTC e marca novos frames `utc_assumed`, nunca
`utc_confirmed`, até existir confirmação documental inequívoca. O texto original é
preservado em `data_frame_raw`; futuros além de `RADAR_MAX_FUTURE_MINUTES` são
persistidos como `suspect`, mas não entram em tracking nem ETA.
Linhas antigas não recebem backfill: permanecem com `data_frame_utc` nulo e
`timestamp_status=legacy_unverified`; para cálculos, o valor legado é assumido UTC e
continua preservado byte a byte na coluna original.

Não há `DROP`, reconstrução, exclusão, `VACUUM` ou backfill massivo. O default `ativo` preserva o comportamento de linhas antigas sem executar `UPDATE` sobre a tabela. Um rollback de código pode ignorar as colunas e a tabela adicionais.

### Deduplicação

Para timestamps não nulos, novas leituras consultam pontualmente a chave lógica `(origem, station_timestamp_ms)` dentro de `BEGIN IMMEDIATE`. Se já existir, o ID é reutilizado e o updater não cria histórico/processamento duplicado. Duplicidades históricas não são apagadas nem modificadas.

Antes de habilitar a deduplicação em escala, audite as duplicidades em uma janela controlada. A auditoria é manual e pode ser pesada:

```bash
python -m estacao.workers.maintenance --audit-duplicates
```

O mesmo comando no formato legado, executado a partir do diretório `estacao`, é:

```bash
cd estacao
python workers/maintenance.py --audit-duplicates
```

### Índices

Bancos novos recebem índices durante a criação, quando as tabelas estão vazias. Em banco existente, índices de tabelas potencialmente grandes não são criados no startup. Para criar/verificar o índice composto de deduplicação e índices operacionais, agende uma janela separada:

```bash
python -m estacao.workers.maintenance --create-indexes
```

Esse comando pode manter lock de escrita enquanto o SQLite constrói cada índice. Não o inclua no deploy normal.

Formato legado, a partir do diretório `estacao`:

```bash
cd estacao
python workers/maintenance.py --create-indexes
```

Em banco de produção existente, primeiro execute a auditoria e revise o resultado; só depois crie os índices em uma janela controlada. Nenhum desses comandos é executado automaticamente pelo startup ou pelo deploy.

## Backup consistente

Com WAL ativo, não copie apenas o arquivo `.db` durante escrita. Antes do deploy, use um destino novo em diretório já existente:

```bash
python -m estacao.workers.backup_db /var/backups/estacao/estacao-2026-08-21.db
```

O comando usa `sqlite3.Connection.backup()` em lotes de 1024 páginas sem pausas artificiais, valida `quick_check`, cria o arquivo com permissão restrita e falha sem sobrescrever um backup existente. Ele não roda automaticamente. O script oficial de backup local e Google Drive, os caminhos e os comandos de instalação estão em [deploy/README.md](deploy/README.md).

## Integrity check, contagens e manutenção

```bash
python -m estacao.workers.maintenance --integrity-check
python -m estacao.workers.maintenance --counts
```

O resultado saudável do primeiro é `ok`. Contagens e auditorias existem apenas no CLI, nunca em requests recorrentes.

### Retenção opt-in

A retenção é desativada por padrão. Primeiro simule:

```bash
python -m estacao.workers.maintenance --dry-run
```

Variáveis:

| Variável | Default |
|---|---:|
| `RETENCAO_AUTOMATICA` | `false` |
| `RETENCAO_LEITURAS_BRUTAS_DIAS` | `365` |
| `RETENCAO_LOGS_DIAS` | `90` |
| `RETENCAO_ALERTAS_ENVIOS_DIAS` | `365` |
| `RETENCAO_CADASTRO_EVENTOS_DIAS` | `730` |
| `RETENCAO_DELETE_BATCH_SIZE` | `1000` |

Uma exclusão requer simultaneamente a variável de opt-in e o comando explícito:

```bash
RETENCAO_AUTOMATICA=true python -m estacao.workers.maintenance --cleanup --batch-size 1000
```

Cada lote faz `COMMIT`; a operação pode ser interrompida e retomada. Não há `VACUUM` posterior. `historico_clima`, `historico_diario`, `usuarios`, fila pendente, estado e acumulados não fazem parte da limpeza configurada.

O radar tem retenção separada, também bloqueada por padrão. O dry-run não remove nada:

```bash
python -m estacao.workers.maintenance --radar-dry-run
```

| Variável | Default |
|---|---:|
| `RADAR_RETENCAO_AUTOMATICA` | `false` |
| `RADAR_RETENCAO_IMAGENS_DIAS` | `7` |
| `RADAR_RETENCAO_FRAMES_DIAS` | `30` |

Para executar deliberadamente:

```bash
RADAR_RETENCAO_AUTOMATICA=true python -m estacao.workers.maintenance --radar-cleanup --batch-size 1000
```

A limpeza aceita apenas caminhos `.png` registrados no banco que permaneçam dentro de `RADAR_DATA_DIR`; caminhos externos são ignorados. Primeiro os arquivos antigos são removidos e seus campos anulados; depois frames além da retenção são excluídos em lotes, com cascade apenas sobre dados derivados do radar.

A retenção regional também é separada e opt-in:

```bash
python -m estacao.workers.maintenance --regional-dry-run
REGIONAL_STATIONS_RETENTION_ENABLED=true python -m estacao.workers.maintenance --regional-cleanup --batch-size 1000
```

`REGIONAL_STATIONS_RETENTION_DAYS` tem default de 730 dias. A limpeza remove primeiro buckets expirados e depois somente observações antigas que não estejam referenciadas por buckets recentes; catálogo e estado das estações são preservados.

## Execução

O sender verifica a prontidão da Evolution antes de cada lote: a instância deve
informar `open` em `/instance/connectionState/{instanceName}`. Enquanto a API
estiver indisponível ou o WhatsApp conectando, o modo contínuo aguarda sem retirar
mensagens da fila nem consumir tentativas. `--once` e `--limite` retornam código 1
nessa condição para permitir nova execução após a recuperação. Falhas temporárias no POST e respostas que excedem o prazo de leitura seguem as regras de recuperação da fila.

Da raiz, os entrypoints por módulo são:

```bash
python -m estacao.workers.updater
python -m estacao.workers.whatsapp_sender
python -m estacao.workers.health_check --no-whatsapp --fail-on-issues
RADAR_ENABLED=true python -m estacao.workers.radar_updater --once
RADAR_ENABLED=true python -m estacao.workers.radar_updater
python -m estacao.workers.radar_updater --diagnose-palette
python -m estacao.workers.radar_updater --diagnose-time
REGIONAL_STATIONS_ENABLED=true python -m estacao.workers.regional_stations_updater --once
REGIONAL_STATIONS_ENABLED=true python -m estacao.workers.regional_stations_updater
REGIONAL_STATIONS_ENABLED=true python -m estacao.workers.regional_stations_updater --once --verbose-time
REGIONAL_STATIONS_ENABLED=true python -m estacao.workers.regional_stations_updater --once --verbose-history
NOWCASTING_ENABLED=true python -m estacao.workers.nowcasting_updater --once
NOWCASTING_ENABLED=true python -m estacao.workers.nowcasting_updater
```

Os comandos legados continuam compatíveis:

```bash
cd estacao
python app.py
python workers/updater.py
python workers/whatsapp_sender.py
python workers/radar_updater.py --once
python workers/regional_stations_updater.py --once
python workers/nowcasting_updater.py --once
```

No radar, `--once` consulta, deduplica, baixa somente frames novos ou anteriormente
falhos, analisa, persiste, imprime um resumo e termina. Nas estações regionais,
`--once` consulta as camadas atual e horária, normaliza, deduplica, persiste, imprime
o resumo e termina. Para atualização permanente, execute cada worker sem `--once`
como um serviço separado do updater Ambient Weather; os intervalos são controlados
por `RADAR_POLL_SECONDS`, `REGIONAL_STATIONS_POLL_SECONDS` e
`NOWCASTING_POLL_SECONDS`. Execute o nowcasting depois que os coletores já tiverem
gravado dados; ele nunca substitui ou reúne os outros workers em um único processo.
O updater Ambient Weather usa execução contínua. Os três workers acima aceitam `--once`.

Gunicorn continua usando:

```bash
cd estacao
gunicorn -w 2 -b 127.0.0.1:8080 app:app
```

## Rotas e saúde

As rotas públicas existentes da estação foram preservadas, incluindo páginas, APIs, cancelamento e `/deploy/python` e `/deploy/php`. As superfícies experimentais ficam sob autenticação administrativa:

- `GET /c/<token>` e `GET /signup/confirm`: confirmação do double opt-in;
- `GET /health`: status externo sem PII/segredos;
- `GET /admin/radar`: último estado persistido, imagem, clusters e tracking;
- `GET /admin/api/radar/status`: JSON do radar sem chave nem paths internos;
- `GET /admin/radar/imagem/<frame_id>` e `/admin/radar/imagem/atual`: PNG local registrado, validado e protegido;
- `GET /admin/estacoes-regionais`: seis cards para diagnóstico da coleta;
- `GET /admin/api/regional-stations`: observações, geografia, freshness e tendências sem payload bruto;
- `GET /admin/monitoramento`: painel unificado do último snapshot observacional;
- `GET /admin/api/nowcasting/status`: último snapshot com `ameaca_principal`, `ameacas` e `confirmacao_regional`.

As URLs experimentais antigas fora de `/admin` não servem dados publicamente: páginas redirecionam ao login e APIs/imagens retornam `401` sem sessão. O menu público permanece equivalente ao da master, com Dashboard, Histórico, Previsão do tempo e Sobre a estação.

`/health` retorna `200` para banco e leitura recente; retorna `503` para banco indisponível, ausência de leitura ou leitura antiga. A resposta contém somente `status`, `database`, `last_reading_age_seconds`, `queue`, `radar`, `regional_stations` e `nowcasting`. Fontes auxiliares desabilitadas aparecem como `disabled`; ausência/stale quando ativas aparece como `warning`, mas não torna sozinha a saúde principal `DOWN`.

### Regras da observação regional

Slots sem nenhuma variável meteorológica são ignorados. A deduplicação das observações usa SHA-256 determinístico sobre código, camada, `DT_MEDICAO` raw, `HR_MEDICAO` raw, coordenadas e valores meteorológicos normalizados. A camada 0 atualiza um único bucket por estação/hora com a última coleta válida daquele período; polls idênticos referenciam a mesma observação e não geram eventos meteorológicos novos. O bucket não duplica `payload_json`.

Freshness operacional usa a última coleta válida da camada 0. Assim, uma coleta atual não vira `MUITO_ATRASADA` porque o histórico externo está antigo. `current_source` e `external_hourly_source` são expostos separadamente; este último pode ficar `STALE` sem degradar o status atual. Uma estação ausente ou com erro não impede persistir as demais.

As tendências usam os buckets locais e só aparecem quando existe uma referência aproximadamente 1h/3h/6h atrás, com tolerância de 45 minutos; caso contrário retornam `null`. `trend_quality` distingue `INSUFFICIENT`, `PARTIAL` e `GOOD`, e `trend_source` informa histórico local ou bootstrap externo. Temperatura, umidade e pressão têm deltas 1h/3h; vento e rajada, delta 1h; a direção usa diferença angular. Chuva usa o valor representativo do bucket e soma cada observação-fonte no máximo uma vez, portanto `CHUVA=2` repetido em vários polls não vira 6 mm. Pressão é comparada somente com a própria estação.

Essa rede é observacional. Não existe inferência de deslocamento meteorológico, frente, tempestade, probabilidade, IA ou previsão; latitude, longitude, bearing, distância e freshness apenas deixam uma futura integração com radar tecnicamente possível.

### Algoritmo e limitações do radar

Cada frame usa os próprios limites `lat_min`, `lat_max`, `lon_min`/`lon_max`, raio informado e dimensões reais do PNG. A paleta foi levantada em 42 PNGs MaxCAPPI reais de Jaraguari, todos 750×750 RGBA: foram observadas 49 cores opacas, agrupadas sem equivalência dBZ em `REFLETIVIDADE_BAIXA` (cinza/azul), `REFLETIVIDADE_MEDIA` (verde), `REFLETIVIDADE_ALTA` (amarelo/laranja) e `REFLETIVIDADE_MUITO_ALTA` (vermelho). A classificação aceita somente essas cores confirmadas.

A área meteorologicamente válida é a interseção entre pixels não transparentes e o círculo de cobertura geográfica do radar. Assim, barras/legendas nas margens e cores fora do raio não viram clusters. A máscara original recebe somente pixels reais da paleta; uma segunda máscara recebe `MORPH_CLOSE` 3×3 e dilatação para conectar fragmentos. Connected components usam a processada apenas para agrupar fragmentos; tamanho, centro, contorno/borda meteorológica, classe predominante, classe máxima e distribuição por classe usam exclusivamente a união dos pixels originais. A dilatação não aproxima artificialmente `distancia_borda_escola_km`.

`python -m estacao.workers.radar_updater --diagnose-palette [PNG]` usa o PNG original mais recente quando o caminho é omitido, mostra dimensões, RGB/HSV, contagens, grupos, descartes e percentual de eco, e grava `mask_original.png`/`mask_classes.png` sob `RADAR_DATA_DIR/diagnosticos` (diretório operacional ignorado pelo Git). `--diagnose-time` consulta somente os metadados atuais e mostra raw, UTC assumido, horário local, agora UTC, diferença e status sem exibir a chave.

O tracking faz matching 1:1 global por custo guloso ordenado. O custo usa 70% de distância (posição prevista com peso padrão 0,65 mais posição anterior), 20% de razão logarítmica de tamanho e 10% de continuidade direcional. Antes do custo, o gating rejeita tempo não positivo, timeout, velocidade impossível, razão de tamanho excessiva, distância prevista incompatível e mudança de direção excessiva. Tracks sem associação sobrevivem até o timeout; células sem associação criam um ID novo. ETA só existe com frames mínimos, movimento coerente/plausível, aproximação e interseção projetada com o raio da escola; `distância / velocidade` isolado não é usado.

O índice interno de persistência de clutter é calculado somente com pelo menos 12
frames históricos e quatro ocorrências próximas, numa janela de 30 dias e raio de
12 km. Combina frequência por frame (45%), persistência da amostra (25%), baixo
deslocamento médio (20%) e proximidade do centro do radar (10%). O valor 0–1 não é
probabilidade meteorológica, não exclui ecos e fica `null` quando faltam dados.

### Regras do nowcasting

Uma estação é a montante quando sua projeção fica atrás do track no vetor inverso
do movimento, até 300 km, e a distância perpendicular ao eixo é menor que o corredor.
Quando o alvo é fornecido, o vetor também precisa apontar para a região da escola.
Direção do vento de superfície nunca é usada como direção da célula.

Na versão 1.4 cada track atual gera uma ameaça independente; scores de células diferentes não são somados. A `ameaca_principal` continua sendo ordenada pela relevância meteorológica: status explícito (`ATENCAO_PREVENTIVA`, `EVIDENCIA_REGIONAL`, `TRAJETORIA_RELEVANTE`, `SISTEMA_SE_APROXIMANDO`, `SISTEMA_EM_MOVIMENTO`, `ECO_EM_MONITORAMENTO`), confirmação regional, trajetória, aproximação, tracking, distância, ETA e clutter. As demais ameaças permanecem em `ameacas` e no painel. Estações com valores estagnados continuam excluídas da confirmação regional.

O estado `alerta_preventivo` é somente visual e é independente da ameaça principal.
Ele seleciona o eco sem clutter forte com a menor distância válida da borda dentro de
100 km: `AMARELO` até 100 km, `LARANJA` até 50 km e `VERMELHO` até 25 km, com limites
inclusivos. Tracking não é obrigatório para mostrar a faixa. Sem eco confiável nessa
faixa, clutter forte dentro de 100 km permanece visível como `AMARELO` diagnóstico,
mesmo que exista eco confiável mais distante; clutter nunca produz laranja ou vermelho
sozinho. Sem nenhum retorno relevante na faixa, o estado é `NORMAL`. Se o radar estiver
stale ou sem frame operacional válido, o estado é `INDISPONIVEL`, nunca `NORMAL` verde.
Confirmação regional aumenta a confiança textual, mas não é exigida para mostrar uma
faixa. Se houver chuva local fresca, a mensagem passa a informar que a chuva já foi
observada na EE São José.

Durante a espera entre ciclos, o worker de nowcasting verifica, a cada cinco
segundos, se uma nova imagem válida terminou de processar no SQLite. Quando
encontra outra imagem, inicia o próximo
cálculo no próprio worker; sem imagem nova, mantém `NOWCASTING_POLL_SECONDS` como
tempo máximo de espera entre ciclos. Uma falha na consulta ou no cálculo mantém
esse intervalo antes de tentar novamente. Isso evita perder a curta janela de validade
de imagens que chegam perto do limite operacional, sem criar outro processo de
envio de alertas.

Recalcular entradas iguais dentro da mesma janela de polling renova o horário
e o estado da análise na mesma linha do snapshot. O fingerprint continua evitando
duplicação nessa janela; cálculos antigos não
sobrescrevem cálculos mais recentes. A idade da imagem e a hora da medição local
continuam preservadas, independentemente do horário do novo cálculo.

As telas administrativas avaliam separadamente a análise, a imagem do radar e a
medição local. A análise vale pelo maior valor entre 10 minutos e dois ciclos de
`NOWCASTING_POLL_SECONDS`; com o polling padrão de 300 segundos, a janela é de
10 minutos. O radar exige imagem com horário válido dentro de
`NOWCASTING_RADAR_MAX_AGE_MINUTES` (15 minutos por padrão). A estação exige medição
recente dentro de `local_max_age_minutes`, derivado de
`HEALTH_MAX_READING_AGE_SECONDS`, revalidada ao abrir o painel.

Uma análise recente com imagem antiga mostra `RADAR DESATUALIZADO`, a idade da
imagem e seu limite, preservando as condições locais ainda atuais. `Chuva na
estação` usa a taxa atual de chuva, sem confundir o acumulado diário com chuva
neste momento. Uma análise antiga mostra `MONITORAMENTO DESATUALIZADO`. Distância,
movimento, projeções e alertas operacionais só aparecem como atuais quando análise
e radar são válidos; caso contrário o alerta passa a `INDISPONIVEL`. Leituras
locais antigas são indicadas como indisponíveis.

Quando a análise ainda é recente, a última imagem válida e sua distância observada
continuam disponíveis até `RADAR_STALE_MINUTES` (45 minutos por padrão), com o
horário da imagem e sua idade visíveis. Acima do limite operacional de 15 minutos,
o painel usa `Última distância observada` e `Última imagem do radar`, indicando
que são observações históricas. Movimento atual, projeções, ETA e alertas continuam
bloqueados enquanto não houver radar operacional. Imagens suspeitas, com horário
inválido ou fora da janela visual não aparecem nesse resumo. Outros valores
históricos continuam nos detalhes técnicos.

`GET /admin/api/nowcasting/status` expõe `analise_atual`, `radar_atual`,
`estacao_atual`, `chuva_na_estacao`, `motivo_indisponibilidade`, `frescor_fontes`
e `ultima_observacao_radar`.
Cada fonte informa idade, limite, validade e motivo. `snapshot_desatualizado`
indica que a análise venceu; `monitoramento_atual` exige análise e radar atuais.
O diagnóstico de radar mantém seu limite visual separado de
`RADAR_STALE_MINUTES` (45 minutos por padrão); esse limite não autoriza projeções
ou envios com imagens acima do limite de nowcasting.

Frames processados com `timestamp_status='suspect'` continuam persistidos para
auditoria, porém são excluídos da seleção operacional, do tracking e do histórico
usado para clutter. A idade e o estado stale usam o último frame processado não
suspeito. O histórico curto da borda é carregado em uma consulta agrupada para todos
os tracks do frame, aproveitando o índice existente `(track_id, data_frame)` e sem
alteração de schema.

O `ETA da trajetória` continua sendo a entrada projetada do centro no raio-alvo. O
`ETA estimado da borda` é separado e usa até oito distâncias recentes do mesmo track:
a taxa de aproximação é a mediana das taxas entre pares, exige no mínimo três frames,
duração mínima, ao menos 75% dos passos convergentes, trajetória compatível e taxa
plausível. Ruído excessivo e estimativas acima de seis horas suprimem o valor.

O índice por ameaça é auditável: eco +8, tracking válido +12, aproximação +12,
trajetória compatível +15 e faixa de distância +2/+5/+8. O radar sozinho chega no
máximo a aproximadamente 55, abaixo da atenção preventiva. Cada estação fresca a
montante pode contribuir no máximo 25 pontos por chuva horária, aumento de rajada ou
vento, queda de temperatura, aumento de umidade e queda da pressão da própria
estação. Clutter persistente desconta 20 e
suspeita simples desconta 5. Radar stale limita o total a 24. As faixas são
`SEM_EVIDENCIA`, `BAIXA`, `MODERADA`, `ELEVADA` e `MUITO_ELEVADA`; nunca são
apresentadas como probabilidade.

`ATENCAO_PREVENTIVA` não depende apenas do score: exige radar fresco, tracking
suficiente, aproximação, trajetória compatível e confirmação regional. Por padrão,
essa confirmação requer ao menos dois sinais independentes distribuídos em uma ou
mais estações frescas a montante com `trend_quality=GOOD`. As tendências vêm do
histórico próprio da camada 0 ou, apenas durante bootstrap, de uma camada 2 recente.
Alteração fora do corredor, estação stale ou histórico ainda em formação não
confirma a ameaça. Chuva local gera a evidência separada “Evento já observado na
estação local”, sem aumentar o score preventivo. `confirmacao_regional`, `radar_only`,
`ameaca_principal` e `ameacas` ficam no snapshot/API para auditoria.
`NOWCASTING_ALERTS_ENABLED=true` permite enfileirar candidatos meteorologicamente
elegíveis para usuários com opt-in ativo.
O campo legado `nivel` mantém as faixas visuais de distância para compatibilidade
administrativa. Ele não determina intensidade nem nível do alerta público.
`would_send` agora usa a frente relevante e as rotas descritas abaixo.
O modo público usa `alertas_eventos` e `alertas_fila`. Essas tabelas não
participam do envio experimental direto ao administrador.

### Alertas preventivos públicos por WhatsApp

`NOWCASTING_ALERTS_ENABLED=false` (default) desabilita novos eventos e filas
públicos. Com `true`, o nowcasting revalida o snapshot pela mesma avaliação
meteorológica usada pelo modo experimental e enfileira somente candidatos elegíveis.
O fluxo é assíncrono: `nowcasting → alertas_eventos → alertas_fila → whatsapp_sender
→ Evolution API`. O processamento público não chama HTTP. Desabilitar a flag
interrompe novos enfileiramentos; itens já na fila continuam sob responsabilidade
do sender, sem limpeza automática.

Destinatários seguem exatamente o opt-in existente:
`(ativo = 1 OR ativo IS NULL) AND receber_whatsapp = 1 AND
(status_cadastro = 'ativo' OR status_cadastro IS NULL)`.
Não há cadastro, reativação ou consentimento separado para radar.
Os alertas públicos do radar começam pelo título, sem saudação personalizada.
O local e o link aparecem uma vez no rodapé. Mensagens são probabilísticas e não substituem avisos oficiais.

| Intensidade | Nível público | Prioridade |
| --- | --- | --- |
| LOW | sem mensagem | — |
| MEDIUM | INFORMATIVO | 50 |
| HIGH | ATENCAO | 80 |
| VERY_HIGH | ALERTA | 100 |

O estado usa `health_check_estado`, chave `nowcasting_public_alert`, separado do
administrador. Cada episódio recebe UUID aleatório persistente; o evento é
`nowcasting:<episode_id>:informativo`, `:atencao` ou `:alerta`. Uma transação
`BEGIN IMMEDIATE` grava estado, evento e fan-out integralmente ou faz rollback.
Os índices únicos existentes impedem duplicação por evento e usuário. Um nível
sem destinatários também é consumido, sem reenvio posterior para novos cadastros.

Aumentos INFORMATIVO → ATENCAO → ALERTA são imediatos no mesmo episódio;
repetições, reduções e trocas de track/cluster não geram novos envios.
`NOWCASTING_ALERT_REARM_MINUTES=60` exige ausência confirmada contínua por
intensidade abaixo de MEDIUM ou pixels insuficientes em dados válidos. Stale,
indisponibilidade, frame/snapshot inválido, dados inconsistentes, clutter, perda
de tracking, falta de aproximação e trajetória incompatível interrompem a contagem
de ausência sem encerrar o episódio. `outside_proximity_range` também interrompe
a contagem e nunca encerra um episódio sozinho, mesmo após 60 minutos.

A histerese é conservadora, por retenção do estado: os limites de distância
autorizam envio, mas nenhuma distância isolada autoriza encerramento. MEDIUM
a 24 → 30 → 24 km mantém o mesmo `episode_id`, sem repetir INFORMATIVO; a mesma
proteção vale para HIGH e VERY_HIGH e para trocas de cluster/track. Não há rearm
por distância: é necessário confirmar ausência meteorológica por todo o período.

Chuva local atual suprime novos preventivos até rearm; leitura local stale não
comprova chuva atual. `NOWCASTING_ALERT_COOLDOWN_MINUTES=180` define o intervalo
mínimo para um novo episódio gerar seu alerta inicial, contado do último
enfileiramento (`last_enqueued_at` é preservado no rearm); não bloqueia escalonamentos
de um episódio já enfileirado. Estado inválido bloqueia o processamento público.

Para habilitar em produção, com os coletores e workers existentes funcionando:

```dotenv
NOWCASTING_ENABLED=true
NOWCASTING_ALERTS_ENABLED=true
NOWCASTING_ALERT_COOLDOWN_MINUTES=180
NOWCASTING_ALERT_REARM_MINUTES=60
```

`RADAR_ALERTS_ENABLED=true` é um alias de compatibilidade para habilitar motor e
envio quando as opções específicas `NOWCASTING_ENABLED` e
`NOWCASTING_ALERTS_ENABLED` não estiverem definidas. Um `false` explícito nessas
opções prevalece. Os controles persistidos no painel continuam tendo precedência
sobre o ambiente para envio público/teste. O coletor, o nowcasting e o sender
precisam estar executando. Consulte [a ativação no servidor](deploy/radar-alerts.md)
e o diagnóstico offline `python -m estacao.workers.radar_alert_status --json`.
O painel administrativo mostra flag, episódio, último nível enfileirado e motivo.

### Alertas preventivos experimentais para o administrador

Com os alertas públicos automáticos desativados, cada novo alerta entregue ao
administrador fica disponível em **Admin → Monitoramento → Enviar um alerta
recebido**. O cartão mostra o texto original e o horário; **Enviar este alerta
a todos → Confirmar envio** enfileira essa mesma mensagem para os usuários ativos
que assinam alertas por WhatsApp, sem ativar o envio automático. O teste ao
administrador precisa estar ativo para receber novos alertas selecionáveis.

Cada mensagem recebida só pode ser enfileirada uma vez, inclusive em cliques
simultâneos. Antes da autorização e de cada entrega, são verificados a validade
da observação original (`NOWCASTING_ALERT_DELIVERY_MAX_AGE_MINUTES`, padrão de
15 minutos), a trajetória e a intensidade atuais. A fila também confere o
consentimento de cada destinatário. Alertas antigos recebidos antes desta versão
não possuem uma cópia persistida: aguarde o próximo alerta ao administrador.
O worker de WhatsApp continua responsável pela entrega e pelo histórico.

A paleta real permanece: azul/ciano = `LOW` (somente monitoramento), verde =
`MEDIUM` (já permite possível chuva), amarelo/laranja = `HIGH`, vermelho =
`VERY_HIGH`. São classes relativas de refletividade do PNG MaxCAPPI, sem conversão
para dBZ, mm/h ou volume de chuva. Cor não representa severidade oficial.

A frente relevante contém somente pixels meteorológicos originais de cada cluster
cuja distância ao Distrito de São José seja menor ou igual à distância mínima mais
`RADAR_ALERT_FRONT_DEPTH_KM=15`. A morfologia agrupa fragmentos, mas seus pixels
artificiais não entram nas contagens nem aproximam a borda. As distâncias de todos
os pixels são calculadas uma única vez na detecção e reutilizadas para borda e
frente. Assim, vermelho na traseira não contamina uma frente verde, e uma frente
vermelha não se dilui no restante de um cluster grande.

Como radar e nowcasting são processos separados, a frente segue pela única coluna
nova `radar_clusters.frente_relevante_json TEXT`, nullable, adicionada de forma
idempotente. Nenhuma tabela é recriada. A migração usa o mecanismo aditivo existente
na inicialização do banco. Registros antigos permanecem intactos, com valor NULL;
snapshots sem frente são legíveis, mas não autorizam envio. Não há reprocessamento
de históricos: novos frames passam a fornecer os dados necessários.

A classificação testa, nesta ordem, quantidade **e** percentual da frente:

| Intensidade | Pixels usados | Mínimo de pixels | Mínimo percentual |
|---|---|---:|---:|
| VERY_HIGH | muito alta | 2 | 2% |
| HIGH | alta + muito alta | 2 | 10% |
| MEDIUM | média + alta + muito alta | 10 | 20% |
| LOW / NONE | abaixo dos critérios / ausência | — | — |

O filtro de tamanho do cluster continua em `RADAR_MIN_CLUSTER_PIXELS=100`,
independente dos limiares de intensidade da frente. HIGH e VERY_HIGH mantêm seus
limiares. Os nomes completos das configurações e seus defaults, sobrescritos
quando definidos no `.env`, são:

```dotenv
RADAR_ALERT_FRONT_DEPTH_KM=15
NOWCASTING_ALERT_MIN_MEDIUM_REFLECTIVITY_PERCENT=20
NOWCASTING_ALERT_MIN_MEDIUM_REFLECTIVITY_PIXELS=10
NOWCASTING_ALERT_MIN_STRONG_REFLECTIVITY_PERCENT=10
NOWCASTING_ALERT_MIN_STRONG_REFLECTIVITY_PIXELS=2
NOWCASTING_ALERT_MIN_VERY_HIGH_REFLECTIVITY_PERCENT=2
NOWCASTING_ALERT_MIN_VERY_HIGH_REFLECTIVITY_PIXELS=2
NOWCASTING_ALERT_MEDIUM_NEAR_KM=25
NOWCASTING_ALERT_MEDIUM_TRACKED_KM=100
NOWCASTING_ALERT_HIGH_NEAR_KM=35
NOWCASTING_ALERT_HIGH_TRACKED_KM=150
NOWCASTING_ALERT_VERY_HIGH_NEAR_KM=50
NOWCASTING_ALERT_VERY_HIGH_TRACKED_KM=150
NOWCASTING_PUBLIC_VERY_HIGH_NEAR_KM=20
NOWCASTING_PUBLIC_TRACK_INTERCEPT_KM=15
NOWCASTING_PUBLIC_IMPACT_RADIUS_KM=5
NOWCASTING_PUBLIC_PROJECTION_MINUTES=120
NOWCASTING_PUBLIC_TRAJECTORY_MIN_FRAMES=4
NOWCASTING_PUBLIC_TRAJECTORY_MAX_GAP_MINUTES=15
NOWCASTING_RADAR_MAX_AGE_MINUTES=15
NOWCASTING_ALERT_DELIVERY_MAX_AGE_MINUTES=15
```

O radar já detecta ecos em toda a cobertura disponível na imagem. Na versão 1.8,
áreas MEDIUM podem ser avaliadas para aviso antecipado até 100 km e HIGH/VERY_HIGH
até 150 km. Estar nessa faixa não autoriza envio por si só: a chegada precisa ser
projetada em até 120 minutos dentro de 5 km do alvo configurado em São José.
`RADAR_INTERCEPT_RADIUS_KM=25` continua na análise geral; a autorização usa a área
de pixels reais MEDIUM ou superiores projetada, preservando espaços sem eco e
concavidades. Azul/ciano permanece visível no diagnóstico, mas sua passagem
isolada não comprova chegada de chuva para enviar um alerta. Polígonos
convexos antigos não comprovam interceptação e ficam somente no diagnóstico.
Uma faixa de chuva ainda entrando no alvo pode autorizar aviso mesmo quando o
centro do sistema já começou a se afastar; a aproximação considera os pixels
reais entrantes. Uma área inteira em afastamento não autoriza novo preventivo.

Todos os alertas, inclusive próximos e os testes ao administrador, exigem pelo
menos quatro imagens distintas, dez minutos de observação contínua, movimento
consistente de aproximação, confiança MODERADA/ALTA e impacto projetado. A previsão
usa as últimas seis observações e calcula continuamente a passagem pelo alvo,
sem depender de amostras espaçadas que poderiam perder uma célula rápida. Perda de
continuidade, mudança inconsistente de direção, passagem lateral e afastamento
mantêm o eco em monitoramento. O envio público exige ainda confirmação em duas
imagens sucessivas do mesmo track; reprocessamentos não contam novamente.

Percentuais aceitam 0–100 inclusive; pixels exigem inteiros >=1; profundidade e
distâncias exigem valores >0. NaN, infinito e valores inválidos voltam ao default.
Mesmo configurando um mínimo de um pixel, um pixel isolado nunca autoriza alerta.
Thresholds e distâncias são **experimentais** e precisam de calibração com eventos
reais. Reinicie os workers após modificar o ambiente; a profundidade nova vale para
os próximos frames e os critérios de decisão são revalidados antes do envio.

| Intensidade | Nível público | PROXIMIDADE | TRACKING |
|---|---|---:|---:|
| MEDIUM | INFORMATIVO | <=25 km, com trajetória e impacto | <=100 km, com trajetória e impacto |
| HIGH | ATENCAO | <=35 km, com trajetória e impacto | <=150 km, com trajetória e impacto |
| VERY_HIGH | ALERTA | <=20 km público (50 km admin), com trajetória e impacto | <=150 km, com trajetória e impacto |

A distância usada é a mínima dos pixels originais até o Distrito. Proximidade
continua sendo uma indicação visual independente; previsão enviada exige
track_id, tracking válido, aproximação, trajetória compatível e impacto projetado
em ambas as rotas. Radar operacional com timestamp real de até 15 minutos,
ausência de clutter forte e chuva local ainda não observada valem para ambas.
Snapshots recém-gerados não tornam uma imagem antiga atual; timestamps ausentes
ou mais de um minuto no futuro bloqueiam a previsão. Confirmação regional
continua no diagnóstico e não é requisito obrigatório.

Nas mensagens de radar, a distância indica a parte mais próxima da área detectada
em relação à estação, e não o centro do sistema. Distâncias positivas abaixo de
1 km aparecem como “menos de 1 km”; zero aparece como “sobre ou muito próxima da
estação”. Medidas ausentes ou inválidas ficam indisponíveis.

O ETA projetado indica a entrada dos pixels de chuva na área monitorada (raio
configurado por `NOWCASTING_PUBLIC_IMPACT_RADIUS_KM`), sem prever a chegada exata
da chuva à estação. Com projeção confiável, ETA zero informa que a área de chuva
já está na área monitorada, sem afirmar chegada futura ou chuva no solo. ETAs
positivos abaixo de um minuto aparecem como “menos de 1 min”. Sem confirmação,
projeção ou confiança suficientes, o texto informa que ainda não há estimativa
confiável. Esse gerador é compartilhado pelo envio automático, teste ao
administrador e revalidação da fila automática. O envio manual preserva o texto
original recebido; mensagens antigas já recebidas não são reescritas.

Antes da entrega, a fila confere novamente o controle público, a validade da
mensagem, o snapshot atual e o cadastro/consentimento do destinatário. Preventivos vencidos, desativados ou que perderam
confirmação são marcados como `cancelado` e não seguem para retries. Alertas de
condições já observadas seguem suas regras próprias. Reinicie os workers de radar,
nowcasting e WhatsApp para carregar esta versão. Valores explícitos antigos no
ambiente continuam prevalecendo: ajuste também as variáveis do bloco acima.

`certainty` é `POSSIVEL` sem aproximação confirmada, `PROVAVEL` com tracking válido,
aproximação e trajetória compatível, ou `OBSERVADO` quando já chove localmente.
`evento_local_observado=True` ou `rain_rate` finito >0 com leitura local
explicitamente atual (`stale=False`) bloqueiam novos preventivos do episódio.
Leituras locais stale ou legadas sem `stale` não comprovam chuva atual pelo
`rain_rate`. `urgency` é `IMEDIATO` para
PROXIMIDADE, `ESPERADO` para TRACKING e `MONITORAMENTO` fora das rotas autorizadas.
O nível público é calculado separadamente de confiança e urgência.

`NOWCASTING_TEST_ALERTS_ENABLED=false` continua sendo o default. Quando habilitado,
o envio usa exclusivamente `ADMIN_ALERT_PHONE`, sem consultar usuários nem usar
filas normais, somente enquanto `NOWCASTING_ALERTS_ENABLED=false`.
Quando o modo público está ativo, o teste direto é suprimido, inclusive quando
não há destinatários elegíveis; o administrador só recebe se tiver opt-in como usuário.
O estado JSON em `health_check_estado`, chave `nowcasting_test_alert`, adiciona
`highest_sent_severity`, `last_sent_alert_level` e `last_sent_radar_intensity`.
INFORMATIVO=1, ATENCAO=2 e ALERTA=3: o primeiro envia, aumentos enviam atualizações,
repetições e reduções não enviam. A troca de track/cluster não reinicia o episódio.
Estados legados já notificados recebem máximo 3 para evitar reenvio na atualização.

O rearm exige 30 minutos de ausência confirmada (sem intensidade relevante ou fora
do alcance). Radar indisponível, clutter ou perda de tracking não comprovam fim do
episódio. Rearmar zera os três campos novos. O cooldown padrão de 60 minutos protege
novos episódios e retries; escalonamentos após sucesso são imediatos. Tentativas
pendentes ou falhas mantêm cooldown, sem apagar a maior severidade já enviada.

As mensagens usam os textos probabilísticos solicitados para cada nível, sempre
“Distrito de São José” e o link https://meteo.eesjv.com.br. Sem tracking confirmado
usam “próxima”; somente com aproximação confiável usam “se aproximando”. O ETA da
borda já existente aparece como “Estimativa de chegada: XX min.” apenas com tracking
confirmado e qualidade BOA/MODERADA, nunca como promessa. Não incluem terminologia
técnica, temperatura nem rajada. O painel administrativo apresenta separadamente
intensidade, nível público, confiança, urgência, autorização, contagens e distribuição
da frente, além de tracking, distância, ETA e motivo de bloqueio. Logs não incluem
telefone, chaves ou credenciais.

O MaxCAPPI processado é imagem RGB, não volume bruto calibrado. Portanto o sistema mostra “eco de radar”/“área de refletividade detectada” e não inventa dBZ, mm/h, probabilidade, granizo, severidade ou “tempestade confirmada”. Estações externas são aproximadamente horárias, o radar pode conter clutter, o ETA depende da continuidade e células podem nascer ou desaparecer rapidamente. Nowcasting não substitui avisos oficiais. As regras precisam rodar em observação por dias/semanas e ser comparadas com a chegada real à escola antes de qualquer alerta preventivo.

Os cenários automatizados validam a lógica, mas não medem a taxa de acerto
meteorológica. Para calibrar, compare os horários de previsão com o início real de
chuva na estação local, contando acertos, falsos alertas, chuvas sem aviso e
antecedência. A [OMM descreve o uso de radar e observações de superfície no
nowcasting](https://wmo.int/media/magazine-article/nowcasting-guidelines-summary);
o [NSSL/NOAA explica que precipitação detectada pelo radar pode evaporar antes de
atingir o solo](https://inside.nssl.noaa.gov/mrms/2018/03/when-radar-observed-precipitation-does-not-reach-the-ground/).

Webhooks mantêm HMAC SHA-256, `compare_digest`, repositório, branch e comandos fixos. O default é `refs/heads/master`. O processo é destacado da request, stdout/stderr são descartados e `flock` evita execução simultânea no host.

## Segurança do frontend

- Tailwind não é carregado por CDN em runtime; `estacao/static/css/tailwind.css` é versionado;
- Chart.js e Font Awesome continuam locais;
- Google Fonts foi removido em favor de `Inter, system-ui, sans-serif`;
- tema/menu foram movidos para `static/js` e usam `addEventListener`;
- cookies preservam `HttpOnly` e `SameSite=Lax`;
- headers incluem nosniff, Referrer-Policy, Permissions-Policy, X-Frame-Options e CSP compatível;
- HSTS e proxy são opt-in para não quebrar HTTP local.

Para recompilar Tailwind somente no ambiente de build:

```bash
npx --yes tailwindcss@3.4.17 -c tailwind.config.js \
  -i estacao/static/css/tailwind.input.css \
  -o estacao/static/css/tailwind.css --minify
```

Node não é necessário no servidor Flask em runtime. Scripts grandes legados ainda inline exigem `'unsafe-inline'` na CSP; removê-los gradualmente é trabalho futuro para evitar uma mudança visual ampla nesta rodada. `unsafe-eval` não é permitido.

## Testes e CI

Todos os testes usam `TemporaryDirectory` e `ESTACAO_DB` temporário. APIs externas, envio e deploy são mockados.

```bash
python -m unittest discover -s tests -v
python -m compileall estacao tests
```

O workflow `.github/workflows/tests.yml` executa esses comandos em push e pull request com Python 3.11 e 3.12, sem segredos reais.

## Deploy seguro e rollback

Ordem recomendada no servidor:

1. confirmar branch `master` e worktree esperado;
2. executar o backup consistente;
3. executar `maintenance --integrity-check` e registrar contagens;
4. atualizar o código sem reescrever histórico;
5. instalar dependências, se o requirements mudou;
6. configurar as novas variáveis necessárias;
7. executar apenas `cd estacao && python init_db.py`;
8. reiniciar Flask/Gunicorn, updater, sender e health check;
9. verificar `/health`, páginas, fila e logs mascarados;
10. repetir `integrity-check`.

Não execute índices, auditoria de duplicidades ou limpeza junto do deploy normal. Agende-os posteriormente em janela de manutenção.

Para rollback, pare os processos, volte apenas o código para o commit anterior sem alterar o SQLite e reinicie. As mudanças de schema são aditivas e a versão anterior tende a ignorá-las. Se houver qualquer comportamento inesperado no banco, preserve o arquivo atual para investigação e restaure o backup consistente somente com os serviços parados e após conferir contagens/integridade; não use `VACUUM`, `DROP` ou deduplicação como tentativa de reparo.
