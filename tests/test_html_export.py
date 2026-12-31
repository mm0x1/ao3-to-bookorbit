"""AO3's HTML-only Download menu, through to the fields read by the sender."""

import json
import unittest
import xml.etree.ElementTree as ET
import zipfile

from ao3archiver import bookorbit, download, send
from ao3archiver.metadata import opf_prefixed_element_names, read_ao3_metadata
from ao3archiver.metrics import extract_epub_text
from tests.support import epub_reply, html, serve_work, sign_in_replies, work_page
from tests.test_download import DownloadHarness, calibre_columns, links_for, owned_library, write_links


HTML_URL = "https://download.archiveofourown.org/downloads/111/Example.html?updated_at=1700&view=full"
EXPORT = """<!DOCTYPE html><html lang="en"><head><title>Example - Pen</title></head><body>
<div id="preface"><h2 class="toc-heading">Preface</h2>
<p class="message"><b>Light &amp; Dark</b><br>
Posted originally on the <a href="https://archiveofourown.org/">Archive</a> at
<a href="https://archiveofourown.org/works/111">https://archiveofourown.org/works/111</a></p>
<div class="meta"><dl class="tags">
<dt>Rating:</dt><dd><a href="/tags/Mature">Mature</a></dd>
<dt>Archive Warning:</dt><dd><a href="/tags/Death">Major Character Death</a></dd>
<dt>Category:</dt><dd><a href="/tags/FF">F/F</a></dd>
<dt>Fandoms:</dt><dd><a href="/tags/A">A</a>, <a href="/tags/B">B</a></dd>
<dt>Relationship:</dt><dd><a href="/tags/Pair">Jo &amp; Sam</a></dd>
<dt>Character:</dt><dd><a href="/tags/Jo">Jo</a></dd>
<dt>Additional Tags:</dt><dd><a href="/tags/T">Wait, What?</a></dd>
<dt>Series:</dt><dd>Part 2 of <a href="/series/42">Nightfall</a></dd>
<dt>Collections:</dt><dd><a href="/collections/Fest">Festival</a></dd></dl>
<h1>Light &amp; Dark</h1><div class="byline">by <a>Pen</a>, <a>Quill</a></div>
<p>Summary</p><blockquote class="userstuff"><p>One <em>last</em> chance.</p><p>or<br>two &lt;3</p></blockquote>
<p>Notes</p><a href="#endnotes">End notes</a></div></div>
<div id="chapters" class="userstuff">
<div class="meta group"><h2 class="heading">Chapter 1: Déjà vu</h2></div>
<div class="userstuff"><p>Please log in, she said.<br>Été&nbsp;&amp; ice.</p></div>
<div class="meta group"><h2 class="heading">Chapter 2</h2></div>
<div class="userstuff"><p onclick="bad()">Second chapter.</p><script>bad()</script></div>
</div><div id="afterword"><div id="endnotes"><p>Thanks!</p></div></div></body></html>"""


