"""Testes do "manter aberto" (POST /api/hold). Roda no PC: python3 test_hold.py"""
import json
import sys
import time
import types

relogio = [0]
time.ticks_ms = lambda: relogio[0]
time.ticks_diff = lambda a, b: a - b
time.ticks_add = lambda a, b: a + b


class Pin:
    IN, OUT, PULL_UP, PULL_DOWN = 0, 1, 2, 3

    def __init__(self, *args, **kwargs):
        pass

    def value(self, *args):
        return 0


sys.modules["network"] = types.ModuleType("network")
sys.modules["machine"] = types.ModuleType("machine")
sys.modules["machine"].Pin = Pin
sys.modules["machine"].UART = object

import main  # noqa: E402


class Sensores:
    estado = main.GATE_ABERTO
    livre = True

    def get_gate_state(self):
        return self.estado

    def is_barrier_clear(self):
        return self.livre


def novo():
    relogio[0] = 0
    sensores = Sensores()
    return main.GateRelay({}, sensores), sensores


def passar(relay, segundos, renovar=False):
    for i in range(segundos * 2):
        if renovar and i % 120 == 0:
            relay.manter_aberto(150)
        relogio[0] += 500
        relay.update()


def test_sem_pedido_fecha_em_3_minutos():
    relay, _ = novo()
    passar(relay, 179)
    assert relay.trigger_count == 0
    passar(relay, 3)
    assert relay.trigger_count == 1


def test_renovado_segura_a_janela_inteira_e_vencido_volta_a_fechar():
    relay, _ = novo()
    passar(relay, 3600, renovar=True)
    assert relay.trigger_count == 0
    assert relay.get_status()["open_for_seconds"] is None  # o gatehouse fecha no fim
    # Servidor caiu: vence (ate 90s restantes) e conta os 180s do zero.
    passar(relay, 180)
    assert relay.trigger_count == 0
    passar(relay, 95)
    assert relay.trigger_count == 1


def test_ciclo_da_tag_nao_fecha_durante_a_janela():
    relay, sensores = novo()
    relay.start_auto_close_cycle()
    relay.manter_aberto(150)
    sensores.livre = False
    passar(relay, 5)
    sensores.livre = True
    passar(relay, 100)
    assert relay.trigger_count == 0
    assert relay.auto_close_state == main.CYCLE_IDLE


def test_pulso_de_fechar_encerra_o_pedido():
    relay, sensores = novo()
    relay.manter_aberto(150)
    assert relay.trigger_manual()[0]
    assert relay.get_status()["hold_seconds"] == 0
    assert relay.auto_close_state == main.CYCLE_CLOSING


def test_obstaculo_para_e_reabre_mesmo_com_pedido():
    relay, sensores = novo()
    relay.trigger_manual()
    relay.manter_aberto(150)
    passar(relay, 6)
    sensores.livre = False
    passar(relay, 1)
    assert relay.trigger_count == 2  # parou
    passar(relay, 12)
    assert relay.trigger_count == 3  # reabriu


def test_pulso_de_abrir_mantem_o_pedido():
    relay, sensores = novo()
    sensores.estado = main.GATE_FECHADO
    relay.manter_aberto(150)
    relay.trigger_manual()
    assert relay.get_status()["hold_seconds"] == 150


def test_rota():
    relay, _ = novo()
    web = main.WebServer.__new__(main.WebServer)
    web.relay, web.config = relay, {"open_token": "segredo"}
    respostas = []
    web._send_json = lambda sock, dados, status=200: respostas.append((status, dados))

    def pedir(body, auth="segredo"):
        web._read_request = lambda sock: ("POST", "/api/hold", auth, body)
        web.handle_client(None)
        return respostas[-1]

    assert pedir('{"seconds": 150}', auth="")[0] == 401
    assert relay.get_status()["hold_seconds"] == 0
    for ruim in ("", "{}", "[]", '{"seconds": null}', '{"seconds": "x"}'):
        assert pedir(ruim)[0] == 400, ruim
    assert pedir('{"seconds": 150}') == (200, {"hold_seconds": 150})
    assert pedir('{"seconds": 99999}') == (200, {"hold_seconds": 300})
    assert pedir('{"seconds": 0}') == (200, {"hold_seconds": 0})
    json.dumps(relay.get_status())


if __name__ == "__main__":
    for nome, teste in list(globals().items()):
        if nome.startswith("test_"):
            teste()
            print("ok", nome)
