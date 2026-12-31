"""The daily batch: which steps run, with what limits, and when it stops."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from ao3archiver import daily, download, harvest

FANDOM = '[[search]]\nname = "{0}"\nurl = "https://archiveofourown.org/tags/{0}/works"\ntotal = 4000\n'


class DailyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.searches = self.root / "searches.toml"
        self.searches.write_text("[daily]\nlimit = 50\ndelay = 15\n" + FANDOM.format("One") + FANDOM.format("Two"))
        self.ran = []

    def batch(self, *options, statuses=(), terminal=True, start=True, links=("one.txt", "two.txt")):
        for name in links:
            (self.root / name).touch()
        results = iter(statuses)

        def runner(command):
            self.ran.append(command[1:])
            return next(results, 0)

        with redirect_stdout(io.StringIO()) as self.output:
            return daily.main(
                [f"--searches={self.searches}", *options], links_dir=self.root, runner=runner,
                confirm=lambda *_, **__: start, terminal_fn=lambda: terminal,
            )

    def scripts(self):
        return [command[0] for command in self.ran]

    def test_the_three_steps_run_in_order_with_the_files_own_limits(self):
        self.assertEqual(self.batch(), 0)

        self.assertEqual(self.scripts(), ["harvest_links.py", "download_fics.py", "send_to_server.py"])
        harvesting = harvest.build_parser().parse_args(self.ran[0][1:])
        self.assertTrue(harvesting.yes)
        args = download.build_parser().parse_args(self.ran[1][1:])
        self.assertEqual((args.limit, args.delay, args.yes), (50, 15.0, True))
        self.assertEqual(args.only_file, ["one.txt", "two.txt"])
        self.assertEqual(self.ran[2], ["send_to_server.py"], "the send asks its own questions")

    def test_one_fandom_and_other_limits_for_today(self):
        self.batch("--only-search=Two", "--limit=5", "--delay=30")

        self.assertEqual(harvest.build_parser().parse_args(self.ran[0][1:]).only_search, ["Two"])
        args = download.build_parser().parse_args(self.ran[1][1:])
        self.assertEqual((args.limit, args.delay, args.only_file), (5, 30.0, ["two.txt"]))

    def test_a_failed_step_ends_the_batch(self):
        self.assertEqual(self.batch(statuses=(2,)), 2)
        self.assertEqual(self.scripts(), ["harvest_links.py"])

    def test_declining_runs_nothing(self):
        self.assertEqual(self.batch(start=False), 0)
        self.assertEqual(self.ran, [])

    def test_a_preview_asks_nothing_and_sends_nothing(self):
        self.batch("--dry-run", start=False)

        self.assertEqual(self.scripts(), ["harvest_links.py", "download_fics.py"])
        self.assertTrue(all(command[-1] == "--dry-run" and "--yes" not in command for command in self.ran))

    def test_without_links_or_a_terminal_it_stops_early_and_says_so(self):
        self.batch(links=())
        self.assertEqual(self.scripts(), ["harvest_links.py"])
        self.batch(terminal=False)
        self.assertNotIn("send_to_server.py", self.scripts())
        self.assertIn("send_to_server.py", self.output.getvalue())
