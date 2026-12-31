"""A fandom kept at a total: what counts, what a rerun asks AO3, and how new chapters arrive."""

from datetime import date
import json
import unittest
from unittest.mock import patch

from ao3archiver import bookorbit, download, fandoms, harvest
from ao3archiver.common import ArchiverError
from ao3archiver.fandoms import FandomStore, sorted_listing, tag_of
from tests.support import CREDENTIALS, epub_reply, html, listing_page, serve_work, sign_in_replies, work_blurb, work_page
from tests.test_harvest import HarvestHarness

TAG = "https://archiveofourown.org/tags/Example%20(TV)/works"
DAY_1, DAY_2, DAY_9 = date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 9)
OLD = "09 Jun 2025"


def page_of(sort, number, url=TAG):
    first = sorted_listing(url, sort)
    return first if number == 1 else f"{first}&page={number}"


def library_of(*works, tag="Example (TV)"):
    """BookOrbit's answer: (work ID, chapters) pairs, each tagged with the fandom."""

    held = {
        work_id: bookorbit.OwnedWork(work_id, index, (), chapters, {"genres": ["Fluff", tag]})
        for index, (work_id, chapters) in enumerate(works, start=1)
    }
    return bookorbit.OwnedLibrary(works=held, ambiguous={}, books=len(held), unidentified=0)


class AddressTest(unittest.TestCase):
    def test_the_tag_is_read_the_way_ao3_displays_it(self):
        for url, tag in (
            (TAG, "Example (TV)"),
            ("https://archiveofourown.org/tags/A*s*B%20*a*%20C/works?page=2", "A/B & C"),
            ("https://archiveofourown.org/works?tag_id=Dr*d*+Who&work_search%5Bcomplete%5D=T", "Dr. Who"),
            ("https://archiveofourown.org/collections/fest/works", None),
        ):
            self.assertEqual(tag_of(url), tag)

    def test_sorting_keeps_the_filters_and_drops_the_old_order_and_page(self):
        url = sorted_listing(
            "https://archiveofourown.org/works?work_search%5Bsort_column%5D=hits&work_search%5Bsort_direction%5D=asc"
            "&work_search%5Blanguage_id%5D=en&page=7&tag_id=X", "updated",
        )

        self.assertEqual(
            url, "https://archiveofourown.org/works?work_search%5Blanguage_id%5D=en&tag_id=X"
                 "&work_search%5Bsort_column%5D=revised_at",
        )


class FandomHarness(HarvestHarness):
    def fandom(self, total, *, name="Example", url=TAG, sorts=("hits",), extra=""):
        with self.searches.open("a", encoding="utf-8") as stream:
            stream.write(f'[[search]]\nname = "{name}"\nurl = "{url}"\ntotal = {total}\n'
                         f"sort_by = {json.dumps(list(sorts))}\n{extra}")

    def list_works(self, sort, number, *blurbs, more=False, url=TAG):
        blurbs = [work_blurb(blurb) if blurb.isdecimal() else blurb for blurb in blurbs]
        following = page_of(sort, number + 1, url).removeprefix("https://archiveofourown.org") if more else None
        text = listing_page(*blurbs, page=number, next_href=following)
        self.session.add(page_of(sort, number, url), html(200, text))

    def run_on(self, day, *owned, **options):
        """One harvest; returns its results and the listing pages it asked for."""

        sign_in_replies(self.session)
        before = len(self.session.requests)
        summary = self.harvest(today_fn=lambda: day, owned_loader=lambda: library_of(*owned), **options)
        pages = [request for request in self.session.requests[before:] if "/works" in request]
        return summary.results, [page.removeprefix("GET ") for page in pages]

    def linked(self, name="example"):
        path = self.links / f"{name}.txt"
        return [line.rsplit("/", 1)[-1] for line in path.read_text().splitlines()] if path.is_file() else []


