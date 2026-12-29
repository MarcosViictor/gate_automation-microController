# 4.3 Artefato — Especificação Técnica (Hardware e Software)

Este documento detalha minuciosamente a arquitetura física (**Hardware**) e lógica (**Software**) que compõe o artefato embarcado de controle de acesso veicular e automação de portões (**Gate Automation**), estabelecendo a ponte entre os requisitos arquiteturais do projeto e sua implementação real em código (`main.py` e `storage_manager.py`).

---

## 1. Hardware

A arquitetura de hardware foi projetada em torno de um microcontrolador de baixo consumo, alta confiabilidade em tempo real e conectividade sem fio integrada, acoplado a periféricos industriais de leitura de identificação por radiofrequência (RFID), sensoriamento de curso/obstáculo e acionamento eletromecânico.

```mermaid
flowchart LR
    subgraph Perifericos_Entrada ["Periféricos de Entrada (Sensores e RFID)"]
        RFID_IN["Leitor RFID Entrada (UHF/HF)<br/>UART1 RX — GP5"]
        RFID_OUT["Leitor RFID Saída (UHF/HF)<br/>UART0 RX — GP1"]
        BARR["Sensor de Barreira (Infravermelho)<br/>GP2 (IN + PULL_UP)"]
        HALL_A["Sensor Hall A (Posição)<br/>GP3 (IN + PULL_UP)"]
        HALL_B["Sensor Hall B (Posição)<br/>GP4 (IN + PULL_UP)"]
    end

    subgraph MCU ["Unidade de Processamento"]
        PICO["Raspberry Pi Pico W<br/>(RP2040 Dual-Core ARM Cortex-M0+ + CYW43439 Wi-Fi)"]
    end

    subgraph Perifericos_Saida ["Atuadores e Rede"]
        RELE["Módulo Relé / Central do Portão<br/>GP16 (Open-Drain / Active Low)"]
        GATEHOUSE["Servidor Central (SB Gatehouse / SIG)<br/>WLAN 802.11n (HTTP REST)"]
    end

    RFID_IN -->|115200 bps| PICO
    RFID_OUT -->|115200 bps| PICO
    BARR -->|Nível Lógico 0/1| PICO
    HALL_A -->|Contagem Magnética| PICO
    HALL_B -->|Contagem Magnética| PICO
    PICO -->|Pulso Temporizado| RELE
    PICO <-->|Wi-Fi STA / AP| GATEHOUSE
```

### 1.1 Unidade Central: Raspberry Pi Pico W
* **Processador:** Dual-core ARM Cortex-M0+ (RP2040) operando a 133 MHz, com 264 KB de SRAM on-chip e 2 MB de memória Flash QSPI dedicada ao firmware e ao sistema de arquivos persistente.
* **Conectividade Sem Fio:** Chip Infineon CYW43439 integrado (IEEE 802.11 b/g/n 2.4 GHz), permitindo operação híbrida:
  * **Modo `STA` (Station):** Conexão direta à LAN corporativa via DHCP ou IP Estático (com *fallback* automático para DHCP em caso de conflito/timeout de gateway).
  * **Modo `AP` (Access Point — Contingência):** Caso o SSID não esteja configurado ou ocorra falha terminal de autenticação, o dispositivo sobe automaticamente a rede `GateAutomation-AP`, servindo a interface web local para reconfiguração em campo sem necessidade de cabo USB.

### 1.2 Leitores RFID (UHF/HF Serial UART)
Diferente de leitores SPI de curta distância (como o RC522 tradicional de bancada), o artefato em produção suporta **dois leitores RFID independentes** (um para o fluxo de **Entrada** e outro para **Saída**), operando com comunicação serial assíncrona (**UART**) para leitura veicular de longo/médio alcance (padrão EPC Gen2 UHF / HF industrial):
* **Barramentos Dedicados no Silício RP2040:**
  * **Leitor de Entrada (`direction="entrada"`):** Conectado à `UART1` através do pino **GP5** (Pino físico 7) configurado exclusivamente como `RX`.
  * **Leitor de Saída (`direction="saida"`):** Conectado à `UART0` através do pino **GP1** (Pino físico 2) configurado exclusivamente como `RX`.
