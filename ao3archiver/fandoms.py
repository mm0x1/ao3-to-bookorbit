"""Hold each fandom at a fixed total, and learn of new chapters from AO3's listings.

A search with a ``total`` is a fandom the library keeps, not a batch to add. Works
already on the server under the listing's own tag count towards it, so do works
in its link file, and once it is full only new chapters are looked for.

``links/fandoms.json`` remembers what would otherwise cost requests again: the
listing page each sort order has reached, and the chapter count AO3 last showed
for each work. One page sorted by date updated shows twenty works' counts, where
opening the works would take twenty requests.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import cycle
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING
import urllib.parse

from ao3archiver.common import ArchiverError, write_json_atomically
from ao3archiver.metadata import chapters_grew

if TYPE_CHECKING:
    from ao3archiver.harvest import Library, ListingPage, Search, SearchResult

LOGGER = logging.getLogger("ao3.harvest")

STATE_NAME = "fandoms.json"
SORT_COLUMNS = {
    "hits": "hits",
    "kudos": "kudos_count",
    "comments": "comments_count",
    "bookmarks": "bookmarks_count",
    "updated": "revised_at",
    "posted": "created_at",
}
# Pages per fandom and run. A long list is filled over days, not in one sitting.
FILL_PAGES = 10
# A check for new chapters stops here and carries on next run. A thousand works a
# day is more than any fandom updates, so daily runs always catch up.
CHECK_PAGES = 50
# What AO3 writes in a tag's address for characters an address cannot hold.
TAG_ESCAPES = {"*s*": "/", "*a*": "&", "*d*": ".", "*q*": "?", "*h*": "#"}


def tag_of(url: str) -> str | None:
    """The tag whose works a listing address shows, as AO3 displays it."""

    parts = urllib.parse.urlsplit(url)
    segments = parts.path.strip("/").split("/")
    if len(segments) == 3 and segments[0] == "tags":
        name = urllib.parse.unquote(segments[1])
    else:
        name = dict(urllib.parse.parse_qsl(parts.query)).get("tag_id", "")
    for escape, character in TAG_ESCAPES.items():
        name = name.replace(escape, character)
    return name or None


def sorted_listing(url: str, sort: str | None) -> str:
    """The first page of a listing, in the given order or else in its address's own."""

    parts = urllib.parse.urlsplit(url)
    dropped = {"page"} | ({"work_search[sort_column]", "work_search[sort_direction]"} if sort else set())
    query = [
        pair for pair in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if pair[0] not in dropped
    ]
    if sort:
        query.append(("work_search[sort_column]", SORT_COLUMNS[sort]))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query), fragment=""))


@dataclass
class FandomState:
    """What one fandom's earlier runs learned."""

    url: str
    # Work ID -> the chapter count AO3 last showed ("3/?").
    works: dict[str, str | None] = field(default_factory=dict)
    # Sort order -> the listing page to read next; None once AO3 has no more.
    pages: dict[str, str | None] = field(default_factory=dict)
    # New chapters are known up to this day.
    checked: date | None = None
    # A check that reached CHECK_PAGES: where it carries on, and the day it began.
    check_page: str | None = None
    check_began: date | None = None


class FandomStore:
    """``links/fandoms.json``: one :class:`FandomState` per link file."""

    def __init__(self, links_dir: Path) -> None:
        self.path = links_dir / STATE_NAME
        self.states: dict[str, FandomState] = {}
        if not self.path.is_file():
            return
        try:
            for name, value in json.loads(self.path.read_text(encoding="utf-8")).items():
                days = {
                    key: date.fromisoformat(value[key]) if value[key] else None for key in ("checked", "check_began")
                }
                self.states[name] = FandomState(**{**value, **days})
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ArchiverError(
                f"{self.path} cannot be read ({error}). It only remembers what earlier harvests saw: move it "
                "away and the next harvest starts its listings from page 1."
            ) from error

    def save(self) -> None:
        write_json_atomically(self.path, {
            name: {
                **vars(state),
                "checked": state.checked and state.checked.isoformat(),
                "check_began": state.check_began and state.check_began.isoformat(),
            }
            for name, state in self.states.items()
        })

    def state(self, link_file: str, url: str) -> FandomState:
        """This fandom's state; a changed address starts its listings over but keeps its works."""

        known = self.states.setdefault(link_file, FandomState(url))
        if known.url != url:
            known.url, known.pages, known.check_page, known.check_began = url, {}, None, None
        return known

    def chapters(self, link_file: str, work_id: str) -> str | None:
        """The chapter count AO3 last showed for a work in this link file, if it is a fandom's."""

        state = self.states.get(link_file)
        return state.works.get(work_id) if state else None

    def record(self, link_file: str, work_id: str, chapters: str | None) -> None:
        """Note the count on the work's own page, so the same check is not made again."""

        state = self.states.get(link_file)
        if state is not None and state.works.get(work_id) != chapters:
            state.works[work_id] = chapters
            self.save()


def held_works(search: Search, state: FandomState, linked: Sequence[str], library: Library) -> set[str]:
    """Every work that counts towards a fandom's total, without asking AO3."""

    owned = library.owned.works if library.owned else {}
    ambiguous = library.owned.ambiguous if library.owned else {}
    listed = {*state.works, *linked}
    # A work deleted from AO3 leaves room for another, unless a copy was saved in time.
    held = {
        work_id for work_id in listed
        if work_id not in library.unavailable
        or work_id in owned or work_id in ambiguous or work_id in library.downloaded
    }
    tag = (tag_of(search.url) or "").casefold()
    if tag:
        for work_id, work in owned.items():
            genres = work.row.get("genres")
            if isinstance(genres, list) and any(str(genre).casefold() == tag for genre in genres):
                held.add(work_id)
    return held


