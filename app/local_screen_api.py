"""Optional localhost-only read-only screenshot API for a runtime host."""
from __future__ import annotations

import hmac
import threading
import time

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response

from .screen_capture_service import ScreenCaptureService


class LocalScreenServer:
    """Serve bounded screenshots from worker-owned guests on loopback only."""

    def __init__(
        self,
        capture_service: ScreenCaptureService,
        screen_token: str,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        if len(screen_token) < 24:
            raise ValueError("local screen token must contain at least 24 characters")
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("screen API must bind to loopback; remote access is not supported")
        if isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        self.capture_service = capture_service
        self.screen_token = screen_token
        self.host = host
        self.port = port
        self.app = FastAPI(title="Monkey Bot Local Screen API", docs_url=None,
                           redoc_url=None, openapi_url=None)
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

        @self.app.get("/health")
        def health():
            return {"status": "ok", "service": "local-screen"}

        @self.app.get("/screen/{instance_id}")
        def screenshot(instance_id: str, authorization: str = Header(default="")):
            supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
            if not supplied or not hmac.compare_digest(supplied, self.screen_token):
                raise HTTPException(401, "Missing or invalid local screen token")
            try:
                capture = self.capture_service.capture(instance_id)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except RuntimeError as exc:
                message = str(exc)
                status = 429 if "rate limit" in message.lower() else 409
                raise HTTPException(status, message) from exc
            return Response(
                content=capture.png,
                media_type="image/png",
                headers={
                    "Cache-Control": "no-store, private",
                    "X-Capture-Time": capture.captured_at,
                    "X-Screen-Width": str(capture.width),
                    "X-Screen-Height": str(capture.height),
                },
            )

    def start(self, timeout_seconds: float = 5.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        config = uvicorn.Config(self.app, host=self.host, port=self.port,
                                log_level="warning", access_log=False)
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run,
                                        name="monkey-local-screen-api", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + timeout_seconds
        while not self._server.started and self._thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self._server.started:
            self.stop()
            raise RuntimeError("Local screen API failed to start")

    def stop(self, timeout_seconds: float = 5.0) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout_seconds)
            if self._thread.is_alive():
                raise RuntimeError("Local screen API did not stop cleanly")
        self._server = None
        self._thread = None
