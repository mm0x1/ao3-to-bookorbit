"""Read AO3 statistics and preserve them in EPUB metadata."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from xml.parsers import expat

DC_NS = "http://purl.org/dc/elements/1.1/"
OPF_NS = "http://www.idpf.org/2007/opf"
CALIBRE_NS = "http://calibre.kovidgoyal.net/2009/metadata"
DCTERMS_NS = "http://purl.org/dc/terms/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

STAT_FIELDS = (
    "published",
    "updated",
    "status",
    "words",
    "chapters",
    "comments",
    "kudos",
    "bookmarks",
    "hits",
)
WORK_ID_PATTERN = re.compile(r"/works/(\d+)(?:/|[?#]|$)")
AO3_STATS_BLOCK_PATTERN = re.compile(
    r"\s*<p><strong>AO3 statistics</strong>.*?</p>",
    re.DOTALL,
)
AO3_RATINGS = (
    "General Audiences",
    "Teen And Up Audiences",
    "Mature",
    "Explicit",
    "Not Rated",
)
_ANY_RATING = "|".join(re.escape(rating) for rating in AO3_RATINGS)
# On an EPUB's front page the rating is a labelled row. Anchoring on the label
# keeps a work tag such as "Explicit Consent" from being read as a rating.
FRONT_PAGE_RATING_PATTERN = re.compile(rf"Rating:\s*({_ANY_RATING})\b", re.IGNORECASE)
FRONT_PAGE_NAMES = ("_split_000.xhtml", "title_page.xhtml")
TAG_PATTERN = re.compile(r"<[^>]+>")
AO3_OPTIONAL_META_NAMES = (
    "ao3:published",
    "ao3:updated",
    "ao3:status",
    "ao3:words",
    "ao3:chapters",
    "ao3:comments",
    "ao3:kudos",
    "ao3:bookmarks",
    "ao3:hits",
    "ao3:category",
    "ao3:local_words",
    "ao3:local_gfog",
)


@dataclass(frozen=True)
class AO3Metadata:
    """Metadata that can be read from an AO3 work page or enriched EPUB."""

    work_id: str
    work_url: str
    title: str | None = None
    authors: tuple[str, ...] = ()
    category: str | None = None
    rating: str | None = None
    published: str | None = None
    updated: str | None = None
    status: str | None = None
    words: int | None = None
    chapters: str | None = None
    comments: int | None = None
    kudos: int | None = None
    bookmarks: int | None = None
    hits: int | None = None
    local_words: int | None = None
    local_gfog: float | None = None
    language: str | None = None


class _AO3StatsParser(HTMLParser):
    """Extract the values in AO3's ``dd`` elements for work statistics."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stats: dict[str, str] = {}
        self.categories: list[str] = []
        self.language: str | None = None
        self.rating: str | None = None
        self._depth = 0
        self._category_depth: int | None = None
        self._category_anchor_depth: int | None = None
        self._category_parts: list[str] = []
        self._rating_depth: int | None = None
        self._rating_parts: list[str] = []
        self._active_stat: str | None = None
        self._active_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._depth += 1
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "dd" and "language" in classes:
            self.language = attributes.get("lang")
        if tag.lower() == "dd" and "category" in classes and self._category_depth is None:
            self._category_depth = self._depth
        if (
            tag.lower() == "a"
            and self._category_depth is not None
            and self._category_anchor_depth is None
        ):
            self._category_anchor_depth = self._depth
            self._category_parts = []
        if tag.lower() == "dd" and "rating" in classes and self._rating_depth is None:
            self._rating_depth = self._depth
            self._rating_parts = []
        if tag.lower() != "dd":
            return

        stat = next((field for field in STAT_FIELDS if field in classes), None)
        if stat is not None:
            self._active_stat = stat
            self._active_parts = []

    def handle_data(self, data: str) -> None:
        if self._category_anchor_depth is not None and self._depth >= self._category_anchor_depth:
            self._category_parts.append(data)
        if self._rating_depth is not None:
            self._rating_parts.append(data)
        if self._active_stat is not None:
            self._active_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._category_anchor_depth == self._depth:
            value = " ".join("".join(self._category_parts).split())
            if value:
                self.categories.append(value)
            self._category_anchor_depth = None
            self._category_parts = []
        if self._category_depth == self._depth:
            self._category_depth = None
        if self._rating_depth == self._depth:
            self.rating = canonical_rating("".join(self._rating_parts))
            self._rating_depth = None
            self._rating_parts = []
        if tag.lower() == "dd" and self._active_stat is not None:
            value = " ".join("".join(self._active_parts).split())
            self.stats[self._active_stat] = value
            self._active_stat = None
            self._active_parts = []
        self._depth = max(0, self._depth - 1)


