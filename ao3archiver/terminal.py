"""Keyboard-driven launcher. Hand the terminal back before running a script."""

from __future__ import annotations

from collections.abc import Sequence
import curses
from pathlib import Path
from typing import TYPE_CHECKING
from unicodedata import east_asian_width

from ao3archiver.batch_options import Form, Option
from ao3archiver.common import ArchiverError, REPO_ROOT

if TYPE_CHECKING:
    from ao3archiver.welcome import Flow

ENTER = ("\n", "\r", curses.KEY_ENTER)
BACK = ("q", "Q", "\x1b")


class Launcher:
    def __init__(self, root: Path = REPO_ROOT):
        paths: dict[str, str] = {}
        self.forms = {
            "daily": Form(root, paths, harvesting=True, daily=True),
            "harvest": Form(root, paths, harvesting=True),
            "download": Form(root, paths, harvesting=False),
        }
        self.cursor = 0
        self.active: Form | None = None

    def choose(self, flows: tuple[Flow, ...], setup: tuple[str, ...]) -> tuple[Flow, list[str]] | None:
        try:
            return curses.wrapper(lambda window: self.menu(View(window), flows, setup))
        except curses.error as error:
            raise ArchiverError(f"Terminal unavailable ({error}). Try python3 start_here.py --plain.") from error

    def menu(self, view: View, flows: tuple[Flow, ...], setup: tuple[str, ...]) -> tuple[Flow, list[str]] | None:
        rows = [f"{i}.  {flow.title}" for i, flow in enumerate(flows, 1)]
        while True:
            if self.active is not None:
                args = view.configure(self.active, flows[self.cursor].title)
                if args is not None:
                    return flows[self.cursor], args
                self.active = None
            key = view.choose(
                "BookOrbit", rows, self.cursor, "Choose a step", "Up/Down  Move   Enter  Open   Q  Quit", setup=setup,
            )
            if key in BACK:
                return None
            if isinstance(key, str) and key.isdecimal() and 1 <= int(key) <= len(rows):
                self.cursor = int(key) - 1
            elif key not in ENTER:
                self.cursor = move(self.cursor, key, len(rows))
                continue
            flow = flows[self.cursor]
            if flow.form is None:
                return flow, []
            self.active = self.forms[flow.form]
            self.active.refresh()


def move(cursor: int, key: str | int, count: int) -> int:
    if key in (curses.KEY_UP, curses.KEY_BTAB, "k"):
        return (cursor - 1) % count
    if key in (curses.KEY_DOWN, "\t", "j"):
        return (cursor + 1) % count
    if key == curses.KEY_HOME:
        return 0
    if key == curses.KEY_END:
        return count - 1
    return cursor


def fit(text: str, width: int, *, tail: bool = False) -> str:
    """Keep a label on one line, preserving the end of an active input."""
    text = "".join(char if char.isprintable() else " " for char in text)
    cells = 0
    for i, char in enumerate(reversed(text) if tail else text):
        cells += 2 if east_asian_width(char) in ("W", "F") else 1
        if cells > width:
            return "..." + text[-(i - 3):] if tail else text[:i - 3] + "..."
    return text


def form_rows(form: Form, options: Sequence[Option]) -> list[str]:
    rows = []
    for option in options:
        if option.default is None:
            rows.append(f"[{'x' if option.flag in form.flags else ' '}] {option.label}")
        else:
            rows.append(f"{option.label:<24} {form.value(option.flag) or option.default}")
    for name, detail in form.sources.items():
        rows.append(f"[{'x' if name in form.selected else ' '}] {name:<20} {detail}")
    return rows


class View:
    def __init__(self, window: curses.window):
        self.window = window
        curses.set_escdelay(80)
        self.accent = curses.A_BOLD
        try:
            curses.curs_set(0)
            if curses.has_colors():
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_CYAN, -1)
                self.accent |= curses.color_pair(1)
        except curses.error:
            pass  # Color and cursor visibility are optional.

    def choose(
        self, title: str, rows: Sequence[str], cursor: int, hint: str, controls: str, *,
        setup: Sequence[str] = (), section: tuple[int, str] | None = None, editing: str | None = None,
    ) -> str | int:
        window = self.window
        height, width = window.getmaxyx()
        window.erase()
        if height < 12 or width < 48:
            window.addnstr(0, 0, "Enlarge to 48 x 12 or press Esc.", max(0, width - 1))
            key = window.get_wch()
            return key if key in BACK else curses.KEY_RESIZE

        def line(y: int, text: str, style: int = 0, *, tail: bool = False) -> None:
            window.addstr(y, 2, fit(text, width - 4, tail=tail), style)

        line(1, f"ao3Archiver   /   {title}", self.accent)
        line(2, "-" * (width - 4), curses.A_DIM)
        visible = height - 9
        start = max(0, min(cursor - visible // 2, len(rows) - visible))
        y = 3
        for index in range(start, min(len(rows), start + visible)):
            if section and index == max(section[0], start):
                line(y, section[1], self.accent)
                y += 1
            active = index == cursor
            label = (" >  " if active else "    ") + rows[index]
            line(y, label, curses.A_REVERSE if active else 0)
            y += 1
        for index, text in enumerate(setup, y + 1):
            if index < height - 5:
                line(index, text, self.accent if index == y + 1 else 0)
        line(height - 5, "-" * (width - 4), curses.A_DIM)
        line(height - 4, hint, curses.A_BOLD)
        if editing is not None:
            line(height - 3, "> " + editing + "_", curses.A_REVERSE, tail=True)
        elif section:
            line(height - 3, "Enter Edit   Space Toggle   A All/none")
            if width >= 72:
                controls += "    Preview may check BookOrbit"
        line(height - 2, controls, self.accent)
        window.refresh()
        return window.get_wch()

    def configure(self, form: Form, title: str) -> list[str] | None:
        options = form.options
        message = ""
        while True:
            rows = form_rows(form, options)
            form.cursor = min(form.cursor, len(rows) - 1)
            option = options[form.cursor] if form.cursor < len(options) else None
            kind = "Saved searches" if form.harvesting else "Link files"
            section = (len(options), f"{kind}    {len(form.selected)} of {len(form.sources)} selected")
            hint = option.hint if option else "Only checked items will be included."
            key = self.choose(
                title, rows, form.cursor, message or form.problem or hint,
                "P Preview   R Review & run   Esc Back", section=section,
            )
            message = ""
            if key in BACK:
                return None
            if key in ("a", "A"):
                form.toggle_all()
            elif key in ("p", "P", "r", "R"):
                try:
                    return form.arguments(preview=key in ("p", "P"))
                except ValueError as error:
                    message = str(error)
            elif key in (*ENTER, " "):
                if option is None:
                    form.toggle(list(form.sources)[form.cursor - len(options)])
                elif option.default is None:
                    form.flags ^= {option.flag}
                else:
                    self.edit(form, option, title, rows, section)
            else:
                form.cursor = move(form.cursor, key, len(rows))

    def edit(self, form: Form, option: Option, title: str, rows: list[str], section: tuple[int, str]) -> None:
        value = form.value(option.flag)
        hint = option.hint
        while True:
            key = self.choose(
                title, rows, form.cursor, hint, "Enter Apply   Esc Cancel   Ctrl+U Clear",
                section=section, editing=value,
            )
            if key in ENTER:
                try:
                    form.edit(option.flag, value)
                except ValueError as error:
                    hint = str(error)
                else:
                    return
            elif key == "\x1b":
                return
            elif key in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                value = value[:-1]
            elif key == "\x15":
                value = ""
            elif isinstance(key, str) and key.isprintable():
                value += key
