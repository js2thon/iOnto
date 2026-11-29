"""Tests for the local canvas static server."""
import json
import unittest
import urllib.request

from ontology_domain.canvas_server import CanvasServer, ensure_data_dir


class CanvasServerTests(unittest.TestCase):
    def setUp(self):
        self.server = CanvasServer()

    def tearDown(self):
        self.server.stop()

    def test_serves_index_html(self):
        with urllib.request.urlopen(f"{self.server.base_url}/index.html", timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertEqual(response.status, 200)
        self.assertIn("Ontosphere", body)

    def test_serves_bridge_html(self):
        with urllib.request.urlopen(f"{self.server.base_url}/bridge.html?nonce=x", timeout=5) as response:
            body = response.read().decode("utf-8", errors="replace")
        self.assertEqual(response.status, 200)
        self.assertIn("BroadcastChannel", body)

    def test_random_loopback_port(self):
        other = CanvasServer()
        try:
            self.assertNotEqual(self.server.port, other.port)
            self.assertTrue(self.server.base_url.startswith("http://127.0.0.1:"))
        finally:
            other.stop()

    def test_canvas_url_with_rdf(self):
        url = self.server.canvas_url("http://127.0.0.1:1/data/x.ttl", view_mode="abox")
        self.assertIn("viewMode=abox", url)
        self.assertIn("rdfUrl=", url)

    def test_nonce_is_random_and_url_safe(self):
        other = CanvasServer()
        try:
            self.assertNotEqual(self.server.nonce, other.nonce)
            self.assertGreaterEqual(len(self.server.nonce), 24)
        finally:
            other.stop()

    def test_data_dir_created(self):
        path = ensure_data_dir()
        self.assertTrue(path.exists())


class EditCaptureEndpointTests(unittest.TestCase):
    def setUp(self):
        self.server = CanvasServer()

    def tearDown(self):
        self.server.stop()

    def _post(self, payload, nonce=None):
        request = urllib.request.Request(
            f"{self.server.base_url}/ionto/edits?nonce={nonce or self.server.nonce}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=5)

    def test_edit_tool_call_captured_and_drained(self):
        with self._post({"tool": "addNode", "params": {"iri": "http://ex/n1"}}) as response:
            self.assertEqual(response.status, 204)
        with urllib.request.urlopen(
            f"{self.server.base_url}/ionto/edits?nonce={self.server.nonce}", timeout=5
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        calls = payload.get("calls") or []
        self.assertEqual(1, len(calls))
        self.assertEqual("addNode", calls[0]["tool"])
        # Drain clears the queue.
        with urllib.request.urlopen(
            f"{self.server.base_url}/ionto/edits?nonce={self.server.nonce}", timeout=5
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual([], payload.get("calls") or [])

    def test_wrong_nonce_rejected(self):
        try:
            self._post({"tool": "addNode", "params": {}}, nonce="wrong-nonce")
            self.fail("expected 403")
        except urllib.error.HTTPError as exc:
            self.assertEqual(403, exc.code)

    def test_non_edit_tool_rejected(self):
        try:
            self._post({"tool": "runLayout", "params": {}})
            self.fail("expected 400")
        except urllib.error.HTTPError as exc:
            self.assertEqual(400, exc.code)

    def test_graph_state_snapshot_kept_latest(self):
        with self._post({"tool": "graphState", "params": {"nodeCount": 1}}):
            pass
        with self._post({"tool": "graphState", "params": {"nodeCount": 2}}):
            pass
        with urllib.request.urlopen(
            f"{self.server.base_url}/ionto/edits?nonce={self.server.nonce}", timeout=5
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        calls = payload.get("calls") or []
        states = [c for c in calls if c["tool"] == "graphState"]
        self.assertEqual(1, len(states))
        self.assertEqual(2, states[0]["params"]["nodeCount"])


if __name__ == "__main__":
    unittest.main()
