import errno

import pytest

from examples.flight_booking import run_demo


class FakeSocket:
    def __init__(self, occupied_ports):
        self.occupied_ports = occupied_ports

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def bind(self, address):
        if address[1] in self.occupied_ports:
            raise OSError(errno.EADDRINUSE, "already bound")


def test_runner_rejects_port_used_by_another_demo_process(monkeypatch):
    monkeypatch.setattr(run_demo.socket, "socket", lambda *_args: FakeSocket({8082}))

    with pytest.raises(SystemExit, match="versioni diverse"):
        run_demo.ensure_demo_ports_available((8082,))


def test_runner_accepts_free_port(monkeypatch):
    monkeypatch.setattr(run_demo.socket, "socket", lambda *_args: FakeSocket(set()))

    run_demo.ensure_demo_ports_available((8082,))