* **Topologia *RX-Only*:** Como os leitores transmitem os frames espontaneamente ao detectar uma tag no campo eletromagnético, os pinos `TX` das UARTs não são alocados, economizando GPIOs (permitindo, por exemplo, que o **GP16** seja usado pelo relé sem conflitar com a `UART0`).
* **Enquadramento e Extração de Dados (`TagReader` e `parse_tag_frame`):**
  * **Taxa de Transmissão:** `115200 bps` (configurável via `reader_baudrate`).
  * **Detecção de Fim de Frame por Silêncio:** Como os frames binários EPC não possuem caractere terminador (`\r\n`), o leitor acumula bytes em um buffer não-bloqueante até detectar uma janela de silêncio (`frame_gap_ms = 30 ms`).
  * **Recorte Determinístico e Auto-Calibração:** Remove bytes nulos (`0x00`) de *padding*, aplica deslocamento de cabeçalho (`tag_offset = 17` bytes quando o frame supera `tag_offset_threshold = 20`) e extrai exatamente `tag_length = 12` bytes (24 caracteres hexadecimais). Conta ainda com o algoritmo `calibrar_offset_trim`, que descobre automaticamente o *offset* de qualquer modelo novo de leitor RFID a partir de uma tag conhecida.

### 1.3 Módulo Relé e Acionamento Eletromecânico (`GateRelay`)
* **Pino de Controle:** **GP16** (Pino físico 21, configurável via `relay_pin`).
* **Estratégia Elétrica *Open-Drain* Simulada (Alta Impedância vs. Nível Baixo):**
  * **Estado de Repouso (Fechado/Inativo):** O pino é configurado como entrada (`Pin(16, Pin.IN)`), permanecendo em **alta impedância (Hi-Z)**. Isso evita acionamentos acidentais durante o *boot* do microcontrolador e protege o acoplador óptico do módulo relé.
  * **Estado Acionado (Pulso de Abertura/Fechamento):** O pino é comutado para saída em nível lógico baixo (`Pin(16, Pin.OUT)` + `value(0)`).
  * **Temporização Não-Bloqueante:** O pulso permanece ativo por `gate_open_duration` (padrão de **5 segundos**), controlado por comparação de *ticks* de hardware (`time.ticks_ms()`), sem jamais utilizar `time.sleep()`, garantindo que o loop principal continue lendo sensores e respondendo à rede durante o acionamento.

### 1.4 Sensores de Segurança e Posição (`SensorManager`)
Todas as entradas digitais operam com resistor de `PULL_UP` interno ativado (repouso em nível lógico `1`, indo a `0` quando o sensor fecha contato com o `GND`):
1. **Sensor de Barreira Infravermelho / Fotocélula (`GP2` — Pino físico 4):**
   * `1` = **Acesso livre** | `0` = **Veículo no caminho**.
   * **Intertravamento de Segurança:** Bloqueia o acionamento do relé caso haja veículo obstruindo o vão e atua como gatilho de emergência durante o fechamento automático: se cortada com o portão fechando (`CYCLE_CLOSING`), a máquina de estados interrompe o motor imediatamente (`_parar_por_obstaculo`), aguarda uma pausa de alívio mecânico de 5 segundos (`CYCLE_OBSTACLE_PAUSE`) para evitar tranco na engrenagem e reabre o portão automaticamente.
2. **Duplo Sensor de Efeito Hall Empilhado (`GP3` / `Hall A` e `GP4` / `Hall B`):**
   * Em vez de fins de curso tradicionais instalados em extremos opostos do trilho, os dois sensores Hall ficam **no mesmo ponto físico**, lendo o arranjo de ímãs fixados no portão.
   * **Codificação por Contagem Magnética (Fios Intercambiáveis):**
     * **2 sensores vendo ímã:** Portão **`Fechado`** (permite abertura por tag).
     * **1 sensor vendo ímã:** Portão **`Aberto`** (ignora novas leituras de tag para não fechar o portão sobre outro veículo).
     * **0 sensores vendo ímã:** Portão **`Em movimento`** (bloqueia novos pulsos durante o curso).
     * **Falha de Inicialização de Pino:** Estado **`Hall indisponivel`** (*fail-safe*: não bloqueia o acionamento por tag para que um sensor danificado não tranque o condomínio/empresa).

