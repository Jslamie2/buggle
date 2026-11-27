"""Small WSGI middleware that reports every request to a Bugle server."""
import http.client
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen

# Default Bugle URL so apps need no config. BUGLE_URL overrides it.
DEFAULT_BUGLE_URL = "https://buggle.fly.dev"
FLY_SOCKET = "/.fly/api"
AUDIENCE = "bugle"

_REPORTERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bugle-beacon")
_token_lock = threading.Lock()
_token = {"value": "", "expires": 0.0}


class _FlySocket(http.client.HTTPConnection):
    """HTTP over the Fly machine's local Unix socket."""

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(2)
        self.sock.connect(FLY_SOCKET)


def _fly_identity_token():
    """Short-lived, Fly-signed identity token for this machine (cached ~8 min).

    Returns "" when not running on a Fly machine.
    """
    with _token_lock:
        if _token["value"] and time.time() < _token["expires"]:
            return _token["value"]
        if not os.path.exists(FLY_SOCKET):
            return ""
        try:
            conn = _FlySocket("localhost", timeout=2)
            conn.request(
                "POST",
                "/v1/tokens/oidc",
                json.dumps({"aud": AUDIENCE}),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            value = response.read().decode("utf-8").strip().strip('"')
            conn.close()
        except Exception:
            return ""
        if response.status != 200 or not value:
            return ""
        _token["value"] = value
        _token["expires"] = time.time() + 480  # Fly tokens last 10 minutes
        return value


def _send(url, event, ingestion_key):
    try:
        headers = {"Content-Type": "application/json"}
        token = _fly_identity_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif ingestion_key:  # optional fallback for non-Fly testing
            headers["X-Buggle-Key"] = ingestion_key
        else:
            return
        request = Request(
            url,
            data=json.dumps(event, separators=(",", ":")).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(request, timeout=2):
            pass
    except Exception:
        # Reporting must never affect the application response.
        pass


class BugleMiddleware:
    """Wrap a WSGI app to report all requests, without editing route handlers.

    On a Fly machine nothing needs configuring: the app, machine and org are proven
    by a Fly-signed identity token. BUGLE_URL overrides the default Bugle URL, and
    BUGLE_INGESTION_KEY is an optional shared-secret fallback for non-Fly testing.
    """

    def __init__(self, app, bugle_url=None, app_name=None, machine=None, ingestion_key=None):
        self.app = app
        self.url = (bugle_url or os.getenv("BUGLE_URL", "") or DEFAULT_BUGLE_URL).rstrip("/")
        self.app_name = app_name or os.getenv("BUGLE_APP") or os.getenv("FLY_APP_NAME", "unknown")
        self.machine = machine if machine is not None else os.getenv("FLY_MACHINE_ID", "")
        self.ingestion_key = ingestion_key or os.getenv("BUGLE_INGESTION_KEY", "")

    def __call__(self, environ, start_response):
        # Do not report the ingestion request back to itself when Bugle monitors
        # its own Fly app.
        if environ.get("PATH_INFO") == "/api/hit":
            return self.app(environ, start_response)
        if not self.url or not (self.ingestion_key or os.path.exists(FLY_SOCKET)):
            return self.app(environ, start_response)

        started = time.perf_counter()
        status_code = 500

        def capture_status(status, headers, exc_info=None):
            nonlocal status_code
            try:
                status_code = int(status.split(" ", 1)[0])
            except (ValueError, IndexError):
                status_code = 500
            return start_response(status, headers, exc_info)

        try:
            response = self.app(environ, capture_status)
        except Exception:
            self._report(environ, status_code, started)
            raise

        def report_on_close():
            nonlocal reported
            if reported:
                return
            reported = True
            try:
                close = getattr(response, "close", None)
                if close:
                    close()
            finally:
                self._report(environ, status_code, started)

        class ResponseIterator:
            def __iter__(self):
                return iter(response)

            def close(self):
                report_on_close()

        reported = False
        return ResponseIterator()

    def _report(self, environ, status, started):
        event = {
            "app": self.app_name,
            "machine": self.machine,
            "method": environ.get("REQUEST_METHOD", ""),
            "path": environ.get("PATH_INFO", ""),
            "status": status,
            "duration_ms": round((time.perf_counter() - started) * 1000),
        }
        try:
            _REPORTERS.submit(_send, f"{self.url}/api/hit", event, self.ingestion_key)
        except RuntimeError:
            pass
