"""起動前の確認（セキュリティソフトに止められた・ポートが使われている）。"""

import socket

from toeic import netcheck


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_no_problem_on_free_port():
    assert netcheck.problem("127.0.0.1", _free_port()) is None


def test_port_in_use():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        msg = netcheck.problem("127.0.0.1", port)
    assert msg is not None and "ほかのアプリが使っています" in msg and f"--port {port + 1}" in msg


def test_blocked_by_security_software(monkeypatch):
    # Windows でセキュリティソフトに止められると、asyncio が内部で使う socketpair が WinError 10013 になる
    def blocked():
        raise PermissionError(13, "アクセス許可で禁じられた方法でソケットにアクセスしようとしました。")

    monkeypatch.setattr(netcheck.socket, "socketpair", blocked)
    msg = netcheck.problem("127.0.0.1", _free_port())
    assert msg is not None and "セキュリティソフト" in msg and netcheck.process_path() in msg


def test_serve_shows_reason_instead_of_traceback(monkeypatch):
    from typer.testing import CliRunner

    from toeic import cli

    monkeypatch.setattr(cli, "_is_running", lambda url: False)
    monkeypatch.setattr(netcheck, "problem", lambda host, port: "TOEIC Trainer を起動できません: テスト")
    r = CliRunner().invoke(cli.app, ["serve", "--port", "8799"])
    assert r.exit_code == 1
    assert "起動できません: テスト" in r.output
