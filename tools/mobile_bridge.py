# tools/mobile_bridge.py - Authenticated LAN/Tailscale WebSocket alert relay for Android companion
# Implementation details:
# Hosts an asyncio WebSocket server (websockets 16.x API) on a daemon thread using a shared bearer
# token stored in .env (KIKO_MOBILE_TOKEN). Mirrors Windows GDI thermal warnings and process/service
# security alerts to connected Android clients in real time with a bounded replay buffer so clients
# connecting shortly after an alert still receive recent events.

import asyncio
from collections import deque
import datetime
import hmac
import json
import os
import secrets
import socket
import threading
import time
from typing import Optional
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed


_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, ".."))
_ENV_PATH = os.path.join(_PROJECT_ROOT, ".env")

_DEFAULT_HOST = "0.0.0.0"
_DEFAULT_PORT = 8765
_REPLAY_LIMIT = 25


class _BridgeState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.started = False
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.clients: set[ServerConnection] = set()
        self.recent_alerts: deque[dict] = deque(maxlen=_REPLAY_LIMIT)
        self.host = _DEFAULT_HOST
        self.port = _DEFAULT_PORT
        self.token = ""
        self.test_seq = 0
        self.thermal_seq = 0
        self.last_error = ""


# Preserve live bridge state across tools.reload_core_systems() module reloads
_STATE: _BridgeState = globals().get("_BRIDGE_STATE") or _BridgeState()
_BRIDGE_STATE = _STATE


def _load_or_create_token() -> tuple[str, bool]:
    """Load KIKO_MOBILE_TOKEN from .env, generating and persisting a random token if absent."""
    load_dotenv(_ENV_PATH, override=False)
    existing = (os.getenv("KIKO_MOBILE_TOKEN") or "").strip()
    if existing:
        return existing, False

    generated = secrets.token_hex(16)
    try:
        prefix = ""
        if os.path.exists(_ENV_PATH):
            with open(_ENV_PATH, "r", encoding="utf-8") as f:
                content = f.read()
            if content and not content.endswith("\n"):
                prefix = "\n"
        with open(_ENV_PATH, "a", encoding="utf-8") as f:
            f.write(f"{prefix}KIKO_MOBILE_TOKEN={generated}\n")
    except OSError as exc:
        print(f"   [⚠️ Mobile Bridge: Could not persist token to .env ({exc}); using ephemeral token]")
    os.environ["KIKO_MOBILE_TOKEN"] = generated
    return generated, True