def canonical_rating(value: str | None) -> str | None:
    """Return AO3's own spelling when ``value`` is exactly one of AO3's ratings.

    Matched whole, because this also decides whether a tag is a rating, and
    AO3 has work tags such as "Explicit Consent" that merely contain one.
    """

    if not value:
        return None
    collapsed = " ".join(value.split()).casefold()
    return next((rating for rating in AO3_RATINGS if rating.casefold() == collapsed), None)


def _document_text(raw: bytes) -> str:
    return " ".join(unescape(TAG_PATTERN.sub(" ", raw.decode("utf-8", errors="replace"))).split())


def read_front_page_rating(epub_path: str | Path) -> str | None:
    """Read the rating from the page every fanfic EPUB opens with.

    AO3's own export states it in the preface (``*_split_000.xhtml``) and
    FanFicFare's on its title page, both as a ``Rating:`` row. Chapter
    documents are never read: a rating named in the story text is not the
    work's rating.
    """

    with zipfile.ZipFile(epub_path) as archive:
        names = archive.namelist()
        for suffix in FRONT_PAGE_NAMES:
            front_page = next((name for name in sorted(names) if name.endswith(suffix)), None)
            if front_page is None:
                continue
            match = FRONT_PAGE_RATING_PATTERN.search(_document_text(archive.read(front_page)))
            if match is not None:
                return canonical_rating(match.group(1))
    return None


CHAPTERS_PATTERN = re.compile(r"^\s*([\d,]+)\s*/\s*([\d,]+|\?)\s*$")


def chapter_progress(text: str | None) -> tuple[int, int | None] | None:
    """AO3's chapter count ("3/?", "3/10") as (written, planned), planned None when AO3 says "?".

    None when there is no count, or it is not in that shape.
    """

    match = CHAPTERS_PATTERN.match(text) if text else None
    if match is None:
        return None
    written = int(match.group(1).replace(",", ""))
    planned = None if match.group(2) == "?" else int(match.group(2).replace(",", ""))
    return written, planned


def chapters_grew(before: str | None, after: str | None) -> bool:
    """Whether a chapter count went up. A count that cannot be read never says so."""

    old, new = chapter_progress(before), chapter_progress(after)
    return old is not None and new is not None and new[0] > old[0]


def is_in_progress(text: str | None) -> bool | None:
    """Whether a work is unfinished by its chapter count; None when the count cannot be read."""

    progress = chapter_progress(text)
    if progress is None:
        return None
    written, planned = progress
    return planned is None or written < planned


def extract_work_id(url: str) -> str:
    """Return the numeric AO3 work id from a work URL."""

    match = WORK_ID_PATTERN.search(url)
    if match is None:
        raise ValueError(f"Could not find an AO3 work id in URL: {url}")
    return match.group(1)


def canonical_work_url(url_or_id: str) -> str:
    """Return the stable public URL for an AO3 work."""

    work_id = url_or_id if url_or_id.isdigit() else extract_work_id(url_or_id)
    return f"https://archiveofourown.org/works/{work_id}"


def _parse_count(value: str | None) -> int | None:
    if value is None:
        return None

    digits = re.sub(r"[^0-9]", "", value)
    return int(digits) if digits else None