class HtmlExportTest(DownloadHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        write_links(self.links, *links_for("111"))
        sign_in_replies(self.session)
        self.page = work_page("111", chapters="2/?", epub_href=HTML_URL.replace("&", "&amp;")).replace(
            ">EPUB<", ">HTML<"
        ).replace('<dl class="stats">', '<dd class="language" lang="fr">Français</dd><dl class="stats">')
        self.epub = self.output / "111.epub"

    def test_html_only_download_is_readable_and_ready_for_bookorbit(self):
        serve_work(self.session, "111", self.page)
        self.session.add(HTML_URL, html(200, EXPORT))
        summary = self.run_downloads(owned_loader=lambda: owned_library(**{"111": "1/?"}))

        self.assertEqual(summary.outcomes, {"updated": 1})
        self.assertEqual([s for s in self.session.requests if "/downloads/" in s], ["GET " + HTML_URL])
        self.assertTrue(download.is_complete(self.epub))
        self.assertEqual(send.read_batch(self.output).epubs[0].work_id, "111")
        fields = bookorbit.epub_field_values(self.epub)
        self.assertEqual(fields["AO3 Link"], links_for("111")[0])
        self.assertEqual(fields["AO3 Rating"], "Mature")
        self.assertEqual(fields["AO3 Chapters"], "2/?")
        self.assertEqual(fields["AO3 Kudos"], 68)
        self.assertEqual(fields["AO3 Updated"], "2018-09-14")
        self.assertGreater(fields["Local Words"], 0)
        self.assertEqual(calibre_columns(self.epub)["ao3_hits"], 1040)
        self.assertEqual(read_ao3_metadata(self.epub).authors, ("Pen", "Quill"))
        with zipfile.ZipFile(self.epub) as archive:
            package = archive.read("content.opf")
            self.assertFalse(opf_prefixed_element_names(package))
            data = ET.fromstring(package).find("{*}metadata")
            self.assertEqual(data.findtext("{*}title"), "Light & Dark")
            self.assertEqual(data.findtext("{*}language"), "fr")
            # AO3's own EPUBs carry the summary's HTML, and the statistics are added as HTML.
            self.assertTrue(data.findtext("{*}description").startswith(
                "<p>One <em>last</em> chance.</p><p>or<br>two &lt;3</p>\n\n<p><strong>AO3 statistics"
            ))
            self.assertEqual(data.find("*[@name='calibre:series']").get("content"), "Nightfall")
            self.assertEqual(data.find("*[@name='calibre:series_index']").get("content"), "2")
            tags = ["Mature", "Major Character Death", "F/F", "A", "B", "Jo & Sam", "Jo", "Wait, What?"]
            self.assertEqual(json.loads(data.find("*[@name='bookorbit:tags']").get("content")), tags)
            self.assertEqual([e.text for e in data.findall("{*}subject")], ["Fanworks", *tags])
            toc = ET.fromstring(archive.read("toc.ncx"))
            pages = [entry.get("src") for entry in toc.findall(".//{*}content")]
            self.assertEqual(len(pages), 4)
            for page in pages:
                content = archive.read(page)
                self.assertNotIn(b"bad()", content)
                ET.fromstring(content)
            self.assertIn(f'{pages[-1]}#endnotes', archive.read(pages[0]).decode())
        self.assertIn("Déjà vu Please log in, she said. Été & ice. Chapter 2 Second chapter. Thanks!", extract_epub_text(self.epub))
        self.assertEqual(self.run_downloads(dry_run=True).planned, 0)

    def test_one_shot_html_works_with_anonymous_byline(self):
        serve_work(self.session, "111", self.page.replace("2/?", "1/1"))
        preface = EXPORT.split('<div id="chapters"')[0].replace("<a>Pen</a>, <a>Quill</a>", "Anonymous")
        self.session.add(HTML_URL, html(200, preface + '<div id="chapters"><h2 class="toc-heading">Title</h2>'
                                      '<div class="userstuff"><p>Only chapter.</p></div></div>'
                                      '<div id="afterword"></div></body></html>'))
        self.assertEqual(self.run_downloads().outcomes, {"downloaded": 1})
        self.assertEqual(read_ao3_metadata(self.epub).authors, ("Anonymous",))
        self.assertIn("Only chapter.", extract_epub_text(self.epub))

    def test_native_epub_is_preferred_when_both_links_exist(self):
        serve_work(self.session, "111", self.page.replace("</li></ul></li>", '</li><li>'
                   '<a href="/downloads/111/Native.epub">EPUB</a></li></ul></li>'))
        self.session.add("https://archiveofourown.org/downloads/111/Native.epub", epub_reply("Native text"))
        self.assertEqual(self.run_downloads().outcomes, {"downloaded": 1})
        self.assertEqual(extract_epub_text(self.epub), "Native text")

    def test_bad_exports_are_recorded_and_do_not_leave_a_book(self):
        for content, reason in (
            ("<html><body>Temporarily unavailable</body></html>", "expected AO3"),
            (EXPORT.replace("/works/111", "/works/222"), "identify work"),
            (EXPORT[:-20], "truncated"),
            (EXPORT.replace('<div class="userstuff"><p onclick="bad()">Second chapter.</p><script>bad()</script></div>', ""),
             "chapters, expected 2"),
            (EXPORT.replace('<dl class="tags">', '<dl>'), "tags"),
            (EXPORT.replace("Second chapter.", "Bad\x01character"), "invalid XML"),
        ):
            with self.subTest(reason=reason):
                for _ in range(2):
                    serve_work(self.session, "111", self.page)
                    self.session.add(HTML_URL, html(200, content))
                summary = self.run_downloads()
                self.assertIn(reason, summary.still_failed["111"])
                self.assertFalse(self.epub.exists())
                failure = download.FailureLog(self.failure_log).latest()["111"]
                self.assertEqual(failure.stage, "convert")
                self.assertFalse(failure.permanent)
                sign_in_replies(self.session)

    def test_legacy_formatting_image_and_script_are_safe_in_xhtml(self):
        serve_work(self.session, "111", self.page)
        content = EXPORT.replace(
            '<p onclick="bad()">Second chapter.</p>',
            '<h2 class="heading">In-story heading</h2><p><strike>Wait</strike> '
            '<img src="https://example.org/test.jpg" alt="A cat"><a href="javascript:bad()">Link</a></p>',
        )
        self.session.add(HTML_URL, html(200, content))
        self.assertEqual(self.run_downloads().outcomes, {"downloaded": 1})
        with zipfile.ZipFile(self.epub) as archive:
            chapter = archive.read("work_split_002.xhtml").decode()
        self.assertIn("<del>Wait</del>", chapter)
        self.assertIn('<a href="https://example.org/test.jpg">A cat</a>', chapter)
        self.assertNotIn("bad()", chapter)