class TotalTest(FandomHarness, unittest.TestCase):
    def test_a_fandom_fills_to_its_total_once_and_a_later_run_adds_nothing(self):
        self.fandom(4, sorts=("hits", "kudos"))
        self.list_works("hits", 1, "1", "2", more=True)
        self.list_works("kudos", 1, "2", "3", more=True)
        self.list_works("hits", 2, "4", "5", more=True)

        (result,), pages = self.run_on(DAY_1, ("50", "1/1"))

        self.assertEqual(result.new, ["1", "2", "3"], "a copy already on the server counts towards the four")
        self.assertEqual((result.held, result.stopped), (4, "full"))
        self.assertEqual(pages, [page_of("hits", 1), page_of("kudos", 1)], "the orders take turns")

        self.list_works("updated", 1, "9", "8")
        (result,), pages = self.run_on(DAY_2, ("50", "1/1"), ("1", "1/1"), ("2", "1/1"))

        self.assertEqual((result.new, result.held), ([], 4))
        self.assertEqual(pages, [page_of("updated", 1)], "a full fandom costs one page")
        self.assertEqual(self.linked(), ["1", "2", "3"])

    def test_a_long_list_is_filled_over_runs_without_reading_a_page_twice(self):
        self.fandom(5, extra="max_pages = 1\n")
        self.list_works("hits", 1, "1", "2", more=True)
        _, pages = self.run_on(DAY_1)
        self.list_works("hits", 2, "3", "4", more=True)
        (result,), later = self.run_on(DAY_1)

        self.assertEqual((pages, later), ([page_of("hits", 1)], [page_of("hits", 2)]))
        self.assertEqual((result.held, self.linked()), (4, ["1", "2", "3", "4"]))

    def test_a_page_the_total_cut_short_is_read_again_when_there_is_room(self):
        self.fandom(1)
        self.list_works("hits", 1, "1", "2", more=True)
        self.run_on(DAY_1)
        # Work 1 turned out to be deleted from AO3, so the fandom is one short.
        download.FailureLog(self.failure_log).record(
            "1", stage="page", error_type="Unavailable", message="HTTP 404", permanent=True
        )
        self.list_works("hits", 1, "1", "2", more=True)
        (result,), _ = self.run_on(DAY_1)

        self.assertEqual((result.new, result.held), (["2"], 1))

    def test_a_crossover_counts_in_each_of_its_fandoms(self):
        other = "https://archiveofourown.org/tags/Other/works"
        self.fandom(1)
        self.fandom(1, name="Other", url=other)
        self.list_works("hits", 1, "1", "2")
        self.list_works("hits", 1, "1", "3", url=other)

        results, _ = self.run_on(DAY_1)

        self.assertEqual([result.held for result in results], [1, 1])
        self.assertEqual((self.linked(), self.linked("other")), (["1"], ["1"]))

    def test_a_small_fandom_read_to_its_end_takes_what_is_posted_later(self):
        self.fandom(10)
        self.list_works("hits", 1, "1", "2")
        (result,), _ = self.run_on(DAY_1)
        self.assertEqual(result.stopped, "AO3 lists no more")
        self.list_works("updated", 1, work_blurb("3", updated="02 Jan 2027"), "1", more=True)
        (result,), pages = self.run_on(DAY_2)

        self.assertEqual((result.new, pages), (["3"], [page_of("updated", 1)]))

    def test_works_still_means_the_most_to_add_in_one_run(self):
        self.fandom(9)
        self.list_works("hits", 1, "1", "2", "3", more=True)
        (result,), _ = self.run_on(DAY_1, works=2)

        self.assertEqual((result.new, result.stopped), (["1", "2"], "found the works asked for"))

    def test_a_page_that_is_not_a_listing_is_not_remembered_as_the_end(self):
        self.fandom(3)
        self.list_works("hits", 1)
        (result,), _ = self.run_on(DAY_1)

        self.assertIn("could not read", result.stopped)
        self.assertEqual(FandomStore(self.links).states["example.txt"].pages, {})

    def test_a_changed_address_starts_over_but_keeps_its_works(self):
        self.fandom(2)
        self.list_works("hits", 1, "1", "2", more=True)
        self.run_on(DAY_1)
        state = FandomStore(self.links).state("example.txt", "https://archiveofourown.org/tags/New/works")

        self.assertEqual((set(state.works), state.pages), ({"1", "2"}, {}))

    def test_an_unreadable_memory_stops_before_ao3_is_asked(self):
        self.fandom(2)
        self.links.mkdir()
        (self.links / fandoms.STATE_NAME).write_text("[]")
        with self.assertRaisesRegex(ArchiverError, "cannot be read"):
            self.harvest(owned_loader=lambda: library_of())
        self.assertEqual(self.session.requests, [])