# AO3 leaves the Comments, Kudos, and Bookmarks rows out of a work's stats block
# when the count is zero. Across the 14,392 complete backfill records not one
# of these counts was 0, and the 47 partial records lacked only comments or
# bookmarks. Hits is always shown, so it marks a genuine stats block.
OMITTED_WHEN_ZERO = frozenset({"comments", "kudos", "bookmarks"})


def _count_or_omitted_zero(values: Mapping[str, str], field: str) -> int | None:
    if field in values:
        return _parse_count(values[field])
    if field in OMITTED_WHEN_ZERO and "hits" in values:
        return 0
    return None


def parse_ao3_metadata(html: str, work_url: str) -> AO3Metadata:
    """Parse AO3's work statistics from an HTML response."""

    parser = _AO3StatsParser()
    parser.feed(html)
    parser.close()

    if not parser.stats:
        raise ValueError("AO3 work page did not contain a statistics block")

    values = parser.stats
    work_id = extract_work_id(work_url)
    # AO3 uses class="status" for the date labelled Updated or Completed.
    updated = values.get("updated")
    if not updated and re.fullmatch(r"\d{4}-\d{2}-\d{2}", values.get("status", "")):
        updated = values["status"]
    return AO3Metadata(
        work_id=work_id,
        work_url=canonical_work_url(work_id),
        category=", ".join(parser.categories) or None,
        rating=parser.rating,
        published=values.get("published"),
        updated=updated,
        status=values.get("status"),
        language=parser.language,
        words=_parse_count(values.get("words")),
        chapters=values.get("chapters"),
        comments=_count_or_omitted_zero(values, "comments"),
        kudos=_count_or_omitted_zero(values, "kudos"),
        bookmarks=_count_or_omitted_zero(values, "bookmarks"),
        hits=_parse_count(values.get("hits")),
    )


def metadata_from_csv_row(row: Mapping[str, str | None], work_url: str) -> AO3Metadata | None:
    """Build metadata from an ao3downloader CSV row when counter fields exist."""

    counter_fields = ("comments", "kudos", "bookmarks", "hits")
    if not any(field in row for field in counter_fields):
        return None

    def value(name: str) -> str | None:
        raw = row.get(name)
        if raw is None:
            return None
        cleaned = raw.strip()
        return cleaned or None

    author = value("author")
    authors = (author,) if author else ()
    category = value("category") or value("categories")
    status = value("status")
    if status is None and value("complete") is not None:
        status = "Complete" if value("complete") == "True" else "Incomplete"

    work_id = extract_work_id(work_url)
    return AO3Metadata(
        work_id=work_id,
        work_url=canonical_work_url(work_id),
        title=value("title"),
        authors=authors,
        category=category,
        published=value("published"),
        updated=value("updated"),
        status=status,
        words=_parse_count(value("words")),
        chapters=value("chapters"),
        comments=_parse_count(value("comments")),
        kudos=_parse_count(value("kudos")),
        bookmarks=_parse_count(value("bookmarks")),
        hits=_parse_count(value("hits")),
    )