> **Resumo do Mapeamento de Pinos (Pinout Padrão):**
> * `GP1` (Pino 2): UART0 RX — Leitor RFID de Saída
> * `GP2` (Pino 4): Entrada Digital (`PULL_UP`) — Sensor de Barreira (Fotocélula)
> * `GP3` (Pino 5): Entrada Digital (`PULL_UP`) — Sensor Hall A
> * `GP4` (Pino 6): Entrada Digital (`PULL_UP`) — Sensor Hall B
> * `GP5` (Pino 7): UART1 RX — Leitor RFID de Entrada
> * `GP16` (Pino 21): Saída Open-Drain (`IN` / `OUT LOW`) — Módulo Relé do Portão

---

## 2. Software

O software embarcado foi construído inteiramente em **MicroPython** (porta `rp2`), estruturado sobre um **Loop Cooperativo de Eventos em Thread Única** com ciclo base de `20 ms` (`50 Hz`). Essa escolha arquitetural evita o uso de `_thread` no RP2040 (prevenindo condições de corrida no driver Wi-Fi CYW43) e mantém o consumo de memória RAM estritamente controlado (operando com folga em ~190 KB de Heap livre).

```mermaid
sequenceDiagram
    autonumber
    participant RFID as Leitor RFID (UART)
    participant MCU as MicroPython (TagManager)
    participant Store as Persistência Local (StorageManager)
    participant API as Servidor Central (SB Gatehouse)
    participant Rele as GateRelay + Sensores

    RFID->>MCU: Frame Binário EPC (115200 bps)
    MCU->>MCU: parse_tag_frame() + Deduplicação (2s)
    MCU->>API: POST /api/raspberry/access {"tag_code", "direction"}
    alt Servidor Online (HTTP 200)
        API-->>MCU: {"open": true, "decision": "allowed"} + Header Date
        MCU->>MCU: Relogio.sincronizar_de_http_date()
        MCU->>Store: add_to_history(tag_code, authorized=True) [Cache FIFO]
        MCU->>Rele: Verifica Barreira + Halls -> trigger_open()
    else Servidor Offline (Timeout / Erro de Rede)
        API--xMCU: Falha de Conexão / Timeout (1s)
        MCU->>Store: is_tag_authorized_offline(tag_code)
        alt Tag Autorizada no Cache Local
            Store-->>MCU: True (Autorizado Offline)
            MCU->>Store: add_to_outbox(tag_code, timestamp) [Fila Persistente]
            MCU->>Rele: Verifica Barreira + Halls -> trigger_open()
        else Tag Desconhecida ou Negada
            Store-->>MCU: False
            MCU->>MCU: Registra Negativa no Log
        end
    end
    loop Worker Assíncrono (A cada 10s se Wi-Fi Conectado)
        MCU->>Store: get_outbox()
        Store-->>MCU: Item pendente (id = timestamp_tag)
        MCU->>API: POST /api/raspberry/access {"offline_pass": true, "offline_timestamp": ...}
        API-->>MCU: HTTP 200 OK
        MCU->>Store: remove_from_outbox(id)
    end
```

### 2.1 Linguagem e Módulos Nativos
* **Linguagem:** Python 3 / **MicroPython** embarcado.
* **Módulos de Hardware e Sistema:** `machine` (`Pin`, `UART`), `network` (`WLAN` para interfaces `STA_IF` e `AP_IF`), `time` (`ticks_ms`, `ticks_diff`, `ticks_add`, `mktime`), `os` (`stat`, `remove`, `rename`, `sync`) e `gc` (coleta de lixo determinística após cada conexão de rede).
* **Serialização:** `ujson` / `json` para manipulação de configurações, payloads REST e arquivos de persistência.

