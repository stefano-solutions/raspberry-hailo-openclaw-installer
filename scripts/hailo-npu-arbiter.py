#!/usr/bin/env python3
"""
hailo-npu-arbiter.py  -  Priority-aware NPU resource manager for Hailo-10H

DEPLOYMENT: this script is deployed system-wide at /usr/local/bin/hailo-npu-arbiter.py
and run by hailo-npu-arbiter.service (see README.md "NPU Arbiter" section).
This copy is the tracked source of truth - keep both in sync when editing.

FIX HISTORY: the SWITCHING-state watchdog recovery (see _watchdog()) was added
after a live-confirmed bug where the arbiter could get stuck in SWITCHING
forever if a client crashed/was killed mid vision_start()/vision_stop() before
the SRAM-settle completed - any subsequent vision_start()/llm_acquire() would
then block until ITS OWN timeout. The watchdog now force-recovers to IDLE
after HAILO_SWITCHING_TIMEOUT (default 20s) and restarts the LLM service if
it was active before the stuck transition.

Hailo-10H hat EINEN geteilten SRAM. hailo-ollama (LLM) und VDevice-Inferenz
(Vision/OCR) koennen NICHT gleichzeitig laufen.

Prioritaeten:
  P0  VISION / OCR   - kurze Frames (~8-80ms), sofort ausfuehren
  P1  LLM            - lange Generierung (~100ms/Token), kann warten

Zustandsautomat:
  IDLE -[vision_start]-> VISION_ACTIVE -[vision_stop]-> IDLE
  IDLE -[llm_acquire]->  LLM_ACTIVE    -[llm_release]-> IDLE
  LLM_ACTIVE -[vision_start]-> SWITCHING(stop LLM) -> VISION_ACTIVE

SRAM-Flush: hailo-ollama beendet sich sauber (VDevice-Release = SRAM geleert).
Nach jedem Wechsel SRAM_SETTLE_SEC warten.

HTTP API auf Port 8090:
  POST /vision/start        - NPU fuer Vision/OCR belegen (preemptiert LLM)
  POST /vision/stop         - Vision-Slot freigeben
  GET  /llm/wait            - long-poll bis LLM bereit (max 60s)
  POST /llm/acquire         - LLM-Slot belegen
  POST /llm/release         - LLM-Slot freigeben
  GET  /status              - JSON-Status
  POST /llm/restart         - hailo-ollama manuell neu starten
"""

import json
import logging
import os
import subprocess
import sys
import time
import urllib.request
from enum import Enum, auto
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread, Lock, Condition

# --- Konfiguration ---
PORT                = int(os.getenv("HAILO_ARBITER_PORT", "8090"))
LLM_SERVICE         = os.getenv("HAILO_LLM_SERVICE", "hailo-ollama.service")
LLM_API_URL         = os.getenv("HAILO_LLM_URL", "http://127.0.0.1:8000")
SRAM_SETTLE_SEC     = float(os.getenv("HAILO_SRAM_SETTLE", "0.3"))
VISION_SLOT_TIMEOUT = float(os.getenv("HAILO_VISION_TIMEOUT", "120.0"))
SWITCHING_TIMEOUT   = float(os.getenv("HAILO_SWITCHING_TIMEOUT", "20.0"))
LLM_QUEUE_TIMEOUT   = float(os.getenv("HAILO_LLM_QUEUE_TIMEOUT", "180.0"))
LLM_STARTUP_MAX_SEC = float(os.getenv("HAILO_LLM_STARTUP", "30.0"))

logging.basicConfig(
    level=getattr(logging, os.getenv("HAILO_ARBITER_LOG", "INFO"), logging.INFO),
    format="%(asctime)s [NPU-ARBITER %(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("arbiter")


class State(Enum):
    IDLE          = auto()
    VISION_ACTIVE = auto()
    LLM_ACTIVE    = auto()
    SWITCHING     = auto()


def _systemctl(action, service):
    for prefix in [[], ["sudo", "-n"]]:
        try:
            r = subprocess.run(
                [*prefix, "systemctl", action, service],
                capture_output=True, text=True, timeout=25,
            )
            if r.returncode == 0:
                return True
        except Exception:
            pass
    return False


def _service_active(service):
    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", service], timeout=5
        ).returncode == 0
    except Exception:
        return False


def _llm_api_ready():
    try:
        return urllib.request.urlopen(
            f"{LLM_API_URL}/api/tags", timeout=3
        ).status == 200
    except Exception:
        return False