def _qname(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_rootfile(container: ET.Element) -> str:
    for element in container.iter():
        if _local_name(element.tag) == "rootfile":
            full_path = element.attrib.get("full-path")
            if full_path:
                return full_path
    raise ValueError("EPUB container did not declare a rootfile")


def _find_metadata_element(package: ET.Element) -> ET.Element:
    for element in package:
        if _local_name(element.tag) == "metadata":
            return element
    raise ValueError("EPUB package did not contain a metadata element")


def _metadata_children(metadata: ET.Element, name: str) -> Iterator[ET.Element]:
    for child in metadata:
        if _local_name(child.tag) == "meta" and child.attrib.get("name") == name:
            yield child


def _set_meta_value(metadata: ET.Element, name: str, value: str) -> None:
    matches = list(_metadata_children(metadata, name))
    existing = matches[0] if matches else None
    if existing is None:
        existing = ET.SubElement(metadata, _qname(OPF_NS, "meta"), {"name": name})
    for duplicate in matches[1:]:
        metadata.remove(duplicate)
    existing.set("content", value)


def _remove_meta_value(metadata: ET.Element, name: str) -> None:
    for element in list(_metadata_children(metadata, name)):
        metadata.remove(element)


def _get_meta_value(metadata: ET.Element, name: str) -> str | None:
    element = next(_metadata_children(metadata, name), None)
    if element is None:
        return None
    return element.attrib.get("content")


def _find_dc_element(metadata: ET.Element, name: str) -> ET.Element | None:
    qualified_name = _qname(DC_NS, name)
    return next((child for child in metadata if child.tag == qualified_name), None)


def rating_subjects(metadata: ET.Element) -> tuple[str, ...]:
    """Ratings already in the tag list, as they are written in the file."""

    return tuple(
        " ".join(child.text.split())
        for child in metadata
        if child.tag == _qname(DC_NS, "subject")
        and child.text
        and canonical_rating(child.text) is not None
    )


def _add_rating_subject(metadata: ET.Element, rating: str) -> None:
    """Add the rating as one more tag, beside the tags AO3 already exports.

    ``dc:subject`` is where AO3's own export puts every other tag, so Calibre
    shows the rating as a Tag and BookOrbit as a Genre, with nothing to
    configure and nothing else to keep in step.
    """

    subject = ET.Element(_qname(DC_NS, "subject"))
    subject.text = rating
    children = list(metadata)
    last_subject = max(
        (index for index, child in enumerate(children) if child.tag == _qname(DC_NS, "subject")),
        default=None,
    )
    if last_subject is None:
        metadata.append(subject)
    else:
        metadata.insert(last_subject + 1, subject)


def _add_bookorbit_tags(metadata: ET.Element) -> None:
    """BookOrbit imports subjects as genres. Its separate tags field accepts a JSON array."""

    if any(child.get("name") == "bookorbit:tags" or child.get("property") == "bookorbit:tags"
           for child in metadata):
        return  # Preserve tags already curated in BookOrbit.
    # AO3 adds Fanworks as a general genre before the work's own tags.
    tags = dict.fromkeys(
        item.text.strip() for item in metadata.findall(_qname(DC_NS, "subject"))
        if item.text and item.text.strip() not in ("", "Fanworks")
    )
    if tags:
        _set_meta_value(metadata, "bookorbit:tags", json.dumps(list(tags), ensure_ascii=False))


def _set_ao3_identifier(metadata: ET.Element, work_url: str) -> None:
    identifier = None
    for child in metadata:
        if child.tag != _qname(DC_NS, "identifier"):
            continue
        if child.attrib.get("id") == "ao3" or child.attrib.get(_qname(OPF_NS, "scheme")) == "ao3":
            identifier = child
            break

    if identifier is None:
        identifier = ET.Element(_qname(DC_NS, "identifier"))
        metadata.append(identifier)

    identifier.set("id", "ao3")
    identifier.set(_qname(OPF_NS, "scheme"), "ao3")
    identifier.text = work_url


def _format_statistics(metadata: AO3Metadata) -> str:
    values: list[tuple[str, str | int | float | None]] = [
        ("Published", metadata.published),
        ("Updated", metadata.updated),
        ("Status", metadata.status),
        ("Words", metadata.words),
        ("Chapters", metadata.chapters),
        ("Comments", metadata.comments),
        ("Kudos", metadata.kudos),
        ("Bookmarks", metadata.bookmarks),
        ("Hits", metadata.hits),
        ("Category", metadata.category),
        ("Local Words", metadata.local_words),
        ("Gunning Fog", metadata.local_gfog),
    ]
    lines = [
        # Floats are rounded for reading only; the column value stays exact.
        f"{label}: {escape(f'{value:.2f}' if isinstance(value, float) else str(value))}"
        for label, value in values
        if value is not None
    ]
    return "<p><strong>AO3 statistics</strong><br/>" + "<br/>".join(lines) + "</p>"


def _update_description(metadata_element: ET.Element, metadata: AO3Metadata) -> None:
    description = _find_dc_element(metadata_element, "description")
    if description is None:
        description = ET.Element(_qname(DC_NS, "description"))
        metadata_element.append(description)

    current = description.text or ""
    statistics = _format_statistics(metadata)
    if AO3_STATS_BLOCK_PATTERN.search(current):
        description.text = AO3_STATS_BLOCK_PATTERN.sub(statistics, current, count=1)
    else:
        separator = "\n\n" if current.strip() else ""
        description.text = f"{current}{separator}{statistics}"


def _metadata_values(metadata: AO3Metadata) -> dict[str, str]:
    values = {
        "ao3:metadata_version": "1",
        "ao3:work_id": metadata.work_id,
        "ao3:work_url": metadata.work_url,
    }
    optional_values: dict[str, str | int | float | None] = {
        "ao3:published": metadata.published,
        "ao3:updated": metadata.updated,
        "ao3:status": metadata.status,
        "ao3:words": metadata.words,
        "ao3:chapters": metadata.chapters,
        "ao3:comments": metadata.comments,
        "ao3:kudos": metadata.kudos,
        "ao3:bookmarks": metadata.bookmarks,
        "ao3:hits": metadata.hits,
        "ao3:category": metadata.category,
        "ao3:local_words": metadata.local_words,
        "ao3:local_gfog": metadata.local_gfog,
    }
    values.update(
        {
            name: str(value)
            for name, value in optional_values.items()
            if value is not None
        }
    )
    return values


def _calibre_user_metadata(
    metadata: AO3Metadata,
    columns: Sequence[tuple[str, str, str, str]],
) -> dict[str, str]:
    """Render Calibre custom-column values as OPF ``calibre:user_metadata`` metas.

    Calibre's importer reads these on add and populates the matching custom
    columns, so a downloaded EPUB carries its own Calibre metadata. Columns
    that do not already exist in the target library are ignored by Calibre.
    """

    values: dict[str, str] = {}
    for index, (label, display_name, datatype, attribute) in enumerate(columns, start=1):
        value = getattr(metadata, attribute, None)
        if value is None:
            continue
        payload = {
            "table": f"custom_column_{index}",
            "column": "value",
            "datatype": datatype,
            "is_multiple": None,
            "kind": "field",
            "name": display_name,
            "search_terms": [f"#{label}"],
            "label": label,
            "colnum": index,
            "display": {},
            "is_custom": True,
            "is_category": False,
            "link_column": "value",
            "category_sort": "value",
            "is_csp": False,
            "is_editable": True,
            "#value#": value,
            "#extra#": None,
        }
        values[f"calibre:user_metadata:#{label}"] = json.dumps(payload, sort_keys=True)
    return values


def _use_default_opf_namespace(package: ET.Element) -> None:
    """Write OPF elements under a default namespace rather than a prefix.

    ``<opf:package>`` and ``<package xmlns="...opf">`` are the same document:
    the namespace identifies an element, not the prefix. Readers that look
    elements up by their literal name disagree. BookOrbit's shows an empty
    book, because its manifest and spine lookups miss, and Calibre's importer
    skips a prefixed ``<opf:meta>`` custom column. AO3 and Calibre both write
    the default-namespace form, so this project does too.

    Attributes keep their prefix: a default namespace never applies to an
    attribute name, so ``opf:role`` and ``opf:scheme`` must stay qualified.
    """

    if package.tag != _qname(OPF_NS, "package"):
        return
    for element in package.iter():
        if element.tag.startswith(f"{{{OPF_NS}}}"):
            element.tag = _local_name(element.tag)
    # ElementTree will not declare a default namespace while any attribute is
    # unqualified, which every OPF's href and id are, so declare it directly.
    package.attrib = {"xmlns": OPF_NS, **package.attrib}


def _serialize_package(package: ET.Element) -> bytes:
    ET.register_namespace("dc", DC_NS)
    ET.register_namespace("opf", OPF_NS)
    ET.register_namespace("calibre", CALIBRE_NS)
    ET.register_namespace("dcterms", DCTERMS_NS)
    ET.register_namespace("xsi", XSI_NS)
    _use_default_opf_namespace(package)
    return ET.tostring(package, encoding="utf-8", xml_declaration=True)


def opf_prefixed_element_names(package_bytes: bytes) -> tuple[str, ...]:
    """OPF elements written with a prefix, named as they appear in the file.

    Parsed twice, once keeping names exactly as written and once resolving
    namespaces, because a namespace-aware parser cannot report the prefix and
    the prefix is the whole question here.
    """

    written: list[str] = []
    resolved: list[str] = []
    for names, separator in ((written, None), (resolved, "\n")):
        parser = expat.ParserCreate(namespace_separator=separator)
        parser.StartElementHandler = lambda name, _attributes, sink=names: sink.append(name)
        parser.Parse(package_bytes, True)
    return tuple(
        name
        for name, qualified in zip(written, resolved)
        if ":" in name and qualified.startswith(f"{OPF_NS}\n")
    )


def validate_epub_file(epub_path: str | Path) -> None:
    """Raise if a file is not a minimally valid EPUB container."""

    _validated_metadata(epub_path)


def _validated_metadata(epub_path: str | Path) -> ET.Element:
    path = Path(epub_path)
    with zipfile.ZipFile(path, "r") as source:
        entries = source.infolist()
        if not entries or entries[0].filename != "mimetype":
            raise ValueError("EPUB mimetype entry must be first")
        if entries[0].compress_type != zipfile.ZIP_STORED:
            raise ValueError("EPUB mimetype entry must be uncompressed")
        if source.read("mimetype") != b"application/epub+zip":
            raise ValueError("EPUB has an invalid mimetype")

        container = ET.fromstring(source.read("META-INF/container.xml"))
        opf_path = _find_rootfile(container)
        package = ET.fromstring(source.read(opf_path))
        return _find_metadata_element(package)


def _rewrite_epub(epub_path: Path, replacements: dict[str, bytes]) -> None:
    original_mode = stat.S_IMODE(epub_path.stat().st_mode)
    temporary_path: str | None = None
    try:
        with zipfile.ZipFile(epub_path, "r") as source:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=f".{epub_path.name}.",
                suffix=".tmp",
                dir=epub_path.parent,
                delete=False,
            ) as temporary:
                temporary_path = temporary.name

            with zipfile.ZipFile(temporary_path, "w") as target:
                for info in source.infolist():
                    data = replacements.get(info.filename, source.read(info.filename))
                    if info.filename == "mimetype":
                        target.writestr(info, data, compress_type=zipfile.ZIP_STORED)
                    else:
                        target.writestr(info, data)

        os.chmod(temporary_path, original_mode)
        os.replace(temporary_path, epub_path)
        temporary_path = None
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def enrich_epub(
    epub_path: str | Path,
    metadata: AO3Metadata,
    *,
    calibre_columns: Sequence[tuple[str, str, str, str]] | None = None,
    bookorbit_tags: bool = False,
) -> None:
    """Add AO3 identifiers, statistics, and a visible comments block to an EPUB.

    When ``calibre_columns`` is given, Calibre custom-column values are baked in
    as well so importing the file populates those columns directly.
    """

    path = Path(epub_path)
    with zipfile.ZipFile(path, "r") as source:
        container = ET.fromstring(source.read("META-INF/container.xml"))
        opf_path = _find_rootfile(container)
        package = ET.fromstring(source.read(opf_path))

    metadata_element = _find_metadata_element(package)
    _set_ao3_identifier(metadata_element, metadata.work_url)
    _update_description(metadata_element, metadata)
    metadata_values = _metadata_values(metadata)
    for name, value in metadata_values.items():
        _set_meta_value(metadata_element, name, value)
    for name in AO3_OPTIONAL_META_NAMES:
        if name not in metadata_values:
            _remove_meta_value(metadata_element, name)
    if calibre_columns:
        for name, value in _calibre_user_metadata(metadata, calibre_columns).items():
            _set_meta_value(metadata_element, name, value)
    if metadata.rating is not None and not rating_subjects(metadata_element):
        _add_rating_subject(metadata_element, metadata.rating)
    if bookorbit_tags:
        _add_bookorbit_tags(metadata_element)

    _rewrite_epub(path, {opf_path: _serialize_package(package)})