### 2.2 Persistência de Dados: Do Modelo Relacional (SQLite) à Persistência Atômica JSON
Em projetos de controle de acesso baseados em SBCs (como Raspberry Pi 3/4 rodando Linux), utiliza-se tradicionalmente o **SQLite** para armazenar a tabela de permissões (`tag_id`, `permissao_valida_ate`) e a fila de logs (`tag_id`, `timestamp`, `status_sincronizacao`).

No microcontrolador **Raspberry Pi Pico W**, para preservar a memória RAM e evitar o desgaste prematuro da memória Flash por páginas de *journal* do SQLite, o esquema relacional foi implementado na classe `StorageManager` utilizando **arquivos JSON estruturados com escrita atômica (*Crash-Safe*)** na Flash via `safe_save_json`:

1. **Mecanismo de Transação Atômica (`safe_save_json`):**
   * Os dados nunca sobrescrevem o arquivo original diretamente. Primeiramente, são gravados em um arquivo temporário (`.tmp`), seguidos de `f.flush()` e sincronização física do sistema de arquivos (`os.sync()`).
   * Somente após a gravação completa, o arquivo temporário substitui o definitivo via operação atômica `os.rename(tmp_path, filepath)`. Se houver queda de energia no exato milissegundo da gravação, o banco de dados local jamais se corrompe.
2. **Equivalência com o Esquema Relacional:**
   * **Cache Downstream de Permissões (`history.json`):**
     * Armazena os dicionários `{"tag_code": str, "authorized": bool, "updated_at": int}`.
     * Substitui consultas pesadas de validade por uma política **FIFO (First-In, First-Out)** enxuta limitada a `max_history_size = 100` tags ativas mais recentes, atualizada sob demanda a cada validação online no servidor.
   * **Fila Upstream de Sincronização (`outbox.json`):**
     * Armazena passagens autorizadas em modo offline no formato:
       ```json
       {
         "id": "1761167000_0102030405060708090A0B0C",
         "tag_code": "0102030405060708090A0B0C",
         "source": "UART_RFID",
         "timestamp": 1761167000,
         "attempts": 0
       }
       ```
     * Limitada a `max_outbox_size = 200` eventos. Caso ocorra um apagão prolongado de rede e a fila atinja a capacidade máxima, os registros históricos mais antigos são preservados e o sistema contabiliza o excedente no contador `overflow_count` para auditoria posterior.

### 2.3 Biblioteca e Framework de Comunicação HTTP (Cliente e Servidor)
A camada de comunicação HTTP opera de forma **bidirecional** (o microcontrolador atua simultaneamente como **Cliente HTTP REST** perante o servidor central e como **Servidor Web/API HTTP** para operação local e comandos remotos):

#### A. Cliente HTTP (`urequests` encapsulado em `ServerClient`)
* **Biblioteca:** `urequests` (com *fallback* para `requests` e detecção automática de suporte ao parâmetro `timeout`).
* **Prevenção de Vazamento de Sockets (*Socket Leak*):** Todo ciclo de requisição executa `res.close()` dentro de um bloco `finally`, garantindo a devolução imediata do descritor de socket ao driver LwIP/CYW43.
* **Convergência de Endpoints (`POST /api/raspberry/access`):**
  * **Validação Online e *Pull* de Permissões (`check_tag`):** Envia `{"tag_code": "...", "direction": "entrada"|"saida"}` com timeout estrito de `1 segundo` (`server_timeout`). Se o servidor responder `HTTP 200` com `{"open": true}` (ou `"decision": "allowed"`), o acesso é concedido e o cache local (`history.json`) é atualizado. Se houver falha de rede/timeout, o `TagManager` comuta instantaneamente para o `offline_fallback`.
  * **Sincronização *Push* de Logs Offline (`sync_outbox_item`):** A cada 10 segundos (`sync_interval`), o loop principal verifica se há itens na `outbox.json` e os despacha com os metadados `"offline_pass": true`, `"offline_timestamp": <epoch>` e `"outbox_overflow_count"`, permitindo que o servidor central registre o evento retroativo sem reabrir o portão.
