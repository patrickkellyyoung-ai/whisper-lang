"""WHISP-136: Whisper IDE local backend server (CLI/LSP/APEX bridge).

Loopback-only HTTP backend the optional Whisper IDE talks to. It contains
NO private compiler: every action delegates to the standalone toolchain
in ``whisper_lang.cli.main`` (check/run/build-transpile/fmt/lint) — the
exact same code paths as the terminal CLI — and chat completions are
bridged to a configured APEX ``ModelProvider`` when one is supplied
(structured 503 when not, never fabricated text).

Routes (JSON in/out, structured errors ``{"error": {"code", "message"}}``):
  GET  /health                    {ok, version, loopback}
  POST /api/check   {source}      -> {ok, errors[]}
  POST /api/run     {source}      -> {ok, output[], error?}
  POST /api/build   {source}      -> {ok, artifact}  (standalone script text)
  POST /api/format  {source}      -> {ok, formatted}
  POST /api/lint    {source}      -> {ok, findings[{severity,message}]}
  GET  /api/lsp/capabilities      -> {capabilities, serverInfo}
  POST /api/apex/chat {messages}  -> {content, provider} | 503 unconfigured
Bodies are capped (default 1 MiB -> 413); binding defaults to 127.0.0.1.
"""
from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from whisper_lang import __version__
from whisper_lang.cli.main import (
    WhisperCLIError,
    check_source,
    format_source,
    lint_source,
    run_source,
    transpile,
)

MAX_BODY = 1_000_000


def _err(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def make_handler(apex_provider=None, apex_model: str = "apex-default", max_body: int = MAX_BODY):
    from ide.debug_bridge import DebuggerBridge

    debugger = DebuggerBridge()
    class Handler(BaseHTTPRequestHandler):
        debug_bridge = debugger
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep test/server logs clean
            pass

        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > max_body:
                self._send(413, _err("BODY_TOO_LARGE", f"body exceeds {max_body} bytes"))
                return None
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError) as exc:
                self._send(400, _err("BAD_JSON", f"invalid JSON body: {exc}"))
                return None
            if not isinstance(data, dict):
                self._send(400, _err("BAD_JSON", "JSON body must be an object"))
                return None
            return data

        @staticmethod
        def _source(data: dict) -> str | None:
            src = data.get("source")
            return src if isinstance(src, str) else None

        def do_GET(self) -> None:
            route = self.path.split("?", 1)[0]
            if route == "/health":
                self._send(200, {"ok": True, "version": __version__, "loopback": True})
            elif route == "/api/lsp/capabilities":
                self._send(200, {"capabilities": {"textDocumentSync": 1},
                                 "serverInfo": {"name": "whisper-lsp", "version": __version__}})
            else:
                self._send(404, _err("NOT_FOUND", f"no route {route}"))

        def do_POST(self) -> None:
            route = self.path.split("?", 1)[0]
            data = self._read_json()
            if data is None:
                return
            if route == "/api/debug":
                try:
                    snapshot = debugger.handle(data)
                except (ValueError, SyntaxError, KeyError) as exc:
                    return self._send(400, _err("DEBUG_REQUEST_FAILED", str(exc)))
                self._send(200, snapshot)
            elif route == "/api/check":
                source = self._source(data)
                if source is None:
                    return self._send(400, _err("BAD_REQUEST", "source (string) is required"))
                errors = check_source(source)
                self._send(200, {"ok": not errors, "errors": errors})
            elif route == "/api/run":
                source = self._source(data)
                if source is None:
                    return self._send(400, _err("BAD_REQUEST", "source (string) is required"))
                try:
                    out, _env = run_source(source)
                except WhisperCLIError as exc:
                    self._send(200, {"ok": False, "output": [], "error": str(exc)})
                    return
                self._send(200, {"ok": True, "output": out, "error": None})
            elif route == "/api/build":
                source = self._source(data)
                if source is None:
                    return self._send(400, _err("BAD_REQUEST", "source (string) is required"))
                try:
                    artifact = transpile(source)
                except WhisperCLIError as exc:
                    self._send(200, {"ok": False, "artifact": None, "error": str(exc)})
                    return
                self._send(200, {"ok": True, "artifact": artifact, "error": None})
            elif route == "/api/format":
                source = self._source(data)
                if source is None:
                    return self._send(400, _err("BAD_REQUEST", "source (string) is required"))
                self._send(200, {"ok": True, "formatted": format_source(source)})
            elif route == "/api/lint":
                source = self._source(data)
                if source is None:
                    return self._send(400, _err("BAD_REQUEST", "source (string) is required"))
                findings = lint_source(source)
                self._send(200, {"ok": not any(s == "error" for s, _ in findings),
                                 "findings": [{"severity": s, "message": m} for s, m in findings]})
            elif route == "/api/apex/chat":
                if apex_provider is None:
                    self._send(503, _err("APEX_NOT_CONFIGURED",
                                         "APEX bridge provider is not configured on this server"))
                    return
                raw_messages = data.get("messages")
                if not isinstance(raw_messages, list) or not raw_messages:
                    return self._send(400, _err("BAD_REQUEST", "messages (non-empty list) is required"))
                from types import SimpleNamespace
                messages = [SimpleNamespace(role=str(m.get("role", "user")),
                                            content=str(m.get("content", "")))
                            for m in raw_messages if isinstance(m, dict)]
                try:
                    resp = apex_provider.generate(apex_model, messages,
                                                  temperature=float(data.get("temperature", 0.2)),
                                                  max_tokens=int(data.get("max_tokens", 1024)))
                except Exception as exc:  # provider failure surfaces typed, never fabricated
                    self._send(502, _err("APEX_PROVIDER_ERROR", f"{type(exc).__name__}: {exc}"))
                    return
                self._send(200, {"content": resp.content, "provider": apex_provider.name,
                                 "model": apex_model})
            else:
                self._send(404, _err("NOT_FOUND", f"no route {route}"))

    return Handler


def create_server(host: str = "127.0.0.1", port: int = 0, *, apex_provider=None,
                  apex_model: str = "apex-default", max_body: int = MAX_BODY) -> ThreadingHTTPServer:
    handler = make_handler(apex_provider=apex_provider, apex_model=apex_model, max_body=max_body)
    class DebugHTTPServer(ThreadingHTTPServer):
        def server_close(self):
            try:
                handler.debug_bridge.close()
            finally:
                super().server_close()

    return DebugHTTPServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Whisper IDE local backend server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
    server = create_server(args.host, args.port)
    print(f"whisper-ide-backend listening on http://{args.host}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
