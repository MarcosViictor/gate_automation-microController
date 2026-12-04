# Gate Automation — MicroController (Raspberry Pi Pico W)

Firmware em **MicroPython** para **Raspberry Pi Pico W (RP2040)** responsável pelo controle de acesso veicular e automação de portões, integrado ao servidor central **SB Gatehouse / SIG**.

O sistema realiza leitura simultânea de dois leitores RFID seriais (entrada e saída), valida permissões em tempo real com contingência offline, monitora sensores de posição (Hall) e barreira infravermelha (fotocélula) com proteção ativa antiesmagamento, e disponibiliza uma interface web embarcada e API HTTP REST para operação e configuração em campo.

---

## Principais Funcionalidades

- **Duplo Leitor RFID Serial (UART):** leitura independente de tags de **entrada** (`UART1`) e **saída** (`UART0`) com detecção de fim de frame por silêncio (`frame_gap_ms`), extração determinística por comprimento fixo (`tag_offset` / `tag_length`), desduplicação temporal (`rfid_dedup_seconds`) e **auto-calibração** pela interface web.
- **Resiliência Online e Offline (`StorageManager`):**
  - **Online:** consulta a API central (`POST /api/raspberry/access`) e atualiza o cache local (`history.json`) sob demanda.
  - **Offline:** autoriza tags previamente conhecidas usando `history.json` e registra as passagens na fila `outbox.json` (com gravação atômica `.tmp` + `rename`) para sincronização automática assim que a conexão retorna.
- **Sincronização de Relógio sem Bateria RTC:** a classe `Relogio` extrai o cabeçalho HTTP `Date` das respostas do servidor para manter timestamps coerentes mesmo após quedas de energia.
- **Proteção Ativa de Barreira e Fechamento Automático (`GateRelay`):**
  - Bloqueia a abertura se houver veículo obstruindo a fotocélula.
  - Após a passagem do veículo e liberação da barreira, inicia contagem regressiva de **10s** e aciona o fechamento automático.
  - Durante **qualquer fechamento** (automático, por timeout ou pulso manual com portão aberto — inclusive no meio do pulso do relé), caso um obstáculo corte a barreira, o firmware **interrompe o motor imediatamente**, aguarda uma pausa de alívio mecânico de **5s** e **reabre o portão automaticamente**.
- **Detecção de Posição por Duplo Sensor Hall Empilhado:** determina o estado do portão pela contagem de ímãs (`Fechado`, `Aberto`, `Em movimento`) com modo *fail-safe* (`Hall indisponivel`) caso algum sensor falhe no boot.
- **Wi-Fi Não-Bloqueante com Fallback:** suporte a DHCP ou IP estático (com queda automática para DHCP se falhar), reconexão com *backoff* exponencial e modo **Access Point (`GateAutomation-AP`)** automático para configuração sem cabo USB.
- **Painel Web Embarcado e API REST:** monitoramento em tempo real de sensores/rede/relé, acionamento manual, histórico de leituras, teste de tag e edição persistente do `config.json`.

---

## Estrutura do Projeto

```text
gate_automation-microController/
├── boot.py                        # Inicialização do MicroPython e coleta de lixo (gc)
├── main.py                        # Firmware principal (Wi-Fi, RFID, sensores, relé, API e loop)
├── storage_manager.py             # Persistência atômica de history.json e outbox.json
├── config.example.json            # Modelo de configuração (copiar para config.json)
├── wwwroot/
│   └── index.html                 # Interface web embarcada (monitoramento e configurações)
├── test_rfid.py                   # Script utilitário de bancada para inspeção de frames RFID via UART
├── upload.ps1                     # Script PowerShell de upload incremental via mpremote (Windows)
├── PINOS.md                       # Mapa detalhado de GPIOs, níveis lógicos e restrições de UART
├── artefato_4_3_especificacao.md  # Especificação técnica completa de hardware e software
├── documentacao_sincronizacao.md  # Detalhamento da persistência local e sincronização offline
└── fluxo_operacional.md           # Visão geral dos fluxos operacionais online e offline
```

> **Atenção:** o arquivo `config.json` real (que guarda a senha do Wi-Fi e o segredo `open_token`) fica fora do versionamento pelo `.gitignore`.

---

## Hardware e Pinout Padrão

As atribuições abaixo correspondem ao `DEFAULT_CONFIG` em `main.py` e podem ser alteradas via `config.json` ou pela aba **Configurações** do painel web.

