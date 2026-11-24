"""LAN casting, compatible with the Android app's CastClient / CastHost.

The Windows build can act in both roles:
  * as a phone: discover a TV with UDP 8478 and drive it over HTTP 8477;
  * as a TV: answer discovery probes and accept /play, /pause, /status, ...

No Google Cast, no account, no cloud: the stream URL and the position travel
directly over the home network, just like in the Android client.
"""

from __future__ import annotations

import json
import platform
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from dataclasses import dataclass
from urllib.request import Request, urlopen

from PySide6.QtCore import QObject, Signal

PORT = 8477
DISCOVERY_PORT = 8478
DISCOVER = "KINOKI_DISCOVER"
HERE = "KINOKI_HERE"


@dataclass(frozen=True)
class Device:
    host: str
    name: str


def local_addresses() -> set[str]:
    addresses = {"127.0.0.1"}
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        addresses.add(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    return addresses


def _broadcast_targets() -> list[str]:
    targets = {"255.255.255.255"}
    for address in local_addresses():
        if address == "127.0.0.1":
            continue
        parts = address.split(".")
        if len(parts) == 4:
            targets.add(".".join(parts[:3] + ["255"]))
    return sorted(targets)


def find_devices(window_ms: int = 3500) -> list[Device]:
    """One blocking discovery round. Call from a worker thread."""
    found: dict[str, Device] = {}
    own = local_addresses()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.4)
    try:
        for target in _broadcast_targets():
            try:
                sock.sendto(DISCOVER.encode("utf-8"), (target, DISCOVERY_PORT))
            except OSError:
                pass
        deadline = time.monotonic() + window_ms / 1000
        while time.monotonic() < deadline:
            try:
                data, address = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            parts = data.decode("utf-8", errors="replace").strip().split("|", 2)
            if len(parts) < 3 or parts[0] != HERE:
                continue
            host = address[0]
            if host not in own and host not in found:
                found[host] = Device(host, parts[1])
    finally:
        sock.close()
    return list(found.values())


