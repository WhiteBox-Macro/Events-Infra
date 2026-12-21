"""Offline checks for the historical X ingester's exit status."""
import argparse
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

SCRIPT = Path(__file__).resolve().parents[1] / "events-infra/scripts/ingest_x_twitterapi_io.py"


def response(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("GET", "https://example.org"))


class IngestStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, DB_BASE=tmp.name, TWITTERAPIIO_API_KEY="fixture"))
        spec = importlib.util.spec_from_file_location("x_ingest", SCRIPT)
        self.ingest = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", sys.path.copy()):
            spec.loader.exec_module(self.ingest)
        self.ingest.DATALAKE_ROOT = self.root
        self.args = argparse.Namespace(handle="example", since=None, until=None, dry_run=False)
        self.request = self.enterContext(patch.object(httpx.Client, "request"))
        self.enterContext(patch("time.sleep"))

    def test_gone_does_not_retry_or_report_success(self):
        self.request.return_value = response(410, {"code": "service_discontinued"})
        self.args.dry_run = True
        with self.assertLogs(self.ingest.log, level="INFO") as logs:
            self.assertEqual(self.ingest.run(self.args), 1)
        self.request.assert_called_once()
        self.assertIn("410", " ".join(logs.output))
        self.assertNotIn("done:", " ".join(logs.output))

    def test_failure_after_a_write_keeps_the_first_page(self):
        tweet = {"id": "42", "createdAt": "Mon Jan 01 12:00:00 +0000 2024"}
        self.request.side_effect = [
            response(200, {"tweets": [tweet]}),
            response(410, {"code": "service_discontinued"}),
        ]
        with self.assertLogs(self.ingest.log, level="ERROR") as logs:
            self.assertEqual(self.ingest.run(self.args), 1)
        self.assertEqual(self.request.call_count, 2)
        self.assertIn("pages=1 tweets=1", " ".join(logs.output))
        self.assertTrue((self.root / "2024/01/01/42.json").is_file())

    def test_error_is_not_an_empty_page(self):
        self.request.return_value = response(200, {"status": "error", "tweets": []})
        self.assertEqual(self.ingest.run(self.args), 1)

    def test_missing_results_are_not_an_empty_page(self):
        self.request.return_value = response(200, {})
        self.assertEqual(self.ingest.run(self.args), 1)

    def test_empty_page_is_success(self):
        self.request.return_value = response(200, {"tweets": []})
        self.assertEqual(self.ingest.run(self.args), 0)