class NewChaptersTest(FandomHarness, unittest.TestCase):
    """Works 1 to 3 fill the fandom on day 1; the server then holds them."""

    def setUp(self):
        super().setUp()
        self.fandom(3)
        self.list_works("hits", 1, work_blurb("1", "3/?"), work_blurb("2", "5/5"), work_blurb("3", "1/2"), more=True)
        self.run_on(DAY_1)
        self.owned = [("1", "3/?"), ("2", "5/5"), ("3", "1/2")]
        self.questions = []

    def download(self, *owned, **options):
        def ask(question, default):
            self.questions.append(question)
            return default

        def factory(credentials, delay, sleep_fn):
            return download.AO3DownloadClient(
                credentials, delay_seconds=delay, sleep_fn=lambda _: None, session=self.session
            )

        return download.run_downloads(
            self.links, self.output, failure_log_path=self.failure_log, lock_path=self.lock,
            credentials_loader=lambda: CREDENTIALS, client_factory=factory, sleep_fn=lambda _: None,
            harvesters=lambda: (), ask=ask, owned_loader=lambda: library_of(*owned), **options,
        )

    def serve_epub(self, work_id, chapters):
        serve_work(self.session, work_id, work_page(work_id, chapters=chapters))
        self.session.add(
            f"https://archiveofourown.org/downloads/{work_id}/Example.epub?updated_at=1700000000&view=full", epub_reply()
        )

    def test_the_listing_finds_them_and_only_those_works_are_opened(self):
        self.list_works(
            "updated", 1, work_blurb("1", "4/?", updated="08 Jan 2027"), work_blurb("2", "6/6", updated="03 Jan 2027"),
            work_blurb("70", updated="02 Jan 2027"), work_blurb("71", updated=OLD), more=True,
        )
        (result,), pages = self.run_on(DAY_9, *self.owned)

        self.assertEqual(result.updates, ["1", "2"], "a finished work can grow too")
        self.assertEqual((result.new, pages), ([], [page_of("updated", 1)]), "it stops at what was already covered")

        sign_in_replies(self.session)
        self.serve_epub("1", "4/?")
        self.serve_epub("2", "6/6")
        summary = self.download(*self.owned)

        self.assertEqual(summary.outcomes, {"updated": 2})
        self.assertEqual(self.questions, [], "nothing is left to ask about")
        self.assertEqual(self.download(("1", "4/?"), ("2", "6/6"), ("3", "1/2")).planned, 0)

    def test_a_copy_still_in_downloaded_is_updated_too(self):
        sign_in_replies(self.session)
        self.serve_epub("1", "3/?")
        self.download(limit=1)
        self.list_works("updated", 1, work_blurb("1", "4/?", updated="08 Jan 2027"))
        self.run_on(DAY_9)

        sign_in_replies(self.session)
        self.serve_epub("1", "4/?")
        summary = self.download(limit=1)

        self.assertEqual(summary.outcomes, {"updated": 1})
        self.assertEqual(download.read_ao3_metadata(self.output / "1.epub").chapters, "4/?")

    def test_a_long_check_carries_on_next_run_and_covers_every_day_between(self):
        self.list_works("updated", 1, work_blurb("70", updated="08 Jan 2027"), more=True)
        with patch.object(fandoms, "CHECK_PAGES", 1):
            self.run_on(DAY_9, *self.owned)
            state = FandomStore(self.links).states["example.txt"]
            self.assertEqual((state.checked, state.check_page), (DAY_1, page_of("updated", 2)))
            self.list_works("updated", 2, work_blurb("3", "2/2", updated="02 Jan 2027"), work_blurb("71", updated=OLD))
            (result,), _ = self.run_on(date(2027, 1, 12), *self.owned)

        self.assertEqual(result.updates, ["3"])
        self.assertEqual(FandomStore(self.links).states["example.txt"].checked, DAY_9, "the day that check began")

    def test_a_listing_without_dates_is_reported_and_checked_again(self):
        self.list_works("updated", 1, work_blurb("1", "4/?", updated="yesterday"), more=True)
        (result,), _ = self.run_on(DAY_9, *self.owned)

        self.assertEqual(result.updates, [])
        self.assertEqual(FandomStore(self.links).states["example.txt"].checked, DAY_1)

    def test_an_unfinished_copy_no_listing_has_shown_is_opened_once(self):
        owned = [*self.owned, ("40", "2/?"), ("41", "9/9")]
        self.list_works("updated", 1, work_blurb("71", updated=OLD))
        self.run_on(DAY_9, *owned)
        self.assertEqual(self.linked(), ["1", "2", "3", "40"], "a finished copy is left alone")

        sign_in_replies(self.session)
        serve_work(self.session, "40", work_page("40", chapters="2/?"))
        self.assertEqual(self.download(*owned).outcomes, {"unchanged": 1})
        self.assertEqual(self.download(*owned).planned, 0)

    def test_a_listing_ahead_of_the_work_page_is_not_chased_every_day(self):
        self.list_works("updated", 1, work_blurb("1", "4/?", updated="08 Jan 2027"))
        self.run_on(DAY_9, *self.owned)
        sign_in_replies(self.session)
        serve_work(self.session, "1", work_page("1", chapters="3/?"))

        self.assertEqual(self.download(*self.owned).outcomes, {"unchanged": 1})
        self.assertEqual(self.download(*self.owned).planned, 0)

    def test_asking_for_a_kept_work_in_a_list_of_its_own_still_asks(self):
        (self.links / "again.txt").write_text("https://archiveofourown.org/works/2\n")
        self.download(*self.owned, only_files=["again.txt"], dry_run=False)

        self.assertIn("Download them again anyway?", self.questions[0])


class InTurnsTest(unittest.TestCase):
    def item(self, work_id, source, **options):
        target = download.WorkTarget(work_id, "", source)
        return download.PlannedWork(target, None, options.pop("action", "download"), **options)

    def test_checking_copies_already_owned_does_not_use_up_a_fandoms_new_works(self):
        checks = [self.item(str(number), "a.txt", action="update") for number in range(1, 4)]
        planned = [*checks, self.item("4", "a.txt"), self.item("5", "a.txt"), self.item("6", "b.txt")]

        self.assertEqual([p.target.work_id for p in download.in_turns(planned)], ["1", "4", "6", "2", "5", "3"])

    def test_updates_come_first_and_then_the_fandoms_take_turns(self):
        item = self.item
        planned = [
            item("1", "a.txt"), item("2", "a.txt"), item("3", "a.txt"), item("4", "b.txt"),
            item("5", "b.txt", action="update", known_update=True), item("6", "c.txt"),
        ]

        self.assertEqual([p.target.work_id for p in download.in_turns(planned)], ["5", "1", "4", "6", "2", "3"])