def request(device: Device, path: str, body: dict | None = None, timeout: float = 3.0) -> dict | None:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    req = Request(
        f"http://{device.host}:{PORT}{path}",
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return None


def play(
    device: Device,
    url: str,
    title: str,
    watch_key: str,
    position_ms: int,
    episode_urls: list[str] | None = None,
    episode_titles: list[str] | None = None,
    episode_index: int = -1,
) -> bool:
    body: dict = {
        "url": url,
        "title": title or "",
        "watchKey": watch_key or url,
        "positionMs": int(position_ms),
    }
    if episode_urls:
        body["episodeUrls"] = episode_urls
        body["episodeTitles"] = episode_titles or []
        body["episodeIndex"] = episode_index
    response = request(device, "/play", body, 3.0)
    return bool(response and response.get("ok"))


def status(device: Device) -> dict | None:
    return request(device, "/status", None, 1.5)


def pause(device: Device) -> None:
    request(device, "/pause", {})


def resume(device: Device) -> None:
    request(device, "/resume", {})


def stop(device: Device) -> None:
    request(device, "/stop", {})


def seek(device: Device, position_ms: int) -> None:
    request(device, "/seek", {"positionMs": int(position_ms)})


def volume(device: Device, action: str) -> dict | None:
    return request(device, "/volume", {"action": action})


class CastHost(QObject):
    """TV-side control server. Signals are delivered on the GUI thread."""

    playRequested = Signal(dict)
    pauseRequested = Signal()
    resumeRequested = Signal()
    stopRequested = Signal()
    seekRequested = Signal(int)
    volumeChanged = Signal(int, bool)  # percent, muted

    def __init__(self, name: str | None = None):
        super().__init__()
        self.name = name or platform.node() or "KinoKi Windows"
        self._status: dict = {
            "url": "",
            "title": "",
            "watchKey": "",
            "positionMs": 0,
            "durationMs": 0,
            "playing": False,
            "idle": True,
        }
        self._lock = threading.RLock()
        self._volume = 100
        self._muted = False
        self._running = False
        self._server: socketserver.ThreadingTCPServer | None = None
        self._discovery: socket.socket | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        threading.Thread(target=self._serve_http, name="cast-server", daemon=True).start()
        threading.Thread(target=self._serve_discovery, name="cast-discovery", daemon=True).start()

    def stop(self) -> None:
        self._running = False
        if self._server:
            self._server.shutdown()
            self._server = None
        if self._discovery:
            try:
                self._discovery.close()
            except OSError:
                pass
            self._discovery = None

    def publish(
        self,
        url: str,
        title: str,
        watch_key: str,
        position_ms: int,
        duration_ms: int,
        playing: bool,
    ) -> None:
        with self._lock:
            self._status = {
                "url": url or "",
                "title": title or "",
                "watchKey": watch_key or url or "",
                "positionMs": int(position_ms),
                "durationMs": int(duration_ms),
                "playing": bool(playing),
                "idle": not bool(url),
            }

    def clear(self) -> None:
        self.publish("", "", "", 0, 0, False)

    def _current_url(self) -> str:
        with self._lock:
            return self._status.get("url", "")

    def _status_copy(self) -> dict:
        with self._lock:
            result = dict(self._status)
        result.update(
            {
                "level": self._volume,
                "max": 100,
                "muted": self._muted,
            }
        )
        return result

    def _serve_http(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):  # noqa: N802
                self._respond("GET")

            def do_POST(self):  # noqa: N802
                self._respond("POST")

            def _respond(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(min(length, 512 * 1024)).decode("utf-8", errors="replace")
                path = self.path.split("?", 1)[0]
                payload = json.dumps(outer._handle(method, path, body), ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):  # noqa: A002
                pass

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        try:
            self._server = Server(("0.0.0.0", PORT), Handler)
            self._server.serve_forever(poll_interval=0.2)
        except OSError:
            pass  # Another instance already owns the port; casting out still works.

    def _serve_discovery(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", DISCOVERY_PORT))
        except OSError:
            sock.close()
            return
        self._discovery = sock
        reply = f"{HERE}|{self.name}|{PORT}".encode("utf-8")
        while self._running:
            try:
                data, address = sock.recvfrom(256)
            except OSError:
                break
            if data.decode("utf-8", errors="replace").strip() == DISCOVER:
                try:
                    sock.sendto(reply, address)
                except OSError:
                    pass

    def _handle(self, method: str, path: str, body: str) -> dict:
        try:
            payload = json.loads(body) if body else {}
        except ValueError:
            payload = {}
        if path == "/info":
            return {"app": "kinoki", "name": self.name, "port": PORT, "ok": True}
        if path == "/status":
            return self._status_copy()
        if path == "/play":
            url = payload.get("url") or ""
            if not url:
                return {"ok": False, "error": "no url"}
            if self._current_url() == url:
                self.seekRequested.emit(int(payload.get("positionMs", 0)))
                self.resumeRequested.emit()
            else:
                self.playRequested.emit(payload)
            return {"ok": True}
        if path == "/pause":
            self.pauseRequested.emit()
            return {"ok": True}
        if path == "/resume":
            self.resumeRequested.emit()
            return {"ok": True}
        if path == "/stop":
            self.stopRequested.emit()
            return {"ok": True}
        if path == "/seek":
            self.seekRequested.emit(int(payload.get("positionMs", 0)))
            return {"ok": True}
        if path == "/volume":
            if method == "GET":
                return {"level": self._volume, "max": 100, "muted": self._muted, "ok": True}
            action = payload.get("action", "up")
            if action == "down":
                self._volume = max(0, self._volume - 10)
            elif action == "mute":
                self._muted = not self._muted
            else:
                self._volume = min(100, self._volume + 10)
                self._muted = False
            self.volumeChanged.emit(self._volume, self._muted)
            return self._status_copy()
        return {"ok": False, "error": "unknown path"}
