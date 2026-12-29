import gc
import json
import os
import time

import network
from machine import Pin, UART

try:
    from machine import WDT
except ImportError:
    WDT = None

ticks_ms = time.ticks_ms
ticks_diff = time.ticks_diff
ticks_add = time.ticks_add

try:
    import usocket as socket
except ImportError:
    import socket

try:
    import urequests as requests
except ImportError:
    try:
        import requests
    except ImportError:
        requests = None


try:
    from storage_manager import StorageManager
except ImportError:
    StorageManager = None


# Rota do SB Gatehouse (AccessController@store, routes/api.php).
ACCESS_PATH = "/api/raspberry/access"

DEFAULT_CONFIG = {
    "wifi_ssid": "",
    "wifi_password": "",
    # Espera do DHCP no boot. Curto demais faz o sistema cair em modo AP com a
    # senha certa, so porque o roteador demorou a entregar o IP.
    "wifi_timeout": 30,
    # Backoff entre tentativas quando a rede esta fora: dobra ate o teto.
    "wifi_retry_base_seconds": 5,
    "wifi_retry_max_seconds": 60,
    # IP fixo na rede da empresa. wifi_static_ip vazio = DHCP.
    # Se a associacao estourar o timeout com IP fixo, cai para DHCP ate reiniciar
    # ou salvar config nova: rede privada mal configurada nao pode deixar o
    # portao inalcancavel.
    "wifi_static_ip": "",
    "wifi_subnet_mask": "255.255.255.0",
    "wifi_gateway": "",
    "wifi_dns": "8.8.8.8",
    # IP do SB Gatehouse na LAN (docker expoe 8001). Sem DNS e sem saida externa.
    "server_base_url": "http://192.168.0.100:8001",
    "access_path": ACCESS_PATH,
    "auth_header": "",
    # 1s era curto demais: o gatehouse responde em ~160ms mas com picos de
    # 274ms, e sob perda de pacote o retransmite estoura o segundo inteiro.
    # Cada estouro manda uma tag valida para o caminho offline sem necessidade.
    "server_timeout": 5,
    # Depois de N falhas seguidas de HTTP com o Wi-Fi se dizendo conectado,
    # derruba e reassocia o radio. E o caso em que o isconnected() mente: a
    # associacao existe mas nao passa trafego, e sem isto o Pico fica preso
    # nesse estado indefinidamente (ficou 7 dias em 30/09/2026).
    "server_falhas_para_reconectar": 10,
    # Watchdog do RP2040. O teto do hardware e ~8,3s; 0 desliga.
    # Reinicia o Pico se o loop principal travar, inclusive num POST que
    # pendurou sem timeout. No reset o rele volta para alta impedancia, entao
    # o portao nao recebe pulso fantasma: ele so para onde esta.
    "watchdog_ms": 8000,
    # Power-save do radio desligado por padrao: ver _desligar_power_save.
    "wifi_power_save_off": 1,
    "relay_pin": 16,
    "gate_open_duration": 5,
    # Teto de tempo com o portao aberto, em segundos (0 desliga).
    # Vale para QUALQUER abertura, inclusive as que nao passam por este
    # sistema — senha, controle, botoeira: o supervisor olha o estado dos
    # halls, nao quem mandou abrir. Ver GateRelay._supervisionar_aberto.
    "gate_max_open_seconds": 180,
    # 0 = so o acionamento manual pulsa (POST /api/automation, SBS-4686). Fica na
    # config para sobreviver a reinicio no meio de um evento.
    "automation_enabled": 1,
    "pin_barrier": 2,
    # Os dois halls ficam no MESMO ponto, empilhados, e sao intercambiaveis:
    # o estado sai da contagem de quantos veem ima (ver SensorManager).
    "pin_hall_a": 3,
    "pin_hall_b": 4,
    # Nivel que significa "ima presente / fim de curso atingido". Com PULL_UP o
    # normal e 0; inverta aqui se o sensor instalado for normalmente fechado,
    # em vez de mexer no codigo com o portao na bancada.
    "hall_active_low": 0,
    # Dois leitores. No RP2040 o GP5 e RX da UART1 e o GP1 e RX da UART0.
    # So RX e configurado: os leitores transmitem sozinhos, entao os TX
    # ficam livres para outros usos.
    "reader_in_uart": 1,
    "reader_in_rx": 5,
    "reader_out_uart": 0,
    "reader_out_rx": 1,
    "reader_baudrate": 115200,
    # Fim de frame por silencio: frames EPC sao binarios e nao tem terminador.
    "frame_gap_ms": 30,
    # Extracao do codigo (ver parse_tag_frame). Valores conferidos contra tags
    # reais cadastradas no SBS, que compara string exata.
    #
    # O frame e "CT" + comprimento + metadados + codigo. O corte de 17 bytes
    # inclui o byte 01 que precede o EPC: ele faz parte do codigo gravado no
    # SBS (as tags reais comecam com 01), nao do cabecalho.
    #
    # trim=0 de proposito: os 2 bytes finais NAO sao CRC, sao EPC. Cortar
    # daria 20 chars e nunca bateria. Como o tamanho do EPC varia por tag
    # (vimos 26 e 24 chars), so trim=0 preserva os dois.
    #
    # Os defaults do read_tag.py (18/4) NAO servem aqui: aquele script le por
    # HID, com outro enquadramento. Nao copie os numeros de la.
    "tag_offset": 17,
    # Comprimento do codigo em BYTES. As tags reais tem 12 (24 chars hex).
    # Prevalece sobre tag_trim: ver parse_tag_frame para o porque.
    "tag_length": 12,
    "tag_trim": 0,
    "tag_offset_threshold": 20,
    "tag_debug": 1,
    # O leitor repete a tag enquanto o cartao esta proximo; ignora releituras.
    "rfid_dedup_seconds": 2,
    "max_history_size": 100,
    "max_outbox_size": 200,
    # Intervalo do worker da outbox. Com fila acumulada ele aperta o passo:
    # a 10s por item, 200 passagens levariam mais de meia hora para subir.
    # Nao desce mais que isso porque cada item e um POST que bloqueia o loop,
    # e a leitura de tag tem prioridade sobre esvaziar a fila.
    "outbox_sync_ms": 10000,
    "outbox_sync_ms_com_fila": 2000,
    # Porta do servidor web. Precisa casar com RASPBERRY_HOST no .env do gatehouse.
    "web_port": 80,
    # Segredo do POST /open vindo do gatehouse (RASPBERRY_SECRET). Vazio = sem auth.
    "open_token": "",
}

CONFIG_FILE = "config.json"
INDEX_FILE = "wwwroot/index.html"

# Pagina minima servida quando wwwroot/index.html nao esta no dispositivo.
# Curta de proposito: fica residente na RAM, ao contrario da UI real.
FALLBACK_HTML = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
    "<title>Gate Automation</title></head><body style='font-family:sans-serif;padding:2em'>"
    "<h2>Sistema no ar, interface ausente</h2>"
    "<p>O firmware respondeu, mas <code>wwwroot/index.html</code> nao esta no dispositivo.</p>"
    "<p>Envie a pasta inteira:<br><code>mpremote connect &lt;porta&gt; fs cp -r wwwroot :</code></p>"
    "<p>A API continua funcionando: <a href='/api/status'>/api/status</a> | "
    "<a href='/health'>/health</a></p></body></html>"
)

def parse_tag_frame(data, offset=0, trim=4, offset_threshold=20, length=0):
    """
    Extrai o codigo da tag de um frame bruto do leitor.

    O codigo tem de bater exatamente com o gravado no SBS, que compara string.

    Passos: hex -> descarta padding 00 do fim -> corta o cabecalho quando o
    frame passa do limiar -> pega o codigo.

    O corte final tem dois modos, e o de comprimento fixo (length) e o correto
    para este leitor. Motivo: o MESMO cartao ja produziu frames de tamanhos
    diferentes (o enquadramento por silencio, frame_gap_ms, pode partir um
    frame e truncar a cauda). Com trim, que conta do fim, um frame truncado
    devolve um codigo errado em silencio — num controle de acesso e o pior
    desfecho: nega quem tem direito, ou pior. Com length, um frame curto demais
    devolve None e a leitura simplesmente e descartada.

    trim continua aceito para nao quebrar quem ja calibrou com ele, mas so
    entra quando length e 0.
    """
    hex_list = ["%02X" % b for b in data]

    while hex_list and hex_list[-1] == "00":
        hex_list.pop()
    if not hex_list:
        return None

    # Frames curtos nao tem cabecalho para cortar; cortar apagaria a tag.
    if len(hex_list) > offset_threshold:
        hex_list = hex_list[offset:]

    if length:
        # Frame curto demais nao vira codigo pela metade: vira leitura perdida.
        if len(hex_list) < length:
            return None
        return "".join(hex_list[:length])

    texto = "".join(hex_list)
    if trim and len(texto) > trim:
        texto = texto[:-trim]
    return texto or None


def calibrar_offset_trim(frame, codigo_esperado, limiar=20):
    """
    Descobre o offset que faz parse_tag_frame devolver o codigo esperado.

    Tira o chute da calibracao: em vez de ajustar numeros no escuro, le-se uma
    tag ja cadastrada, informa-se o codigo dela e o corte sai por busca.

    O comprimento nao precisa ser procurado — ele e o do proprio codigo
    informado. Por isso a busca e so pelo offset, e o resultado ja vem no modo
    de comprimento fixo (tag_trim = 0), que e imune a frame truncado.

    Devolve tambem o limiar, porque parse_tag_frame so aplica o offset em
    frames longos — num frame curto o corte nunca valeria e a busca falharia
    sem explicacao. Nesse caso a segunda passada zera o limiar.
    """
    esperado = str(codigo_esperado).strip().upper()
    if not frame or not esperado or len(esperado) % 2:
        return None

    comprimento = len(esperado) // 2

    for tentativa in (limiar, 0):
        for offset in range(0, len(frame) + 1):
            if parse_tag_frame(frame, offset=offset, trim=0,
                               offset_threshold=tentativa,
                               length=comprimento) == esperado:
                return {"tag_offset": offset, "tag_trim": 0,
                        "tag_length": comprimento,
                        "tag_offset_threshold": tentativa}
    return None