def enrich_epub_portable(epub_path: str | Path, metadata: AO3Metadata) -> None:
    """Add namespaced AO3/local metadata without changing standard EPUB fields."""

    path = Path(epub_path)
    with zipfile.ZipFile(path, "r") as source:
        container = ET.fromstring(source.read("META-INF/container.xml"))
        opf_path = _find_rootfile(container)
        package = ET.fromstring(source.read(opf_path))

    metadata_element = _find_metadata_element(package)
    for name, value in _metadata_values(metadata).items():
        _set_meta_value(metadata_element, name, value)
    _rewrite_epub(path, {opf_path: _serialize_package(package)})


def repair_epub(epub_path: str | Path, *, rating: str | None = None) -> None:
    """Rewrite an EPUB's OPF in the standard form, optionally adding a rating tag.

    Nothing else is touched: no statistics, no identifier, no columns. This is
    for files that were written with prefixed OPF elements, or downloaded
    before the rating was part of the tag list.
    """

    path = Path(epub_path)
    with zipfile.ZipFile(path, "r") as source:
        container = ET.fromstring(source.read("META-INF/container.xml"))
        opf_path = _find_rootfile(container)
        package = ET.fromstring(source.read(opf_path))

    if rating is not None:
        metadata_element = _find_metadata_element(package)
        if not rating_subjects(metadata_element):
            _add_rating_subject(metadata_element, rating)

    _rewrite_epub(path, {opf_path: _serialize_package(package)})