* **Sincronização de Relógio via HTTP (`Date` Header em `Relogio`):**
  * Como o RP2040 não possui bateria de RTC e opera em VLAN isolada sem acesso a servidores NTP externos, a classe `ServerClient` intercepta o cabeçalho `Date` (padrão RFC 7231 GMT) de toda resposta HTTP do servidor central.
  * A classe `Relogio` calcula o deslocamento de época (`EPOCH_SHIFT`) e mantém um `offset` em relação ao relógio monotônico interno (`time.time()`), garantindo que os *timestamps* gravados nos logs e na `outbox.json` representem o horário Unix UTC real sem causar saltos nos temporizadores internos de *debounce* e relé.

#### B. Servidor HTTP Embarcado (`usocket` não-bloqueante em `WebServer`)
* **Framework Próprio sobre Raw Sockets TCP (`usocket`):** Implementa um servidor HTTP/1.1 leve na porta `80` (`web_port`), configurado com `settimeout(0)` no socket de escuta para aceitar conexões via `poll()` sem bloquear a leitura das UARTs RFID.
* **Streaming de Arquivos da Flash (`_send_file`):** A interface gráfica SPA (`wwwroot/index.html`, ~28 KB) é transmitida diretamente da memória Flash em blocos de `512 bytes`, evitando alocar o arquivo inteiro na RAM e prevenindo erros de fragmentação de Heap (`MemoryError`).
* **Rotas Expostas pelo Microcontrolador:**
  * `GET /` ou `GET /index.html`: Interface web completa de monitoramento, diagnóstico de pinos, calibração de RFID e configuração de rede.
  * `GET /health`: *Healthcheck* leve (`{"status": "ok"}`) consumido pelo dashboard do servidor central para monitorar a disponibilidade do microcontrolador.
  * `POST /open`: Endpoint autenticado via token (`open_token` / Header `Authorization`) para abertura remota comandada diretamente pela portaria no sistema central.
  * `POST /api/open-if-closed`: abertura pela placa lida na câmera, comandada pelo sistema central (SBS-5092). Só aciona com o portão fechado e a barreira livre, e depois segue o mesmo ciclo de fechamento da tag. Usa o mesmo token do `/open`. Responde `{"opened": true, "reason": null}` ou `{"opened": false, "reason": ...}` com `already_open` (reinicia o tempo máximo aberto), `in_motion`, `busy`, `blocked` ou `sensor_fault`; falha no relé responde `409` com `relay_error`.
  * `POST /api/hold`: `{"seconds": 150}` suspende o fechamento automático (teto de 3 minutos e ciclo da tag) enquanto dura uma janela agendada do sistema central. Usa o mesmo token do `/open`, vale no máximo 300 segundos e é renovado a cada minuto: se o servidor cair, o pedido vence e o fechamento automático volta. Não aciona o relé, e a parada por obstáculo continua ativa. `0` cancela.
  * `POST /api/automation`: `{"enabled": false}` desliga a automação do relé durante eventos e `{"enabled": true}` religa (SBS-4686). Desligada, só o acionamento manual (`/open` e `/api/trigger`) pulsa: tag, placa, fechamento automático e reação à barreira ficam parados, e as leituras de tag continuam registradas. Religar não aciona o relé, e o tempo máximo aberto conta do zero. O estado é gravado no `config.json`, sobrevive a reinício e aparece em `automation.enabled` no `/api/status`. Usa o mesmo token do `/open`.
  * `GET /api/status`: Telemetria completa em tempo real (estado dos sensores Hall e barreira, leituras cruas de GPIO, estado das UARTs, conectividade Wi-Fi, estado do relé e sincronismo do relógio).
  * `GET /api/config` e `POST /api/config`: Leitura (com mascaramento de senhas/tokens) e atualização persistente do `config.json`, aplicando reconexão Wi-Fi imediata sem necessidade de reinicialização física.
  * `GET /api/tags`, `POST /api/scan`, `POST /api/calibrar` e `POST /api/trigger`: Rotas de auditoria local dos últimos 50 acessos, simulação manual de leitura de tags, calibração automática de frames RFID e acionamento manual do portão.
