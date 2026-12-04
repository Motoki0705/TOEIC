"""PC の起動時（ログイン時）に TOEIC Trainer を裏で起動する登録。

起動するのは `python -m toeic serve --background`（ブラウザは開かず、ログは var/server.log）。
登録の有無は OS 側を正とする（タスク マネージャーなどで無効にされたら、オフとして表示する）。

- Windows: HKCU の Run に pythonw.exe で登録する（黒い画面は出ない）
- WSL: Windows 側の同じ Run に wslg.exe 経由で登録する（WSL は Windows にログインしても自動では起動しないため）
- Linux: ~/.config/autostart/toeic-trainer.desktop（デスクトップ環境にログインしたとき）
- macOS: ~/Library/LaunchAgents/local.toeic-trainer.plist
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from toeic import config

NAME = "TOEIC Trainer"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# タスク マネージャーの「スタートアップ アプリ」で無効にすると、ここに同じ名前の値ができる（先頭のバイトが奇数なら無効）
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
WSLG = r"C:\Program Files\WSL\wslg.exe"
DESKTOP_FILE = "toeic-trainer.desktop"
LAUNCHD_LABEL = "local.toeic-trainer"


@dataclass
class Status:
    supported: bool
    enabled: bool = False  # 登録があり、OS 側で無効にされていない
    current: bool = False  # 登録がこのフォルダー・このポートで起動する内容になっている
    where: str = ""  # 登録先（画面に出す）
    command: str = ""  # PC の起動時に実行するコマンド
    reason: str = ""  # 使えないときの理由


def serve_args(host: str, port: int) -> list[str]:
    """PC の起動時に python の後ろに付ける引数。"""
    args = ["-m", "toeic", "serve", "--background", "--port", str(port)]
    if host != "127.0.0.1":
        args += ["--host", host]
    return args


class Backend(Protocol):
    where: str

    def reason(self) -> str: ...  # 使えないときの理由（使えるなら空）
    def expected(self, host: str, port: int) -> str: ...  # 登録する内容
    def command(self, host: str, port: int) -> str: ...  # 画面に出すコマンド
    def read(self) -> tuple[str | None, bool]: ...  # (登録されている内容, OS 側で無効にされているか)
    def write(self, value: str) -> None: ...
    def delete(self) -> None: ...


def _backend() -> Backend | None:
    if sys.platform == "win32":
        return WindowsBackend()
    if sys.platform == "darwin":
        return MacBackend()
    if sys.platform.startswith("linux"):
        return WslBackend() if _is_wsl() else LinuxBackend()
    return None


def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def supported() -> bool:
    b = _backend()
    return b is not None and not b.reason()


def status(host: str = "127.0.0.1", port: int = 8000) -> Status:
    b = _backend()
    if b is None:
        return Status(False, reason="この OS では使えません")
    if reason := b.reason():
        return Status(False, where=b.where, reason=reason)
    value, off = b.read()
    return Status(
        True,
        enabled=value is not None and not off,
        current=value == b.expected(host, port),
        where=b.where,
        command=b.command(host, port),
    )


def enable(host: str = "127.0.0.1", port: int = 8000) -> None:
    b = _require()
    b.write(b.expected(host, port))


def disable() -> None:
    _require().delete()


def sync(host: str, port: int) -> bool:
    """登録が別のフォルダー（更新前の古いフォルダーなど）やポートを指していたら、いま起動したものに合わせる。"""
    if not supported():
        return False
    st = status(host, port)
    if st.enabled and not st.current:
        enable(host, port)
        return True
    return False


def _require() -> Backend:
    b = _backend()
    if b is None:
        raise RuntimeError("この OS では使えません")
    if reason := b.reason():
        raise RuntimeError(reason)
    return b


def _approved_off(data: bytes | None) -> bool:
    return bool(data) and data[0] % 2 == 1  # type: ignore[index]


# --------------------------------------------------------------------------- Windows


class WindowsBackend:
    where = "Windows のスタートアップ（タスク マネージャーの「スタートアップ アプリ」）"

    def reason(self) -> str:
        return ""

    def expected(self, host: str, port: int) -> str:
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")  # コンソールのない python。黒い画面を出さない
        return subprocess.list2cmdline([str(pythonw if pythonw.exists() else exe), *serve_args(host, port)])

    def command(self, host: str, port: int) -> str:
        return self.expected(host, port)

    def read(self) -> tuple[str | None, bool]:
        import winreg

        def get(key: str) -> object | None:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                    return winreg.QueryValueEx(k, NAME)[0]
            except OSError:
                return None

        run = get(RUN_KEY)
        approved = get(APPROVED_KEY)
        return (run if isinstance(run, str) else None), _approved_off(approved if isinstance(approved, bytes) else None)

    def write(self, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, value)
        self._delete(APPROVED_KEY)  # タスク マネージャーで無効にされていたら有効に戻す

    def delete(self) -> None:
        self._delete(RUN_KEY)
        self._delete(APPROVED_KEY)

    @staticmethod
    def _delete(key: str) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, NAME)
        except FileNotFoundError:
            pass


# --------------------------------------------------------------------------- WSL


class WslBackend:
    """WSL の中のアプリを、Windows にログインしたときに wslg.exe で起動する（wslg.exe はウィンドウを出さない）。

    レジストリは PowerShell で読み書きする（reg.exe の出力は Windows の文字コードになり、日本語のパスが化ける）。
    """

    where = "Windows のスタートアップ（WSL の中のアプリを起動します）"

    def __init__(self) -> None:
        self.distro = os.environ.get("WSL_DISTRO_NAME", "")

    def reason(self) -> str:
        if not self.distro:
            return "WSL のディストリビューション名（WSL_DISTRO_NAME）がわかりません"
        if not self._win_exists(WSLG):
            return "wslg.exe が見つかりません（Microsoft Store 版の WSL に更新すると使えます: wsl --update）"
        if not self._powershell():
            return "Windows の PowerShell を呼び出せません（WSL の Windows 連携が無効です）"
        return ""

    def expected(self, host: str, port: int) -> str:
        # wslg.exe は「--」より後ろをそのまま Linux のシェルに渡す
        linux = shlex.join([sys.executable, *serve_args(host, port)])
        return subprocess.list2cmdline([WSLG, "-d", self.distro, "-u", getpass.getuser()]) + " -- " + linux

    def command(self, host: str, port: int) -> str:
        return self.expected(host, port)

    def read(self) -> tuple[str | None, bool]:
        out = self._ps(
            f"$r = (Get-ItemProperty -LiteralPath 'HKCU:\\{RUN_KEY}' -ErrorAction SilentlyContinue).'{NAME}'\n"
            f"$a = (Get-ItemProperty -LiteralPath 'HKCU:\\{APPROVED_KEY}' -ErrorAction SilentlyContinue).'{NAME}'\n"
            "$b = $null; if ($a -is [byte[]]) { $b = [Convert]::ToBase64String($a) }\n"
            "@{ run = $r; approved = $b } | ConvertTo-Json -Compress\n"
        )
        data = json.loads(out)
        run = data.get("run")
        approved = base64.b64decode(data["approved"]) if data.get("approved") else None
        return (run if isinstance(run, str) else None), _approved_off(approved)

    def write(self, value: str) -> None:
        # 値は環境変数で渡す（引用符やパスの日本語をコマンドラインに埋め込まない）
        self._ps(
            f"New-ItemProperty -LiteralPath 'HKCU:\\{RUN_KEY}' -Name '{NAME}' -Value $env:TOEIC_RUN"
            " -PropertyType String -Force | Out-Null\n"
            f"Remove-ItemProperty -LiteralPath 'HKCU:\\{APPROVED_KEY}' -Name '{NAME}' -ErrorAction SilentlyContinue\n",
            env={"TOEIC_RUN": value},
        )

    def delete(self) -> None:
        self._ps(
            f"Remove-ItemProperty -LiteralPath 'HKCU:\\{RUN_KEY}' -Name '{NAME}' -ErrorAction SilentlyContinue\n"
            f"Remove-ItemProperty -LiteralPath 'HKCU:\\{APPROVED_KEY}' -Name '{NAME}' -ErrorAction SilentlyContinue\n"
        )

    @staticmethod
    def _win_exists(win_path: str) -> bool:
        try:
            linux = subprocess.run(["wslpath", "-u", win_path], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return False
        return bool(linux) and Path(linux).exists()

    @staticmethod
    def _powershell() -> str | None:
        found = shutil.which("powershell.exe")
        if found:
            return found
        fallback = Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
        return str(fallback) if fallback.exists() else None

    def _ps(self, script: str, env: dict[str, str] | None = None) -> str:
        ps = self._powershell()
        if not ps:
            raise RuntimeError("Windows の PowerShell を呼び出せません")
        full = (
            "$ErrorActionPreference = 'Stop'\n$ProgressPreference = 'SilentlyContinue'\n"
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + script
            # 最後のコマンドが（無視してよい）失敗だと終了コードが 1 になるので、最後まで来たら 0 で終える
            + "\nexit 0\n"
        )
        encoded = base64.b64encode(full.encode("utf-16-le")).decode("ascii")
        penv = dict(os.environ)
        if env:  # WSLENV に名前を書いた環境変数だけが Windows 側に渡る
            penv.update(env)
            penv["WSLENV"] = ":".join([*filter(None, [os.environ.get("WSLENV")]), *env])
        last = ""
        for _ in range(3):  # WSL と Windows の連携はまれに一時的に失敗する
            try:
                r = subprocess.run(
                    [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", env=penv, timeout=30,
                )
            except (OSError, subprocess.SubprocessError) as e:
                last = str(e)
                continue
            if r.returncode == 0:
                return r.stdout.strip().lstrip("\ufeff")
            last = re.sub(r"#< CLIXML|<[^>]+>|_x000D__x000A_", " ", r.stderr or r.stdout).strip()
        raise RuntimeError(f"Windows のスタートアップを読み書きできませんでした: {last[:300]}")


# --------------------------------------------------------------------------- Linux


def _desktop_arg(arg: str) -> str:
    """デスクトップ エントリの Exec に書く 1 引数（freedesktop の引用規則）。"""
    if arg and not any(c in arg for c in " \t\n\"'\\><~|&;$*?#()`"):
        out = arg
    else:
        out = '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'
    return out.replace("\\", "\\\\").replace("%", "%%")


class LinuxBackend:
    def __init__(self) -> None:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.path = base / "autostart" / DESKTOP_FILE
        self.where = str(self.path).replace(str(Path.home()), "~", 1)

    def reason(self) -> str:
        if not any(os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP")):
            return "デスクトップ環境が見つかりません（デスクトップにログインしたときに起動する仕組みです）"
        return ""

    def expected(self, host: str, port: int) -> str:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={NAME}\n"
            "Comment=TOEIC Trainer を裏で起動する（ブラウザで http://127.0.0.1:" + str(port) + " を開いて使う）\n"
            "Exec=" + " ".join(_desktop_arg(a) for a in [sys.executable, *serve_args(host, port)]) + "\n"
            f"Path={config.ROOT}\n"
            "Terminal=false\n"
            "NoDisplay=true\n"
            "X-GNOME-Autostart-enabled=true\n"
        )

    def command(self, host: str, port: int) -> str:
        return shlex.join([sys.executable, *serve_args(host, port)])

    def read(self) -> tuple[str | None, bool]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return None, False
        lines = {line.strip().replace(" ", "") for line in text.splitlines()}
        return text, bool(lines & {"Hidden=true", "X-GNOME-Autostart-enabled=false"})

    def write(self, value: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(value, encoding="utf-8")

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- macOS


class MacBackend:
    def __init__(self) -> None:
        self.path = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        self.where = str(self.path).replace(str(Path.home()), "~", 1)

    def reason(self) -> str:
        return ""

    def expected(self, host: str, port: int) -> str:
        plist = {
            "Label": LAUNCHD_LABEL,
            "ProgramArguments": [sys.executable, *serve_args(host, port)],
            "WorkingDirectory": str(config.ROOT),
            "RunAtLoad": True,
        }
        return plistlib.dumps(plist).decode("utf-8")

    def command(self, host: str, port: int) -> str:
        return shlex.join([sys.executable, *serve_args(host, port)])

    def read(self) -> tuple[str | None, bool]:
        try:
            return self.path.read_text(encoding="utf-8"), False
        except OSError:
            return None, False

    def write(self, value: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(value, encoding="utf-8")

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)
