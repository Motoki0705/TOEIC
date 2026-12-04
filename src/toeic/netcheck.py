"""起動前の確認: このパソコンで、アプリが通信の受け口（ポート）を開けるか。

開けないときは長いエラーの代わりに、原因と対処を日本語で返す。よくある原因は 2 つ:
- セキュリティソフト（ファイアウォール）が Python の通信を止めている。asyncio が内部で使う
  「自分自身との接続」（127.0.0.1 の一時ポート）すら開けず、WinError 10013 になる。
- ポート 8000 をほかのアプリが使っている／Windows が予約している。
"""

from __future__ import annotations

import errno
import socket
import sys

_IN_USE = {errno.EADDRINUSE, 10048}  # 10048 = WSAEADDRINUSE
_DENIED = {errno.EACCES, errno.EPERM, 10013}  # 10013 = WSAEACCES


def process_path() -> str:
    """いま動いている実行ファイル（セキュリティソフトで許可するもの）。venv の python.exe ではなく本体を返す。"""
    if sys.platform == "win32":
        import ctypes

        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf)):  # type: ignore[attr-defined]
            return buf.value
    return sys.executable


def _code(e: OSError) -> int | None:
    return getattr(e, "winerror", None) or e.errno


def _how_to_start(port: int) -> str:
    return f"start.bat --port {port + 1}（Linux・macOS は sh start.sh --port {port + 1}）"


def problem(host: str, port: int) -> str | None:
    """起動できない理由（日本語）。問題がなければ None。"""
    try:
        a, b = socket.socketpair()
        a.close()
        b.close()
    except OSError as e:
        return (
            "TOEIC Trainer を起動できません: セキュリティソフト（ファイアウォール）が、このアプリの通信を止めています。\n"
            "このアプリは、パソコンの中だけで使う通信（127.0.0.1）でブラウザとやり取りします。インターネットには公開しません。\n"
            "セキュリティソフトの設定（「ファイアウォール」「アプリの通信の許可」など）で、次のファイルを許可してから、もう一度起動してください。\n"
            f"  {process_path()}\n"
            "会社や学校のパソコンでは、管理している人に相談してください。\n"
            f"（詳しいエラー: {e}）"
        )
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    if sys.platform != "win32":
        # uvicorn（asyncio）と同じにする。直前に終了したサーバの TIME_WAIT を「使用中」と誤らないように
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((host, port))
    except OSError as e:
        code = _code(e)
        if code in _IN_USE:
            return (
                f"TOEIC Trainer を起動できません: ポート {port} をほかのアプリが使っています。\n"
                f"別のポートで起動してください（例: {_how_to_start(port)}）。"
            )
        if code in _DENIED:
            return (
                f"TOEIC Trainer を起動できません: ポート {port} を開くことが禁止されています"
                "（Windows が予約しているか、セキュリティソフトが止めています）。\n"
                f"別のポートで起動してみてください（例: {_how_to_start(port)}）。\n"
                "それでも起動しないときは、セキュリティソフトの設定で次のファイルの通信を許可してください。\n"
                f"  {process_path()}\n"
                f"（詳しいエラー: {e}）"
            )
        return f"TOEIC Trainer を起動できません: {host}:{port} を開けませんでした（{e}）"
    finally:
        s.close()
    return None