def read_epub_package(epub_path: str | Path) -> tuple[str, bytes]:
    """Return an EPUB's OPF path and its bytes exactly as stored."""

    with zipfile.ZipFile(epub_path, "r") as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        opf_path = _find_rootfile(container)
        return opf_path, archive.read(opf_path)


def epub_rating_subjects(epub_path: str | Path) -> tuple[str, ...]:
    """Ratings already in an EPUB's tag list."""

    package = ET.fromstring(read_epub_package(epub_path)[1])
    return rating_subjects(_find_metadata_element(package))


def _read_dc_text(metadata: ET.Element, name: str) -> str | None:
    element = _find_dc_element(metadata, name)
    if element is None or element.text is None:
        return None
    value = " ".join(element.text.split())
    return value or None


def _read_dc_authors(metadata: ET.Element) -> tuple[str, ...]:
    return tuple(
        " ".join(child.text.split())
        for child in metadata
        if child.tag == _qname(DC_NS, "creator") and child.text and child.text.strip()
    )


def _read_int_meta(metadata: ET.Element, name: str) -> int | None:
    value = _get_meta_value(metadata, name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as error:
        raise ValueError(f"Invalid integer in EPUB metadata {name}: {value}") from error


def _read_float_meta(metadata: ET.Element, name: str) -> float | None:
    value = _get_meta_value(metadata, name)
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except ValueError as error:
        raise ValueError(f"Invalid float in EPUB metadata {name}: {value}") from error


def read_ao3_metadata(epub_path: str | Path) -> AO3Metadata:
    """Read metadata previously written by :func:`enrich_epub`."""

    package = ET.fromstring(read_epub_package(epub_path)[1])
    return _ao3_from_metadata(_find_metadata_element(package), Path(epub_path))


def read_catalog_metadata(path: Path) -> tuple[AO3Metadata, tuple[str, ...]]:
    """Validate the container and read the stats and subjects in one pass."""

    element = _validated_metadata(path)
    tags = tuple(dict.fromkeys(
        " ".join(child.text.split()) for child in element.findall(_qname(DC_NS, "subject"))
        if child.text and child.text.strip()
    ))
    return _ao3_from_metadata(element, path), tags


def _ao3_from_metadata(metadata_element: ET.Element, path: Path) -> AO3Metadata:
    work_id = _get_meta_value(metadata_element, "ao3:work_id")
    work_url = _get_meta_value(metadata_element, "ao3:work_url")
    if work_id is None or work_url is None:
        raise ValueError(f"EPUB does not contain AO3 metadata: {path}")
    if work_url != canonical_work_url(work_id):
        raise ValueError(f"EPUB AO3 metadata URL does not match its work id: {path}")

    return AO3Metadata(
        work_id=work_id,
        work_url=work_url,
        title=_read_dc_text(metadata_element, "title"),
        authors=_read_dc_authors(metadata_element),
        language=_read_dc_text(metadata_element, "language"),
        category=_get_meta_value(metadata_element, "ao3:category"),
        published=_get_meta_value(metadata_element, "ao3:published"),
        updated=_get_meta_value(metadata_element, "ao3:updated"),
        status=_get_meta_value(metadata_element, "ao3:status"),
        words=_read_int_meta(metadata_element, "ao3:words"),
        chapters=_get_meta_value(metadata_element, "ao3:chapters"),
        comments=_read_int_meta(metadata_element, "ao3:comments"),
        kudos=_read_int_meta(metadata_element, "ao3:kudos"),
        bookmarks=_read_int_meta(metadata_element, "ao3:bookmarks"),
        hits=_read_int_meta(metadata_element, "ao3:hits"),
        local_words=_read_int_meta(metadata_element, "ao3:local_words"),
        local_gfog=_read_float_meta(metadata_element, "ao3:local_gfog"),
    )


def _calibre_readable_user_metadata(epub_path: str | Path) -> dict[str, object]:
    """Return ``{label: parsed content}`` for every custom-column entry Calibre would import.

    Calibre matches ``//*[name() = "meta" and starts-with(@name, "calibre:user_metadata:")]``,
    so ``<meta>`` counts whether or not a default namespace applies, but ``<opf:meta>`` never
    does. ElementTree drops prefixes, so the package is read without namespace processing to
    see names exactly as written.
    """

    package = read_epub_package(epub_path)[1]
    entries: dict[str, object] = {}

    def start_element(tag: str, attributes: dict[str, str]) -> None:
        name = attributes.get("name", "")
        if tag != "meta" or not name.startswith("calibre:user_metadata:#"):
            return
        try:
            payload = json.loads(attributes.get("content", ""))
        except json.JSONDecodeError:
            return
        if isinstance(payload, dict):
            entries[name.split(":#", 1)[1]] = payload

    parser = expat.ParserCreate()
    parser.StartElementHandler = start_element
    parser.Parse(package, True)
    return entries


def read_calibre_user_metadata(epub_path: str | Path) -> dict[str, object]:
    """Return ``{label: value}`` for the custom columns Calibre would import from an EPUB."""

    return {label: payload.get("#value#") for label, payload in _calibre_readable_user_metadata(epub_path).items()}


def has_calibre_user_metadata(epub_path: str | Path) -> bool:
    """Return whether an EPUB carries Calibre custom-column values Calibre can read."""

    try:
        return bool(_calibre_readable_user_metadata(epub_path))
    except (KeyError, ValueError, OSError, zipfile.BadZipFile, ET.ParseError, expat.ExpatError):
        return False


def has_ao3_metadata(epub_path: str | Path) -> bool:
    """Return whether an EPUB contains metadata written by this project."""

    try:
        read_ao3_metadata(epub_path)
    except (KeyError, ValueError, OSError, zipfile.BadZipFile, ET.ParseError):
        return False
    return True
