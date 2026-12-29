"""Private snapshot of enriched EPUBs. Only the explicit index operation opens books."""

from collections.abc import Iterator
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Literal
import xml.etree.ElementTree as ET
import zipfile
import zlib

from ao3archiver.common import STATE_DIR, utc_now
from ao3archiver.metadata import canonical_rating, chapter_progress, read_catalog_metadata

DATABASE = STATE_DIR / "library.sqlite3"
Status = Literal["any", "complete", "wip", "unknown"]
Sort = Literal["kudos", "gems", "shortest"]
Kind = Literal["tag", "author"]


def _epubs(folder: Path) -> Iterator[Path]:
    for path in folder.iterdir():
        if path.name.startswith(".") or path.is_symlink():
            continue
        if path.is_dir():
            yield from _epubs(path)
        elif path.suffix.lower() == ".epub" and path.is_file():
            yield path


def _add(db: sqlite3.Connection, path: Path) -> None:
    work, tags = read_catalog_metadata(path)
    if not work.work_id.isascii() or not work.work_id.isdigit():
        raise ValueError("Invalid work ID")
    progress = chapter_progress(work.chapters)
    status = "unknown"
    if progress and progress[0] > 0:
        written, planned = progress
        if planned is None or written < planned:
            status = "wip"
        elif written == planned:
            status = "complete"
    words = work.words if work.words is not None else work.local_words
    rating = next((value for tag in tags if (value := canonical_rating(tag))), None)
    # Keep the agent-visible fields explicit. Work URLs can trigger automatic link previews.
    details = dict(
        work_id=work.work_id, title=work.title, authors=work.authors, language=work.language,
        category=work.category, rating=rating, tags=tags, completion=status, chapters=work.chapters,
        published=work.published, updated=work.updated, word_count=words, local_gfog=work.local_gfog,
        hits=work.hits, kudos=work.kudos, comments=work.comments, bookmarks=work.bookmarks,
    )
    db.execute(
        """INSERT INTO works VALUES (?, 1, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(work_id) DO UPDATE SET copies = copies + 1""",
        (work.work_id, status, words, work.kudos, work.hits, rating, json.dumps(details, allow_nan=False)),
    )
    db.executemany("INSERT OR IGNORE INTO terms VALUES (?, ?, ?, ?)", (
        (kind, value.casefold(), work.work_id, value)
        for kind, values in (("tag", tags), ("author", work.authors)) for value in values
    ))


def _index_queue(db: sqlite3.Connection, links: Path) -> None:
    from ao3archiver.download import DEFAULT_FAILURE_LOG, FailureLog, load_link_inventory

    if not links.is_dir() or any(path.is_symlink() for path in links.glob("*.txt")):
        raise ValueError("Choose a links directory with regular text files.")
    inventory = load_link_inventory(links)
    unavailable = FailureLog(DEFAULT_FAILURE_LOG).permanently_unavailable()
    indexed = {row[0] for row in db.execute("SELECT work_id FROM works")}
    pending = []
    skipped = present = 0
    for target in inventory.targets:
        if target.work_id in indexed:
            present += 1
        elif target.work_id in unavailable:
            skipped += 1
        else:
            pending.append(target.work_id)
    counts = dict(duplicate_lines=inventory.duplicates, invalid_lines=len(inventory.invalid),
                  already_indexed=present, unavailable=skipped, not_indexed=len(pending))
    db.execute("INSERT INTO queue_counts VALUES (?)", (json.dumps(counts),))
    db.executemany("INSERT INTO pending VALUES (?, ?)", enumerate(pending))


def _build(db: sqlite3.Connection, folder: Path, links: Path | None) -> dict[str, object]:
    db.executescript("""
        CREATE TABLE works(work_id TEXT PRIMARY KEY, copies INTEGER, status TEXT, words INTEGER,
                           kudos INTEGER, hits INTEGER, rating TEXT, details TEXT);
        CREATE TABLE terms(kind TEXT, value TEXT, work_id TEXT, label TEXT, PRIMARY KEY(kind, value, work_id));
        CREATE TABLE snapshot(report TEXT);
        CREATE TABLE queue_counts(report TEXT);
        CREATE TABLE pending(position INTEGER PRIMARY KEY, work_id TEXT);
    """)
    epubs = rejected = 0
    examples = []
    for path in _epubs(folder):
        epubs += 1
        try:
            _add(db, path)
        except (ValueError, LookupError, OverflowError, ET.ParseError, zipfile.BadZipFile,
                RuntimeError, EOFError, zlib.error):
            rejected += 1
            if len(examples) < 20:
                examples.append(str(path.relative_to(folder)))
    if epubs == rejected:
        raise ValueError("No usable enriched EPUBs found. The previous index was left alone.")
    if links is not None:
        _index_queue(db, links)
    duplicates = db.execute("SELECT work_id FROM works WHERE copies > 1 ORDER BY work_id LIMIT 20")
    searchable, duplicate_count, unknown, unrated = db.execute("""
        SELECT count(*) FILTER (WHERE copies = 1), count(*) FILTER (WHERE copies > 1),
               count(*) FILTER (WHERE copies = 1 AND status = 'unknown'),
               count(*) FILTER (WHERE copies = 1 AND rating IS NULL)
        FROM works
    """).fetchone()
    report = dict(indexed_at=utc_now(), epubs=epubs, rejected=rejected, searchable=searchable,
                  duplicates=duplicate_count, duplicate_ids=[row[0] for row in duplicates],
                  unknown_chapters=unknown, missing_ratings=unrated, queue_included=links is not None)
    db.execute("INSERT INTO snapshot VALUES (?)", (json.dumps(report),))
    # The local operator can locate bad files. Never persist their paths for agents.
    return dict(report, rejected_examples=examples)


