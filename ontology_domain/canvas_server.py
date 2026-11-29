"""Local static server for the vendored ontosphere canvas and RDF exports.

Streamlit's st.components.v1.html renders iframes via srcdoc, which cannot
be fetched by ontosphere's rdfUrl loader. The canvas therefore needs a
real http:// origin: this module starts a ThreadingHTTPServer bound to
127.0.0.1 on an OS-assigned port, serving

  /               -> vendor/ontosphere/dist/ (the built app)
  /data/<file>    -> session-exported Turtle/TriG files
  /bridge.html    -> same-origin BroadcastChannel bridge document
  /ionto/edits    -> POST: canvas tool calls; GET: drain captured calls

The server is a daemon thread; Streamlit reruns reuse the cached instance
via get_canvas_server().
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIST = _PROJECT_ROOT / "vendor" / "ontosphere" / "dist"
BRIDGE_DIR = _PROJECT_ROOT / "ontology_domain" / "ontosphere_component" / "frontend"
DATA_DIR = _PROJECT_ROOT / "ontology_workspace" / "graph_exports"

# The bridge posts two kinds of payloads to /ionto/edits:
#   {"tool": "graphState", "params": {...}}  - canvas state snapshots (diffed in Python)
#   {"tool": <edit tool>, "params": {...}}   - direct edit tool calls (if any)
# Only these canvas tools map to V5 edit operations; anything else posted
# by the bridge is dropped and counted.
EDIT_TOOLS = {"addNode", "removeNode", "addLink", "removeLink", "updateNode", "graphState"}


class _TraversalBlocked(Exception):
    """Raised when a /data/ request escapes the export directory."""


class _CanvasRequestHandler(SimpleHTTPRequestHandler):
    # Set by CanvasServer on each request via the server instance.
    max_edit_queue = 200

    def translate_path(self, path: str) -> str:
        # Serve the component bridge pages from the component frontend dir;
        # exported RDF data from the workspace; the vendored dist under its
        # build-time base path /ontosphere/ (GitHub Pages deployment base).
        if path.startswith("/bridge.html"):
            return str(BRIDGE_DIR / "bridge.html")
        if path.startswith("/data/"):
            relative = path[len("/data/"):]
            target = (DATA_DIR / relative).resolve()
            if DATA_DIR.resolve() not in target.parents:
                # Reject traversal outside the export directory.
                raise _TraversalBlocked()
            return str(target)
        if path.startswith("/ontosphere/"):
            path = "/" + path[len("/ontosphere/"):]
        return super().translate_path(path)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/ionto/edits":
            self._handle_drain_edits(parsed)
            return
        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/ionto/edits":
            self._handle_post_edit(parsed)
            return
        super().do_POST()

    def _handle_drain_edits(self, parsed: urlparse) -> None:
        server = self.server
        nonce = (parse_qs(parsed.query).get("nonce") or [""])[0]
        if nonce != server.nonce:  # type: ignore[attr-defined]
            self.send_error(403, "Forbidden")
            return
        calls = server.drain_edits()  # type: ignore[attr-defined]
        body = json.dumps({"calls": calls}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_post_edit(self, parsed: urlparse) -> None:
        server = self.server
        nonce = (parse_qs(parsed.query).get("nonce") or [""])[0]
        if nonce != server.nonce:  # type: ignore[attr-defined]
            self.send_error(403, "Forbidden")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                self.send_error(400, "Bad request")
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.send_error(400, "Bad request")
            return
        tool = payload.get("tool")
        if tool not in EDIT_TOOLS:
            self.send_error(400, f"Non-edit tool rejected: {tool}")
            return
        server.record_edit({"tool": tool, "params": payload.get("params") or {}})  # type: ignore[attr-defined]
        self.send_response(204)
        self.end_headers()

    def send_head(self):
        try:
            return super().send_head()
        except _TraversalBlocked:
            self.send_error(404, "File not found")
            return None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(VENDOR_DIST), **kwargs)

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        # Keep the Streamlit console clean; the canvas is chatty.
        pass

    def end_headers(self):
        # The canvas is same-origin with our bridge page; allow framing by
        # the Streamlit component iframe (which is served from a different
        # Streamlit origin).
        self.send_header("X-Frame-Options", "ALLOWALL")
        super().end_headers()


class _EditCaptureHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer plus the nonce-gated edit capture queue."""

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.nonce = ""
        self._edits: List[Dict[str, Any]] = []
        self._last_graph_state: Optional[Dict[str, Any]] = None
        self._lock = threading.Lock()

    def record_edit(self, call: Dict[str, Any]) -> None:
        with self._lock:
            if call.get("tool") == "graphState":
                # Keep only the latest snapshot; the host diffs it against
                # the previous one when draining.
                self._last_graph_state = call.get("params") or {}
                return
            if len(self._edits) < _CanvasRequestHandler.max_edit_queue:
                self._edits.append(call)

    def drain_edits(self) -> List[Dict[str, Any]]:
        with self._lock:
            drained = self._edits
            self._edits = []
            state = self._last_graph_state
        calls = drained
        if state is not None:
            calls = drained + [{"tool": "graphState", "params": state}]
        return calls


class CanvasServer:
    """Serves the vendored ontosphere dist on a random loopback port."""

    def __init__(self):
        self._httpd = _EditCaptureHTTPServer(("127.0.0.1", 0), _CanvasRequestHandler)
        self._httpd.daemon_threads = True
        self._httpd.nonce = secrets.token_urlsafe(24)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def nonce(self) -> str:
        return self._httpd.nonce

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def canvas_url(
        self,
        rdf_url: Optional[str] = None,
        *,
        view_mode: str = "abox",
        ontology_url: Optional[str] = None,
    ) -> str:
        # The dist is built with base "/ontosphere/" (GitHub Pages); the
        # React Router basename requires the app to be served under that
        # prefix at its root route, so the entry point is /ontosphere/.
        # ontology_url feeds ontosphere's ?ontology= parameter, which loads
        # a T-Box-only file into the schema graph.
        from urllib.parse import quote

        url = f"{self.base_url}/ontosphere/"
        params = [f"viewMode={view_mode}"]
        if rdf_url:
            params.append(f"rdfUrl={quote(rdf_url, safe='')}")
        if ontology_url:
            params.append(f"ontology={quote(ontology_url, safe='')}")
        return url + "?" + "&".join(params)

    def data_url(self, file_name: str) -> str:
        """URL for a file previously written into the export directory."""
        return f"{self.base_url}/data/{file_name}"

    def edits_url(self) -> str:
        """POST/GET endpoint for canvas edit capture (nonce gated)."""
        return f"{self.base_url}/ionto/edits"

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def get_canvas_server() -> CanvasServer:
    """Return the process-wide canvas server, starting it on first use.

    Cached on the module (not session_state) so every Streamlit session
    and rerun shares one server; the nonce is per-process.
    """
    global _CANVAS_SERVER
    if _CANVAS_SERVER is None:
        _CANVAS_SERVER = CanvasServer()
    return _CANVAS_SERVER


_CANVAS_SERVER: Optional[CanvasServer] = None
