"""Background 1 Hz sampler: bandwidth (ss), process and system resources.

Mirrors monitor_live / monitor_sample from the bash dash: per-socket byte
counters from ``ss -tin`` are diffed between ticks to derive RX/TX rates,
per-client-IP rates, session totals and peaks.
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from collections import deque

from .sudoku_backend import Backend, fmt_bytes, fmt_dbytes, fmt_mbps, fmt_rate


def _read_int(path: str) -> int | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def _proc_ticks(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
    except OSError:
        return None
    # Fields after the (possibly spaced) comm in parentheses.
    rest = data.rsplit(")", 1)[-1].split()
    if len(rest) < 14:
        return None
    try:
        return int(rest[11]) + int(rest[12])  # utime + stime
    except ValueError:
        return None


def _proc_rss(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _proc_threads(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _proc_fds(pid: int) -> int:
    try:
        return len(__import__("os").listdir(f"/proc/{pid}/fd"))
    except OSError:
        return 0


def _proc_start_and_uptime(pid: int) -> int:
    """Process uptime in seconds (mirrors proc_uptime)."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
        rest = data.rsplit(")", 1)[-1].split()
        start_ticks = int(rest[19])
        with open("/proc/uptime", "r", encoding="utf-8") as fh:
            up = int(float(fh.read().split()[0]))
        hz = 100
        try:
            hz = int(subprocess.run(
                ["getconf", "CLK_TCK"], capture_output=True, text=True, timeout=5
            ).stdout.strip() or 100)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return max(0, up - start_ticks // hz)
    except (OSError, ValueError, IndexError):
        return 0


def _clk_tck() -> int:
    try:
        value = int(subprocess.run(
            ["getconf", "CLK_TCK"], capture_output=True, text=True, timeout=5
        ).stdout.strip())
        return value if value > 0 else 100
    except (OSError, ValueError, subprocess.SubprocessError):
        return 100


def parse_ss(text: str) -> list[tuple[str, int, int]]:
    """[(peer, bytes_acked(tx), bytes_received(rx)), ...] for ESTAB sockets."""
    out: list[tuple[str, int, int]] = []
    peer = ""
    for line in text.splitlines():
        if not line:
            continue
        if re.match(r"^[A-Za-z]", line):
            parts = line.split()
            peer = parts[4] if parts and parts[0] == "ESTAB" and len(parts) > 4 else ""
            continue
        if not peer:
            continue
        tx = rx = 0
        for token in line.split():
            if token.startswith("bytes_acked:"):
                try:
                    tx = int(token.split(":", 1)[1])
                except ValueError:
                    tx = 0
            elif token.startswith("bytes_received:"):
                try:
                    rx = int(token.split(":", 1)[1])
                except ValueError:
                    rx = 0
        out.append((peer, tx, rx))
        peer = ""
    return out


def peer_ip(peer: str) -> str:
    if peer.startswith("["):
        return peer[1:].split("]", 1)[0]
    return peer.rsplit(":", 1)[0]


class Sampler(threading.Thread):
    def __init__(self, backend: Backend) -> None:
        super().__init__(name="panel-sampler", daemon=True)
        self.backend = backend
        self._lock = threading.Lock()
        self._state: dict = {
            "ts": 0.0,
            "running": False,
            "rate_rx": 0,
            "rate_tx": 0,
            "hist_rx": deque(maxlen=150),
            "hist_tx": deque(maxlen=150),
            "tot_rx": 0,
            "tot_tx": 0,
            "peak_rx": 0,
            "peak_tx": 0,
            "conns": 0,
            "top": [],
            "proc": {"cpu": 0.0, "rss": 0, "threads": 0, "fds": 0, "uptime": 0},
            "system": {"load": "", "mem_used": 0, "mem_total": 0},
            "installed": False,
        }
        self._prev: dict[str, tuple[int, int]] = {}
        self._first = True
        self._last_ms = 0
        self._last_ticks: int | None = None

    # ── sampling ─────────────────────────────────────────────────────────────
    def run(self) -> None:
        hz = _clk_tck()
        while True:
            try:
                self._tick(hz)
            except Exception:  # noqa: BLE001 — the sampler must never die
                with self._lock:
                    self._state["running"] = False
            time.sleep(1.0)

    def _tick(self, hz: int) -> None:
        backend = self.backend
        installed = backend.config_file.is_file()
        now_ms = int(time.time() * 1000)
        dt_ms = now_ms - self._last_ms if self._last_ms else 1000
        if dt_ms < 200:
            dt_ms = 1000
        self._last_ms = now_ms

        snapshot: dict = {"ts": time.time(), "installed": installed, "running": False}
        if not installed:
            snapshot.update(self._idle_fields())
            with self._lock:
                self._state.update(snapshot)
            return

        active = backend.svc_is_active()
        snapshot["running"] = active
        if not active:
            snapshot.update(self._idle_fields())
            snapshot["proc"] = dict(self._state["proc"])
            with self._lock:
                self._state.update(snapshot)
                self._state["hist_rx"].append(0)
                self._state["hist_tx"].append(0)
            self._prev = {}
            self._first = True
            return

        port = 0
        try:
            port = int(backend.cfg_get("local_port") or 0)
        except Exception:  # noqa: BLE001
            port = 0

        cur: dict[str, tuple[int, int]] = {}
        rate_rx = rate_tx = 0
        if port:
            try:
                proc = subprocess.run(
                    ["ss", "-H", "-tin", f"( sport = :{port} )"],
                    capture_output=True, text=True, errors="replace", timeout=5,
                    env=backend._shell_env(),
                )
                rows = parse_ss(proc.stdout or "")
            except (OSError, subprocess.SubprocessError):
                rows = []
            ip_rx: dict[str, int] = {}
            ip_tx: dict[str, int] = {}
            drx = dtx = 0
            for peer, tx, rx in rows:
                cur[peer] = (tx, rx)
                ip = peer_ip(peer)
                if peer in self._prev:
                    d = tx - self._prev[peer][0]
                    if d < 0:
                        d = tx
                    dtx += d
                    ip_tx[ip] = ip_tx.get(ip, 0) + d
                    d = rx - self._prev[peer][1]
                    if d < 0:
                        d = rx
                    drx += d
                    ip_rx[ip] = ip_rx.get(ip, 0) + d
                elif not self._first:
                    dtx += tx
                    ip_tx[ip] = ip_tx.get(ip, 0) + tx
                    drx += rx
                    ip_rx[ip] = ip_rx.get(ip, 0) + rx
            rate_rx = drx * 1000 // dt_ms
            rate_tx = dtx * 1000 // dt_ms

            with self._lock:
                self._state["tot_rx"] += drx
                self._state["tot_tx"] += dtx
                self._state["peak_rx"] = max(self._state["peak_rx"], rate_rx)
                self._state["peak_tx"] = max(self._state["peak_tx"], rate_tx)
                self._state["hist_rx"].append(rate_rx)
                self._state["hist_tx"].append(rate_tx)

            top = []
            for ip in set(ip_rx) | set(ip_tx):
                r = ip_rx.get(ip, 0) * 1000 // dt_ms
                t = ip_tx.get(ip, 0) * 1000 // dt_ms
                top.append({"ip": ip, "rx": r, "tx": t})
            top.sort(key=lambda item: item["rx"] + item["tx"], reverse=True)
            snapshot["top"] = top[:5]
        else:
            with self._lock:
                self._state["hist_rx"].append(0)
                self._state["hist_tx"].append(0)

        self._prev = cur
        self._first = False
        snapshot["rate_rx"] = rate_rx
        snapshot["rate_tx"] = rate_tx
        snapshot["conns"] = len(cur)

        # Process resources
        pid = backend.svc_pid()
        proc_stats = {"cpu": 0.0, "rss": 0, "threads": 0, "fds": 0, "uptime": 0}
        if pid:
            ticks = _proc_ticks(pid)
            if ticks is not None and self._last_ticks is not None:
                delta = ticks - self._last_ticks
                if delta < 0:
                    delta = 0
                proc_stats["cpu"] = round(delta * 100000 / (hz * dt_ms) / 10, 1)
            if ticks is not None:
                self._last_ticks = ticks
            proc_stats["rss"] = _proc_rss(pid)
            proc_stats["threads"] = _proc_threads(pid)
            proc_stats["fds"] = _proc_fds(pid)
            proc_stats["uptime"] = _proc_start_and_uptime(pid)
        else:
            self._last_ticks = None
        snapshot["proc"] = proc_stats

        # System load / memory
        system = {"load": "", "mem_used": 0, "mem_total": 0}
        try:
            with open("/proc/loadavg", "r", encoding="utf-8") as fh:
                parts = fh.read().split()
                system["load"] = " ".join(parts[:3])
        except (OSError, IndexError):
            pass
        try:
            total = used = 0
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        total = int(line.split()[1]) * 1024
                    elif line.startswith("MemAvailable:"):
                        used = total - int(line.split()[1]) * 1024
            system["mem_total"] = total
            system["mem_used"] = used
        except (OSError, ValueError, IndexError):
            pass
        snapshot["system"] = system

        with self._lock:
            self._state.update(snapshot)

    @staticmethod
    def _idle_fields() -> dict:
        return {
            "rate_rx": 0,
            "rate_tx": 0,
            "conns": 0,
            "top": [],
            "system": {"load": "", "mem_used": 0, "mem_total": 0},
        }

    # ── API ──────────────────────────────────────────────────────────────────
    def snapshot(self) -> dict:
        with self._lock:
            state = dict(self._state)
            state["hist_rx"] = list(self._state["hist_rx"])
            state["hist_tx"] = list(self._state["hist_tx"])
            state["proc"] = dict(self._state["proc"])
            state["system"] = dict(self._state["system"])
            state["top"] = list(self._state["top"])
        state.pop("installed", None)
        return state

    def formatted(self) -> dict:
        snap = self.snapshot()
        proc = snap["proc"]
        return {
            "ts": snap["ts"],
            "running": snap["running"],
            "rate_rx": snap["rate_rx"],
            "rate_tx": snap["rate_tx"],
            "rate_rx_text": fmt_rate(snap["rate_rx"]),
            "rate_tx_text": fmt_rate(snap["rate_tx"]),
            "rate_rx_mbps": fmt_mbps(snap["rate_rx"]),
            "rate_tx_mbps": fmt_mbps(snap["rate_tx"]),
            "hist_rx": snap["hist_rx"],
            "hist_tx": snap["hist_tx"],
            "tot_rx": snap["tot_rx"],
            "tot_tx": snap["tot_tx"],
            "tot_rx_text": fmt_bytes(snap["tot_rx"]),
            "tot_tx_text": fmt_bytes(snap["tot_tx"]),
            "peak_rx": snap["peak_rx"],
            "peak_tx": snap["peak_tx"],
            "peak_rx_text": fmt_rate(snap["peak_rx"]),
            "peak_tx_text": fmt_rate(snap["peak_tx"]),
            "conns": snap["conns"],
            "top": [
                {**row, "rx_text": fmt_rate(row["rx"]), "tx_text": fmt_rate(row["tx"])}
                for row in snap["top"]
            ],
            "proc": {
                **proc,
                "rss_text": fmt_bytes(proc.get("rss", 0)),
                "uptime_text": _fmt_uptime(proc.get("uptime", 0)),
            },
            "system": {
                **snap["system"],
                "mem_used_text": fmt_bytes(snap["system"].get("mem_used", 0)),
                "mem_total_text": fmt_bytes(snap["system"].get("mem_total", 0)),
            },
            "month_used_text": "",
        }


def _fmt_uptime(seconds: int) -> str:
    d, rem = divmod(int(seconds or 0), 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m"
    return f"{_}s"


def fmt_quota(value: int) -> str:
    return fmt_dbytes(value)
