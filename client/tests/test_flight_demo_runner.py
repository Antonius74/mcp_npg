import pytest

from examples.flight_booking import run_demo


class FakeSocket:
    def __init__(self, occupied_ports):
        self.occupied_ports = occupied_ports

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def connect_ex(self, address):
        return 0 if address[1] in self.occupied_ports else 61


def test_runner_rejects_port_used_by_another_demo_process(monkeypatch):
    monkeypatch.setattr(run_demo.socket, "socket", lambda *_args: FakeSocket({8082}))

    with pytest.raises(SystemExit, match="versioni diverse"):
        run_demo.ensure_demo_ports_available((8082,))


def test_runner_accepts_free_port(monkeypatch):
    monkeypatch.setattr(run_demo.socket, "socket", lambda *_args: FakeSocket(set()))

    run_demo.ensure_demo_ports_available((8082,))


def test_demo_gateway_order_id_respects_nexi_recommended_length():
    order_id = run_demo.new_gateway_order_id()
    assert len(order_id) == 18
    assert order_id.startswith("FL")
    assert order_id.isalnum()
