"""Exercise the offline catalog through the CLI, with no AO3 or BookOrbit setup."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ao3archiver import catalog, download
from ao3archiver.common import REPO_ROOT
from ao3archiver.metadata import AO3Metadata, canonical_work_url, enrich_epub
from tests.support import create_epub


class LibraryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.books = self.home / "books"
        self.books.mkdir()

    def book(self, work_id, *, tags=(), filename=None, **values):
        path = self.books / (filename or f"{work_id}.epub")
        path.parent.mkdir(parents=True, exist_ok=True)
        create_epub(path, "private preface", "private chapter", subjects=tags)
        enrich_epub(path, AO3Metadata(work_id, canonical_work_url(work_id), **values))
        return path

    def cli(self, *args, ok=True):
        process = subprocess.run(
            [sys.executable, REPO_ROOT / "library.py", *args], cwd=self.home,
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(process.returncode == 0, ok, process.stderr + process.stdout)
        return json.loads(process.stdout)

    def test_filter_by_whole_tags_and_chapter_counts_in_a_nested_backup(self):
        self.book("1", filename="older/renamed.epub", chapters="2/2", local_words=500,
                  tags=["Café, AU", "Fluff"], rating="Mature")
        self.book("2", chapters="1/?", words=100, tags=["Café, AU"])
        self.book("3", chapters="1/1", words=100, tags=["Café, AU", "Angst"])
        self.book("4", chapters="2/2", words=501, tags=["Café, AU"])
        self.book("5", words=100, tags=["Café, AU"])
        self.cli("index", self.books)
        self.books.rename(self.home / "offline")
        result = self.cli("search", "--tag", "CAFÉ, au", "--exclude-tag", "angst",
                          "--status", "complete", "--max-words", "500")
        self.assertEqual([item["work_id"] for item in result["works"]], ["1"])
        self.assertEqual(self.cli("search", "--tag", "Café")["total"], 0)
        work = self.cli("work", "1")["work"]
        self.assertEqual(work["rating"], "Mature")
        self.assertIn("Fluff", work["tags"])
        self.assertNotIn("private", str(work))
        self.assertNotIn("older", str(work))
        self.assertNotIn("archiveofourown.org", str(work))
        self.assertEqual(self.cli("work", "999")["copies"], 0)
        self.assertEqual(self.cli("search", "--status", "wip")["works"][0]["work_id"], "2")
        self.assertEqual(self.cli("search", "--status", "unknown")["works"][0]["work_id"], "5")

    def test_gems_consider_sample_size_and_page_through_a_stable_ranking(self):
        self.book("1", hits=2, kudos=2)
        self.book("2", hits=1000, kudos=80)
        self.book("3", hits=300, kudos=60)
        self.book("4", hits=5000, kudos=600)
        self.cli("index", self.books)
        args = ("search", "--sort", "gems", "--max-kudos", "100", "--limit", "1")
        result = self.cli(*args)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["works"][0]["work_id"], "3")
        self.assertAlmostEqual(result["works"][0]["score"], 0.15)
        self.assertEqual(self.cli(*args, "--offset", "1")["works"][0]["work_id"], "2")
        self.assertIn("error", self.cli("search", "--limit", "-1", ok=False))
        self.assertIn("error", self.cli("search", "--limit", "51", ok=False))

    def test_audit_reports_bad_files_and_ambiguous_copies_without_choosing_one(self):
        path = self.book("1", chapters="3/?")
        before = path.read_bytes()
        self.book("1", filename="renamed.epub", chapters="4/4")
        (self.books / "outside.epub").symlink_to(path)
        (self.books / "broken.epub").write_bytes(b"broken")
        create_epub(self.books / "no-identity.epub", "")
        self.cli("index", self.books)
        report = self.cli("audit")
        self.assertEqual(report["epubs"], 4)
        self.assertEqual(report["rejected"], 2)
        self.assertEqual(report["duplicate_ids"], ["1"])
        self.assertEqual(self.cli("search")["total"], 0)
        self.assertEqual(self.cli("work", "1")["copies"], 2)
        self.assertIsNone(self.cli("work", "1")["work"])
        self.assertEqual(before, path.read_bytes())

    def test_no_automatic_scan_or_loss_of_previous_snapshot_on_failed_refresh(self):
        self.book("1")
        self.assertIn("error", self.cli("audit", ok=False))
        self.cli("index", self.books)
        empty = self.home / "empty"
        empty.mkdir()
        self.assertIn("error", self.cli("index", empty, ok=False))
        self.assertEqual(self.cli("work", "1")["copies"], 1)
        self.book("2")
        self.assertEqual(self.cli("work", "2")["copies"], 0)
        self.cli("index", self.books)
        self.assertEqual(self.cli("work", "2")["copies"], 1)

    def test_discover_exact_terms_and_filter_by_multiple_tags_and_author(self):
        self.book("1", tags=["Fluff", "Family, Found"])
        self.book("2", tags=["fluff"])
        self.cli("index", self.books)
        terms = self.cli("terms", "--contains", "LU")["terms"]
        self.assertEqual(terms, [{"value": "Fluff", "works": 2}])
        self.assertEqual(self.cli("terms", "--kind", "author")["terms"][0]["value"], "Author")
        result = self.cli("search", "--tag", "Fluff", "--tag", "Family, Found", "--author", "author")
        self.assertEqual([work["work_id"] for work in result["works"]], ["1"])
        self.assertEqual(self.cli("search", "--author", "other")["total"], 0)

    def test_queue_review_is_opt_in_and_counts_neither_owned_nor_unavailable_as_candidates(self):
        self.book("1")
        self.cli("index", self.books)
        self.assertIn("error", self.cli("queue", ok=False))
        state = self.home / ".local/share/ao3-calibre-backfill"
        (state / "download-failures.jsonl").write_text('{"work_id":"2","permanent":true}\n')
        links = self.home / "links"
        links.mkdir()
        urls = [canonical_work_url(i) for i in ("1", "2", "3", "3", "4")]
        (links / "private.txt").write_text("\n".join([*urls, "invalid"]))
        self.cli("index", self.books, "--links", links)
        links.rename(self.home / "offline")
        preview = self.cli("queue", "--limit", "1")
        self.assertEqual(preview["duplicate_lines"], 1)
        self.assertEqual(preview["invalid_lines"], 1)
        self.assertEqual(preview["already_indexed"], 1)
        self.assertEqual(preview["unavailable"], 1)
        self.assertEqual(preview["not_indexed"], 2)
        self.assertEqual(preview["work_ids"], ["3"])
        self.assertEqual(self.cli("queue", "--offset", "1")["work_ids"], ["4"])
        self.assertFalse(preview["server_checked"])
        self.assertNotIn("private", str(preview))

    def test_index_and_queries_need_no_network_or_child_processes(self):
        self.book("1", tags=["Fluff"])
        (self.home / "links.txt").write_text(canonical_work_url("2"))

        def offline(*args, **kwargs):
            raise AssertionError("Offline catalog attempted external access")

        with (
            patch.object(catalog, "DATABASE", self.home / "index.sqlite3"),
            patch.object(download, "DEFAULT_FAILURE_LOG", self.home / "failures.jsonl"),
            patch.object(socket, "getaddrinfo", offline),
            patch.object(socket.socket, "connect", offline),
            patch.object(subprocess, "Popen", offline),
        ):
            catalog.index_library(self.books, links=self.home)
            self.assertEqual(catalog.audit_library()["searchable"], 1)
            self.assertEqual(catalog.search_library()["total"], 1)
            self.assertEqual(catalog.list_terms()["terms"][0]["value"], "Fluff")
            self.assertEqual(catalog.get_work("1")["copies"], 1)
            self.assertEqual(catalog.preview_queue()["work_ids"], ["2"])

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK not installed")
    def test_stdio_exposes_only_snapshot_queries(self):
        from mcp import Client, StdioServerParameters

        self.book("123", tags=["Fluff"], chapters="1/1")
        (self.home / "links.txt").write_text(canonical_work_url("456"))
        self.cli("index", self.books, "--links", self.home)
        expected = self.cli("search", "--tag", "fluff")
        server = StdioServerParameters(
            command=sys.executable, args=[str(REPO_ROOT / "library.py"), "serve"],
            env={"HOME": str(self.home)}, cwd=self.home,
        )

        async def exercise():
            async with Client(server, read_timeout_seconds=10) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual({tool.name for tool in tools},
                                 {"search_library", "get_work", "list_terms", "audit_library", "preview_queue"})
                for tool in tools:
                    self.assertTrue(tool.annotations.read_only_hint)
                    self.assertFalse(tool.annotations.open_world_hint)
                result = await client.call_tool("search_library", {"tag": ["fluff"]})
                self.assertEqual(result.structured_content, expected)
                result = await client.call_tool("get_work", {"work_id": "123"})
                self.assertEqual(result.structured_content["copies"], 1)
                self.assertEqual((await client.call_tool("audit_library")).structured_content["searchable"], 1)
                self.assertEqual((await client.call_tool("list_terms")).structured_content["terms"][0]["value"], "Fluff")
                self.assertEqual((await client.call_tool("preview_queue")).structured_content["work_ids"], ["456"])
                self.assertTrue((await client.call_tool("search_library", {"limit": -1})).is_error)

        asyncio.run(exercise())