class NpuArbiter:
    def __init__(self):
        self._lock  = Lock()
        self._cond  = Condition(self._lock)
        self._state = State.IDLE
        self._vision_ts = 0.0
        self._llm_ts    = 0.0
        self._switching_ts = 0.0
        self._stats = dict(
            switches_llm_to_vision=0,
            switches_vision_to_llm=0,
            vision_preemptions=0,
            llm_queue_waits=0,
            sram_flushes=0,
        )

    # ------------------------------------------------------------------ API

    def vision_start(self):
        """P0: Belegt NPU fuer Vision. Stoppt LLM falls noetig."""
        with self._lock:
            if self._state == State.VISION_ACTIVE:
                return {"ok": True, "note": "already_vision"}

            preempted_llm = self._state == State.LLM_ACTIVE

            # Warten bis SWITCHING abgeschlossen
            deadline = time.monotonic() + 15.0
            while self._state == State.SWITCHING:
                self._cond.wait(timeout=max(0.1, deadline - time.monotonic()))
                if time.monotonic() > deadline:
                    return {"ok": False, "error": "switching_timeout"}

            if preempted_llm:
                log.info("Vision preemptiert LLM - stoppe hailo-ollama ...")
                self._stats["vision_preemptions"] += 1
                self._state = State.SWITCHING
                self._switching_ts = time.monotonic()
                self._cond.notify_all()
            else:
                self._state = State.VISION_ACTIVE
                self._vision_ts = time.monotonic()
                return {"ok": True, "sram_flushed": False}

        # Ausserhalb des Lock: LLM stoppen
        self._do_stop_llm()
        time.sleep(SRAM_SETTLE_SEC)
        self._stats["sram_flushes"] += 1

        with self._lock:
            self._state = State.VISION_ACTIVE
            self._vision_ts = time.monotonic()
            self._stats["switches_llm_to_vision"] += 1
            self._cond.notify_all()
            log.info("NPU -> VISION_ACTIVE (SRAM geleert)")
        return {"ok": True, "sram_flushed": True}

    def vision_stop(self):
        """P0: Gibt Vision-Slot frei."""
        with self._lock:
            if self._state != State.VISION_ACTIVE:
                return {"ok": True, "note": "not_in_vision"}
            held = time.monotonic() - self._vision_ts
            self._state = State.SWITCHING
            self._switching_ts = time.monotonic()
            self._cond.notify_all()

        time.sleep(SRAM_SETTLE_SEC)
        self._stats["sram_flushes"] += 1

        with self._lock:
            self._state = State.IDLE
            self._cond.notify_all()
            log.info(f"NPU -> IDLE (Vision hielt {held:.1f}s)")

        # LLM im Hintergrund hochfahren
        Thread(target=self._ensure_llm, daemon=True).start()
        return {"ok": True, "held_sec": round(held, 2)}

    def llm_acquire(self, timeout=LLM_QUEUE_TIMEOUT):
        """P1: Wartet bis NPU frei, dann LLM-Slot belegen."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._state in (State.VISION_ACTIVE, State.SWITCHING):
                self._stats["llm_queue_waits"] += 1
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"ok": False, "error": "timeout", "state": self._state.name}
                log.info("LLM wartet auf NPU ...")
                self._cond.wait(timeout=min(remaining, 5.0))

            if time.monotonic() > deadline:
                return {"ok": False, "error": "timeout"}

            self._state = State.LLM_ACTIVE
            self._llm_ts = time.monotonic()
            self._cond.notify_all()
            log.info("NPU -> LLM_ACTIVE")
        return {"ok": True}

    def llm_release(self):
        """P1: Gibt LLM-Slot frei."""
        with self._lock:
            if self._state == State.LLM_ACTIVE:
                held = time.monotonic() - self._llm_ts
                self._state = State.IDLE
                self._cond.notify_all()
                log.info(f"NPU -> IDLE (LLM hielt {held:.1f}s)")
        return {"ok": True}

    def llm_wait_ready(self, timeout=60.0):
        """Long-poll: Blockiert bis LLM-API antwortet."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._state in (State.VISION_ACTIVE, State.SWITCHING):
                self._cond.wait(timeout=min(5.0, deadline - time.monotonic()))
                if time.monotonic() > deadline:
                    return {"ok": False, "error": "timeout"}

        deadline2 = min(deadline, time.monotonic() + LLM_STARTUP_MAX_SEC)
        while time.monotonic() < deadline2:
            if _llm_api_ready():
                return {"ok": True}
            time.sleep(1.0)
        return {"ok": False, "error": "llm_not_ready"}

    def status(self):
        with self._lock:
            return {
                "state": self._state.name,
                "llm_api_ready": _llm_api_ready(),
                "stats": dict(self._stats),
            }

    def restart_llm(self):
        with self._lock:
            if self._state == State.VISION_ACTIVE:
                return {"ok": False, "error": "vision_active"}
        Thread(target=self._ensure_llm, daemon=True).start()
        return {"ok": True}

    # --------------------------------------------------------------- intern

    def _do_stop_llm(self):
        if not _service_active(LLM_SERVICE):
            return
        log.info(f"Stoppe {LLM_SERVICE} fuer SRAM-Flush ...")
        _systemctl("stop", LLM_SERVICE)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if not _service_active(LLM_SERVICE):
                log.info("hailo-ollama sauber beendet - SRAM geleert")
                return
            time.sleep(0.2)
        log.warning("hailo-ollama Stopp-Timeout")

    def _ensure_llm(self):
        if _service_active(LLM_SERVICE):
            return
        log.info(f"Starte {LLM_SERVICE} ...")
        _systemctl("start", LLM_SERVICE)
        self._stats["switches_vision_to_llm"] += 1
        deadline = time.monotonic() + LLM_STARTUP_MAX_SEC
        while time.monotonic() < deadline:
            if _llm_api_ready():
                log.info("hailo-ollama API bereit")
                return
            time.sleep(1.0)
        log.warning("hailo-ollama nach Timeout nicht bereit")