class TagReader:
    """
    Um leitor RFID: uma UART, um sentido, seu proprio buffer e dedup.

    Frames EPC sao binarios e nao tem terminador, entao o fim do frame e
    detectado por silencio: passados frame_gap_ms sem chegar byte, o que
    estiver no buffer e um frame completo.
    """

    MAX_FRAME = 128

    def __init__(self, config_manager, uart_id, rx_pin, direction):
        self.config = config_manager
        self.uart_id = uart_id
        self.rx_pin = rx_pin
        self.direction = direction
        self.uart = None
        self.last_tag = None
        self.last_tag_time = 0
        self._last_tag_ticks = -999999
        self._buf = b""
        self._last_byte_ticks = 0
        self.last_frame = b""  # ultimo frame bruto, base da calibracao
        self.setup()

    def setup(self):
        baudrate = self.config.get("reader_baudrate", 115200)
        try:
            self.uart = UART(self.uart_id, baudrate=baudrate,
                             rx=Pin(self.rx_pin), timeout=10)
            print("[LEITOR %s] UART%d RX GP%d a %d bps"
                  % (self.direction, self.uart_id, self.rx_pin, baudrate))
        except Exception as exc:
            print("[LEITOR %s] NAO inicializou:" % self.direction, exc)
            self.uart = None

    def poll(self):
        """Devolve um codigo de tag novo, ou None. Nunca bloqueia."""
        if self.uart is None:
            return None
        try:
            if self.uart.any():
                data = self.uart.read()
                if data:
                    self._buf += data
                    self._last_byte_ticks = ticks_ms()
                    if len(self._buf) > self.MAX_FRAME:
                        self._buf = self._buf[-self.MAX_FRAME:]
                    return None  # ainda pode vir mais desta rajada

            if not self._buf:
                return None
            if ticks_diff(ticks_ms(), self._last_byte_ticks) < self.config.get("frame_gap_ms", 30):
                return None

            frame = self._buf
            self._buf = b""
            return self._handle_frame(frame)
        except Exception as exc:
            print("[LEITOR %s] erro de leitura:" % self.direction, exc)
            self._buf = b""
            return None

    def _handle_frame(self, frame):
        self.last_frame = frame
        codigo = parse_tag_frame(
            frame,
            offset=self.config.get("tag_offset", 17),
            trim=self.config.get("tag_trim", 0),
            offset_threshold=self.config.get("tag_offset_threshold", 20),
            length=self.config.get("tag_length", 12),
        )
        if self.config.get("tag_debug", 0):
            # Como calibrar tag_offset/tag_trim: o valor certo depende do
            # leitor e so aparece comparando o HEX bruto com uma tag conhecida.
            print("[LEITOR %s] HEX %s -> codigo %s"
                  % (self.direction, "".join(["%02X" % b for b in frame]), codigo))
        if not codigo:
            return None
        return self._accept(codigo)

    def _accept(self, codigo):
        """Ignora releituras do mesmo cartao dentro da janela de dedup."""
        agora = ticks_ms()
        janela = int(self.config.get("rfid_dedup_seconds", 2)) * 1000
        if codigo == self.last_tag and ticks_diff(agora, self._last_tag_ticks) < janela:
            return None
        self.last_tag = codigo
        self._last_tag_ticks = agora
        self.last_tag_time = time.time()
        return codigo

    def get_status(self):
        return {
            "direction": self.direction,
            "uart": self.uart_id,
            "rx_pin": self.rx_pin,
            "ready": self.uart is not None,
            "last_tag": self.last_tag if self.last_tag else "Nenhuma",
            "timestamp": self.last_tag_time,
        }


class ConfigManager:
    def __init__(self, filepath=CONFIG_FILE):
        self.filepath = filepath
        self.config = dict(DEFAULT_CONFIG)
        self.load()

    def load(self):
        try:
            with open(self.filepath, "r") as f:
                data = json.load(f)
                for key, value in data.items():
                    self.config[key] = value
            self._migrar_hall(data)
        except Exception as exc:
            print("Aviso ao carregar config.json, usando padrão:", exc)
            self.save()

    def _migrar_hall(self, data):
        """
        Chaves antigas dos halls viram pin_hall_a / pin_hall_b.

        Duas geracoes anteriores: pin_hall (sensor unico) e o par
        pin_hall_closed/pin_hall_open (fins de curso em extremos opostos).
        Sem isto, um dispositivo em campo herdaria os GPIOs do DEFAULT_CONFIG
        em silencio: as chaves novas existem no default, entao o get() nunca
        cairia no valor que o operador gravou.
        """
        if "pin_hall_a" not in data:
            antigo = data.get("pin_hall_closed", data.get("pin_hall"))
            if antigo is not None:
                self.config["pin_hall_a"] = antigo
                print("[CONFIG] hall antigo", antigo, "adotado como pin_hall_a")

        if "pin_hall_b" not in data and "pin_hall_open" in data:
            self.config["pin_hall_b"] = data["pin_hall_open"]
            print("[CONFIG] pin_hall_open", data["pin_hall_open"], "adotado como pin_hall_b")

    def save(self):
        try:
            with open(self.filepath, "w") as f:
                json.dump(self.config, f)
            return True
        except Exception as exc:
            print("Erro ao salvar config.json:", exc)
            return False

    def get(self, key, default=None):
        if default is None:
            default = DEFAULT_CONFIG.get(key)
        return self.config.get(key, default)

    def update(self, new_data):
        for key, value in new_data.items():
            if key not in DEFAULT_CONFIG:
                continue
            # O tipo do default manda na coercao: nenhum campo numerico novo
            # vira string por ter sido esquecido numa lista a parte.
            default = DEFAULT_CONFIG[key]
            if isinstance(default, int):
                try:
                    self.config[key] = int(value)
                except (TypeError, ValueError):
                    pass
            else:
                self.config[key] = str(value)
        return self.save()


# Codigos de network.WLAN.status() no port rp2 (driver CYW43).
# Os negativos sao TERMINAIS: esperar mais nao muda o resultado.
# 1 e 2 sao progresso — e o 2 (associado, DHCP pendente) e o que estoura
# timeout curto em rede lenta, parecendo falha de credencial sem ser.
WLAN_STATUS = {
    0: "desconectado",
    1: "associando a rede",
    2: "associado - aguardando IP do DHCP",
    3: "conectado (IP obtido)",
    -1: "falha na conexao",
    -2: "rede nao encontrada",
    -3: "senha incorreta",
}
WLAN_TERMINAL = (-1, -2, -3)

WIFI_OCIOSO = "ocioso"
WIFI_ASSOCIANDO = "associando"
WIFI_CONECTADO = "conectado"
WIFI_AGUARDANDO = "aguardando"
WIFI_AP = "ap"