class FandomHarvest:
    """One fandom's run: first new chapters, then new works while there is room."""

    def __init__(
        self,
        search: Search,
        state: FandomState,
        library: Library,
        linked: Sequence[str],
        result: SearchResult,
        *,
        read_page: Callable[[str], ListingPage],
        write: Callable[[Sequence[str]], None],
        save: Callable[[], None],
        today: date,
    ) -> None:
        self.search, self.state, self.library, self.result = search, state, library, result
        self.linked = set(linked)
        self.held = held_works(search, state, linked, library)
        self.read_page, self.write, self.save, self.today = read_page, write, save, today
        self.sorts = search.sort_by or ("",)

    @property
    def room(self) -> bool:
        assert self.search.total is not None
        return len(self.held) < self.search.total and len(self.result.new) < self.search.works

    @property
    def exhausted(self) -> bool:
        return all(self.state.pages.get(sort, "unread") is None for sort in self.sorts)

    def run(self) -> None:
        self.link_unchecked()
        self.check_chapters()
        self.fill()
        self.result.held = len(self.held)

    def link(self, work_ids: Sequence[str]) -> None:
        missing = [work_id for work_id in work_ids if work_id not in self.linked]
        self.write(missing)
        self.linked.update(missing)

    def link_unchecked(self) -> None:
        """Hand over the unfinished copies no listing has shown yet: the download checks each once."""

        owned = self.library.owned.works if self.library.owned else {}
        self.link([
            work_id for work_id in sorted(self.held, key=int)
            if work_id not in self.state.works and work_id in owned and owned[work_id].in_progress
        ])

    def read(self, url: str) -> ListingPage:
        page = self.read_page(url)
        self.result.pages += 1
        LOGGER.info(f"{self.search.name}: page {self.result.pages}: {len(page.blurbs)} works")
        return page

    def take(self, page: ListingPage, *, add_new: bool) -> bool:
        """Record a page's works. False when the list filled up before the page's end."""

        library = self.library
        owned = library.owned.works if library.owned else {}
        ambiguous = library.owned.ambiguous if library.owned else {}
        to_link: list[str] = []
        whole = True
        for blurb in page.blurbs:
            work_id = blurb.work_id
            if work_id not in self.held and work_id not in owned and work_id not in ambiguous:
                if not add_new or work_id in library.unavailable:
                    continue
                if not self.room:
                    whole = False
                    continue
                to_link.append(work_id)
                if work_id not in library.downloaded and work_id not in library.linked:
                    self.result.new.append(work_id)
            elif (
                work_id in owned
                and chapters_grew(owned[work_id].chapters, blurb.chapters)
                and work_id not in self.result.updates
            ):
                to_link.append(work_id)
                self.result.updates.append(work_id)
            self.held.add(work_id)
            if blurb.chapters:
                self.state.works[work_id] = blurb.chapters
        # Links first: a work remembered but never linked would never be downloaded.
        self.link(to_link)
        return whole

    def check_chapters(self) -> None:
        """Read the listing by date updated, back to the day the last check covered."""

        state = self.state
        if state.checked is None:
            # Every work recorded from today on is recorded with today's count.
            state.checked = self.today
            self.save()
            return
        if state.checked >= self.today:
            return
        # AO3 dates by its own clock, so overlap by a day.
        since = state.checked - timedelta(days=1)
        began = state.check_began or self.today
        url = state.check_page or sorted_listing(self.search.url, "updated")
        for _ in range(CHECK_PAGES):
            page = self.read(url)
            dates = [blurb.updated for blurb in page.blurbs if blurb.updated is not None]
            if page.blurbs and not dates:
                LOGGER.warning(
                    f"{self.search.name}: no dates on AO3's listing, so new chapters were not checked; "
                    "AO3 may have changed its page layout"
                )
                return
            # A fandom read to its end grows only by what is newly posted, and that shows up here.
            self.take(page, add_new=self.exhausted)
            if page.next_url is None or not dates or min(dates) < since:
                state.checked, state.check_page, state.check_began = began, None, None
                self.save()
                return
            url = page.next_url
            state.check_page, state.check_began = url, began
            self.save()
        LOGGER.info(f"{self.search.name}: more updates than one run reads; the next run carries on from here")

    def fill(self) -> None:
        """Add works, one page of each sort order in turn, from where the last run stopped."""

        pages = 0
        for sort in cycle(self.sorts):
            if not self.room:
                full = len(self.held) >= (self.search.total or 0)
                self.result.stopped = "full" if full else "found the works asked for"
                return
            if self.exhausted:
                self.result.stopped = "AO3 lists no more"
                return
            if pages >= self.search.max_pages:
                self.result.stopped = f"read its {self.search.max_pages} pages; the next run carries on from there"
                return
            url = self.state.pages.get(sort, sorted_listing(self.search.url, sort or None))
            if url is None:
                continue
            page = self.read(url)
            pages += 1
            if page.next_url is None and (not page.blurbs or (not page.paginated and len(page.blurbs) >= 20)):
                # An end that is not AO3's usual one: say so, and do not remember it as the end.
                LOGGER.warning(f"{self.search.name}: {url} does not look like an AO3 listing; check its url")
                self.result.stopped = "stopped at a page it could not read"
                return
            whole = self.take(page, add_new=True)
            self.state.pages[sort] = page.next_url if whole else url
            self.save()
