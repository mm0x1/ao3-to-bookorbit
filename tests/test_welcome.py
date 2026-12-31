"""Tests for the front door: the setup check, the menu, and the commands it prints."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import requests

from ao3archiver import welcome


def marks(checks):
    return {check.label: check.ok for check in checks}


def details(checks):
    return {check.label: check.detail for check in checks}


SERVER_SETTINGS = (
    "SERVER=myserver\nSERVER_BOOKORBIT_DIR=/srv/bookorbit\nSERVER_LIBRARY_DIR=/srv/bookorbit/fanfiction\n"
    "BOOKORBIT_LIBRARY_PATH_IN_CONTAINER=/books/fanfiction\nBACKUP_DIR=/backups/bookorbit\n"
)


class ServerCheckTest(unittest.TestCase):
    def check(self, text):
        with tempfile.TemporaryDirectory() as directory:
            dotenv = Path(directory) / ".env"
            dotenv.write_text(text, encoding="utf-8")
            return welcome.server_check({}, dotenv_path=dotenv)

    def test_every_setting_present_is_ok(self):
        check = self.check(SERVER_SETTINGS)

        self.assertTrue(check.ok)
        self.assertEqual(check.detail, "myserver:/srv/bookorbit/fanfiction")

    def test_the_missing_settings_are_named(self):
        check = self.check("SERVER=myserver\n")

        self.assertFalse(check.ok)
        self.assertIn("SERVER_BOOKORBIT_DIR", check.detail)
        self.assertIn("BACKUP_DIR", check.detail)
        self.assertNotIn("SERVER,", check.detail)

    def test_a_setting_a_command_would_refuse_is_flagged_here_first(self):
        check = self.check(
            SERVER_SETTINGS.replace("SERVER_BOOKORBIT_DIR=/srv/bookorbit", "SERVER_BOOKORBIT_DIR=bookorbit")
        )

        self.assertFalse(check.ok)
        self.assertIn("absolute path", check.detail)


class SetupCheckTest(unittest.TestCase):
    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.root = Path(self._directory.name)

    def tearDown(self):
        self._directory.cleanup()

    def checks(self, **options):
        defaults = {
            "dotenv_path": self.root / ".env",
            "environ": {},
            "links_dir": self.root / "links",
            "output_dir": self.root / "downloaded",
            "searches_path": self.root / "searches.toml",
        }
        return welcome.setup_checks(**{**defaults, **options})

    def test_a_bare_clone_says_what_is_missing_without_failing(self):
        checks = self.checks()

        self.assertEqual(marks(checks)[".env"], False)
        self.assertEqual(marks(checks)["AO3 credentials"], False)
        self.assertEqual(marks(checks)["links/"], False)
        self.assertIn(".env.example", details(checks)[".env"])

    def test_credentials_are_reported_by_source_and_never_by_value(self):
        (self.root / ".env").write_text("AO3_USERNAME=reader\nAO3_PASSWORD=hunter2\n", encoding="utf-8")

        checks = self.checks()

        self.assertEqual(marks(checks)["AO3 credentials"], True)
        self.assertNotIn("hunter2", "".join(details(checks).values()))

    def test_an_unused_bookorbit_is_neither_right_nor_wrong(self):
        checks = self.checks()

        self.assertIsNone(marks(checks)["BookOrbit"], "the download works without it")
        self.assertIn("send_to_server.py", details(checks)["BookOrbit"])

    def test_calibre_is_no_longer_part_of_the_setup(self):
        self.assertNotIn("Calibre library", marks(self.checks()))

    def test_missing_server_settings_are_reported_not_fatal(self):
        self.assertEqual(marks(self.checks())["Server settings"], False)

    def test_the_check_stays_offline_with_everything_configured(self):
        """The screen must be instant even when the server is down."""

        (self.root / ".env").write_text(
            SERVER_SETTINGS + "BOOKORBIT_URL=http://books.example\nBOOKORBIT_USERNAME=a\nBOOKORBIT_PASSWORD=b\n",
            encoding="utf-8",
        )

        def offline(*args, **options):
            raise AssertionError("the setup check went to the network")

        with patch.object(subprocess, "Popen", offline), patch.object(requests.Session, "request", offline):
            checks = self.checks()

        self.assertEqual(marks(checks)["Server settings"], True)
        self.assertEqual(marks(checks)["BookOrbit"], True)

    def test_links_and_downloads_are_counted(self):
        links = self.root / "links"
        links.mkdir()
        (links / "a.txt").write_text(
            "https://archiveofourown.org/works/111\nhttps://archiveofourown.org/works/222\n",
            encoding="utf-8",
        )
        downloaded = self.root / "downloaded"
        downloaded.mkdir()
        (downloaded / "111.epub").write_bytes(b"")

        checks = self.checks()

        self.assertEqual(marks(checks)["links/"], True)
        self.assertIn("2 works", details(checks)["links/"])
        self.assertIn("1 EPUB", details(checks)["downloaded/"])

    def test_searches_are_optional_but_a_broken_file_is_flagged_here_first(self):
        self.assertIsNone(marks(self.checks())["searches.toml"], "links/ can be filled by hand")

        (self.root / "searches.toml").write_text('[[search]]\nname = "x"\n', encoding="utf-8")

        self.assertEqual(marks(self.checks())["searches.toml"], False)
        self.assertIn("works is missing", details(self.checks())["searches.toml"])

    def test_the_searches_are_summed_up(self):
        (self.root / "searches.toml").write_text(
            '[[search]]\nname = "x"\nurl = "https://archiveofourown.org/tags/X/works"\nworks = 40\n',
            encoding="utf-8",
        )

        self.assertIn("40 new works", details(self.checks())["searches.toml"])

    def test_fandoms_are_summed_apart_and_unfinished_entries_are_mentioned(self):
        (self.root / "searches.toml").write_text(
            '[[search]]\nname = "x"\nurl = "https://archiveofourown.org/tags/X/works"\ntotal = 4000\n'
            '[[search]]\nname = "y"\nurl = ""\nworks = 5\n', encoding="utf-8",
        )

        self.assertEqual(
            details(self.checks())["searches.toml"], "1 fandom(s) kept at 4000 works in all; 1 left out with no url"
        )


class AddFandomsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "searches.toml"
        self.said = []

    def add(self, *answers):
        given = iter(answers)
        return welcome.add_fandoms(self.path, emit=self.said.append, input_fn=lambda _: next(given))

    def test_pasting_links_is_enough_and_the_file_reads_back(self):
        added = self.add(
            "https://archiveofourown.org/tags/Example%20Show%20(TV)/works", "", "",
            "https://archiveofourown.org/tags/Dr*d*%20%22Q%22/works?page=3", "", "500", "",
        )

        self.assertEqual(added, 2)
        self.assertEqual(
            [(s.name, s.total, s.sort_by, s.link_file) for s in welcome.load_searches(self.path)],
            [
                ("Example Show (TV)", 4000, ("hits", "kudos", "comments"), "example-show-tv.txt"),
                ('Dr. "Q"', 500, ("hits", "kudos", "comments"), "dr-q.txt"),
            ],
        )

    def test_what_is_already_in_the_file_stays_as_written(self):
        original = '# mine\n[[search]]\nname = "Old"\nurl = ""\nworks = 50\n'
        self.path.write_text(original)
        self.add("https://archiveofourown.org/tags/X/works", "", "", "")

        self.assertTrue(self.path.read_text().startswith(original))
        self.assertEqual([s.name for s in welcome.load_searches(self.path)], ["X"])

    def test_a_mistake_is_explained_and_changes_nothing(self):
        link = "https://archiveofourown.org/tags/X/works"
        self.assertEqual(self.add(
            "https://example.com/works", "Y", "", link, "", "lots", link, "", "0",
            "https://archiveofourown.org/users/me/bookmarks", "Mine", "", "",
        ), 0)
        self.assertFalse(self.path.exists())
        self.add(link, "", "", link, "", "", "")
        self.assertIn("already has a search named 'X'", self.said[-1])
        self.assertEqual(len(welcome.load_searches(self.path)), 1)


class FlowTest(unittest.TestCase):
    def test_the_menu_is_the_everyday_batch_and_then_the_pipeline_in_order(self):
        self.assertEqual(
            [flow.title for flow in welcome.flows()],
            [
                "Daily batch for my fandoms",
                "Add a fandom",
                "Harvest links from AO3",
                "Download the works",
                "Send them to the server",
                "Back up the server",
                "Read the documentation",
            ],
        )

    def test_each_script_is_offered_since_each_asks_first(self):
        offered = [flow.offer for flow in welcome.flows() if flow.offer is not None]

        self.assertEqual(
            offered,
            [
                "python3 daily_batch.py",
                "python3 harvest_links.py",
                "python3 download_fics.py",
                "python3 send_to_server.py",
                "python3 backup_server.py",
            ],
        )
        for command in offered:
            self.assertTrue((welcome.REPO_ROOT / command.split()[1]).is_file(), command)

    def test_an_offered_command_is_one_of_the_printed_ones(self):
        for flow in welcome.flows():
            if flow.offer is not None:
                self.assertIn(flow.offer, flow.commands, flow.title)

    def test_the_retired_backfill_is_documented_not_offered(self):
        text = "\n".join(line for flow in welcome.flows() for line in (*flow.explanation, *flow.commands))

        self.assertNotIn("backfill.py", "\n".join(command for flow in welcome.flows() for command in flow.commands))
        self.assertIn("docs/BACKFILL.md", text)


class MenuTest(unittest.TestCase):
    """The menu is tested on its own; the machine's real .env never takes part."""

    CHECKS = (welcome.Check(".env", True, "/somewhere/.env"),)

    def setUp(self):
        self.lines: list[str] = []
        self.ran: list[list[str]] = []
        patcher = patch.object(welcome, "setup_checks", lambda **options: self.CHECKS)
        patcher.start()
        self.addCleanup(patcher.stop)

    def emit(self, line):
        self.lines.append(line)

    def runner(self, command):
        self.ran.append(list(command))
        return 0

    def main(self, *, choices=(), confirmations=()):
        chosen = iter(choices)
        answers = iter(confirmations)
        with patch.object(welcome.prompts, "choose", lambda *args, **options: next(chosen, None)), patch.object(
            welcome.prompts, "confirm", lambda *args, **options: next(answers, False)
        ), patch.object(welcome.prompts, "at_a_terminal", lambda: True):
            return welcome.main(emit=self.emit, runner=self.runner)

    DOWNLOAD = [flow.title for flow in welcome.flows()].index("Download the works")

    def text(self):
        return "\n".join(self.lines)

    def test_quitting_straight_away_runs_nothing(self):
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.ran, [])
        self.assertIn("Setup", self.text())

    def test_a_chosen_flow_prints_the_exact_command_before_offering_to_run_it(self):
        self.main(choices=(self.DOWNLOAD,), confirmations=(False,))

        self.assertIn("$ python3 download_fics.py\n", self.text() + "\n")
        self.assertIn("$ nohup python3 download_fics.py &", self.text())
        self.assertEqual(self.ran, [], "a declined offer runs nothing")

    def test_accepting_runs_exactly_the_command_that_was_printed(self):
        self.main(choices=(self.DOWNLOAD,), confirmations=(True,))

        self.assertEqual(self.ran, [["python3", "download_fics.py"]])

    def test_a_flow_with_nothing_to_run_just_explains_itself(self):
        documentation = [flow.title for flow in welcome.flows()].index("Read the documentation")
        self.main(choices=(documentation,))

        self.assertIn("docs/HARVESTING.md", self.text())
        self.assertEqual(self.ran, [])

    def test_off_a_terminal_it_prints_what_it_can_and_stops(self):
        with patch.object(welcome.prompts, "at_a_terminal", lambda: False):
            exit_code = welcome.main(emit=self.emit, runner=self.runner)

        self.assertEqual(exit_code, 0)
        self.assertIn("Download the works", self.text())
        self.assertEqual(self.ran, [])