| GPIO | Pino Físico | Periférico | Modo / Observação | Chave no `config.json` |
|---|---|---|---|---|
| **GP1** | 2 | Leitor RFID **Saída** | `UART0 RX` (115200 bps) | `reader_out_rx` |
| **GP2** | 4 | Sensor de Barreira (Fotocélula) | `IN` + `PULL_UP` (`1` livre / `0` obstruído) | `pin_barrier` |
| **GP3** | 5 | Sensor Hall **A** | `IN` + `PULL_UP` (intercambiável com Hall B) | `pin_hall_a` |
| **GP4** | 6 | Sensor Hall **B** | `IN` + `PULL_UP` (intercambiável com Hall A) | `pin_hall_b` |
| **GP5** | 7 | Leitor RFID **Entrada** | `UART1 RX` (115200 bps) | `reader_in_rx` |
| **GP16** | 21 | Módulo Relé do Portão | Repouso em `Pin.IN` (Hi-Z); aciona em `Pin.OUT` (`0`) | `relay_pin` |

### Lógica dos Sensores Hall Empilhados

Os dois sensores Hall ficam instalados **no mesmo ponto físico**, lendo o arranjo de ímãs no portão. A posição é obtida pela **contagem** de sensores detectando ímã (a polaridade é configurável via `hall_active_low`):

| Halls vendo ímã | Estado do Portão | Leitura de Tag Aciona? |
|---|---|---|
| **2** | `Fechado` | Sim |
| **1** (qualquer um) | `Aberto` | Não (já está aberto) |
| **0** | `Em movimento` | Não (aguarda fim do curso) |
| Falha no pino | `Hall indisponivel` | Sim (*fail-safe*) |

Para detalhes completos sobre restrições de UART do RP2040 e pinos livres, consulte [`PINOS.md`](PINOS.md).

---

## Como Instalar e Fazer Upload

### 1. Pré-requisitos

- **Raspberry Pi Pico W** com firmware **MicroPython** gravado.
- **Python 3** instalado no computador.
- Ferramenta **mpremote** (ou extensão **MicroPico** no VS Code):

```bash
pip install mpremote
```

### 2. Criar o arquivo de configuração

Copie o arquivo de exemplo e preencha os dados da sua rede e servidor:

```bash
cp config.example.json config.json
```

Edite `config.json` com, no mínimo:
- `wifi_ssid` e `wifi_password` (ou deixe vazio para configurar depois pelo modo AP)
- `server_base_url` (ex.: `http://192.168.0.100:8001`)
- `open_token` (se o SB Gatehouse exigir autenticação no `POST /open`)

### 3. Enviar os arquivos para o Pico W

Conecte o Pico W via USB, identifique a porta serial (ex.: `/dev/ttyACM0` no Linux ou `COM3` no Windows) e envie os arquivos necessários:

**Linux / macOS / Windows (via `mpremote`):**

```bash
# Substitua /dev/ttyACM0 pela porta do seu Pico W (ex.: COM3 no Windows)
mpremote connect /dev/ttyACM0 fs cp boot.py main.py storage_manager.py config.json :
mpremote connect /dev/ttyACM0 fs cp -r wwwroot :
mpremote connect /dev/ttyACM0 reset
```

**Windows (script PowerShell incremental):**

```powershell
.\upload.ps1 -port COM3
```

> **Dica:** caso `wwwroot/index.html` não seja enviado, o firmware sobe normalmente e serve uma página de aviso em `/` mantendo toda a API HTTP ativa.

### 4. Acompanhar logs no console serial

```bash
mpremote connect /dev/ttyACM0 repl
```

No boot, o firmware exibe o diagnóstico inicial, o status de conexão Wi-Fi e o endereço IP para acessar o painel web.

---

## Como Usar e Configurar

### Primeiro Acesso (Modo AP de Contingência)

Se `wifi_ssid` estiver vazio ou ocorrer falha terminal de autenticação no Wi-Fi, o Pico W ativa automaticamente uma rede própria:

1. Conecte seu celular ou notebook à rede Wi-Fi **`GateAutomation-AP`** (aberta).
2. Acesse pelo navegador o IP exibido no console (normalmente `http://192.168.4.1/`).
3. Abra a aba **Configurações**, informe o SSID, senha (e IP fixo, se desejado) e clique em **Salvar**.
4. O microcontrolador encerra o modo AP e conecta-se à rede configurada automaticamente, sem precisar reiniciar manualmente.

### Painel Web Embarcado

Ao acessar `http://<ip-do-pico>/`, a interface oferece:

- **Sensores em Tempo Real:** estado atual do portão (`Fechado`, `Aberto`, `Em movimento`, `Hall indisponivel`), barreira (`Livre` / `Obstruída`), leitores RFID e sincronia do relógio.
- **Status de Rede & Relé:** modo Wi-Fi (`STA` / `AP`), IP (`dhcp` / `static`), estado do pulso e botão de acionamento manual.
- **Teste Manual de Tag RFID:** permite simular uma passagem de entrada ou saída pela interface web (`POST /api/scan`).
- **Histórico de Leituras de Tags:** exibe as últimas tags processadas e o resultado da validação.
- **Configurações do Sistema:** altera rede Wi-Fi, URL do servidor, pinos de hardware, tempos e parâmetros dos leitores RFID, salvando diretamente no `config.json`.

### Calibração dos Leitores RFID

