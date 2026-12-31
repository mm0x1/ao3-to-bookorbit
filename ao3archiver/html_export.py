"""Turn AO3's full HTML download into a chaptered EPUB 2, entirely offline."""

from __future__ import annotations

from html import escape
from html.parser import HTMLParser
import io
import re
from urllib.parse import unquote, urljoin, urlsplit
import xml.etree.ElementTree as ET
import zipfile

from ao3archiver.ao3_client import AO3_BASE_URL
from ao3archiver.metadata import AO3Metadata, DC_NS, OPF_NS, chapter_progress


CONTAINER = """<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
TEXT_TAGS = frozenset("""
    a abbr b big blockquote br caption cite code dd del dfn div dl dt em h1 h2 h3 h4 h5 h6
    hr i img ins kbd li ol p pre q samp small span strong sub sup table tbody td tfoot th
    thead tr tt ul var
""".split())
XHTML_TAGS = {"s": "del", "strike": "del", "u": "span", "center": "div"}


def _link(target: str) -> str | None:
    if not target or target.startswith("#"):
        return target
    url = urljoin(AO3_BASE_URL, target)
    return url if urlsplit(url).scheme in ("https", "http", "mailto") else None


class _ExportParser(HTMLParser):
    """Keep passive markup and links, normalizing HTML entities and void tags to XML."""

    def __init__(self) -> None:
        super().__init__()
        self.tree = ET.TreeBuilder()
        self.stack: list[str] = []
        self.suppress = False
        self.body: ET.Element | None = None
        self.finished = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body" and self.body is None:
            self.body = self.tree.start(tag, {})
            self.stack.append(tag)
            return
        if tag in ("script", "style"):
            self.suppress = True
        if not self.stack or (tag not in TEXT_TAGS and tag not in XHTML_TAGS):
            return
        attributes = {k: v for k, v in attrs if v}
        keep = {k: v for k, v in attributes.items() if k in ("class", "id", "title", "dir", "colspan", "rowspan")}
        if tag == "center":
            keep["style"] = "text-align: center"
        if tag == "u":
            keep["style"] = "text-decoration: underline"
        # Keep remote images as links without contacting third parties.
        if tag in ("a", "img"):
            target = _link(attributes.get("href" if tag == "a" else "src", ""))
            if target:
                keep["href"] = target
        if tag == "img":
            if "a" not in self.stack:
                self.tree.start("a", keep)
            self.tree.data(attributes.get("alt", "[Image]"))
            if "a" not in self.stack:
                self.tree.end("a")
            return
        self.tree.start(XHTML_TAGS.get(tag, tag), keep)
        if tag in ("br", "hr"):
            self.tree.end(tag)
        else:
            self.stack.append(tag)

    def handle_data(self, data: str) -> None:
        if self.stack and not self.suppress:
            self.tree.data(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.suppress = False
        if tag in self.stack:
            while self.stack:
                current = self.stack.pop()
                self.tree.end(XHTML_TAGS.get(current, current))
                if current == tag:
                    break
        if tag == "html":
            self.finished = True


def _text(node: ET.Element) -> str:
    return " ".join("".join(node.itertext()).split())


def _inner_html(node: ET.Element) -> str:
    return escape(node.text or "", quote=False) + "".join(
        ET.tostring(child, encoding="unicode", method="html") for child in node
    )


def _sections(content: bytes, work: AO3Metadata) -> tuple[ET.Element, ET.Element, ET.Element]:
    parser = _ExportParser()
    parser.feed(content.decode("utf-8-sig"))
    parser.close()
    if not parser.finished or parser.stack or parser.body is None:
        raise ValueError("truncated AO3 HTML export")
    body = parser.tree.close()
    preface = body.find("div[@id='preface']")
    chapters = body.find("div[@id='chapters']")
    afterword = body.find("div[@id='afterword']")
    if preface is None or chapters is None or afterword is None:
        raise ValueError("expected AO3's HTML download with preface, chapters and afterword")
    # Summary, notes and related works can link to any number of other works.
    if not any(a.get("href") == work.work_url for a in preface.findall("./p[@class='message']/a")):
        raise ValueError(f"AO3 HTML export does not identify work {work.work_id}")
    contents = chapters.findall("div[@class='userstuff']")
    if not contents or not all(any(t.strip() for t in section.itertext()) for section in contents):
        raise ValueError("AO3 HTML export has missing or empty chapter content")
    expected = chapter_progress(work.chapters)
    if expected and len(contents) != expected[0]:
        raise ValueError(f"AO3 HTML export has {len(contents)} chapters, expected {expected[0]}")
    return preface, chapters, afterword


def _metadata(package: ET.Element, preface: ET.Element, work: AO3Metadata) -> str:
    meta = ET.SubElement(package, "metadata", {"xmlns:dc": DC_NS})
    title = preface.findtext(".//h1") or work.title
    if not title:
        raise ValueError("AO3 HTML export has no title")
    ET.SubElement(meta, "dc:identifier", id="ao3").text = work.work_url
    ET.SubElement(meta, "dc:title").text = title
    ET.SubElement(meta, "dc:language").text = work.language or "und"
    ET.SubElement(meta, "dc:publisher").text = "Archive of Our Own"
    # AO3 dates its EPUBs by the latest revision. The original date travels in ao3:published.
    if work.updated or work.published:
        ET.SubElement(meta, "dc:date").text = work.updated or work.published
    byline = preface.find(".//div[@class='byline']")
    authors = work.authors
    if byline is not None:
        authors = tuple(_text(a) for a in byline.iter("a")) or (_text(byline).removeprefix("by "),)
    for author in authors:
        ET.SubElement(meta, "dc:creator").text = author

    _tags_and_series(meta, preface)
    rows = preface.findall("./div[@class='meta']/*")
    for label, value in zip(rows, rows[1:]):
        if label.tag == "p" and _text(label) == "Summary" and value.tag == "blockquote":
            # AO3 puts the summary's HTML in its own EPUBs, so paragraphs and escapes survive.
            ET.SubElement(meta, "dc:description").text = _inner_html(value).strip()
            break
    return title


def _tags_and_series(meta: ET.Element, preface: ET.Element) -> None:
    tags = []
    for row in preface.findall("./div[@class='meta']/dl[@class='tags']/dd"):
        for link in row.findall("a"):
            path = urlsplit(link.get("href", "")).path
            if path.startswith("/tags/"):
                # AO3's EPUB uses the canonical warning name, while HTML displays a longer label.
                name = unquote(path.removeprefix("/tags/"))
                tags.append(name if name == "Choose Not To Use Archive Warnings" else _text(link))
            elif path.startswith("/series/") and meta.find("meta[@name='calibre:series']") is None:
                ET.SubElement(meta, "meta", name="calibre:series", content=_text(link))
                match = re.search(r"\b(\d+)\b", row.text or "")
                if match:
                    ET.SubElement(meta, "meta", name="calibre:series_index", content=match[1])
    if not tags:
        raise ValueError("AO3 HTML export has no recognizable tags")
    for tag in dict.fromkeys(["Fanworks", *tags]):
        ET.SubElement(meta, "dc:subject").text = tag


def _pages(preface: ET.Element, chapters: ET.Element, afterword: ET.Element) -> list[tuple[str, ET.Element]]:
    pages = [("Preface", preface)]
    for node in chapters:
        # Only AO3's own headings delimit chapters. A story can contain headings too.
        heading = None
        if node.tag == "h2" and node.get("class") == "toc-heading":
            heading = node
        elif node.get("class") == "meta group":
            heading = node.find("h2[@class='heading']")
        if heading is not None:
            pages.append((_text(heading), ET.Element("div")))
        if len(pages) == 1:
            raise ValueError("AO3 HTML export is missing its first chapter heading")
        pages[-1][1].append(node)
    if any(len(page.findall("div[@class='userstuff']")) != 1 for _, page in pages[1:]):
        raise ValueError("AO3 HTML export has mismatched headings and chapters")
    pages.append(("Afterword", afterword))
    return pages


def _xml(node: ET.Element) -> bytes:
    data = ET.tostring(node, encoding="utf-8", xml_declaration=True)
    # ElementTree can serialize control characters that XML readers reject.
    try:
        ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"AO3 HTML produced invalid XML: {error}") from error
    return data


def html_to_epub(content: bytes, work: AO3Metadata) -> bytes:
    """Build the same kind of EPUB the regular enrichment and send steps consume."""

    preface, chapters, afterword = _sections(content, work)
    package = ET.Element("package", {"xmlns": OPF_NS, "version": "2.0", "unique-identifier": "ao3"})
    title = _metadata(package, preface, work)
    manifest = ET.SubElement(package, "manifest")
    ET.SubElement(manifest, "item", {"id": "ncx", "href": "toc.ncx", "media-type": "application/x-dtbncx+xml"})
    spine = ET.SubElement(package, "spine", toc="ncx")
    toc = ET.Element("ncx", xmlns="http://www.daisy.org/z3986/2005/ncx/", version="2005-1")
    head = ET.SubElement(toc, "head")
    ET.SubElement(head, "meta", name="dtb:uid", content=work.work_url)
    ET.SubElement(ET.SubElement(toc, "docTitle"), "text").text = title
    nav = ET.SubElement(toc, "navMap")
    pages = _pages(preface, chapters, afterword)
    targets = {
        f"#{node.get('id')}": index
        for index, (_, page) in enumerate(pages)
        for node in page.iter() if node.get("id")
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", CONTAINER)
        for index, (label, page) in enumerate(pages):
            key = f"work_split_{index:03d}"
            filename = f"{key}.xhtml"
            ET.SubElement(manifest, "item", {"id": key, "href": filename, "media-type": "application/xhtml+xml"})
            ET.SubElement(spine, "itemref", idref=key)
            point = ET.SubElement(nav, "navPoint", id=key, playOrder=str(index + 1))
            ET.SubElement(ET.SubElement(point, "navLabel"), "text").text = label
            ET.SubElement(point, "content", src=filename)
            doc = ET.Element("html", xmlns="http://www.w3.org/1999/xhtml")
            ET.SubElement(ET.SubElement(doc, "head"), "title").text = label
            ET.SubElement(doc, "body").append(page)
            for link in page.iter("a"):
                href = link.get("href", "")
                if href in targets and targets[href] != index:
                    link.set("href", f"work_split_{targets[href]:03d}.xhtml{href}")
            archive.writestr(filename, _xml(doc))
        archive.writestr("content.opf", _xml(package))
        archive.writestr("toc.ncx", _xml(toc))
    return buffer.getvalue()