def index_library(folder: Path, *, links: Path | None = None) -> dict[str, object]:
    """Publish a complete snapshot in one rename, keeping the last one on interruption."""

    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DATABASE.parent) as directory:
        temporary = Path(directory) / DATABASE.name
        temporary.touch(mode=0o600)
        with closing(sqlite3.connect(temporary)) as db, db:
            result = _build(db, folder, links)
        os.replace(temporary, DATABASE)
    return result


def _open() -> sqlite3.Connection:
    if not DATABASE.is_file():
        raise ValueError("No local catalog. Run library.py index FOLDER first.")
    return sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)


def _report(db: sqlite3.Connection) -> dict[str, object]:
    return json.loads(db.execute("SELECT report FROM snapshot").fetchone()[0])


def audit_library() -> dict[str, object]:
    """Summarize the local snapshot, rejected EPUBs and up to 20 duplicate work IDs."""

    with closing(_open()) as db:
        return _report(db)


def get_work(work_id: str) -> dict[str, object]:
    """Look up an AO3 ID locally. Only a single unambiguous copy returns metadata and tags."""

    if not work_id.isascii() or not work_id.isdigit():
        raise ValueError("Supply a numeric AO3 work ID.")
    with closing(_open()) as db:
        row = db.execute("SELECT copies, details FROM works WHERE work_id = ?", (work_id,)).fetchone()
        copies = row[0] if row else 0
        return dict(indexed_at=_report(db)["indexed_at"], copies=copies,
                    work=json.loads(row[1]) if copies == 1 else None)


def _check_page(limit: int, offset: int) -> None:
    if not 1 <= limit <= 50 or offset < 0:
        raise ValueError("Limit must be 1–50 and offset nonnegative.")


def preview_queue(limit: int = 10, offset: int = 0) -> dict[str, object]:
    """Compare saved links to the snapshot and unavailable log. IDs may already be on the server.
    No live checks or downloads. Counts cover the whole queue. Limit 1–50 IDs.
    """

    _check_page(limit, offset)
    with closing(_open()) as db:
        row = db.execute("SELECT report FROM queue_counts").fetchone()
        if row is None:
            raise ValueError("No queue snapshot. Include --links DIR when indexing to opt in.")
        pending = db.execute("SELECT work_id FROM pending ORDER BY position LIMIT ? OFFSET ?", (limit, offset))
        return dict(json.loads(row[0]), indexed_at=_report(db)["indexed_at"], server_checked=False,
                    work_ids=[row[0] for row in pending])


def list_terms(kind: Kind = "tag", contains: str = "", limit: int = 10, offset: int = 0) -> dict[str, object]:
    """Discover exact tags or authors by substring, most frequent first. Limit 1–50."""

    _check_page(limit, offset)
    with closing(_open()) as db:
        rows = db.execute("""
            SELECT min(label), count(*) AS n FROM terms JOIN works USING (work_id)
            WHERE kind = ? AND instr(value, ?) > 0 AND copies = 1
            GROUP BY value ORDER BY n DESC, value LIMIT ? OFFSET ?
        """, (kind, contains.casefold(), limit, offset))
        terms = [dict(value=value, works=count) for value, count in rows]
        return dict(indexed_at=_report(db)["indexed_at"], terms=terms)


def search_library(
    tag: list[str] | None = None, exclude_tag: list[str] | None = None, author: str | None = None,
    status: Status = "any", min_words: int | None = None, max_words: int | None = None,
    max_kudos: int | None = None, sort: Sort = "kudos", limit: int = 10, offset: int = 0,
) -> dict[str, object]:
    """Search indexed EPUBs by all required tags, forbidden tags and exact author (case insensitive).
    Gems rank by kudos / (hits + 100) for works with at least 100 hits. Limit 1–50.
    Use get_work for full tags. Missing works may still exist elsewhere.
    """

    _check_page(limit, offset)
    if min_words is not None and max_words is not None and min_words > max_words:
        raise ValueError("Minimum words exceeds maximum words.")
    if len(tag or []) + len(exclude_tag or []) > 50:
        raise ValueError("Use at most 50 tag filters per search.")
    filters = ["copies = 1"]
    params: list[object] = []
    for clause, count in (("words >= ?", min_words), ("words <= ?", max_words), ("kudos <= ?", max_kudos)):
        if count is not None:
            if count < 0:
                raise ValueError("Counts must be nonnegative.")
            filters.append(clause)
            params.append(count)
    if status != "any":
        filters.append("status = ?")
        params.append(status)
    for kind, values, match in (("tag", tag, "IN"), ("tag", exclude_tag, "NOT IN"),
                                ("author", [author] if author else [], "IN")):
        for value in values or []:
            filters.append(f"work_id {match} (SELECT work_id FROM terms WHERE kind = ? AND value = ?)")
            params.extend((kind, " ".join(value.split()).casefold()))

    score = "NULL"
    order = "kudos DESC"
    if sort == "gems":
        filters.extend(["hits >= 100", "kudos >= 0"])
        score = "1.0 * kudos / (hits + 100.0)"
        order = "score DESC"
    elif sort == "shortest":
        filters.append("words IS NOT NULL")
        order = "words"
    where = " AND ".join(filters)
    with closing(_open()) as db:
        total = db.execute(f"SELECT count(*) FROM works WHERE {where}", params).fetchone()[0]
        rows = db.execute(
            f"SELECT details, {score} AS score FROM works WHERE {where} ORDER BY {order}, work_id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        works = []
        for raw, value in rows:
            item = json.loads(raw)
            del item["tags"]
            if value is not None:
                item["score"] = value
            works.append(item)
        return dict(indexed_at=_report(db)["indexed_at"], total=total, works=works)