class WifiManager:


    def __init__(self, config_manager):
        self.config = config_manager
        self.ip_address = "0.0.0.0"
        self.mode = "STA"
        self.state = WIFI_OCIOSO
        self.wlan = None
        self._deadline = 0
        self._backoff = 0
        self._last_code = None
        # Ligado quando o IP fixo falha; a partir dai as tentativas vao em DHCP.
        self._dhcp_forcado = False
        self._ip_fixo_ativo = False

    @property
    def is_connected(self):
        """
        Estado real do radio, nao o resultado do ultimo connect().

        Como atributo simples, isto ficava True para sempre: uma queda de rede
        depois do boot passava despercebida e o modo AP se declarava conectado.
        """
        if self.wlan is None:
            return False
        try:
            if self.mode == "AP":
                return bool(self.wlan.active())
            return bool(self.wlan.isconnected())
        except Exception:
            return False

    # --- entrada publica ---

    def connect(self):
        """Inicia a associacao e volta na hora. Nao promete sucesso."""
        self._iniciar_sta()

    def tick(self):
        """Uma transicao por volta do loop principal."""
        if self.state == WIFI_ASSOCIANDO:
            self._em_associando()
        elif self.state == WIFI_CONECTADO:
            self._em_conectado()
        elif self.state == WIFI_AGUARDANDO:
            self._em_aguardando()
        elif self.state == WIFI_OCIOSO:
            self._iniciar_sta()
        # WIFI_AP e terminal: so reconfigurado() sai dele.

    def reconfigurado(self):
        """
        Credenciais mudaram na tela: tenta de novo agora.

        Sem isto o operador corrigiria a senha pelo proprio AP e ainda
        precisaria reiniciar na mao — o modo AP nao serviria para nada.
        """
        self._backoff = 0
        self._dhcp_forcado = False
        self._iniciar_sta()

    # --- transicoes ---

    def _iniciar_sta(self):
        ssid = self.config.get("wifi_ssid", "").strip()
        if not ssid:
            print("[WIFI] Nenhum SSID configurado.")
            self.start_ap()
            return

        if self.mode == "AP" and self.wlan is not None:
            try:
                self.wlan.active(False)  # desliga o AP antes de voltar para STA
            except Exception:
                pass

        self.mode = "STA"
        self.wlan = network.WLAN(network.STA_IF)
        self.wlan.active(True)
        self._desligar_power_save()
        self._aplicar_ip_fixo()
        print("Tentando conectar a rede Wi-Fi:", ssid)
        try:
            self.wlan.connect(ssid, self.config.get("wifi_password", "").strip())
        except Exception as exc:
            print("[WIFI] Erro ao iniciar conexao:", exc)

        self._last_code = None
        self.state = WIFI_ASSOCIANDO
        self._deadline = ticks_add(ticks_ms(), int(self.config.get("wifi_timeout", 30)) * 1000)

    def _desligar_power_save(self):
        """
        Mantem o radio acordado.

        O CYW43 do Pico W liga em PM_PERFORMANCE: ele dorme entre beacons e,
        acordado, perde pacote e responde devagar. Medido nesta instalacao:
        13% a 62% de perda no ping e latencia de 1,4ms a 909ms. Com isso um
        POST curto estoura o timeout e a tag cai no modo offline, mesmo com a
        rede inteira no ar e o `isconnected()` dizendo que esta tudo bem.

        Este portao e alimentado da rede eletrica, nao de bateria, entao nao ha
        o que economizar. PM_NONE e o valor 0xa11140; usamos a constante quando
        o firmware a expoe.
        """
        if not int(self.config.get("wifi_power_save_off", 1)):
            return
        try:
            pm_none = getattr(network.WLAN, "PM_NONE", 0xa11140)
            self.wlan.config(pm=pm_none)
            print("[WIFI] power-save desligado (pm=PM_NONE)")
        except Exception as exc:
            # Firmware antigo pode nao aceitar 'pm'. Nao e motivo para nao subir.
            print("[WIFI] nao foi possivel desligar o power-save:", exc)

    def _aplicar_ip_fixo(self):
        """
        Fixa o IP antes do connect(), quando configurado.

        Depois de associado nao adianta: o DHCP ja respondeu e trocar o endereco
        derruba a sessao. Por isso o ifconfig vem antes, e a validacao dos campos
        tambem — IP fixo sem gateway nao roteia, e melhor cair em DHCP avisando.
        """
        self._ip_fixo_ativo = False

        ip = str(self.config.get("wifi_static_ip", "") or "").strip()
        if not ip:
            return
        if self._dhcp_forcado:
            print("[WIFI] IP fixo desativado nesta sessao; usando DHCP.")
            return

        mask = str(self.config.get("wifi_subnet_mask", "") or "").strip()
        gw = str(self.config.get("wifi_gateway", "") or "").strip()
        dns = str(self.config.get("wifi_dns", "") or "").strip() or gw

        if not mask or not gw:
            print("[WIFI] IP fixo ignorado: mascara ou gateway em branco. Usando DHCP.")
            return

        try:
            self.wlan.ifconfig((ip, mask, gw, dns))
            self._ip_fixo_ativo = True
            print("[WIFI] IP fixo", ip, "| mascara", mask, "| gateway", gw, "| DNS", dns)
        except Exception as exc:
            print("[WIFI] Erro ao aplicar IP fixo:", exc, "- usando DHCP.")

    def _em_associando(self):
        if self.is_connected:
            self._virar_conectado()
            return

        code = self._codigo()
        if code != self._last_code:
            print("[WIFI]  ...", self._status_text(code))
            self._last_code = code

        # Codigo terminal: nenhuma espera resolve senha errada ou rede ausente.
        if code in WLAN_TERMINAL:
            print("[WIFI] Erro de configuracao:", self._status_text(code))
            self.start_ap()
            return

        if ticks_diff(ticks_ms(), self._deadline) >= 0:
            if self._ip_fixo_ativo and not self._dhcp_forcado:
                # Conferir a config aqui e impossivel: o radio nao diz "esse IP
                # ja e de outro host". So sobra tentar sem ele.
                self._dhcp_forcado = True
                self._ip_fixo_ativo = False
                print("[WIFI] IP fixo falhou, tentando DHCP.")
            else:
                print("[WIFI] Rede indisponivel no momento.")
            self._virar_aguardando()

    def _em_conectado(self):
        if self.is_connected:
            return
        print("[WIFI] Conexao caiu.")
        self._virar_aguardando()

    def _em_aguardando(self):
        if ticks_diff(ticks_ms(), self._deadline) >= 0:
            self._iniciar_sta()

    def _virar_conectado(self):
        self.state = WIFI_CONECTADO
        self._backoff = 0
        cfg = self.wlan.ifconfig()
        self.ip_address = cfg[0]
        print("Conectado ao Wi-Fi! Acesse http://%s:%s"
              % (self.ip_address, self.config.get("web_port", 80)))
        print("[WIFI] gateway", cfg[2], "| mascara", cfg[1], "| DNS", cfg[3])

    def _virar_aguardando(self):
        base = int(self.config.get("wifi_retry_base_seconds", 5))
        teto = int(self.config.get("wifi_retry_max_seconds", 60))
        self._backoff = base if not self._backoff else min(self._backoff * 2, teto)
        self.state = WIFI_AGUARDANDO
        self._deadline = ticks_add(ticks_ms(), self._backoff * 1000)
        print("[WIFI] Nova tentativa em", self._backoff, "s")

    # --- apoio ---

    def _codigo(self):
        try:
            return self.wlan.status()
        except Exception:
            return None

    def _status_text(self, code=None):
        """Traduz o codigo. Recebe o valor ja lido para nao reler o radio e
        acabar reportando um estado diferente do que a logica avaliou."""
        if code is None:
            code = self._codigo()
        if code is None:
            return "desconhecido"
        return "%s (%s)" % (WLAN_STATUS.get(code, "codigo %s" % code), code)

    def start_ap(self, ap_ssid="GateAutomation-AP", ap_password=""):
        ap = network.WLAN(network.AP_IF)
        ap.active(True)
        try:
            ap.config(essid=ap_ssid, password=ap_password)
        except Exception as exc:
            print("[WIFI] Erro ao configurar AP:", exc)
        self.wlan = ap
        self.mode = "AP"
        self.state = WIFI_AP
        self.ip_address = ap.ifconfig()[0]
        print("Modo AP ativado! Conecte-se em", ap_ssid, "- IP:", self.ip_address)
        print("[WIFI] Corrija a rede na tela; ao salvar, ele tenta de novo sozinho.")

    def get_status(self):
        return {
            "connected": self.is_connected,
            "state": self.state,
            "ip": self.ip_address,
            "mode": self.mode,
            "ip_mode": self.get_ip_mode(),
            "ssid": self.config.get("wifi_ssid", ""),
        }

    def get_ip_mode(self):
        if self._ip_fixo_ativo:
            return "static"
        if self._dhcp_forcado:
            return "dhcp (fallback)"
        return "dhcp"


# Estados do portao derivados da CONTAGEM de halls vendo ima. Nao existe mais
# "erro nos sensores": com os dois halls no mesmo ponto, os dois ativos passou
# a ser o estado normal de fechado, e nenhuma combinacao e impossivel.
GATE_FECHADO = "Fechado"
GATE_ABERTO = "Aberto"
GATE_MOVIMENTO = "Em movimento"
GATE_INDISPONIVEL = "Hall indisponivel"


class SensorManager:
    """
    Dois halls empilhados no mesmo ponto dizem onde o portao esta.

    Nao sao fins de curso em extremos opostos: os dois ficam juntos, e quem
    codifica o estado e a posicao dos imas no portao. O estado sai da CONTAGEM
    de quantos veem ima, nao de qual deles ve:

        2 imas -> Fechado       (os dois imas alinhados com os dois sensores)
        1 ima  -> Aberto        (o ima da posicao aberta alcanca um sensor so)
        0 imas -> Em movimento  (o portao esta entre as duas posicoes)

    Por isso os dois pinos sao intercambiaveis, e trocar os fios entre eles nao
    muda nada. Nenhuma combinacao e impossivel, entao nao ha estado de erro
    instantaneo: sensor colado so aparece com checagem por tempo.
    """

    def __init__(self, config_manager):
        self.config = config_manager
        self.barrier_pin = None
        self.hall_a_pin = None
        self.hall_b_pin = None
        self.setup_hardware()

    def setup_hardware(self):
        pin_b = self.config.get("pin_barrier", 2)
        # Chaves antigas (pin_hall, pin_hall_closed/open) sao convertidas em
        # ConfigManager._migrar_hall antes de chegarem aqui.
        pin_ha = self.config.get("pin_hall_a", 3)
        pin_hb = self.config.get("pin_hall_b", 4)

        try:
            self.barrier_pin = Pin(pin_b, Pin.IN, Pin.PULL_UP)
            print("Sensor de barreira no GPIO", pin_b)
        except Exception as exc:
            print("Erro ao configurar pino da barreira:", exc)

        try:
            self.hall_a_pin = Pin(pin_ha, Pin.IN, Pin.PULL_UP)
            print("Hall A no GPIO", pin_ha)
        except Exception as exc:
            print("Erro ao configurar pino Hall A:", exc)

        try:
            self.hall_b_pin = Pin(pin_hb, Pin.IN, Pin.PULL_UP)
            print("Hall B no GPIO", pin_hb)
        except Exception as exc:
            print("Erro ao configurar pino Hall B:", exc)


    def is_barrier_clear(self):
        if self.barrier_pin is None:
            return True
        return self.barrier_pin.value() == 1

    def get_barrier_status(self):
        if self.barrier_pin is None:
            return "Barreira indisponivel"
        return "Veículo no caminho" if self.barrier_pin.value() == 0 else "Acesso livre"

    def _ve_ima(self, pin):
        """True quando o ima esta na frente do sensor. None se o Pin falhou."""
        if pin is None:
            return None
        ativo_em_zero = bool(int(self.config.get("hall_active_low", 1)))
        return pin.value() == (0 if ativo_em_zero else 1)

    def get_gate_state(self):
        a = self._ve_ima(self.hall_a_pin)
        b = self._ve_ima(self.hall_b_pin)

        # Um pino fora do ar torna a contagem mentirosa: 1 ima poderia ser
        # "aberto" ou um "fechado" com metade da leitura faltando. Declara
        # indisponivel em vez de escolher, e o acionamento por tag segue
        # liberado — sensor quebrado nao pode trancar o portao.
        if a is None or b is None:
            return GATE_INDISPONIVEL

        imas = int(a) + int(b)
        if imas == 2:
            return GATE_FECHADO
        if imas == 1:
            return GATE_ABERTO
        return GATE_MOVIMENTO

    def get_hall_status(self):
        """Nome antigo, agora devolvendo o estado vindo dos dois halls."""
        return self.get_gate_state()

    def _leitura_crua(self, pin, numero):
        """
        Valor do pino sem interpretacao, para diagnostico de fiacao.

        O rotulo ("Acesso livre", "Fechado") ja passou pelo hall_active_low e
        pela maquina de estados: olhando so para ele nao da para distinguir
        "sensor nao puxou o pino" de "puxou e a logica inverteu". ok=False diz
        que o Pin() falhou no boot, e nesse caso valor vem None.
        """
        return {"gpio": numero,
                "valor": None if pin is None else pin.value(),
                "ok": pin is not None}

    def get_pin_readings(self):
        return {
            "barrier": self._leitura_crua(
                self.barrier_pin, self.config.get("pin_barrier", 2)),
            "hall_a": self._leitura_crua(
                self.hall_a_pin, self.config.get("pin_hall_a", 3)),
            "hall_b": self._leitura_crua(
                self.hall_b_pin, self.config.get("pin_hall_b", 4)),
            "hall_active_low": int(self.config.get("hall_active_low", 1)),
        }

    def get_all_status(self):
        estado = self.get_gate_state()
        return {
            "barrier": {"clear": self.is_barrier_clear(), "label": self.get_barrier_status()},
            "hall": {"label": estado, "state": estado, "is_closed": estado == GATE_FECHADO},
            "pins": self.get_pin_readings(),
        }


CYCLE_IDLE = 0
CYCLE_WAITING_VEHICLE = 1
CYCLE_WAITING_CLEAR = 2
CYCLE_COUNTDOWN = 3
CYCLE_CLOSING = 4
CYCLE_OBSTACLE_STOPPED = 5
CYCLE_OBSTACLE_PAUSE = 6
CYCLE_OBSTACLE_RELEASE = 7

