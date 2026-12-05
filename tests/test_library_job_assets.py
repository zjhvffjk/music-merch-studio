import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "workbench"))
import server


class LibraryJobAssetsTests(unittest.TestCase):
    def test_jobs_expose_single_parts_and_first_batch_parts(self):
        with tempfile.TemporaryDirectory() as folder:
            design_dir = Path(folder)
            for jid, prefixes in (("test-single", ("part",)), ("test-batch", ("01", "02"))):
                project = design_dir / jid
                project.mkdir()
                for prefix in prefixes:
                    for part in ("cover", "disc", "strip"):
                        (project / f"{prefix}-{part}.png").touch()

            with (patch.object(server.DSDESIGN, "OUT_DIR", design_dir),
                  patch.object(server, "list_meta", return_value=[]),
                  patch.object(server, "slog"),
                  server.Server(("127.0.0.1", 0), server.Handler) as httpd):
                worker = threading.Thread(target=httpd.serve_forever, daemon=True)
                worker.start()
                conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
                try:
                    conn.request("GET", "/api/jobs")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    payload = json.loads(response.read())
                finally:
                    conn.close()
                    httpd.shutdown()
                    worker.join()

        self.assertEqual(payload["bad"], [])
        cards = {card["id"]: card for card in payload["jobs"]}
        for jid, prefix in (("test-single", "part"), ("test-batch", "01")):
            with self.subTest(jid=jid):
                card = cards[jid]
                self.assertEqual(card["batch"], prefix == "01")
                for part in ("cover", "disc", "strip"):
                    self.assertEqual(card[f"{part}Url"],
                                     f"/api/design/file?jid={jid}&name={prefix}-{part}.png")
