"""复用本机 Chrome 已登录的会话。

两条路，都不需要用户重新登录：

1. `cookies_from_chrome()` —— 从 Chrome 的 Cookies 库读出并解密 x.com 的 cookie。
   macOS 上 Chrome 用 Keychain 里的 "Chrome Safe Storage" 派生 AES 密钥，
   v10/v11 前缀即 AES-128-CBC；新版还会在明文前拼 32 字节的域名哈希，需要剥掉。
2. `attach_cdp()` —— 接管一个带 --remote-debugging-port 启动的 Chrome。
   这条更接近"真人浏览"，被风控拦的概率更低。

只在用户本机、用户明确授权的前提下使用；不写入、不上传、不打印任何 cookie 值。
"""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

CHROME_DIR = Path.home() / "Library/Application Support/Google/Chrome"


def _safe_storage_key() -> bytes | None:
    """macOS Keychain 里 Chrome 的加密口令。取不到就返回 None，不静默降级。"""
    try:
        out = subprocess.check_output(
            ["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage"],
            stderr=subprocess.DEVNULL, timeout=20)
        return out.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def _decrypt_bytes(value: bytes, key: bytes) -> bytes:
    """解密成 bytes。域名哈希的剥离必须在解码之前做，否则二进制前缀会被破坏。"""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    iv = b" " * 16
    if value[:3] in (b"v10", b"v11"):
        value = value[3:]
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    raw = dec.update(value) + dec.finalize()
    if raw and 0 < raw[-1] <= 16:
        raw = raw[:-raw[-1]]
    return raw


def cookies_from_chrome(domains: tuple[str, ...] = ("x.com",),
                        profile: str = "Default") -> list[dict]:
    """返回可直接喂给 Playwright 的 cookie 列表；失败时返回空列表并说明原因。"""
    pw = _safe_storage_key()
    if not pw:
        print("读取 Chrome 密钥失败（Keychain 未授权）。可改用 --cdp 或 login x。",
              file=sys.stderr)
        return []
    key = hashlib.pbkdf2_hmac("sha1", pw, b"saltysalt", 1003, 16)

    src = CHROME_DIR / profile / "Cookies"
    if not src.exists():
        print(f"找不到 Chrome cookie 库：{src}", file=sys.stderr)
        return []

    tmp = Path(tempfile.mkdtemp(prefix="ck-")) / "Cookies"
    shutil.copy2(src, tmp)  # 复制一份，避免锁住正在运行的 Chrome
    out: list[dict] = []
    try:
        con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        rows = con.execute(
            "select host_key, name, encrypted_value, path, expires_utc from cookies"
        ).fetchall()
        con.close()
    except sqlite3.Error as e:
        print(f"读取 cookie 库失败：{e}", file=sys.stderr)
        return []
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)

    for host, name, enc, path, expires in rows:
        if not any(d in host for d in domains):
            continue
        try:
            raw = _decrypt_bytes(enc, key)
        except Exception:  # noqa: BLE001 - 单条坏了不影响其它
            continue
        # 新版 Chrome 在明文前拼了 32 字节的域名哈希
        if raw[:32] == hashlib.sha256(host.encode()).digest():
            raw = raw[32:]
        value = raw.decode("utf-8", "replace").strip("\x00")
        if not value or any(ord(ch) < 32 for ch in value):
            continue
        item = {"name": name, "value": value, "domain": host,
                "path": path or "/", "secure": True}
        # Chrome 存的是 1601 起的微秒；小于等于 0 的当作会话 cookie
        try:
            ts = int(expires or 0) / 1_000_000 - 11644473600
        except (TypeError, ValueError):
            ts = 0
        if ts > 0:
            item["expires"] = int(ts)
        out.append(item)
    return out


def has_x_session(cookies: list[dict]) -> bool:
    names = {c["name"] for c in cookies}
    return "auth_token" in names and "ct0" in names


def chrome_debug_hint() -> str:
    return (
        "要用你自己的 Chrome 会话抓 X，二选一：\n"
        "  A) 直接读本机 Chrome 的登录态：--from-chrome\n"
        "  B) 用可调试端口启动 Chrome（保留登录）：\n"
        "     '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' "
        "--remote-debugging-port=9222\n"
        "     然后 --cdp http://127.0.0.1:9222"
    )
