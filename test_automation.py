"""Testes da automacao desligada em eventos (POST /api/automation). Roda no PC: python3 test_automation.py"""
import json
import os
import tempfile

from test_hold import Sensores, main, passar, relogio


def novo():
    relogio[0] = 0
    arquivo = os.path.join(tempfile.mkdtemp(), "config.json")
    config = main.ConfigManager(arquivo)
    sensores = Sensores()
    sensores.get_all_status = lambda: {}
    return main.GateRelay(config, sensores), sensores, config


def servidor(relay, config, token="segredo"):
    config.update({"open_token": token})
    web = main.WebServer.__new__(main.WebServer)
    web.relay, web.config, web.sensors, web.readers = relay, config, relay.sensor_manager, []
    web.tags = None
    web.wifi = type("Wifi", (), {"get_status": lambda self: {}})()
    respostas = []
    web._send_json = lambda sock, dados, status=200: respostas.append((status, dados))

    def pedir(method, path, body="", auth="segredo"):
        web._read_request = lambda sock: (method, path, auth, body)
        web.handle_client(None)
        return respostas[-1]

    return pedir


def test_desligada_nao_fecha_por_tempo_e_religar_conta_do_zero():
    relay, _, _ = novo()
    passar(relay, 170)
    relay.definir_automacao(False)
    passar(relay, 7200)
    assert relay.trigger_count == 0
    relay.definir_automacao(True)
    passar(relay, 179)
    assert relay.trigger_count == 0
    passar(relay, 3)
    assert relay.trigger_count == 1


def test_desligar_abandona_o_ciclo_em_qualquer_etapa():
    for etapa in range(main.CYCLE_WAITING_VEHICLE, main.CYCLE_OBSTACLE_RELEASE + 1):
        relay, sensores, _ = novo()
        relay.auto_close_state, relay.auto_close_timeout_at = etapa, 1000
        relay.definir_automacao(False)
        for livre in (False, True):
            sensores.livre = livre
            passar(relay, 200)
        assert relay.trigger_count == 0, etapa


def test_desligar_no_meio_do_pulso_solta_o_rele():
    relay, _, _ = novo()
    relay.trigger_close_pulse()
    relay.definir_automacao(False)
    passar(relay, 6)
    assert not relay.is_busy
    assert relay.trigger_count == 1


def test_manual_pulsa_e_a_barreira_nao_reage():
    relay, sensores, _ = novo()
    relay.definir_automacao(False)
    assert relay.trigger_manual()[0]
    sensores.livre = False
    passar(relay, 60)
    assert relay.trigger_count == 1


def test_placa_nao_pulsa():
    relay, sensores, _ = novo()
    sensores.estado = main.GATE_FECHADO
    relay.definir_automacao(False)
    assert relay.open_if_closed() == "automation_off"
    assert relay.trigger_count == 0


def test_tag_e_registrada_sem_pulsar():
    relay, sensores, config = novo()
    sensores.estado = main.GATE_FECHADO
    servidor_sbs = type("S", (), {"check_tag": lambda self, tag, direction: (True, {}, "online_success")})()
    tags = main.TagManager(config, servidor_sbs, sensores, relay)
    relay.definir_automacao(False)
    log = tags.process_tag("01AA")
    assert log["authorized"] and not log["gate_triggered"]
    assert tags.get_logs() == [log]
    assert relay.trigger_count == 0
    relay.definir_automacao(True)
    assert tags.process_tag("01AA")["gate_triggered"]


def test_estado_sobrevive_a_reinicio():
    relay, sensores, config = novo()
    assert relay.automacao_ligada()
    relay.definir_automacao(False)
    assert not main.GateRelay(main.ConfigManager(config.filepath), sensores).automacao_ligada()


def test_rota():
    relay, _, config = novo()
    pedir = servidor(relay, config)
    rota = "/api/automation"
    assert pedir("POST", rota, '{"enabled": false}', auth="")[0] == 401
    for ruim in ("", "{}", "[]", '{"enabled": null}', '{"enabled": 0}', '{"enabled": "false"}'):
        assert pedir("POST", rota, ruim)[0] == 400, ruim
    assert relay.automacao_ligada()
    assert pedir("POST", rota, '{"enabled": false}') == (200, {"enabled": False})
    assert pedir("GET", "/api/status")[1]["automation"] == {"enabled": False}
    # Formulario de configuracoes aberto antes do evento nao religa.
    assert pedir("POST", "/api/config", json.dumps({"automation_enabled": 1, "server_timeout": 7}))[0] == 200
    assert not relay.automacao_ligada() and config.get("server_timeout") == 7
    assert pedir("POST", rota, '{"enabled": true}') == (200, {"enabled": True})
    config.save = lambda: False
    assert pedir("POST", rota, '{"enabled": false}')[0] == 500
    assert not relay.automacao_ligada()  # vale ja, mesmo sem gravar


if __name__ == "__main__":
    for nome, teste in list(globals().items()):
        if nome.startswith("test_"):
            teste()
            print("ok", nome)