Se trocar o modelo do leitor RFID ou precisar ajustar o recorte do frame EPC:

1. Aproxime uma tag já cadastrada no servidor de um dos leitores.
2. Na aba **Configurações**, informe o código esperado dessa tag e clique em **Calibrar**.
3. O firmware analisa o último frame bruto recebido, calcula automaticamente `tag_offset`, `tag_length` e `tag_offset_threshold`, e salva no `config.json`.

Para depuração de bancada (descobrir baudrate ou inspecionar bytes brutos da UART1), você também pode executar [`test_rfid.py`](test_rfid.py) diretamente no Pico W via `mpremote run test_rfid.py`.

---

## Principais Parâmetros do `config.json`

| Chave | Padrão | Descrição |
|---|---|---|
| `wifi_ssid` / `wifi_password` | `""` | Credenciais da rede Wi-Fi local |
| `wifi_timeout` | `30` | Tempo máximo (s) aguardando associação/DHCP |
| `wifi_static_ip` | `""` | IP fixo opcional (vazio = DHCP; com fallback automático para DHCP) |
| `server_base_url` | `http://192.168.0.100:8001` | Endereço base do servidor SB Gatehouse na LAN |
| `access_path` | `/api/raspberry/access` | Endpoint usado para validação online e sincronização da outbox |
| `server_timeout` | `1` | Timeout (s) das chamadas HTTP ao servidor central |
| `relay_pin` | `16` | GPIO de acionamento do relé |
| `gate_open_duration` | `5` | Duração (s) do pulso enviado à central do portão |
| `pin_barrier` | `2` | GPIO do sensor de barreira (fotocélula) |
| `pin_hall_a` / `pin_hall_b` | `3` / `4` | GPIOs dos dois sensores Hall empilhados |
| `hall_active_low` | `0` | Define qual nível lógico representa ímã presente (`0` ou `1`) |
| `reader_in_uart` / `reader_in_rx` | `1` / `5` | UART e pino RX do leitor RFID de entrada |
| `reader_out_uart` / `reader_out_rx` | `0` / `1` | UART e pino RX do leitor RFID de saída |
| `reader_baudrate` | `115200` | Velocidade serial (bps) dos leitores RFID |
| `tag_offset` / `tag_length` | `17` / `12` | Deslocamento de cabeçalho e comprimento fixo da tag (em bytes) |
| `rfid_dedup_seconds` | `2` | Janela (s) para ignorar leituras repetidas da mesma tag |
| `max_history_size` / `max_outbox_size` | `100` / `200` | Limites do cache offline e da fila de sincronização |
| `web_port` | `80` | Porta do servidor HTTP embarcado |
| `open_token` | `""` | Token esperado no header `Authorization` do `POST /open` (vazio = sem auth) |

---

## API HTTP Local

O servidor web embarcado (`WebServer`) expõe os seguintes endpoints na porta configurada (`web_port`, padrão `80`):

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/` ou `/index.html` | Serve o painel web (`wwwroot/index.html`) |
| `GET` | `/health` | Healthcheck de integração (`{"status": "ok"}`) |
| `POST` | `/open` | Acionamento manual comandado pelo servidor central (respeita `open_token` e a barreira) |
| `GET` | `/api/status` | Retorna JSON completo com sensores, leitores, Wi-Fi, relé e relógio |
| `GET` | `/api/config` | Retorna a configuração atual (com `wifi_password` e `open_token` mascarados) |
| `POST` | `/api/config` | Atualiza e persiste parâmetros no `config.json` (reconecta Wi-Fi se rede mudar) |
| `GET` | `/api/tags` | Retorna o histórico recente de leituras de tags |
| `POST` | `/api/scan` | Simula leitura manual (`{"code": "...", "direction": "entrada"}`) |
| `POST` | `/api/calibrar` | Calibra `tag_offset`/`tag_length` com base no último frame (`{"tag_code": "..."}`) |
| `POST` | `/api/trigger` | Dispara pulso manual no relé (respeitando a barreira e vigiando fechamento se aberto) |

### Exemplos com `curl`

```bash
# Verificar saúde do dispositivo
curl http://<ip>/health

# Consultar status completo
curl http://<ip>/api/status

# Acionar portão via endpoint do Gatehouse (com token configurado)
curl -X POST http://<ip>/open \
  -H "Authorization: SEU_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"portaria": 1}'
```

---

## Documentação Complementar

- [`PINOS.md`](PINOS.md) — Mapa detalhado de pinos, níveis lógicos e migração de versões anteriores.
- [`artefato_4_3_especificacao.md`](artefato_4_3_especificacao.md) — Especificação técnica detalhada de hardware, arquitetura de software e máquina de estados.
- [`documentacao_sincronizacao.md`](documentacao_sincronizacao.md) — Estratégia de cache local (`history.json`), fila offline (`outbox.json`), API e idempotência.
- [`fluxo_operacional.md`](fluxo_operacional.md) — Visão conceitual dos cenários online e offline.