def _detect_lan_ip() -> str:
    """Resolve the active local LAN IPv4 address without sending network traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _extract_token(ws: ServerConnection) -> str:
    """Read bearer token from Authorization header first, falling back to ?token= query parameter."""
    req = ws.request
    if req is not None:
        auth_header = req.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        parsed = urlparse(req.path or "")
        token_vals = parse_qs(parsed.query).get("token")
        if token_vals:
            return token_vals[0].strip()
    return ""


async def _send_json(ws: ServerConnection, payload: dict) -> bool:
    try:
        await ws.send(json.dumps(payload, ensure_ascii=False))
        return True
    except (ConnectionClosed, OSError):
        return False


async def _fanout(payload: dict) -> None:
    with _STATE.lock:
        targets = list(_STATE.clients)
    if not targets:
        return
    encoded = json.dumps(payload, ensure_ascii=False)
    dead: list[ServerConnection] = []
    for ws in targets:
        try:
            await ws.send(encoded)
        except (ConnectionClosed, OSError):
            dead.append(ws)
    if dead:
        with _STATE.lock:
            for ws in dead:
                _STATE.clients.discard(ws)


def _record_and_broadcast(payload: dict) -> None:
    """Append alert to replay ring buffer and schedule non-blocking async fan-out."""
    with _STATE.lock:
        _STATE.recent_alerts.append(payload)
        loop = _STATE.loop
    if loop is None or loop.is_closed():
        return
    try:
        asyncio.run_coroutine_threadsafe(_fanout(payload), loop)
    except RuntimeError:
        pass


def push_thermal_alert(component: str, temp_c: float, threshold_c: float) -> dict:
    """Broadcast a thermal GDI warning (CPU or GPU threshold crossed) to connected phones."""
    with _STATE.lock:
        _STATE.thermal_seq += 1
        seq = _STATE.thermal_seq
    comp = (component or "CPU").upper()
    alert = {
        "type": "alert",
        "id": f"THERM-{comp}-{seq}-{int(time.time())}",
        "category": "thermal",
        "severity": "HIGH",
        "title": f"{comp} Thermal Warning ({temp_c:.1f}°C)",
        "body": f"{comp} exceeded threshold ({threshold_c:.0f}°C). Current reading: {temp_c:.1f}°C.",
        "component": comp,
        "pid": 0,
        "path": "",
        "cmdline": "",
        "reasons": [f"{comp} temperature reached {temp_c:.1f}°C (limit {threshold_c:.0f}°C)"],
        "signature": "",
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    _record_and_broadcast(alert)
    return alert


def push_security_alert(alert_dict: dict) -> dict:
    """Broadcast a process_monitor SEC-<N> alert to connected phones."""
    kind = alert_dict.get("kind", "process")
    kind_label = "Service" if kind == "service" else "Process"
    pid = int(alert_dict.get("pid") or 0)
    name = str(alert_dict.get("name") or "Unknown")
    reasons = [str(r) for r in (alert_dict.get("reasons") or [])]
    reason_summary = reasons[0] if reasons else "Suspicious activity detected"
    pid_tag = f" (PID {pid})" if pid else ""

    payload = {
        "type": "alert",
        "id": str(alert_dict.get("alert_id") or f"SEC-{int(time.time())}"),
        "category": "security",
        "severity": str(alert_dict.get("severity") or "MEDIUM").upper(),
        "title": f"Sus {kind_label}: {name}{pid_tag}",
        "body": reason_summary,
        "component": kind,
        "pid": pid,
        "path": str(alert_dict.get("exe_path") or ""),
        "cmdline": str(alert_dict.get("cmdline") or ""),
        "reasons": reasons,
        "signature": str(alert_dict.get("signature_status") or ""),
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    _record_and_broadcast(payload)
    return payload


def _build_test_alert() -> dict:
    with _STATE.lock:
        _STATE.test_seq += 1
        seq = _STATE.test_seq
    return {
        "type": "alert",
        "id": f"TEST-{seq}",
        "category": "thermal",
        "severity": "MEDIUM",
        "title": "Kiko Bridge Test",
        "body": "Live WebSocket connection between PC and Android is working.",
        "component": "PC",
        "pid": 0,
        "path": "",
        "cmdline": "",
        "reasons": ["Manual connection test triggered from Android app"],
        "signature": "",
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
    }


async def _handle_client(ws: ServerConnection) -> None:
    provided = _extract_token(ws)
    expected = _STATE.token
    if not expected or not hmac.compare_digest(provided, expected):
        await ws.close(code=4001, reason="Invalid or missing KIKO_MOBILE_TOKEN")
        return

    with _STATE.lock:
        _STATE.clients.add(ws)
        replay = list(_STATE.recent_alerts)

    await _send_json(ws, {
        "type": "welcome",
        "hostname": socket.gethostname(),
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "recent_alerts": replay,
    })

    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
            msg_type = str(msg.get("type") or "").lower()
            if msg_type == "ping":
                await _send_json(ws, {
                    "type": "pong",
                    "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
                })
            elif msg_type == "test":
                await _send_json(ws, _build_test_alert())
    except ConnectionClosed:
        pass
    finally:
        with _STATE.lock:
            _STATE.clients.discard(ws)


async def _serve_forever(host: str, port: int) -> None:
    async with serve(_handle_client, host, port, ping_interval=25, ping_timeout=15):
        await asyncio.Future()


def start_bridge_thread(host: Optional[str] = None, port: Optional[int] = None) -> bool:
    """Start the WebSocket alert bridge daemon thread once; returns True if started or active."""
    with _STATE.lock:
        if _STATE.started:
            return True
        load_dotenv(_ENV_PATH, override=False)
        bind_host = host or (os.getenv("KIKO_MOBILE_HOST") or _DEFAULT_HOST).strip()
        port_raw = str(port) if port is not None else (os.getenv("KIKO_MOBILE_PORT") or str(_DEFAULT_PORT)).strip()
        try:
            bind_port = int(port_raw)
        except ValueError:
            bind_port = _DEFAULT_PORT
        token, freshly_created = _load_or_create_token()
        _STATE.host = bind_host
        _STATE.port = bind_port
        _STATE.token = token
        _STATE.started = True

    def _runner() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with _STATE.lock:
            _STATE.loop = loop
        try:
            lan_ip = _detect_lan_ip()
            if freshly_created:
                print(f"   [📱 Mobile Bridge listening on ws://{lan_ip}:{bind_port} (generated KIKO_MOBILE_TOKEN in .env)]")
            else:
                print(f"   [📱 Mobile Bridge listening on ws://{lan_ip}:{bind_port} (token from .env)]")
            loop.run_until_complete(_serve_forever(bind_host, bind_port))
        except OSError as exc:
            with _STATE.lock:
                _STATE.last_error = str(exc)
                _STATE.started = False
            print(f"   [⚠️ Mobile Bridge failed to bind {bind_host}:{bind_port}: {exc}]")
        finally:
            with _STATE.lock:
                _STATE.loop = None
            loop.close()

    t = threading.Thread(target=_runner, name="kiko-mobile-bridge", daemon=True)
    t.start()
    return True


def get_bridge_status() -> dict:
    """Return current bridge status without exposing the secret token value."""
    with _STATE.lock:
        return {
            "running": _STATE.started and _STATE.loop is not None,
            "host": _STATE.host,
            "port": _STATE.port,
            "lan_ip": _detect_lan_ip(),
            "connected_clients": len(_STATE.clients),
            "buffered_alerts": len(_STATE.recent_alerts),
            "last_error": _STATE.last_error,
        }

