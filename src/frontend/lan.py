"""局域网唯一连接通道：本机物理局域网 IP 识别、持久化密钥鉴权与 HMAC UDP 自动发现。

设计约束：
1. 仅保留局域网连接方式（默认固定 HTTP 8765 / UDP 发现 8766，禁止随机跳端口）。
2. 所有业务 API 强制校验 PHM_LAN_KEY（支持 Header 或 HttpOnly 会话 Cookie）。
3. UDP 自动发现要求请求携带基于 PHM_LAN_KEY 的 HMAC-SHA256 签名，未持密钥的扫描包静默丢弃。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import threading
import time
from uuid import uuid4

from src.core.logger import get_logger

logger = get_logger(__name__)

DEFAULT_LAN_PORT = 8765
DEFAULT_DISCOVERY_PORT = 8766
SESSION_COOKIE_NAME = "phm_lan_session"

_VIRTUAL_ADAPTER_KEYWORDS = (
    "vethernet",
    "wsl",
    "hyper-v",
    "docker",
    "vmware",
    "virtualbox",
    "vbox",
    "clash",
    "mihomo",
    "sing-box",
    "tun",
    "tap",
    "tailscale",
    "zerotier",
    "loopback",
)


def _private_lan_rank(ip_str: str) -> int | None:
    """对 RFC 1918 私有局域网地址按常见家用/工业路由器网段优先级打分；非私网地址返回 None。"""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return None
    if not isinstance(addr, ipaddress.IPv4Address):
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return None
    octets = ip_str.split(".")
    first, second = int(octets[0]), int(octets[1])
    if first == 192 and second == 168:
        return 0
    if first == 10:
        return 1
    if first == 172 and 16 <= second <= 31:
        return 2
    return None


def detect_lan_ip() -> str:
    """识别本机真实局域网 IPv4 地址，排除代理 TUN 与虚拟网卡地址。"""
    candidates: list[tuple[int, str]] = []

    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["ipconfig"],
                capture_output=True,
                timeout=2.5,
                check=False,
            )
            enc = "mbcs" if hasattr(os, "device_encoding") else "utf-8"
            stdout_text = proc.stdout.decode(enc, errors="ignore")
            adapter_header = ""
            for raw_line in stdout_text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
                    adapter_header = line.lower()
                    continue
                if any(kw in adapter_header for kw in _VIRTUAL_ADAPTER_KEYWORDS):
                    continue
                if "ipv4" in line.lower() or "ip address" in line.lower():
                    match = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", line)
                    if match:
                        ip_val = match.group(1)
                        rank = _private_lan_rank(ip_val)
                        if rank is not None:
                            candidates.append((rank, ip_val))
        except Exception:
            pass

    try:
        _, _, host_ips = socket.gethostbyname_ex(socket.gethostname())
        for ip_val in host_ips:
            rank = _private_lan_rank(ip_val)
            if rank is not None:
                candidates.append((rank + 10, ip_val))
    except Exception:
        pass

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]
    return "127.0.0.1"


def load_or_create_lan_key(project_root: Path) -> str:
    """读取环境变量 PHM_LAN_KEY；若未配置则在 data/.lan_key 生成并持久化唯一密钥。"""
    env_key = os.getenv("PHM_LAN_KEY", "").strip()
    if len(env_key) >= 8:
        return env_key

    key_file = project_root / "data" / ".lan_key"
    if key_file.is_file():
        saved = key_file.read_text(encoding="utf-8").strip()
        if len(saved) >= 8:
            return saved

    key_file.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_urlsafe(18)
    key_file.write_text(generated + "\n", encoding="utf-8")
    logger.info("已自动生成新的局域网访问密钥并持久化至 %s", key_file)
    return generated


def save_lan_key(key_dir: Path, new_key: str) -> str:
    """持久化新的局域网访问密钥（至少 8 位）。"""
    cleaned = (new_key or "").strip()
    if len(cleaned) < 8:
        raise ValueError("访问密钥长度至少为 8 位")
    key_dir.mkdir(parents=True, exist_ok=True)
    key_file = key_dir / ".lan_key"
    key_file.write_text(cleaned + "\n", encoding="utf-8")
    logger.info("局域网访问密钥已更新保存（长度 %d 位）", len(cleaned))
    return cleaned


def parse_client_label(user_agent: str, device_hint: str = "") -> str:
    """根据 User-Agent 与客户端标识生成可读设备名称。"""
    ua = (user_agent or "").lower()
    hint = (device_hint or "").lower()
    if "-apk" in hint:
        return "Android 原生壳"
    if "android" in ua:
        return "Android 浏览器"
    if "iphone" in ua or "ipad" in ua:
        return "iOS 设备"
    if "harmonyos" in ua or "ohos" in ua:
        return "HarmonyOS 设备"
    if "windows" in ua:
        return "Windows 端"
    if "macintosh" in ua or "mac os" in ua:
        return "macOS 端"
    if "curl" in ua or "python" in ua or "httpx" in ua:
        return "自动化/接口客户端"
    return "局域网终端"


class MobileSessionTracker:
    """线程安全的手机与局域网终端会话追踪与单端强踢控制器（支持可选 SQLite 持久化）。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._db_path = Path(db_path) if db_path is not None else None
        self._sessions: dict[str, dict] = {}
        self._key_to_id: dict[str, str] = {}
        self._revoked_keys: set[str] = set()
        if self._db_path is not None:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._ensure_schema_and_load()

    def _connect(self) -> sqlite3.Connection:
        assert self._db_path is not None
        conn = sqlite3.connect(self._db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema_and_load(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mobile_sessions (
                    session_id TEXT PRIMARY KEY,
                    device_key TEXT NOT NULL UNIQUE,
                    ip TEXT NOT NULL,
                    device_label TEXT NOT NULL,
                    user_agent TEXT NOT NULL,
                    connected_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    request_count INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'ACTIVE'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS revoked_device_keys (
                    device_key TEXT PRIMARY KEY,
                    revoked_at TEXT NOT NULL
                )
                """
            )
            conn.commit()
            for row in conn.execute("SELECT * FROM mobile_sessions").fetchall():
                rec = {
                    "session_id": row["session_id"],
                    "device_key": row["device_key"],
                    "ip": row["ip"],
                    "device_label": row["device_label"],
                    "user_agent": row["user_agent"],
                    "connected_at": row["connected_at"],
                    "last_seen_at": row["last_seen_at"],
                    "request_count": int(row["request_count"] or 0),
                    "status": row["status"],
                }
                self._sessions[rec["session_id"]] = rec
                self._key_to_id[rec["device_key"]] = rec["session_id"]
            for row in conn.execute("SELECT device_key FROM revoked_device_keys").fetchall():
                self._revoked_keys.add(str(row["device_key"]))

    def _persist_session(self, rec: dict) -> None:
        if self._db_path is None:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mobile_sessions (
                    session_id, device_key, ip, device_label, user_agent,
                    connected_at, last_seen_at, request_count, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    device_key = excluded.device_key,
                    ip = excluded.ip,
                    device_label = excluded.device_label,
                    user_agent = excluded.user_agent,
                    last_seen_at = excluded.last_seen_at,
                    request_count = excluded.request_count,
                    status = excluded.status
                """,
                (
                    rec["session_id"],
                    rec["device_key"],
                    rec["ip"],
                    rec["device_label"],
                    rec["user_agent"],
                    rec["connected_at"],
                    rec["last_seen_at"],
                    int(rec["request_count"]),
                    rec["status"],
                ),
            )
            conn.commit()

    def _persist_revocations(self, added: list[str] | None = None, removed: str = "") -> None:
        if self._db_path is None:
            return
        now = self._now_iso()
        with self._connect() as conn:
            if removed:
                conn.execute("DELETE FROM revoked_device_keys WHERE device_key = ?", (removed,))
            if added:
                conn.executemany(
                    "INSERT OR REPLACE INTO revoked_device_keys (device_key, revoked_at) VALUES (?, ?)",
                    [(k, now) for k in added],
                )
            conn.commit()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    @staticmethod
    def _make_device_key(ip: str, user_agent: str, device_id: str) -> str:
        did = (device_id or "").strip()
        if did:
            return f"dev:{did}"
        ua_sig = hashlib.sha256((user_agent or "").encode("utf-8")).hexdigest()[:10]
        return f"ip:{ip}:{ua_sig}"

    def record_auth(self, ip: str, user_agent: str, device_id: str = "") -> dict:
        dkey = self._make_device_key(ip, user_agent, device_id)
        now = self._now_iso()
        label = parse_client_label(user_agent, device_id)
        with self._lock:
            self._revoked_keys.discard(dkey)
            self._persist_revocations(removed=dkey)
            sid = self._key_to_id.get(dkey)
            if sid and sid in self._sessions:
                rec = self._sessions[sid]
                rec["ip"] = ip
                rec["user_agent"] = user_agent
                rec["device_label"] = label
                rec["last_seen_at"] = now
                rec["request_count"] += 1
                rec["status"] = "ACTIVE"
                self._persist_session(rec)
                return dict(rec)
            sid = f"mob-{uuid4().hex[:8]}"
            rec = {
                "session_id": sid,
                "device_key": dkey,
                "ip": ip,
                "device_label": label,
                "user_agent": user_agent,
                "connected_at": now,
                "last_seen_at": now,
                "request_count": 1,
                "status": "ACTIVE",
            }
            self._sessions[sid] = rec
            self._key_to_id[dkey] = sid
            self._persist_session(rec)
            return dict(rec)

    def record_access(self, ip: str, user_agent: str, device_id: str = "") -> bool:
        dkey = self._make_device_key(ip, user_agent, device_id)
        now = self._now_iso()
        label = parse_client_label(user_agent, device_id)
        with self._lock:
            if dkey in self._revoked_keys:
                return False
            sid = self._key_to_id.get(dkey)
            if sid and sid in self._sessions:
                rec = self._sessions[sid]
                rec["ip"] = ip
                rec["last_seen_at"] = now
                rec["request_count"] += 1
                rec["status"] = "ACTIVE"
                self._persist_session(rec)
                return True
            sid = f"mob-{uuid4().hex[:8]}"
            rec = {
                "session_id": sid,
                "device_key": dkey,
                "ip": ip,
                "device_label": label,
                "user_agent": user_agent,
                "connected_at": now,
                "last_seen_at": now,
                "request_count": 1,
                "status": "ACTIVE",
            }
            self._sessions[sid] = rec
            self._key_to_id[dkey] = sid
            self._persist_session(rec)
            return True

    def kick_session(self, session_id: str) -> bool:
        with self._lock:
            rec = self._sessions.get(session_id)
            if rec is None:
                return False
            rec["status"] = "REVOKED"
            self._revoked_keys.add(rec["device_key"])
            self._persist_session(rec)
            self._persist_revocations(added=[rec["device_key"]])
            return True

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            rec = self._sessions.pop(session_id, None)
            if rec is None:
                return False
            dkey = rec["device_key"]
            if self._key_to_id.get(dkey) == session_id:
                self._key_to_id.pop(dkey, None)
            if rec["status"] == "ACTIVE":
                self._revoked_keys.add(dkey)
                self._persist_revocations(added=[dkey])
            else:
                self._revoked_keys.discard(dkey)
                self._persist_revocations(removed=dkey)
            if self._db_path is not None:
                with self._connect() as conn:
                    conn.execute("DELETE FROM mobile_sessions WHERE session_id = ?", (session_id,))
                    conn.commit()
            return True

    def prune_sessions(self, *, remove_revoked: bool = True, remove_loopback: bool = False) -> int:
        loopback_hosts = {"127.0.0.1", "::1", "localhost", "testclient"}
        with self._lock:
            target_sids = [
                sid
                for sid, rec in self._sessions.items()
                if (remove_revoked and rec.get("status") != "ACTIVE")
                or (remove_loopback and rec.get("ip") in loopback_hosts)
            ]
            if not target_sids:
                return 0
            deleted_keys: list[str] = []
            for sid in target_sids:
                rec = self._sessions.pop(sid, None)
                if rec is None:
                    continue
                dkey = rec["device_key"]
                if self._key_to_id.get(dkey) == sid:
                    self._key_to_id.pop(dkey, None)
                self._revoked_keys.discard(dkey)
                deleted_keys.append(dkey)
            if self._db_path is not None:
                with self._connect() as conn:
                    conn.executemany(
                        "DELETE FROM mobile_sessions WHERE session_id = ?",
                        [(sid,) for sid in target_sids],
                    )
                    conn.executemany(
                        "DELETE FROM revoked_device_keys WHERE device_key = ?",
                        [(dkey,) for dkey in deleted_keys],
                    )
                    conn.commit()
            return len(target_sids)

    def clear_all_on_key_rotate(self) -> None:
        with self._lock:
            added: list[str] = []
            for rec in self._sessions.values():
                rec["status"] = "REVOKED"
                self._revoked_keys.add(rec["device_key"])
                self._persist_session(rec)
                added.append(rec["device_key"])
            if added:
                self._persist_revocations(added=added)

    def list_sessions(self) -> list[dict]:
        with self._lock:
            items = [dict(rec) for rec in self._sessions.values()]
        items.sort(key=lambda r: (r["status"] == "ACTIVE", r["last_seen_at"]), reverse=True)
        return items


def verify_lan_key(candidate: str, secret_key: str) -> bool:
    cand = (candidate or "").strip()
    if not cand or not secret_key:
        return False
    return hmac.compare_digest(cand.encode("utf-8"), secret_key.encode("utf-8"))


def issue_session_token(secret_key: str) -> str:
    nonce = secrets.token_hex(12)
    sig = hmac.new(secret_key.encode("utf-8"), f"session:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{nonce}.{sig}"


def verify_session_token(token: str, secret_key: str) -> bool:
    if not token or "." not in token or not secret_key:
        return False
    nonce, _, sig = token.partition(".")
    if not nonce or not sig:
        return False
    expected = hmac.new(secret_key.encode("utf-8"), f"session:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def build_discovery_probe(secret_key: str, *, ts: int | None = None) -> bytes:
    timestamp = int(time.time()) if ts is None else int(ts)
    msg = f"discover:centripump-phm:{timestamp}".encode("utf-8")
    mac = hmac.new(secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return json.dumps({"probe": "centripump-phm", "ts": timestamp, "mac": mac}).encode("utf-8")


def handle_discovery_packet(
    raw: bytes,
    *,
    secret_key: str,
    lan_url: str,
    version: str,
    now_ts: int | None = None,
) -> bytes | None:
    """校验局域网自动发现探测包；签名不符或超时静默返回 None，防止向未持密钥设备暴露端口。"""
    try:
        data = json.loads(raw.decode("utf-8"))
        if data.get("probe") != "centripump-phm":
            return None
        ts = int(data["ts"])
        mac = str(data["mac"])
    except Exception:
        return None

    current = int(time.time()) if now_ts is None else int(now_ts)
    if abs(current - ts) > 300:
        return None

    expected_in = hmac.new(
        secret_key.encode("utf-8"),
        f"discover:centripump-phm:{ts}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(mac, expected_in):
        return None

    reply_payload = f"reply:centripump-phm:{lan_url}:{version}:{ts}".encode("utf-8")
    reply_mac = hmac.new(secret_key.encode("utf-8"), reply_payload, hashlib.sha256).hexdigest()
    return json.dumps(
        {
            "service": "centripump-phm",
            "version": version,
            "url": lan_url,
            "ts": ts,
            "mac": reply_mac,
        }
    ).encode("utf-8")


def verify_discovery_reply(raw: bytes, *, secret_key: str) -> str | None:
    try:
        data = json.loads(raw.decode("utf-8"))
        if data.get("service") != "centripump-phm":
            return None
        url = str(data["url"])
        version = str(data["version"])
        ts = int(data["ts"])
        mac = str(data["mac"])
    except Exception:
        return None

    expected = hmac.new(
        secret_key.encode("utf-8"),
        f"reply:centripump-phm:{url}:{version}:{ts}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return url if hmac.compare_digest(mac, expected) else None


class LanDiscoveryResponder:
    """局域网 UDP 自动发现守护线程（监听 0.0.0.0:8766）。"""

    def __init__(
        self,
        *,
        secret_key: str,
        lan_port: int = DEFAULT_LAN_PORT,
        discovery_port: int = DEFAULT_DISCOVERY_PORT,
        version: str = "0.3.0",
        bind_host: str = "0.0.0.0",
    ) -> None:
        self.secret_key = secret_key
        self.lan_port = lan_port
        self.discovery_port = discovery_port
        self.version = version
        self.bind_host = bind_host
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        if self._sock is None:
            return self.discovery_port
        return int(self._sock.getsockname()[1])

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind_host, self.discovery_port))
        sock.settimeout(0.4)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="phm-lan-discovery", daemon=True)
        self._thread.start()
        logger.info("UDP 局域网自动发现监听已启动（%s:%d）", self.bind_host, self.bound_port)

    def _serve(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                raw, addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError as exc:
                if not self._stop.is_set():
                    logger.warning("UDP 自动发现接收中断：%s", exc)
                break
            lan_url = f"http://{detect_lan_ip()}:{self.lan_port}"
            reply = handle_discovery_packet(
                raw,
                secret_key=self.secret_key,
                lan_url=lan_url,
                version=self.version,
            )
            if reply is not None:
                try:
                    self._sock.sendto(reply, addr)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


def discover_lan_server(
    secret_key: str,
    *,
    discovery_port: int = DEFAULT_DISCOVERY_PORT,
    target_host: str = "255.255.255.255",
    timeout: float = 0.8,
) -> str | None:
    """客户端持密钥广播单包自动发现局域网服务端 URL，无需手动输入 IP 与端口。"""
    probe = build_discovery_probe(secret_key)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.sendto(probe, (target_host, discovery_port))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                raw, _ = sock.recvfrom(2048)
            except socket.timeout:
                break
            url = verify_discovery_reply(raw, secret_key=secret_key)
            if url:
                return url
    return None
