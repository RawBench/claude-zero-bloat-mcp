import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from vault_mcp import EvidenceVault

HTML = b"""<html><head><title>Acme API</title><style>hidden css</style></head><body>
<nav>navigation</nav><h1>Webhooks</h1><p>Sign the timestamp and body.</p>
<table><tr><th>Header</th><th>Meaning</th></tr><tr><td>Acme-Signature-256</td><td>HMAC</td></tr></table>
<pre>sha256=example</pre><script>secret script</script></body></html>"""


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = EvidenceVault(self.root / "vault.sqlite3", self.root / "report.md")
        self.page = self.root / "page.html"
        self.page.write_bytes(HTML)

    def tearDown(self):
        self.vault.db.close()
        self.tmp.cleanup()

    def ingest(self):
        return self.vault.vault_ingest(str(self.page))

    def test_receipt_contains_hash_of_original_bytes(self):
        self.assertEqual(self.ingest()["sha256"], hashlib.sha256(HTML).hexdigest())

    def test_receipt_contains_headings_and_table_count(self):
        receipt = self.ingest()
        self.assertEqual(receipt["headings"], ["Webhooks"])
        self.assertEqual(receipt["table_count"], 1)

    def test_receipt_is_bounded_for_large_page(self):
        self.page.write_text("<h1>Large</h1><p>" + "x" * 100000 + "</p>")
        self.assertLess(len(str(self.ingest())), 1800)

    def test_slice_strips_page_clutter(self):
        text = self.vault.vault_slice(self.ingest()["source_id"])["content"]
        self.assertNotIn("navigation", text)
        self.assertNotIn("secret script", text)
        self.assertNotIn("hidden css", text)

    def test_cookie_banner_with_void_element_does_not_hide_following_content(self):
        self.page.write_text(
            '<div class="cookie-banner"><img src="x">cookie settings</div><p>Visible text</p>'
        )
        text = self.vault.vault_slice(self.ingest()["source_id"])["content"]
        self.assertIn("Visible text", text)
        self.assertNotIn("cookie settings", text)

    def test_table_slice_contains_cells(self):
        result = self.vault.vault_slice(self.ingest()["source_id"], section="tables")
        self.assertIn("Acme-Signature-256", result["content"])

    def test_code_slice_contains_preformatted_text(self):
        result = self.vault.vault_slice(self.ingest()["source_id"], section="code")
        self.assertIn("sha256=example", result["content"])

    def test_slice_caps_length(self):
        self.page.write_text("<p>" + "x" * 10000 + "</p>")
        result = self.vault.vault_slice(self.ingest()["source_id"], max_chars=9000)
        self.assertLessEqual(len(result["content"]), 4000)

    def test_slice_rejects_negative_offset(self):
        with self.assertRaises(ValueError):
            self.vault.vault_slice(self.ingest()["source_id"], offset=-1)

    def test_query_finds_relevant_portion(self):
        self.page.write_text("<p>" + "a" * 5000 + " NEEDLE " + "b" * 5000 + "</p>")
        self.assertIn(
            "NEEDLE",
            self.vault.vault_slice(self.ingest()["source_id"], query="NEEDLE")[
                "content"
            ],
        )

    def test_multi_word_query_finds_the_passage_without_an_exact_phrase(self):
        filler = "".join(f"<p>Reference note {i}: review API guidance and status codes.</p>" for i in range(300))
        self.page.write_text(
            f"<h1>Docs</h1>{filler}<p>Retry-After-Ms is milliseconds; divide by 1000 to get seconds.</p>{filler}"
        )
        receipt = self.ingest()
        result = self.vault.vault_slice(receipt["source_id"], query="unit of retry delay in milliseconds")
        self.assertIn("divide by 1000", result["content"])

    def test_query_with_no_matching_word_returns_empty_slice(self):
        receipt = self.ingest()
        result = self.vault.vault_slice(receipt["source_id"], query="zebra giraffe")
        self.assertEqual(result["content"], "")

    def test_verify_rejects_search_results(self):
        with patch("vault_mcp.fetch_search", return_value=[]):
            lead = self.vault.vault_search("example")
        with self.assertRaisesRegex(ValueError, "Search snippets are leads"):
            self.vault.vault_verify(lead["source_id"], "claim", "example")

    def test_search_results_json_cannot_be_ingested_as_primary(self):
        payload = b'{"results":[{"title":"old guide","snippet":"use old header"}]}'
        with (
            patch("vault_mcp.urlopen", return_value=io.BytesIO(payload)),
            self.assertRaisesRegex(ValueError, "Search results are leads"),
        ):
            self.vault.vault_ingest("http://127.0.0.1:8765/search?q=acme")

    def test_search_returns_real_leads_from_search_endpoint(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(
                    {
                        "results": [
                            {
                                "title": "Guide",
                                "url": "https://example.test/v2",
                                "snippet": "Old guide",
                            }
                        ]
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with patch.dict(
                os.environ,
                {"VAULT_SEARCH_URL": f"http://127.0.0.1:{server.server_port}/search"},
            ):
                result = self.vault.vault_search("AcmePay")
            self.assertEqual(result["results"][0]["url"], "https://example.test/v2")
            self.assertIn("Old guide", result["results"][0]["snippet"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_verify_rejects_nonverbatim_quote(self):
        with self.assertRaisesRegex(ValueError, "verbatim"):
            self.vault.vault_verify(self.ingest()["source_id"], "claim", "invented")

    def test_verify_rejects_empty_quote(self):
        with self.assertRaises(ValueError):
            self.vault.vault_verify(self.ingest()["source_id"], "claim", "  ")

    def test_verified_finding_exports_hash_and_quote(self):
        receipt = self.ingest()
        self.vault.vault_verify(
            receipt["source_id"], "Signatures", "Sign the timestamp and body."
        )
        report = (self.root / "report.md").read_text(encoding="utf-8")
        self.assertIn(receipt["sha256"], report)
        self.assertIn("Sign the timestamp and body.", report)

    def test_report_redacts_home_path(self):
        self.vault.vault_verify(
            self.ingest()["source_id"], "claim", "Sign the timestamp and body."
        )
        self.assertNotIn(
            str(Path.home()), (self.root / "report.md").read_text(encoding="utf-8")
        )

    def test_receipt_and_slice_redact_home_in_source_text(self):
        self.page.write_text(f"<h1>Path</h1><p>{Path.home()} is a private path</p>")
        receipt = self.ingest()
        result = self.vault.vault_slice(receipt["source_id"])
        self.assertNotIn(str(Path.home()), str(receipt))
        self.assertNotIn(str(Path.home()), str(result))
        self.assertIn("~ is a private path", result["content"])

    def test_cli_rejection_prints_a_short_error_not_a_traceback(self):
        import subprocess
        import sys

        receipt = self.ingest()
        env = {**os.environ, "VAULT_DB_PATH": str(self.root / "vault.sqlite3")}
        self.vault.db.close()
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "vault_mcp.py"),
             "verify", receipt["source_id"], "Claim", "Not on the page at all"],
            capture_output=True, text=True, env=env, cwd=self.root, check=False,
        )
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("Traceback", done.stderr)
        self.assertIn("exact_quote must appear verbatim", done.stderr)
        self.vault = EvidenceVault(self.root / "vault.sqlite3", self.root / "report.md")


if __name__ == "__main__":
    unittest.main()