# Teto do "manter aberto" pedido pelo gatehouse (POST /api/hold). O pedido tem
# validade curta e e renovado a cada minuto: servidor fora do ar = ele vence.
MANTER_ABERTO_MAX_S = 300

# Folga entre soltar o pulso de fechar e dar o de parar: sem ela a central
# enxerga um toque so e nao para.
OBSTACLE_RELEASE_GAP_MS = 300

class GateRelay:
    """
    Aciona o rele com pulso NAO bloqueante.

    O fechamento e agendado por deadline e conferido pelo loop principal em
    update(). Nao usa _thread: no Pico W o driver CYW43 do Wi-Fi nao e seguro
    entre os dois cores, e um time.sleep(5) no core principal congelaria o
    servidor web e a leitura de RFID durante toda a abertura.
    """

    def __init__(self, config_manager, sensor_manager=None):
        self.config = config_manager
        self.sensor_manager = sensor_manager
        self.is_busy = False
        self.last_action_time = 0
        self.last_action_status = "Pronto"
        self.trigger_count = 0
        self._close_at = None
        self.auto_close_state = CYCLE_IDLE
        self.auto_close_timeout_at = None
        # Desde quando o portao esta Aberto sem ninguem cuidando dele.
        # None = nao esta sendo supervisionado.
        self._aberto_desde = None
        # Ate quando o gatehouse pediu para nao fechar sozinho. None = sem pedido.
        self._manter_ate = None
        self.setup_gpio()

    def setup_gpio(self):
        pin_num = self.config.get("relay_pin", 16)
        try:
            Pin(pin_num, Pin.IN)  # repouso em alta impedancia
            print("GPIO do rele configurado no pino", pin_num)
        except Exception as exc:
            print("Erro ao configurar GPIO do rele:", exc)

    def automacao_ligada(self):
        return bool(self.config.get("automation_enabled", 1))

    def definir_automacao(self, ligada):
        """
        Liga ou desliga todo pulso que nao seja manual (eventos, SBS-4686).

        Desligar abandona o ciclo em andamento, inclusive a reacao a obstaculo:
        com gente passando, qualquer pulso pode fechar o portao. O pulso ja
        iniciado termina no prazo. Religar nao pulsa: os tempos contam do zero.
        Devolve False se a config nao foi gravada.
        """
        gravou = self.config.update({"automation_enabled": int(ligada)})
        self._aberto_desde = None
        if not ligada:
            self.auto_close_state = CYCLE_IDLE
        return gravou

    def start_auto_close_cycle(self):
        """Inicia o ciclo de monitoramento do veículo após autorização da tag."""
        if not self.sensor_manager:
            return
        self.auto_close_state = CYCLE_WAITING_VEHICLE
        # 60 segundos de timeout caso o carro desista de passar
        self.auto_close_timeout_at = ticks_add(ticks_ms(), 60000)
        print("[CICLO] Aguardando veículo bloquear a barreira...")

    def trigger_close_pulse(self):
        """Manda fechar e passa a vigiar a barreira ate o portao fechar."""
        print("[CICLO] Enviando pulso para fechar...")
        success, message = self.trigger_open(ignore_barrier=True, log_msg="Fechando portao...")
        if success:
            self._vigiar_fechamento()
        return success, message

    def trigger_manual(self):
        """
        Pulso do /api/trigger e do /open.

        Com o portao aberto esse pulso e o comando de fechar, entao ele entra
        na mesma vigilancia da barreira do fechamento automatico.
        """
        fechando = (self.sensor_manager is not None
                    and self.sensor_manager.get_gate_state() == GATE_ABERTO)
        success, message = self.trigger_open()
        if success and fechando:
            print("[CICLO] Pulso manual com portao aberto: vigiando o fechamento...")
            # Mandaram fechar: o "manter aberto" acaba aqui, senao seguraria
            # aberto o portao da proxima tag.
            self._manter_ate = None
            self._vigiar_fechamento()
        return success, message

    def open_if_closed(self):
        """
        Abre pela placa lida na camera, so com o portao comprovadamente fechado.

        O pulso alterna o portao: fora de Fechado ele poderia fechar sobre o
        veiculo. Por isso, diferente da tag, hall indisponivel tambem recusa.
        Devolve None se abriu, ou o motivo da recusa que o gatehouse conhece.
        """
        if not self.automacao_ligada():
            return "automation_off"
        # A reacao a obstaculo ainda vai dar os proprios pulsos: um a mais inverteria o portao.
        if self.is_busy or self.auto_close_state in (
                CYCLE_OBSTACLE_RELEASE, CYCLE_OBSTACLE_STOPPED, CYCLE_OBSTACLE_PAUSE):
            return "busy"
        estado = self.sensor_manager.get_gate_state()
        if estado == GATE_ABERTO:
            self.renovar_supervisao_aberto()
            return "already_open"
        if estado == GATE_MOVIMENTO:
            return "in_motion"
        if estado != GATE_FECHADO:
            return "sensor_fault"
        if not self.sensor_manager.is_barrier_clear():
            return "blocked"
        if not self.trigger_open()[0]:
            return "relay_error"
        self.start_auto_close_cycle()
        return None

    def manter_aberto(self, segundos):
        """
        Suspende o fechamento automatico por alguns segundos (janela agendada).

        Nao aciona o rele nem interrompe um fechamento em curso, e a reacao a
        obstaculo continua valendo. 0 cancela. Devolve os segundos aceitos.
        """
        segundos = max(0, min(int(segundos), MANTER_ABERTO_MAX_S))
        self._manter_ate = ticks_add(ticks_ms(), segundos * 1000) if segundos else None
        return segundos

    def _mantendo_aberto(self, agora):
        if self._manter_ate is not None and ticks_diff(self._manter_ate, agora) <= 0:
            self._manter_ate = None
        return self._manter_ate is not None

    def _vigiar_fechamento(self):
        if not self.automacao_ligada():
            return
        self.auto_close_state = CYCLE_CLOSING
        self.auto_close_timeout_at = ticks_add(ticks_ms(), 45000)

    def _parar_por_obstaculo(self, agora):
        """
        Primeiro pulso da reacao ao obstaculo: o que para o motor.

        Se o pulso de fechar ainda esta ativo, solta o rele antes e da o de
        parar depois de OBSTACLE_RELEASE_GAP_MS, senao a central veria um
        toque continuo e seguiria fechando.
        """
        if self.is_busy:
            self._close()
            self.auto_close_timeout_at = ticks_add(agora, OBSTACLE_RELEASE_GAP_MS)
            self.auto_close_state = CYCLE_OBSTACLE_RELEASE
            return
        self.trigger_open(ignore_barrier=True, log_msg="Parando: obstaculo na barreira")
        self.auto_close_state = CYCLE_OBSTACLE_STOPPED

    def trigger_open(self, duration=None, ignore_barrier=False, log_msg="Abrindo portao..."):
        if self.is_busy:
            return False, "Portao ja esta em processo de abertura"

        if not ignore_barrier and self.sensor_manager and not self.sensor_manager.is_barrier_clear():
            self.last_action_status = "Bloqueado: veiculo no caminho"
            print("[SEGURANCA] Abertura bloqueada: veiculo no caminho")
            return False, "Bloqueado pelo sensor de barreira"

        if duration is None:
            duration = self.config.get("gate_open_duration", 5)

        pin_num = self.config.get("relay_pin", 16)
        try:
            relay = Pin(pin_num, Pin.OUT)
            relay.value(0)
            print("Portao ABERTO - sinal LOW no pino", pin_num)
        except Exception as exc:
            print("Erro no acionamento do rele:", exc)
            self.last_action_status = "Erro no rele: " + str(exc)
            return False, "Erro no rele: " + str(exc)

        self.is_busy = True
        self.trigger_count += 1
        self.last_action_time = time.time()
        self.last_action_status = log_msg
        self._close_at = ticks_add(ticks_ms(), int(duration * 1000))
        return True, "Acionamento do portao iniciado"

    def update(self):
        """Atualiza estado do pulso e da maquina de fechamento. Chamado a cada volta do loop."""
        agora = ticks_ms()

        # 0. Seguranca antes de tudo: fechando e a barreira cortou, para ja.
        # Fica acima do pulso e do is_busy de proposito: o portao ja anda
        # durante o pulso de fechar. Nao consulta os halls: saindo da posicao
        # aberta eles ainda dizem "Aberto", e isso nao pode segurar a parada.
        if self.auto_close_state == CYCLE_CLOSING and not self.sensor_manager.is_barrier_clear():
            print("[CICLO] SEGURANCA: Obstaculo detectado enquanto fecha! Parando...")
            self._parar_por_obstaculo(agora)
            return

        mantendo = self._mantendo_aberto(agora)

        # 1. Trata o pulso ativo (alta impedância apos X tempo)
        if self.is_busy and self._close_at is not None:
            if ticks_diff(self._close_at, agora) <= 0:
                self._close()

        # 2. Trata o ciclo de fechamento automatico
        if self.auto_close_state == CYCLE_IDLE:
            # Ninguem esta cuidando do portao: e aqui, e so aqui, que o teto
            # de tempo aberto vale. Com um ciclo em andamento ele ja e o dono
            # do fechamento, e dois donos dariam pulso em cima de pulso.
            if mantendo:
                self._aberto_desde = None
            else:
                self._supervisionar_aberto(agora)
            return

        # Nao avança o ciclo enquanto o portão estiver recebendo o pulso (ex: 5 segundos de pulso)
        if self.is_busy:
            return

        # Janela agendada: o ciclo da tag nao fecha. Quando o pedido vencer, o
        # teto de tempo aberto assume a partir do zero.
        if mantendo and self.auto_close_state in (
                CYCLE_WAITING_VEHICLE, CYCLE_WAITING_CLEAR, CYCLE_COUNTDOWN):
            print("[CICLO] Mantendo aberto a pedido do gatehouse: ciclo encerrado.")
            self.auto_close_state = CYCLE_IDLE
            return

        if self.auto_close_state == CYCLE_WAITING_VEHICLE:
            if not self.sensor_manager.is_barrier_clear():
                self.auto_close_state = CYCLE_WAITING_CLEAR
                # O carro esta cruzando, timeout de 120s pra ele liberar tudo
                self.auto_close_timeout_at = ticks_add(agora, 120000)
                print("[CICLO] Barreira bloqueada, veículo cruzando...")
            elif ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Timeout: veículo não cruzou a barreira. Cancelando/Fechando...")
                if not self.trigger_close_pulse()[0]:
                    self.auto_close_state = CYCLE_IDLE

        elif self.auto_close_state == CYCLE_WAITING_CLEAR:
            if self.sensor_manager.is_barrier_clear():
                print("[CICLO] Barreira totalmente liberada. Iniciando contagem de 10s...")
                self.auto_close_timeout_at = ticks_add(agora, 10000)
                self.auto_close_state = CYCLE_COUNTDOWN
            elif ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Timeout CRITICO: veiculo na barreira ha mt tempo! Cancelando fechamento.")
                self.auto_close_state = CYCLE_IDLE

        elif self.auto_close_state == CYCLE_COUNTDOWN:
            if not self.sensor_manager.is_barrier_clear():
                print("[CICLO] Barreira bloqueada novamente! Aguardando liberar...")
                self.auto_close_timeout_at = ticks_add(agora, 120000)
                self.auto_close_state = CYCLE_WAITING_CLEAR
            elif ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Contagem de 10s concluída. Fechando portão...")
                if not self.trigger_close_pulse()[0]:
                    self.auto_close_state = CYCLE_IDLE

        elif self.auto_close_state == CYCLE_CLOSING:
            # A barreira ja foi olhada no topo do update().
            if self.sensor_manager.get_gate_state() == GATE_FECHADO:
                print("[CICLO] Portão fechou com sucesso.")
                self.auto_close_state = CYCLE_IDLE
            elif ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Timeout de fechamento (45s). Presumindo fechado ou sensor inativo.")
                self.auto_close_state = CYCLE_IDLE

        elif self.auto_close_state == CYCLE_OBSTACLE_RELEASE:
            if ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Rele solto. Enviando pulso para parar...")
                self._parar_por_obstaculo(agora)

        elif self.auto_close_state == CYCLE_OBSTACLE_STOPPED:
            # Aguarda o rele desativar (terminar o 1o pulso) para depois contar 5s de pausa
            if not self.is_busy:
                print("[CICLO] Relé liberado. Aguardando pausa de 5s para não dar tranco...")
                self.auto_close_timeout_at = ticks_add(agora, 5000)
                self.auto_close_state = CYCLE_OBSTACLE_PAUSE

        elif self.auto_close_state == CYCLE_OBSTACLE_PAUSE:
            if ticks_diff(self.auto_close_timeout_at, agora) <= 0:
                print("[CICLO] Pausa concluida. Enviando pulso para reabrir portao...")
                self.trigger_open(ignore_barrier=True, log_msg="Reabrindo após obstáculo...")
                self.auto_close_state = CYCLE_WAITING_VEHICLE
                self.auto_close_timeout_at = ticks_add(agora, 60000)

    def renovar_supervisao_aberto(self):
        """
        Reinicia o teto de tempo aberto, sem acionar nada.

        Chamado quando uma tag valida e lida com o portao JA ABERTO: quem tem
        direito acabou de chegar e vai passar, entao nao faz sentido fechar na
        cara dele por causa de uma contagem que comecou antes de ele existir.

        De proposito nao mexe no rele nem no ciclo: a resposta ao usuario
        continua sendo "Portao ja esta aberto!", exatamente como antes desta
        funcionalidade. So a marca de tempo anda.
        """
        if self._aberto_desde is not None:
            self._aberto_desde = ticks_ms()

    def _supervisionar_aberto(self, agora):
        """
        Fecha o portao que ficou aberto tempo demais, nao importa quem abriu.

        O gatilho e o ESTADO, nao o comando: por isso pega abertura por senha,
        por controle ou por botoeira, que nunca passaram por este firmware.

        Duas condicoes que parecem zelo e sao seguranca:

        1. So age com GATE_ABERTO confirmado. O pulso e um toggle — com o
           estado desconhecido (`Hall indisponivel`) ou em movimento, pulsar
           poderia ABRIR um portao fechado, ou inverter o motor no meio do
           curso. Na duvida, nao toca.
        2. Com a barreira ocupada, espera. Pulsar ali seria inutil e ruim: o
           topo do update() cancelaria o fechamento no instante seguinte, e o
           motor levaria um tranco de ida e volta por nada.

        Nao tem retentativa propria: se o portao nao fechar, o CYCLE_CLOSING
        estoura, o ciclo volta para IDLE, e a contagem recomeca daqui.
        """
        limite = int(self.config.get("gate_max_open_seconds", 180))
        if not limite or not self.automacao_ligada() or self.sensor_manager is None or self.is_busy:
            self._aberto_desde = None
            return

        if self.sensor_manager.get_gate_state() != GATE_ABERTO:
            self._aberto_desde = None
            return

        if self._aberto_desde is None:
            self._aberto_desde = agora
            return

        if ticks_diff(agora, ticks_add(self._aberto_desde, limite * 1000)) < 0:
            return

        if not self.sensor_manager.is_barrier_clear():
            return

        print("[CICLO] Portao aberto ha mais de %ds: fechando." % limite)
        self._aberto_desde = None
        self.trigger_close_pulse()

    def _close(self):
        pin_num = self.config.get("relay_pin", 16)
        try:
            Pin(pin_num, Pin.IN)  # volta para alta impedancia
            print("Portao FECHADO - alta impedancia no pino", pin_num)
            self.last_action_status = "Portao acionado com sucesso"
        except Exception as exc:
            print("Erro ao fechar o rele:", exc)
            self.last_action_status = "Erro no rele: " + str(exc)
        finally:
            self._close_at = None
            self.is_busy = False

    def _segundos_ate(self, prazo, agora):
        """Segundos inteiros que faltam ate o prazo (arredonda para cima, nunca negativo)."""
        return max(0, (ticks_diff(prazo, agora) + 999) // 1000)

    def get_status(self):
        agora = ticks_ms()

        # Contagem da etapa atual do fechamento automatico. Sem ciclo nao ha prazo, e
        # parado por obstaculo o prazo guardado e o da etapa anterior (espera o rele soltar).
        cycle_seconds = None
        if (self.auto_close_state not in (CYCLE_IDLE, CYCLE_OBSTACLE_STOPPED)
                and self.auto_close_timeout_at is not None):
            cycle_seconds = self._segundos_ate(self.auto_close_timeout_at, agora)

        # O teto de tempo aberto so vale sem ciclo (ver update); com ciclo o
        # _aberto_desde fica parado no valor antigo e nao deve aparecer.
        open_for = None
        if self.auto_close_state == CYCLE_IDLE and self._aberto_desde is not None:
            open_for = max(0, ticks_diff(agora, self._aberto_desde) // 1000)

        return {
            "is_busy": self.is_busy,
            "relay_pin": self.config.get("relay_pin", 16),
            "gate_open_duration": self.config.get("gate_open_duration", 5),
            "last_status": self.last_action_status,
            # Lidos pela tela Portaria do gatehouse (GateStatus::fromPico).
            "cycle_stage": self.auto_close_state,
            "cycle_seconds": cycle_seconds,
            "open_for_seconds": open_for,
            "max_open_seconds": int(self.config.get("gate_max_open_seconds", 180)),
            # 0 = sem pedido. A presenca da chave diz ao gatehouse que ha /api/hold.
            "hold_seconds": (self._segundos_ate(self._manter_ate, agora)
                             if self._manter_ate is not None else 0),
        }


# Quanto somar ao time.mktime() local para chegar no epoch Unix (1970).
#
# A epoca NAO e a mesma em todo MicroPython: portas baremetal costumam contar
# de 2000-01-01, mas o build rp2 deste Pico conta de 1970 e inicia o RTC em
# 2021-01-01. Assumir uma das duas erra por 30 anos, entao medimos: mktime de
# 2000-01-01 devolve 0 numa porta de epoca 2000 e 946684800 numa de epoca 1970.
UNIX_EM_2000 = 946684800
try:
    EPOCH_SHIFT = UNIX_EM_2000 - time.mktime((2000, 1, 1, 0, 0, 0, 0, 0))
except Exception:
    EPOCH_SHIFT = 0

_MESES = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
          "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}


class Relogio:
    """
    Hora de parede do Pico, aprendida do header Date do gatehouse.

    O RP2040 nao tem RTC com bateria e a rede do portao nao tem saida externa,
    entao nao ha NTP: sem isto o time.time() conta segundos desde o boot e todo
    registro nasce em 1970 + tempo ligado.

    Guarda um OFFSET em vez de acertar o RTC de proposito. O time.time() segue
    monotonico para quem depende de duracao — dedup de tag, TTL do historico,
    idade do outbox — e um salto de 26 anos no meio da operacao nao os afeta.

    Enquanto nao sincroniza, agora_unix() devolve None. Melhor a tela dizer que
    nao sabe a hora do que carimbar um horario inventado num log de acesso.
    """

    def __init__(self):
        self._offset = None
        self.ultima_sync = None

    @property
    def sincronizado(self):
        return self._offset is not None

    def agora_unix(self):
        """Epoch Unix em UTC, ou None enquanto o relogio nao foi acertado."""
        if self._offset is None:
            return None
        return int(time.time() + self._offset)

    def sincronizar_de_http_date(self, valor):
        """
        Acerta o relogio a partir de um header Date (RFC 7231), sempre em GMT:
            Sat, 29 Aug 2026 14:03:21 GMT

        Devolve True se acertou. Nao ha strptime no MicroPython, entao o parse e
        manual. Qualquer formato inesperado devolve False sem levantar: o header
        vem de fora e nao pode derrubar a leitura de tag.
        """
        if not valor:
            return False
        try:
            partes = valor.split()
            # ['Sat,', '29', 'Aug', '2026', '14:03:21', 'GMT']
            if len(partes) < 5:
                return False
            dia = int(partes[1])
            mes = _MESES[partes[2]]
            ano = int(partes[3])
            h, m, seg = [int(x) for x in partes[4].split(":")]
            # mktime trata a tupla como UTC, que e o que o header entrega; o
            # EPOCH_SHIFT leva do epoch da porta para o Unix. A conversao de fuso
            # fica com o navegador, no toLocaleTimeString.
            local = time.mktime((ano, mes, dia, h, m, seg, 0, 0))
            unix = local + EPOCH_SHIFT
        except Exception as exc:
            print("[RELOGIO] Header Date ilegivel:", valor, "-", exc)
            return False

        novo = unix - time.time()
        primeira = self._offset is None
        self._offset = novo
        self.ultima_sync = time.time()
        if primeira:
            print("[RELOGIO] Acertado pelo gatehouse:", valor)
        return True

    def get_status(self):
        return {"sincronizado": self.sincronizado, "agora_unix": self.agora_unix()}


class ServerClient:
    """
    Cliente HTTP do SB Gatehouse.

    Contrato (AccessController@store):
        POST {base}/api/raspberry/access   {"tag_code": "..."}
        -> 200 {"decision": "allowed"|"denied", "open": bool, "reason"?: str}

    ATENCAO: 200 NAO significa autorizado. A decisao vem no corpo, em "open".
    """

    def __init__(self, config_manager, relogio=None):
        self.config = config_manager
        self.relogio = relogio
        # Nem toda versao do urequests aceita 'timeout'. Descobrimos na primeira
        # requisicao e lembramos, para nao pagar a excecao a cada tag lida.
        self._aceita_timeout = True
        # Nem todo urequests guarda os headers da resposta. Se nao guardar, o
        # relogio nunca acerta por aqui — avisamos uma vez e seguimos.
        self._avisou_sem_headers = False
        # Falhas seguidas de requisicao. Zera em qualquer resposta HTTP, mesmo
        # 4xx/5xx: o que se mede aqui e "a rede entrega", nao "o servidor
        # concorda". Quem le isso e o loop principal, para reassociar o radio.
        self.falhas_seguidas = 0

    def _endpoint(self):
        base = self.config.get("server_base_url", DEFAULT_CONFIG["server_base_url"])
        return base.rstrip("/") + self.config.get("access_path", ACCESS_PATH)

    def _post(self, payload):
        """Envia o payload e devolve (status_code, corpo_json). (0, None) em falha."""
        if requests is None:
            print("[SERVER] Sem cliente HTTP disponivel.")
            return 0, None

        headers = {"Content-Type": "application/json"}
        auth = self.config.get("auth_header", "")
        if auth:
            headers["Authorization"] = auth

        res = None
        try:
            res = self._enviar(payload, headers)
            self.falhas_seguidas = 0
            self._acertar_relogio(res)
            status = res.status_code
            try:
                body = res.json()
            except Exception:
                body = None
            return status, body
        except Exception as exc:
            self.falhas_seguidas += 1
            print("[SERVER] Falha na requisicao:", exc,
                  "(%d seguida%s)" % (self.falhas_seguidas,
                                      "s" if self.falhas_seguidas > 1 else ""))
            return 0, None
        finally:
            # urequests so devolve o socket no close(); sem isso o Pico vaza socket
            # a cada tag e para de conseguir abrir conexoes.
            if res is not None:
                try:
                    res.close()
                except Exception:
                    pass

    def _acertar_relogio(self, res):
        """
        Aproveita o header Date da resposta para dar hora ao Pico.

        E de graca: a requisicao ja acontece a cada tag lida, e o gatehouse e
        uma fonte de hora melhor que nenhuma numa rede sem saida externa.
        """
        if self.relogio is None:
            return
        cabecalhos = getattr(res, "headers", None)
        if not cabecalhos:
            if not self._avisou_sem_headers:
                self._avisou_sem_headers = True
                print("[RELOGIO] Este urequests nao expoe os headers da resposta;")
                print("[RELOGIO] o horario dos registros ficara indisponivel.")
            return
        for chave in ("Date", "date", b"Date", b"date"):
            valor = cabecalhos.get(chave)
            if valor:
                if isinstance(valor, bytes):
                    valor = valor.decode("utf-8", "ignore")
                self.relogio.sincronizar_de_http_date(valor)
                return

    def _enviar(self, payload, headers):
        """
        Faz o POST, contornando urequests sem suporte a 'timeout'.

        Sem esta saida o TypeError derrubaria TODA consulta: nenhuma requisicao
        chegaria ao servidor, toda tag cairia no fallback offline e o sintoma
        no campo seria "o portao nao abre para ninguem e o servidor nao registra
        nada" — apontando para a rede quando a causa e o cliente HTTP.
        """
        url = self._endpoint()
        if self._aceita_timeout:
            try:
                return requests.post(url, json=payload, headers=headers,
                                     timeout=self.config.get("server_timeout", 1))
            except TypeError:
                self._aceita_timeout = False
                print("[SERVER] Este urequests nao aceita 'timeout'.")
                print("[SERVER] Seguindo sem ele: uma requisicao travada pode")
                print("[SERVER] segurar o loop principal ate o servidor responder.")
        return requests.post(url, json=payload, headers=headers)

    def check_tag(self, tag_code, direction="entrada"):
        """Devolve (autorizado, info, status_type) para o TagManager."""
        tag_code = str(tag_code).strip()
        # direction viaja como extra: o AccessController valida so tag_code e
        # ignora o resto, entao e inofensivo hoje e pronto quando ele aceitar.
        status, body = self._post({"tag_code": tag_code, "direction": direction})

        if status != 200 or not isinstance(body, dict):
            print("[SERVER] Sem decisao (status", status, ") para tag", tag_code)
            return False, {"status": status, "mode": "server_error"}, "server_error"

        # "open" e a fonte da verdade; "decision" e o fallback. Ausentes = negado.
        if "open" in body:
            authorized = body.get("open") is True
        else:
            authorized = str(body.get("decision", "")).lower() == "allowed"

        print("[SERVER] Tag", tag_code, "->", "LIBERADA" if authorized else "NEGADA")
        info = {"status": 200, "mode": "online", "reason": body.get("reason")}
        return authorized, info, "online_success" if authorized else "online_denied"

    def sync_outbox_item(self, item, overflow_count=0):
        """
        Reenvia uma passagem liberada offline.

        O gatehouse nao tem endpoint proprio de sincronizacao: ele reavalia a tag
        e grava um novo AccessRecord com o horario de agora. Os campos offline_*
        seguem como metadado e hoje sao ignorados pelo servidor.
        """
        payload = {
            "tag_code": item.get("tag_code"),
            "source": item.get("source", "RFID_OFFLINE"),
            "direction": item.get("direction", "entrada"),
            "offline_timestamp": item.get("timestamp"),
            "offline_pass": True,
            # Chave do evento: se a confirmacao se perder e o item for reenviado,
            # o gatehouse reconhece o registro e nao o duplica.
            "event_id": item.get("id"),
        }
        if overflow_count > 0:
            payload["outbox_overflow_count"] = overflow_count

        status, _body = self._post(payload)
        if status != 200:
            # Um item que nunca recebe 200 fica na frente da fila para sempre:
            # sem este log, isso parece "a sincronizacao parou" sem motivo.
            print("[SYNC] Falhou (status %s) para %s - outbox segue com %s"
                  % (status, item.get("tag_code"), item.get("id")))
        return status == 200


class TagManager:
    def __init__(self, config_manager, server_client, sensor_manager, gate_relay, storage_manager=None, relogio=None):
        self.config = config_manager
        self.server_client = server_client
        self.sensor_manager = sensor_manager
        self.gate_relay = gate_relay
        self.storage_manager = storage_manager
        self.relogio = relogio
        self.access_logs = []
        self.max_logs = 50
        self.last_authorized_time = 0
        # Numera os logs para quem coleta /api/tags juntar leituras sem repetir (zera no boot).
        self._seq = 0

    def process_tag(self, tag_code, source="RFID", direction="entrada"):
        tag_code = str(tag_code).strip()
        if not tag_code:
            return {"authorized": False, "reason": "Código de tag inválido"}
        inicio = ticks_ms()

        is_valid, server_info, status_type = self.server_client.check_tag(tag_code, direction=direction)
        authorized = False
        mode = "online"
        reason = ""

        if status_type == "online_success":
            authorized = True
            mode = "online"
            if self.storage_manager:
                self.storage_manager.add_to_history(tag_code, authorized=True)
        elif status_type == "online_denied":
            authorized = False
            mode = "online"
            reason = server_info.get("reason") or "Tag negada pelo servidor"
            if self.storage_manager:
                self.storage_manager.add_to_history(tag_code, authorized=False)
        else:
            mode = "offline_fallback"
            if self.storage_manager and self.storage_manager.is_tag_authorized_offline(tag_code):
                authorized = True
                reason = "Autorizado em modo offline (historico local)"
                self.storage_manager.add_to_outbox(
                    tag_code, source=source, direction=direction,
                    timestamp=self.relogio.agora_unix() if self.relogio else None)
            else:
                authorized = False
                reason = "Servidor indisponivel e tag nao autorizada no historico local"

        barrier_clear = self.sensor_manager.is_barrier_clear() if self.sensor_manager else True
        gate_state = self.sensor_manager.get_gate_state() if self.sensor_manager else GATE_FECHADO
        gate_triggered = False

        if authorized:
            self.last_authorized_time = time.time()

        if not authorized:
            if not reason:
                reason = "Tag não autorizada pelo servidor local"
        elif not self.gate_relay.automacao_ligada():
            reason = "Acesso concedido. Automação desligada: portão não acionado."
        elif not barrier_clear:
            reason = "Tag válida, mas portão bloqueado: veículo no caminho"
        elif gate_state == GATE_ABERTO:
            # Nada de pulso aqui: com o portao aberto o pulso seria o comando
            # de FECHAR, na cara de quem acabou de chegar. A tag so renova o
            # teto de tempo aberto; a resposta segue identica a de sempre.
            self.gate_relay.renovar_supervisao_aberto()
            reason = "Acesso concedido. Portão já está aberto!"
        elif gate_state == GATE_MOVIMENTO:
            # Pulso no meio do curso inverte ou trava o motor na maioria das
            # centrais. O portao ja esta indo; deixa terminar.
            reason = "Acesso concedido. Portão em movimento, aguarde!"
        else:
            success, message = self.gate_relay.trigger_open()
            gate_triggered = success
            reason = "Acesso concedido. Portão acionado!" if success else "Erro ao acionar portão: " + str(message)
            if success:
                self.gate_relay.start_auto_close_cycle()

        log_entry = {
            # Epoch Unix em UTC, ou None enquanto o relogio nao foi acertado.
            # A tela converte para o fuso de quem olha; nao carimbamos hora
            # inventada num registro de acesso.
            "timestamp": self.relogio.agora_unix() if self.relogio else None,
            "tag_code": tag_code,
            "authorized": authorized,
            "gate_triggered": gate_triggered,
            "barrier_clear": barrier_clear,
            "gate_state": gate_state,
            "source": source,
            "direction": direction,
            "reason": reason,
            "mode": mode,
            "server_status": server_info.get("status", 0),
            # Da tag aceita ao comando do rele: consulta ao Fog (ou ao cache) mais a decisao.
            "latency_ms": ticks_diff(ticks_ms(), inicio),
            "seq": self._seq + 1,
        }
        self._seq += 1
        self.add_log(log_entry)
        return log_entry

    def add_log(self, entry):
        self.access_logs.insert(0, entry)
        if len(self.access_logs) > self.max_logs:
            self.access_logs.pop()

    def get_logs(self):
        return self.access_logs


# Intervalo entre tentativas de subir o servidor web quando o bind falha.
WEB_RETRY_MS = 5000


class WebServer:
    def __init__(self, config_manager, wifi_manager, sensor_manager, gate_relay, tag_manager, readers=None, port=None):
        self.config = config_manager
        self.wifi = wifi_manager
        self.sensors = sensor_manager
        self.relay = gate_relay
        self.tags = tag_manager
        self.readers = readers or []
        self.port = port if port is not None else self.config.get("web_port", 80)
        self.server_socket = None
        self.last_error = None
        self._retry_at = None

    def start(self):
        sock = None
        try:
            addr = socket.getaddrinfo("0.0.0.0", self.port)[0][-1]
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(addr)
            sock.listen(2)
            sock.settimeout(0)
            self.server_socket = sock
            self.last_error = None
            self._retry_at = None
            print("Servidor web na porta", self.port, "- http://%s:%d" % (self.wifi.ip_address, self.port))
        except Exception as exc:
            # Antes o servidor tentava uma vez so: um bind que falhava no boot
            # deixava o sistema operando sem web ate alguem reiniciar na mao,
            # e sem dizer por que. O candidato conhecido e EADDRINUSE depois de
            # um soft reset, que nao libera o socket da execucao anterior; nao
            # foi reproduzido aqui, entao o erro vai para o log e para
            # last_error em vez de a gente presumir qual e.
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            self.server_socket = None
            self.last_error = str(exc)
            self._retry_at = ticks_add(ticks_ms(), WEB_RETRY_MS)
            print("Erro ao iniciar servidor socket:", exc,
                  "- nova tentativa em %ds" % (WEB_RETRY_MS // 1000))

    def stop(self):
        """Solta a porta para a proxima execucao conseguir fazer o bind."""
        if self.server_socket is not None:
            try:
                self.server_socket.close()
            except Exception:
                pass
            self.server_socket = None

    def poll(self):
        """Aceita no maximo uma conexao por iteracao, sem bloquear o loop."""
        if self.server_socket is None:
            if self._retry_at is not None and ticks_diff(ticks_ms(), self._retry_at) >= 0:
                self.start()
            return
        client_sock = None
        try:
            client_sock, _addr = self.server_socket.accept()
        except Exception:
            return  # nenhuma conexao pendente
        try:
            self.handle_client(client_sock)
        except Exception as exc:
            print("Erro ao tratar requisicao:", exc)
        finally:
            try:
                client_sock.close()
            except Exception:
                pass
            gc.collect()

    # --- parsing da requisicao ---

    def _read_request(self, client_sock):
        """
        Le cabecalhos e corpo. Devolve (metodo, caminho, auth, corpo) ou None.

        O corpo e lido ate completar o Content-Length: um unico recv() corta
        payloads que o cliente manda em mais de um pacote.
        """
        client_sock.settimeout(2.0)
        data = client_sock.recv(1024)
        if not data:
            return None

        while b"\r\n\r\n" not in data and len(data) < 4096:
            more = client_sock.recv(1024)
            if not more:
                break
            data += more

        head, _sep, body = data.partition(b"\r\n\r\n")
        lines = head.decode("utf-8", "ignore").split("\r\n")
        parts = lines[0].split()
        if len(parts) < 2:
            return None
        method, path = parts[0], parts[1]

        auth = ""
        length = 0
        for line in lines[1:]:
            low = line.lower()
            if low.startswith("authorization:"):
                auth = line.split(":", 1)[1].strip()
            elif low.startswith("content-length:"):
                try:
                    length = int(line.split(":", 1)[1].strip())
                except ValueError:
                    length = 0

        while len(body) < length:
            more = client_sock.recv(min(512, length - len(body)))
            if not more:
                break
            body += more

        return method, path, auth, body.decode("utf-8", "ignore")

    def handle_client(self, client_sock):
        req = self._read_request(client_sock)
        if req is None:
            return
        method, path, auth, body = req

        if method == "GET" and path in ("/", "/index.html"):
            self._send_file(client_sock, INDEX_FILE)

        elif method == "GET" and path == "/health":
            # Contrato do gatehouse: indicador de "Pi online" no dashboard.
            self._send_json(client_sock, {"status": "ok"})

        elif method == "POST" and path == "/open":
            self._handle_open(client_sock, auth, body)

        elif method == "POST" and path == "/api/open-if-closed":
            self._handle_open_if_closed(client_sock, auth)

        elif method == "POST" and path == "/api/hold":
            self._handle_hold(client_sock, auth, body)

        elif method == "POST" and path == "/api/automation":
            self._handle_automation(client_sock, auth, body)

        elif method == "GET" and path == "/api/status":
            self._send_json(client_sock, {
                "sensors": self.sensors.get_all_status(),
                "readers": [r.get_status() for r in self.readers],
                "wifi": self.wifi.get_status(),
                "relay": self.relay.get_status(),
                "automation": {"enabled": self.relay.automacao_ligada()},
                "outbox": ({"pendentes": len(self.tags.storage_manager.get_outbox()),
                            "excedentes": self.tags.storage_manager.get_overflow_count()}
                           if getattr(self.tags, "storage_manager", None) else None),
                "relogio": (self.tags.relogio.get_status()
                            if getattr(self.tags, "relogio", None) else
                            {"sincronizado": False, "agora_unix": None}),
            })

        elif method == "GET" and path == "/api/config":
            cfg = dict(self.config.config)
            cfg["wifi_password"] = "******" if cfg.get("wifi_password") else ""
            cfg["open_token"] = "******" if cfg.get("open_token") else ""
            self._send_json(client_sock, cfg)

        elif method == "POST" and path == "/api/config":
            try:
                payload = json.loads(body or "{}")
                for masked in ("wifi_password", "open_token"):
                    if payload.get(masked) == "******":
                        del payload[masked]
                # So o /api/automation muda isto: um formulario aberto antes do
                # evento religaria a automacao ao salvar.
                payload.pop("automation_enabled", None)
                antes = self._chaves_de_rede()
                self.config.update(payload)
                # Mudou a rede? Tenta agora — inclusive para sair do modo AP,
                # que e justamente onde o operador corrige a senha. O IP fixo
                # entra na comparacao: salvar o endereco e so ver efeito depois
                # de reiniciar na mao seria uma armadilha.
                if self._chaves_de_rede() != antes:
                    self.wifi.reconfigurado()
                self._send_json(client_sock, {"success": True, "message": "Configuracoes salvas com sucesso!"})
            except Exception as exc:
                self._send_json(client_sock, {"success": False, "error": str(exc)}, status=400)

        elif method == "GET" and path == "/api/tags":
            self._send_json(client_sock, self.tags.get_logs())

        elif method == "POST" and path == "/api/scan":
            try:
                payload = json.loads(body or "{}")
                result = self.tags.process_tag(payload.get("code", ""), source="WEB_MANUAL",
                                               direction=payload.get("direction", "entrada"))
                self._send_json(client_sock, result)
            except Exception as exc:
                self._send_json(client_sock, {"success": False, "error": str(exc)}, status=400)

        elif method == "POST" and path == "/api/calibrar":
            self._handle_calibrar(client_sock, body)

        elif method == "POST" and path == "/api/trigger":
            success, message = self.relay.trigger_manual()
            self._send_json(client_sock, {"success": success, "message": message},
                            status=200 if success else 400)
        else:
            self._send_response(client_sock, 404, "text/plain", "404 Not Found")

    def _handle_calibrar(self, client_sock, body):
        """
        Deduz tag_offset/tag_trim a partir da ultima tag lida.

        O operador aproxima uma tag ja cadastrada, digita o codigo dela e o
        sistema descobre os cortes sozinho, gravando na config.
        """
        try:
            esperado = str(json.loads(body or "{}").get("tag_code", "")).strip()
        except Exception:
            self._send_json(client_sock, {"success": False, "error": "JSON invalido"}, status=400)
            return
        if not esperado:
            self._send_json(client_sock, {"success": False,
                                          "error": "Informe o codigo da tag cadastrada"}, status=400)
            return

        limiar = self.config.get("tag_offset_threshold", 20)
        lidos = 0
        for leitor in self.readers:
            if not leitor.last_frame:
                continue
            lidos += 1
            achado = calibrar_offset_trim(leitor.last_frame, esperado, limiar)
            if achado:
                self.config.update(achado)
                print("[CALIBRACAO] %s -> offset %d, %d bytes, limiar %d"
                      % (leitor.direction, achado["tag_offset"], achado["tag_length"],
                         achado["tag_offset_threshold"]))
                self._send_json(client_sock, {
                    "success": True,
                    "direction": leitor.direction,
                    "frame": "".join(["%02X" % b for b in leitor.last_frame]),
                    "tag_offset": achado["tag_offset"],
                    "tag_trim": achado["tag_trim"],
                    "tag_length": achado["tag_length"],
                    "tag_offset_threshold": achado["tag_offset_threshold"],
                    "message": "Calibrado pelo leitor de %s e salvo." % leitor.direction,
                })
                return

        if lidos == 0:
            msg = "Nenhuma tag foi lida ainda. Aproxime a tag de um leitor e tente de novo."
        else:
            msg = ("O codigo informado nao aparece no ultimo frame lido. "
                   "Confira o codigo cadastrado ou leia a tag novamente.")
        self._send_json(client_sock, {"success": False, "error": msg,
                                      "frames": ["".join(["%02X" % b for b in r.last_frame])
                                                 for r in self.readers if r.last_frame]},
                        status=400)

    def _chaves_de_rede(self):
        return tuple(self.config.get(chave) for chave in (
            "wifi_ssid", "wifi_password",
            "wifi_static_ip", "wifi_subnet_mask", "wifi_gateway", "wifi_dns",
        ))

    def _autorizado(self, auth):
        token = self.config.get("open_token", "")
        return not token or auth == token

    def _handle_hold(self, client_sock, auth, body):
        """
        Janela agendada do SB Gatehouse: nao fechar sozinho por N segundos.
            POST /api/hold  {"seconds": 150}  ->  200 {"hold_seconds": 150}
        """
        if not self._autorizado(auth):
            print("[HOLD] Recusado: token invalido")
            self._send_json(client_sock, {"reason": "unauthorized"}, status=401)
            return
        try:
            segundos = self.relay.manter_aberto(json.loads(body)["seconds"])
        except (ValueError, KeyError, TypeError):
            self._send_json(client_sock, {"reason": "seconds invalido"}, status=400)
            return
        self._send_json(client_sock, {"hold_seconds": segundos})

    def _handle_automation(self, client_sock, auth, body):
        """
        Automacao do rele, comandada pelo SB Gatehouse (SBS-4686).
            POST /api/automation  {"enabled": false}  ->  200 {"enabled": false}
        """
        if not self._autorizado(auth):
            print("[AUTOMACAO] Recusado: token invalido")
            self._send_json(client_sock, {"reason": "unauthorized"}, status=401)
            return
        try:
            ligada = json.loads(body)["enabled"]
            if not isinstance(ligada, bool):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self._send_json(client_sock, {"reason": "enabled invalido"}, status=400)
            return
        gravou = self.relay.definir_automacao(ligada)
        print("[AUTOMACAO]", "ligada" if ligada else "desligada", "" if gravou else "(NAO gravou)")
        # Sem gravar, um reinicio desfaria o comando: responde erro e o gatehouse tenta de novo.
        self._send_json(client_sock, {"enabled": ligada} if gravou else {"reason": "save_error"},
                        status=200 if gravou else 500)

    def _handle_open(self, client_sock, auth, body):
        """
        Abertura manual comandada pelo SB Gatehouse (ADR 0011).
            POST /open  {"portaria": 1}  ->  200 {"opened": true}
        """
        if not self._autorizado(auth):
            print("[OPEN] Recusado: token invalido")
            self._send_json(client_sock, {"opened": False, "reason": "unauthorized"}, status=401)
            return

        success, message = self.relay.trigger_manual()
        print("[OPEN] Abertura manual do gatehouse:", message)
        self._send_json(client_sock, {"opened": success, "reason": None if success else message},
                        status=200 if success else 409)

    def _handle_open_if_closed(self, client_sock, auth):
        """
        Abertura pela placa, comandada pelo SB Gatehouse (SBS-5092). O corpo e ignorado.
            POST /api/open-if-closed  ->  200 {"opened": false, "reason": "already_open"}
        """
        if not self._autorizado(auth):
            print("[PLACA] Recusado: token invalido")
            self._send_json(client_sock, {"opened": False, "reason": "unauthorized"}, status=401)
            return

        motivo = self.relay.open_if_closed()
        print("[PLACA] Abertura pela placa:", motivo or "aberto")
        # Recusa prevista e 200; so a falha do rele e erro.
        self._send_json(client_sock, {"opened": motivo is None, "reason": motivo},
                        status=409 if motivo == "relay_error" else 200)

    # --- respostas ---

    def _send_file(self, client_sock, path, content_type="text/html; charset=utf-8"):
        """
        Envia o arquivo em blocos, direto do flash.

        Nunca carrega o conteudo inteiro na RAM. E o que permite servir 28KB de
        HTML num heap de ~190KB sem MemoryError por fragmentacao.
        """
        try:
            size = os.stat(path)[6]
        except Exception:
            # A UI vive no flash, nao mais embutida no main.py. Se a pasta wwwroot/
            # nao subiu para o dispositivo, um 404 seco nao diz o que houve.
            if path == INDEX_FILE:
                self._send_response(client_sock, 200, "text/html; charset=utf-8", FALLBACK_HTML)
            else:
                self._send_response(client_sock, 404, "text/plain", "404 Not Found")
            return
        self._send_headers(client_sock, 200, content_type, size)
        with open(path, "rb") as f:
            while True:
                chunk = f.read(512)
                if not chunk:
                    break
                client_sock.sendall(chunk)

    def _send_headers(self, client_sock, status, content_type, length):
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized",
                  404: "Not Found", 409: "Conflict"}.get(status, "OK")
        header = "HTTP/1.1 {} {}\r\nContent-Type: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n"
        client_sock.sendall(header.format(status, reason, content_type, length).encode("utf-8"))

    def _send_json(self, client_sock, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self._send_headers(client_sock, status, "application/json", len(body))
        client_sock.sendall(body)

    def _send_response(self, client_sock, status_code, content_type, body_text):
        body = body_text.encode("utf-8")
        self._send_headers(client_sock, status_code, content_type, len(body))
        client_sock.sendall(body)


def diagnostico(config, wifi, web_server, readers=()):
    """
    Estado de cada camada em um unico boot: sem isso, uma falha do servidor web
    e indistinguivel de uma falha de arquivo, de RAM ou de rede.
    """
    print("\n===== DIAGNOSTICO =====")

    print("Wi-Fi   :", wifi.state, "| IP", wifi.ip_address, "| modo", wifi.mode)
    if wifi.state != WIFI_CONECTADO:
        print("          ainda sem rede - o resto do sistema ja esta no ar")

    # A UI e servida do flash; sem o arquivo, GET / responde 404.
    try:
        tamanho = os.stat(INDEX_FILE)[6]
        print("UI      :", INDEX_FILE, "OK -", tamanho, "bytes")
    except Exception:
        print("UI      : FALTA", INDEX_FILE, "- envie a pasta wwwroot/ para o dispositivo")
        try:
            print("          raiz do flash:", os.listdir())
        except Exception:
            pass

    if requests is None:
        print("HTTP    : SEM CLIENTE - instale urequests (mpremote mip install urequests)")
        print("          sem ele nenhuma tag e consultada no servidor")
    else:
        print("HTTP    : cliente disponivel")
    print("Servidor:", config.get("server_base_url") + config.get("access_path"))

    for leitor in readers:
        if leitor.uart is None:
            print("LEITOR  : %-8s NAO INICIALIZOU (UART%d RX GP%d)"
                  % (leitor.direction, leitor.uart_id, leitor.rx_pin))
        else:
            print("LEITOR  : %-8s UART%d RX GP%d a %d bps"
                  % (leitor.direction, leitor.uart_id, leitor.rx_pin,
                     config.get("reader_baudrate", 115200)))
    if config.get("tag_debug", 0):
        print("          tag_debug LIGADO - cada frame imprime o HEX bruto")
        print("          calibre tag_offset/tag_trim comparando com uma tag conhecida")

    if web_server.server_socket is None:
        print("WEB     : NAO INICIOU - veja o erro de socket acima")
    else:
        print("WEB     : escutando em http://%s:%d" % (wifi.ip_address, web_server.port))

    print("RAM     :", gc.mem_free(), "bytes livres")
    print("=======================\n")


def main():
    gc.collect()

    print("Iniciando sistema Gate Automation...")

    config = ConfigManager()
    wifi = WifiManager(config)
    wifi.connect()
    sensors = SensorManager(config)
    relay = GateRelay(config, sensor_manager=sensors)
    relogio = Relogio()
    server_client = ServerClient(config, relogio=relogio)
    storage_manager = StorageManager(config) if StorageManager else None
    tag_mgr = TagManager(config, server_client, sensors, relay,
                         storage_manager=storage_manager, relogio=relogio)
    readers = [
        TagReader(config, config.get("reader_in_uart", 1),
                  config.get("reader_in_rx", 5), "entrada"),
        TagReader(config, config.get("reader_out_uart", 0),
                  config.get("reader_out_rx", 1), "saida"),
    ]
    web_server = WebServer(config, wifi, sensors, relay, tag_mgr, readers=readers)
    web_server.start()

    diagnostico(config, wifi, web_server, readers)

    last_sync = ticks_ms()

    wdt = None
    wdt_ms = int(config.get("watchdog_ms", 8000))
    if wdt_ms and WDT is not None:
        try:
            # O RP2040 satura em ~8,3s; pedir mais levanta excecao.
            wdt = WDT(timeout=min(wdt_ms, 8300))
            print("[WDT] watchdog armado em", min(wdt_ms, 8300), "ms")
        except Exception as exc:
            print("[WDT] nao foi possivel armar o watchdog:", exc)

    try:
        while True:
            if wdt is not None:
                wdt.feed()

            for leitor in readers:
                tag_code = leitor.poll()
                if tag_code:
                    print("Tag lida (%s):" % leitor.direction, tag_code)
                    tag_mgr.process_tag(tag_code, source="UART_RFID",
                                        direction=leitor.direction)

            # Fecha o portao quando o pulso expira (nao bloqueia o loop).
            relay.update()

            # Avanca a maquina de estados do Wi-Fi (uma transicao por volta).
            wifi.tick()

            web_server.poll()

            # Worker de sincronizacao da outbox.
            com_fila = bool(storage_manager and storage_manager.get_outbox())
            sync_interval = int(config.get(
                "outbox_sync_ms_com_fila" if com_fila else "outbox_sync_ms",
                2000 if com_fila else 10000))
            if ticks_diff(ticks_ms(), last_sync) > sync_interval:
                last_sync = ticks_ms()
                if wifi.mode == "STA" and wifi.is_connected and storage_manager:
                    outbox = storage_manager.get_outbox()
                    if outbox:
                        overflow = storage_manager.get_overflow_count()
                        item = outbox[0]
                        if server_client.sync_outbox_item(item, overflow_count=overflow):
                            storage_manager.remove_from_outbox([item.get("id")])
                            if overflow > 0:
                                storage_manager.reset_overflow_count()

                    # Associacao de pe que nao passa trafego: o isconnected()
                    # diz "conectado" e nada sai. Reassociar e a unica saida
                    # que o Pico tem sozinho, e e o que faltava para ele nao
                    # ficar dias parado esperando uma rede que nunca volta.
                    limite = int(config.get("server_falhas_para_reconectar", 10))
                    if limite and server_client.falhas_seguidas >= limite:
                        print("[WIFI] %d falhas seguidas de HTTP com o radio"
                              " conectado: reassociando." % server_client.falhas_seguidas)
                        server_client.falhas_seguidas = 0
                        wifi.reconfigurado()

            time.sleep(0.02)
    except KeyboardInterrupt:
        print("\nEncerrando sistema...")
    finally:
        # Sem isto a porta 80 fica presa ate um reset fisico, e o proximo
        # Run do MicroPico sobe sem servidor web.
        web_server.stop()


if __name__ == "__main__":
    main()
