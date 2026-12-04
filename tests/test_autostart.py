"""PC の起動時に起動する登録。OS ごとの登録内容と、状態の判定。"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

import pytest

from toeic import autostart, cli


def test_enable_disable_and_sync(fake_autostart):
    assert autostart.status().enabled is False
    autostart.enable("127.0.0.1", 8000)
    st = autostart.status("127.0.0.1", 8000)
    assert st.enabled and st.current
    # 別のポート（や更新前の古いフォルダー）を指していたら、起動したものに合わせる
    assert autostart.status("127.0.0.1", 8001).current is False
    assert autostart.sync("127.0.0.1", 8001) is True
    assert autostart.status("127.0.0.1", 8001).current
    assert autostart.sync("127.0.0.1", 8001) is False
    autostart.disable()
    assert autostart.status().enabled is False
    assert autostart.sync("127.0.0.1", 8000) is False  # オフのときは登録しない


def test_sync_keeps_entry_disabled_in_os(fake_autostart):
    autostart.enable("127.0.0.1", 8000)
    fake_autostart.off = True  # タスク マネージャーなどで無効にされた
    assert autostart.status("127.0.0.1", 8000).enabled is False
    assert autostart.sync("127.0.0.1", 8001) is False
    assert fake_autostart.value == "serve 127.0.0.1:8000"


def test_unsupported(fake_autostart):
    fake_autostart.unsupported = "使えません"
    assert autostart.supported() is False
    assert autostart.status().reason == "使えません"
    with pytest.raises(RuntimeError):
        autostart.enable()


def test_serve_args():
    assert autostart.serve_args("127.0.0.1", 8000) == ["-m", "toeic", "serve", "--background", "--port", "8000"]
    assert autostart.serve_args("0.0.0.0", 8001)[-2:] == ["--host", "0.0.0.0"]


def test_windows_command_uses_pythonw(tmp_path, monkeypatch):
    scripts = tmp_path / "My TOEIC" / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").touch()
    (scripts / "pythonw.exe").touch()
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    cmd = autostart.WindowsBackend().expected("127.0.0.1", 8000)
    assert cmd == f'"{scripts / "pythonw.exe"}" -m toeic serve --background --port 8000'


def test_wsl_command(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(sys, "executable", "/home/u/my dir/.venv/bin/python3")
    monkeypatch.setattr(autostart.getpass, "getuser", lambda: "u")
    cmd = autostart.WslBackend().expected("127.0.0.1", 8000)
    # wslg.exe は「--」より後ろをそのまま Linux のシェルに渡すので、後ろはシェルの引用にする
    assert cmd == (
        '"C:\\Program Files\\WSL\\wslg.exe" -d Ubuntu -u u -- '
        "'/home/u/my dir/.venv/bin/python3' -m toeic serve --background --port 8000"
    )


def test_wsl_needs_distro_name(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert "WSL_DISTRO_NAME" in autostart.WslBackend().reason()


def test_startup_approved_flag():
    assert autostart._approved_off(None) is False
    assert autostart._approved_off(bytes([2] + [0] * 11)) is False
    assert autostart._approved_off(bytes([3] + [0] * 11)) is True


def test_linux_desktop_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(sys, "executable", "/opt/toeic/.venv/bin/python3")
    b = autostart.LinuxBackend()
    assert b.reason() == ""
    assert b.read() == (None, False)
    value = b.expected("127.0.0.1", 8000)
    b.write(value)
    path = tmp_path / "cfg" / "autostart" / "toeic-trainer.desktop"
    assert path.read_text(encoding="utf-8") == value
    assert "Exec=/opt/toeic/.venv/bin/python3 -m toeic serve --background --port 8000\n" in value
    assert b.read() == (value, False)
    # デスクトップの「自動起動するアプリ」で無効にされた
    path.write_text(value.replace("X-GNOME-Autostart-enabled=true", "X-GNOME-Autostart-enabled=false"), encoding="utf-8")
    assert b.read()[1] is True
    b.delete()
    assert not path.exists()


def test_linux_needs_desktop(monkeypatch):
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(k, raising=False)
    assert autostart.LinuxBackend().reason()


def test_desktop_exec_quoting():
    assert autostart._desktop_arg("/usr/bin/python3") == "/usr/bin/python3"
    assert autostart._desktop_arg("/home/a b/python3") == '"/home/a b/python3"'
    # 引用の中の $ は \$、さらに文字列の規則で \ を重ねる。% は %%
    assert autostart._desktop_arg("/x/$y") == '"/x/\\\\$y"'
    assert autostart._desktop_arg("/x/100%") == "/x/100%%"


def test_macos_launch_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    b = autostart.MacBackend()
    b.write(b.expected("127.0.0.1", 8000))
    plist = plistlib.loads((tmp_path / "Library" / "LaunchAgents" / "local.toeic-trainer.plist").read_bytes())
    assert plist["RunAtLoad"] is True
    assert plist["ProgramArguments"] == [sys.executable, *autostart.serve_args("127.0.0.1", 8000)]
    assert b.read()[0] == b.expected("127.0.0.1", 8000)
    b.delete()
    assert b.read() == (None, False)


def test_background_log_goes_to_var(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    log = cli.config.VAR_DIR / "server.log"
    log.parent.mkdir(parents=True)
    log.write_text("x" * 1_000_001, encoding="utf-8")
    cfg = cli._log_to_file()
    try:
        print("起動しました")
        assert cfg["formatters"]["default"]["fmt"].startswith("%(asctime)s")
    finally:
        sys.stdout.close()
    assert log.read_text(encoding="utf-8") == "起動しました\n"
    assert log.with_name("server.log.1").stat().st_size == 1_000_001