# ------------------------------------------------------------------ HTTP --

_arbiter = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if "/status" not in self.path:
            log.debug(f"HTTP {fmt % args}")

    def _send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/status":
            self._send(200, _arbiter.status())
        elif self.path.startswith("/llm/wait"):
            t = 60.0
            if "timeout=" in self.path:
                try: t = float(self.path.split("timeout=")[1].split("&")[0])
                except Exception: pass
            r = _arbiter.llm_wait_ready(timeout=t)
            self._send(200 if r["ok"] else 503, r)
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self):
        routes = {
            "/vision/start": _arbiter.vision_start,
            "/vision/stop":  _arbiter.vision_stop,
            "/llm/acquire":  _arbiter.llm_acquire,
            "/llm/release":  _arbiter.llm_release,
            "/llm/restart":  _arbiter.restart_llm,
        }
        fn = routes.get(self.path)
        if fn:
            r = fn()
            self._send(200 if r.get("ok", True) else 503, r)
        else:
            self._send(404, {"error": "not_found"})


def _watchdog(arbiter):
    """Erzwingt Vision-Freigabe bei Timeout (Absturz-Schutz)."""
    while True:
        time.sleep(5.0)
        force_idle_recovery = False
        with arbiter._lock:
            if arbiter._state == State.VISION_ACTIVE:
                held = time.monotonic() - arbiter._vision_ts
                if held > VISION_SLOT_TIMEOUT:
                    log.warning(f"Vision-Watchdog: {held:.0f}s Timeout - erzwinge Freigabe")
                    arbiter._state = State.SWITCHING
                    arbiter._switching_ts = time.monotonic()
                    arbiter._cond.notify_all()
            elif arbiter._state == State.SWITCHING:
                # Haenge-Erkennung: falls SWITCHING > SWITCHING_TIMEOUT haengt der
                # normale vision_stop()/vision_start()-Uebergang fest (z.B. Client
                # abgestuerzt/gekillt, bevor SRAM-Settle abgeschlossen war) - ohne
                # diesen Fallback bleibt der Arbiter sonst dauerhaft in SWITCHING
                # haengen und jeder weitere vision_start()/llm_acquire() blockiert
                # bis zum eigenen Timeout.
                stuck_for = time.monotonic() - arbiter._switching_ts
                if stuck_for > SWITCHING_TIMEOUT:
                    log.warning(f"Switching-Watchdog: {stuck_for:.0f}s in SWITCHING haengengeblieben - erzwinge IDLE")
                    arbiter._state = State.IDLE
                    arbiter._cond.notify_all()
                    force_idle_recovery = True

        if force_idle_recovery:
            # Ausserhalb des Locks: LLM ggf. wieder hochfahren, wie es ein
            # regulaeres vision_stop() auch tun wuerde.
            Thread(target=arbiter._ensure_llm, daemon=True).start()


def main():
    global _arbiter
    _arbiter = NpuArbiter()
    log.info(f"hailo-npu-arbiter v1.0 | Port {PORT} | SRAM-Settle {SRAM_SETTLE_SEC}s")
    Thread(target=_watchdog, args=(_arbiter,), daemon=True).start()
    srv = HTTPServer(("127.0.0.1", PORT), Handler)
    log.info("Bereit. Status: http://127.0.0.1:8090/status")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
