"""Drive menu choices offline and check the handoff to the existing scripts."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from ao3archiver import terminal, welcome


class Keyboard(terminal.View):
    def __init__(self, *keys):
        self.keys = iter(keys)
        self.hints = []

    def choose(self, title, rows, cursor, hint, *args, **kwargs):
        self.hints.append(hint)
        return next(self.keys)


def flow_for(form):
    return next(flow for flow in welcome.flows() if flow.form == form)


class LauncherTest(unittest.TestCase):
    def test_edit_correct_toggle_preview_and_return_to_the_same_form(self):
        with tempfile.TemporaryDirectory() as folder:
            links = Path(folder) / "links"
            links.mkdir()
            for name in ("one.txt", "two.txt"):
                (links / name).touch()
            launcher = terminal.Launcher(Path(folder))
            keyboard = Keyboard(
                "4", "\n", "0", "\n", "\x15", "3", "\n",
                terminal.curses.KEY_DOWN, " ", terminal.curses.KEY_END, " ", "p", "r", "q", "q",
            )
            flow, preview = launcher.menu(keyboard, welcome.flows(), ())
            _, run = launcher.menu(keyboard, welcome.flows(), ())
            self.assertIsNone(launcher.menu(keyboard, welcome.flows(), ()))

        self.assertTrue(any("whole number" in hint for hint in keyboard.hints))
        self.assertEqual(flow.form, "download")
        self.assertEqual(run, ["--limit=3", "--metadata-only", "--only-file=one.txt"])
        self.assertEqual(preview, [*run, "--dry-run"])

    def test_preview_runs_once_and_declining_a_real_run_starts_nothing(self):
        flow = flow_for("harvest")
        args = ["--only-search=Star Wars"]
        choices = [(flow, [*args, "--dry-run"]), (flow, args), None]
        checks = (welcome.Check("test", True, "ready"),)
        with (
            patch.object(welcome, "setup_checks", return_value=checks),
            patch.object(terminal.Launcher, "choose", side_effect=choices),
            patch.object(welcome.prompts, "confirm", return_value=False) as confirm,
            patch.object(welcome, "run_command", return_value=0) as run,
            patch("builtins.print"), patch("builtins.input"),
        ):
            self.assertEqual(welcome.interactive(), 0)
        confirm.assert_called_once_with("Run this command now?", default=False)
        run.assert_called_once_with([sys.executable, "harvest_links.py", *args, "--dry-run"])

    def test_the_daily_batch_asks_only_its_own_question(self):
        checks = (welcome.Check("test", True, "ready"),)
        with (
            patch.object(welcome, "setup_checks", return_value=checks),
            patch.object(terminal.Launcher, "choose", side_effect=[(flow_for("daily"), ["--limit=9"]), None]),
            patch.object(welcome.prompts, "confirm", side_effect=AssertionError("asked twice")),
            patch.object(welcome, "run_command", return_value=0) as run,
            patch("builtins.print"), patch("builtins.input"),
        ):
            self.assertEqual(welcome.interactive(), 0)
        run.assert_called_once_with([sys.executable, "daily_batch.py", "--limit=9"])

    def test_launch_waits_for_the_child_to_stop_cleanly_after_ctrl_c(self):
        command = ["python3", "download_fics.py", "--only-file=two $names.txt"]
        with patch.object(welcome.subprocess, "Popen") as start:
            child = start.return_value.__enter__.return_value
            child.wait.side_effect = [KeyboardInterrupt, 130]
            self.assertEqual(welcome.run_command(command), 130)
        start.assert_called_once_with(command, cwd=welcome.REPO_ROOT)
        child.kill.assert_not_called()
