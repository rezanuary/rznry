#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(os.environ.get("PAYMENT_PROCEED_ROOT", Path(__file__).resolve().parents[1]))
SYNC_SCRIPT = ROOT / "scripts" / "auto_fill_payment_proceed_from_lark_approval.py"
PYTHON = Path(os.environ.get("PYTHON_BIN", "python3"))
LOG_DIR = Path(os.environ.get("PAYMENT_PROCEED_LOG_DIR", ROOT / "logs" / "lenotes-payment-proceed"))
LOG_FILE = LOG_DIR / "payment_proceed_webhook.log"
PORT = int(os.environ.get("PORT") or os.environ.get("PAYMENT_PROCEED_WEBHOOK_PORT", "8765"))
HOST = os.environ.get("PAYMENT_PROCEED_WEBHOOK_HOST", "0.0.0.0")
SECRET = os.environ.get("PAYMENT_PROCEED_WEBHOOK_TOKEN", "")

_sync_lock = threading.Lock()


def _log(message: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(message.rstrip() + "\n")


def _run_sync(payload: dict[str, Any]) -> dict[str, Any]:
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "status": "already_running"}
    try:
        env = os.environ.copy()
        path_prefix = "/Users/rn/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin:/Users/rn/.local/npm/bin"
        env["PATH"] = f"{path_prefix}:{env.get('PATH', '')}"
        env["TZ"] = "Asia/Jakarta"
        _log(f"[webhook] received {json.dumps(payload, ensure_ascii=False)}")
        proc = subprocess.run(
            [str(PYTHON), str(SYNC_SCRIPT)],
            cwd=str(ROOT),
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        _log(proc.stdout)
        return {
            "ok": proc.returncode == 0,
            "status": "completed",
            "returncode": proc.returncode,
            "output": proc.stdout[-2000:],
        }
    finally:
        _sync_lock.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "LenotesPaymentProceedWebhook/1.0"

    def do_GET(self) -> None:
        if self.path not in ("/", "/health"):
            self._send(404, {"ok": False, "error": "not_found"})
            return
        self._send(200, {"ok": True, "service": "payment-proceed-webhook"})

    def do_POST(self) -> None:
        if self.path != "/lark/payment-proceed-sync":
            self._send(404, {"ok": False, "error": "not_found"})
            return
        token = self.headers.get("X-Lenotes-Token", "")
        if not SECRET or token != SECRET:
            self._send(401, {"ok": False, "error": "unauthorized"})
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "error": "invalid_json"})
            return

        result = _run_sync(payload if isinstance(payload, dict) else {"payload": payload})
        status = 200 if result.get("ok") else 500
        self._send(status, result)

    def log_message(self, fmt: str, *args: Any) -> None:
        _log("[http] " + (fmt % args))

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    _log(f"[webhook] listening on {HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
