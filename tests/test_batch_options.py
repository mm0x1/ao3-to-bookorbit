"""Exercise the launcher's choices without a live library or a real terminal."""

from pathlib import Path
import tempfile
import unittest

from ao3archiver import daily, download, harvest
from ao3archiver.batch_options import Form


class FormTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.links = self.root / "links"
        self.links.mkdir()
        self.searches = self.root / "searches.toml"
        self.searches.write_text(
            '[[search]]\nname = "One"\nurl = "https://archiveofourown.org/works"\nworks = 10\n'
            '[[search]]\nname = "Star Wars"\nurl = "https://archiveofourown.org/works"\nworks = 20\n'
        )
        paths = {}
        self.harvest = Form(self.root, paths, harvesting=True)
        self.download = Form(self.root, paths, harvesting=False)

    def test_harvest_preview_and_run_use_the_same_selection(self):
        form = self.harvest
        form.refresh()
        form.toggle("One")
        form.edit("--works", "3")
        form.edit("--delay", "12.5")

        self.assertEqual(form.sources["Star Wars"], "3 new  /  star-wars.txt")
        run = form.arguments(preview=False)
        preview = form.arguments(preview=True)

        self.assertEqual(preview, [*run, "--dry-run"])
        args = harvest.build_parser().parse_args(run)
        self.assertEqual(args.only_search, ["Star Wars"])
        self.assertEqual((args.works, args.delay), (3, 12.5))
        self.assertFalse(args.yes)
        self.assertEqual(harvest.load_searches(self.searches)[1].works, 20)

    def test_the_daily_form_shows_the_files_limits_and_passes_only_what_was_changed(self):
        self.searches.write_text(
            "[daily]\nlimit = 75\n" + self.searches.read_text()
            + '[[search]]\nname = "Kept"\nurl = "https://archiveofourown.org/works"\ntotal = 4000\n'
        )
        form = Form(self.root, {}, harvesting=True, daily=True)
        form.refresh()

        self.assertEqual([option.default for option in form.options], ["75", "20", "searches.toml"])
        self.assertEqual(form.sources["Kept"], "keep 4000  /  kept.txt")
        form.toggle("One")
        form.edit("--limit", "9")
        args = daily.build_parser().parse_args(form.arguments(preview=True))
        self.assertEqual((args.limit, args.delay, args.dry_run), (9, None, True))
        self.assertEqual(args.only_search, ["Star Wars", "Kept"])

    def test_custom_links_folder_is_shared_and_names_are_single_arguments(self):
        folder = self.root / "my queue"
        folder.mkdir()
        name = "-one & two's.txt"
        (folder / name).touch()
        self.harvest.edit("--links", folder.name)
        form = self.download
        form.refresh()
        form.edit("--limit", "7")
        form.flags.add("--refresh-metadata")

        args = download.build_parser().parse_args(form.arguments(preview=False))

        self.assertEqual(args.links, Path(folder.name))
        self.assertEqual(args.only_file, [name])
        self.assertEqual(args.limit, 7)
        self.assertTrue(args.refresh_metadata)
        self.assertFalse(args.metadata_only or args.yes or args.retry_unavailable or args.dry_run)

    def test_empty_selection_never_expands_to_everything(self):
        form = self.download
        form.refresh()
        with self.assertRaisesRegex(ValueError, "No .*txt"):
            form.arguments(preview=True)
        (self.links / "one.txt").touch()
        form.refresh()
        form.toggle_all()
        with self.assertRaisesRegex(ValueError, "Select"):
            form.arguments(preview=False)

    def test_refresh_keeps_a_subset_when_new_files_appear(self):
        for name in ("one.txt", "two.txt"):
            (self.links / name).touch()
        self.download.refresh()
        self.download.toggle("one.txt")
        (self.links / "three.txt").touch()
        self.download.refresh()
        self.assertEqual(self.download.selected, {"two.txt"})

    def test_a_missing_search_file_can_be_corrected_from_the_form(self):
        self.harvest.edit("--searches", "missing.toml")
        with self.assertRaisesRegex(ValueError, "TOML"):
            self.harvest.arguments(preview=False)
        self.harvest.edit("--searches", self.searches.name)
        self.assertFalse(self.harvest.problem)
        self.assertEqual(self.harvest.selected, {"One", "Star Wars"})

    def test_fix_an_invalid_setting_or_clear_it_to_go_back_to_the_default(self):
        form = self.harvest
        form.refresh()
        for key, value in [("--works", "0"), ("--works", "1.5"), ("--delay", "4"), ("--delay", "nan")]:
            with self.assertRaises(ValueError):
                form.edit(key, value)
        form.edit("--delay", "7")
        form.edit("--delay", "")
        args = harvest.build_parser().parse_args(form.arguments(preview=True))
        self.assertEqual(args.delay, harvest.DEFAULT_DELAY_SECONDS)
