"""Testes da abertura pela placa (POST /api/open-if-closed). Roda no PC: python3 test_open_if_closed.py"""
from test_hold import main, novo, passar


def rota(relay, token="segredo"):
    web = main.WebServer.__new__(main.WebServer)
    web.relay, web.config = relay, {"open_token": token}
    respostas = []
    web._send_json = lambda sock, dados, status=200: respostas.append((status, dados))

    def pedir(auth="segredo", path="/api/open-if-closed"):
        web._read_request = lambda sock: ("POST", path, auth, "[]")
        web.handle_client(None)
        return respostas[-1]

    return pedir


def recusado(motivo):
    return 200, {"opened": False, "reason": motivo}


ABRIU = (200, {"opened": True, "reason": None})


def fechado():
    relay, sensores = novo()
    sensores.estado = main.GATE_FECHADO
    return relay, sensores, rota(relay)


def test_fechado_abre_e_inicia_o_ciclo_da_tag():
    relay, sensores, pedir = fechado()
    assert pedir() == ABRIU
    assert relay.trigger_count == 1
    assert relay.auto_close_state == main.CYCLE_WAITING_VEHICLE
    # Ninguem passou: fecha sozinho pelo tempo limite do ciclo.
    sensores.estado = main.GATE_ABERTO
    passar(relay, 61)
    assert relay.trigger_count == 2
    assert relay.auto_close_state == main.CYCLE_CLOSING


def test_aberto_em_movimento_e_sem_sensor_nao_pulsam():
    for estado, motivo in ((main.GATE_ABERTO, "already_open"), (main.GATE_MOVIMENTO, "in_motion"),
                           (main.GATE_INDISPONIVEL, "sensor_fault")):
        relay, sensores, pedir = fechado()
        sensores.estado = estado
        assert pedir() == recusado(motivo), estado
        assert relay.trigger_count == 0
        assert relay.auto_close_state == main.CYCLE_IDLE


def test_pulso_em_curso_nao_pulsa_de_novo():
    relay, _, pedir = fechado()
    assert pedir() == ABRIU
    assert pedir() == recusado("busy")
    assert relay.trigger_count == 1


def test_reacao_a_obstaculo_nao_recebe_pulso_no_meio():
    for etapa in (main.CYCLE_OBSTACLE_RELEASE, main.CYCLE_OBSTACLE_STOPPED, main.CYCLE_OBSTACLE_PAUSE):
        relay, _, pedir = fechado()
        relay.auto_close_state = etapa
        assert pedir() == recusado("busy"), etapa
        assert relay.trigger_count == 0


def test_barreira_ocupada_nao_pulsa():
    relay, sensores, pedir = fechado()
    sensores.livre = False
    assert pedir() == recusado("blocked")
    assert relay.trigger_count == 0


def test_aberto_reinicia_o_tempo_maximo():
    relay, sensores, pedir = fechado()
    sensores.estado = main.GATE_ABERTO
    passar(relay, 170)
    assert pedir() == recusado("already_open")
    passar(relay, 170)
    assert relay.trigger_count == 0
    passar(relay, 15)
    assert relay.trigger_count == 1


def test_token():
    relay, _, pedir = fechado()
    for errado in ("", "outro"):
        assert pedir(auth=errado) == (401, {"opened": False, "reason": "unauthorized"})
    assert relay.trigger_count == 0
    assert rota(relay, token="")(auth="") == ABRIU


def test_erro_no_rele_nao_responde_que_abriu():
    relay, _, pedir = fechado()
    relay.trigger_open = lambda: (False, "Erro no rele: pino")
    assert pedir() == (409, {"opened": False, "reason": "relay_error"})
    assert relay.auto_close_state == main.CYCLE_IDLE


def test_open_continua_alternando():
    relay, sensores, pedir = fechado()
    sensores.estado = main.GATE_ABERTO
    assert pedir(path="/open") == ABRIU
    assert relay.auto_close_state == main.CYCLE_CLOSING


if __name__ == "__main__":
    for nome, teste in list(globals().items()):
        if nome.startswith("test_"):
            teste()
            print("ok", nome)
