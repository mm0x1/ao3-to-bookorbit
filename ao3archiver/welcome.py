"""The front door: what this project does, whether it is set up, and what to run.

Every flow prints the command it would run, because the commands are what
the guides in ``docs/`` document and what an unattended run needs. Each of the
scripts it offers shows its own plan and asks before it changes
anything, so running one from here is as safe as running it by hand. Nothing
here is required: the scripts behave the same with or without this screen.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
import sys
from typing import Literal

from ao3archiver import prompts
from ao3archiver.bookorbit import BookOrbitError, load_bookorbit_config
from ao3archiver.common import ArchiverError, REPO_ROOT
from ao3archiver.credentials import CredentialError, DEFAULT_DOTENV_PATH, load_ao3_credentials
from ao3archiver.download import DEFAULT_LINKS_DIR, DEFAULT_OUTPUT_DIR, load_link_inventory
from ao3archiver.fandoms import tag_of
from ao3archiver.harvest import (
    add_fandom,
    blank_searches,
    DEFAULT_SEARCHES_PATH,
    EXAMPLE_NAME,
    HarvestError,
    load_searches,
)
from ao3archiver.server import ALL_KEYS, load_server_settings, missing_settings, ServerError

SUMMARY = (
    "Downloads Archive of Our Own works as EPUBs with their AO3 statistics baked in,",
    "sends them to your library server, and backs that server up.",
)

DOCS = (
    ("docs/TUTORIAL.md", "the whole pipeline, end to end"),
    ("docs/HARVESTING.md", "harvest_links.py: searches.toml and what counts as new"),
    ("docs/DOWNLOADING.md", "download_fics.py: the plan, owned works, unattended runs"),
    ("docs/SERVER.md", "send_to_server.py and backup_server.py"),
    ("docs/BOOKORBIT.md", "BookOrbit's custom fields and folder watch"),
    ("docs/CONFIGURATION.md", ".env keys, paths, and the SSH alias"),
    ("docs/BACKFILL.md", "the retired Calibre backfill"),
)

DEFAULT_TOTAL = 4000
MARKS = {True: "ok", False: "--", None: "  "}


@dataclass(frozen=True)
class Check:
    """One line of the setup check. ``ok`` is None for an optional part."""

    label: str
    ok: bool | None
    detail: str


@dataclass(frozen=True)
class Flow:
    """One thing someone might want to do, and the commands that do it."""

    title: str
    explanation: tuple[str, ...]
    commands: tuple[str, ...] = ()
    # The script offered to run from here. Each one prints its plan and asks
    # before it changes anything, so offering it is safe.
    offer: str | None = None
    form: Literal["daily", "harvest", "download"] | None = None
    # Asks its own questions here instead of running a script.
    adds_fandoms: bool = False


def server_check(
    environ: Mapping[str, str] | None = None,
    *,
    dotenv_path: Path = DEFAULT_DOTENV_PATH,
) -> Check:
    """Whether the server settings are all there and well formed; offline, like every check here."""

    missing = missing_settings(ALL_KEYS, environ, dotenv_path=dotenv_path)
    if missing:
        return Check("Server settings", False, f"not set: {', '.join(missing)}")
    try:
        settings = load_server_settings(ALL_KEYS, environ, dotenv_path=dotenv_path)
    except ServerError as error:
        return Check("Server settings", False, str(error).splitlines()[0])
    return Check("Server settings", True, f"{settings.server}:{settings.library_dir}")


def searches_check(path: Path) -> Check:
    """Whether harvest_links.py has searches to run; links/ can also be filled by hand."""

    if not path.is_file():
        return Check(path.name, None, f"none yet (choose Add a fandom, or copy {EXAMPLE_NAME})")
    try:
        searches = load_searches(path)
        blank = len(blank_searches(path))
    except (HarvestError, OSError) as error:
        return Check(path.name, False, str(error).splitlines()[0])
    totals = [search.total for search in searches if search.total is not None]
    batches = [search.works for search in searches if search.total is None]
    parts = [
        f"{len(totals)} fandom(s) kept at {sum(totals)} works in all" if totals else "",
        f"{len(batches)} search(es), {sum(batches)} new works wanted" if batches else "",
        f"{blank} left out with no url" if blank else "",
    ]
    return Check(path.name, True, "; ".join(part for part in parts if part))


def setup_checks(
    *,
    dotenv_path: Path = DEFAULT_DOTENV_PATH,
    environ: Mapping[str, str] | None = None,
    links_dir: Path = DEFAULT_LINKS_DIR,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    searches_path: Path = DEFAULT_SEARCHES_PATH,
) -> tuple[Check, ...]:
    """Answer, one line each, every question someone asks before their first run."""

    checks = [Check(".env", dotenv_path.is_file(), str(dotenv_path) if dotenv_path.is_file() else "copy .env.example to .env")]

    try:
        credentials = load_ao3_credentials(environ, dotenv_path=dotenv_path)
        checks.append(Check("AO3 credentials", True, f"from {credentials.source}"))
    except (CredentialError, OSError) as error:
        checks.append(Check("AO3 credentials", False, str(error).split(".")[0]))

    try:
        config = load_bookorbit_config(environ, dotenv_path=dotenv_path)
        checks.append(
            Check("BookOrbit", None, "not configured (send_to_server.py needs it)")
            if config is None
            else Check("BookOrbit", True, config.base_url)
        )
    except (BookOrbitError, OSError) as error:
        checks.append(Check("BookOrbit", False, str(error)))

    checks.append(server_check(environ, dotenv_path=dotenv_path))
    checks.append(searches_check(searches_path))

    if links_dir.is_dir():
        inventory = load_link_inventory(links_dir)
        checks.append(
            Check(
                "links/",
                bool(inventory.targets),
                f"{len(inventory.targets)} works in {inventory.files} file(s)"
                if inventory.targets
                else f"no work links in {links_dir}",
            )
        )
    else:
        checks.append(Check("links/", False, f"no {links_dir} yet"))

    downloaded = len(list(output_dir.glob("*.epub"))) if output_dir.is_dir() else 0
    checks.append(Check("downloaded/", downloaded > 0, f"{downloaded} EPUB(s)"))
    return tuple(checks)


def flows() -> tuple[Flow, ...]:
    """The things this project does, in the order someone does them."""

    return (
        Flow(
            "Daily batch for my fandoms",
            (
                "Checks AO3's listings for new chapters, adds links until each fandom reaches its",
                "total, downloads up to the daily limit with updates first, then offers to send",
                "them to the server. Run it once a day; a fandom at its total gets no more works.",
            ),
            commands=("python3 daily_batch.py",),
            offer="python3 daily_batch.py",
            form="daily",
        ),
        Flow(
            "Add a fandom",
            (
                "Asks for the AO3 page that lists the fandom's works and how many to keep, and",
                "adds it to searches.toml. Paste one after another; a blank link finishes.",
            ),
            adds_fandoms=True,
        ),
        Flow(
            "Harvest links from AO3",
            (
                "Reads each AO3 search in searches.toml and turns its pages until it has found",
                "as many works as you asked for that you do not have yet: not on the server,",
                "not in downloaded/ or links/, and not found by an earlier search. Unfinished",
                "works with new chapters come along too. Writes links/<search>.txt; asks first.",
            ),
            commands=("python3 harvest_links.py",),
            offer="python3 harvest_links.py",
            form="harvest",
        ),
        Flow(
            "Download the works",
            (
                "Reads each link and asks BookOrbit which works are already on the server.",
                "New works are downloaded; for unfinished ones it offers to check AO3 for new",
                "chapters. Each EPUB gets its AO3 statistics, a local word count and a",
                "readability score written into it. It shows the plan and asks before starting;",
                "under nohup it takes the defaults, for runs that last days.",
            ),
            commands=("python3 download_fics.py", "nohup python3 download_fics.py &"),
            offer="python3 download_fics.py",
            form="download",
        ),
        Flow(
            "Send them to the server",
            (
                "Adds new works to the library folder on the server and replaces the files of",
                "works BookOrbit already holds, in place. Adding and replacing are asked",
                "separately. Then it waits for BookOrbit to pick up the new books and fills in",
                "their custom fields. Deletes nothing; empty downloaded/ yourself.",
            ),
            commands=("python3 send_to_server.py",),
            offer="python3 send_to_server.py",
        ),
        Flow(
            "Back up the server",
            (
                "Dumps BookOrbit's database, then copies its folder on the server, and the",
                "library if it is elsewhere, into BACKUP_DIR on this PC with rsync. The first",
                "run copies everything; later runs only what changed.",
            ),
            commands=("python3 backup_server.py",),
            offer="python3 backup_server.py",
        ),
        Flow(
            "Read the documentation",
            tuple(f"{path:<24} {what}" for path, what in DOCS),
        ),
    )


def render(lines: Sequence[str], emit: Callable[[str], None]) -> None:
    for line in lines:
        emit(line)


def setup_lines(checks: Sequence[Check]) -> tuple[str, ...]:
    width = max(len(check.label) for check in checks)
    return (
        "Setup",
        *(f"  [{MARKS[check.ok]}]  {check.label.ljust(width)}  {check.detail}" for check in checks),
    )


def screen(checks: Sequence[Check]) -> tuple[str, ...]:
    """The banner and the setup check, as printed lines."""

    return (
        "",
        "ao3Archiver",
        *(f"  {line}" for line in SUMMARY),
        "",
        *setup_lines(checks),
    )


def describe(flow: Flow) -> tuple[str, ...]:
    lines = ["", flow.title, *(f"  {line}" for line in flow.explanation)]
    if flow.commands:
        lines.append("")
        lines += [f"  $ {command}" for command in flow.commands]
    return tuple(lines)


def run_command(command: str | Sequence[str], *, runner: Callable[[Sequence[str]], int] | None = None) -> int:
    """Run a printed command from the repository root, exactly as it was shown."""

    argv = shlex.split(command) if isinstance(command, str) else list(command)
    if runner is not None:
        return runner(argv)
    with subprocess.Popen(argv, cwd=REPO_ROOT) as job:
        try:
            return job.wait()
        except KeyboardInterrupt:
            # The terminal also signalled the job. Let its interrupt guard
            # finish the current page or work before taking back the screen.
            return job.wait()


def add_fandoms(
    path: Path = DEFAULT_SEARCHES_PATH,
    *,
    emit: Callable[[str], None] = print,
    input_fn: Callable[[str], str] = input,
) -> int:
    """Ask for fandoms until a blank link, and return how many were added."""

    added = 0
    while True:
        try:
            url = input_fn("\nLink to the fandom's works on AO3 (blank to finish): ").strip()
            if not url:
                return added
            suggested = tag_of(url)
            name = input_fn(f"Name [{suggested}]: " if suggested else "Name: ").strip() or suggested or ""
            total = input_fn(f"Works to keep, counting what you have [{DEFAULT_TOTAL}]: ").strip()
        except EOFError:
            return added
        if total and not total.isdecimal():
            emit("Not added: works to keep must be a whole number.")
            continue
        try:
            search = add_fandom(path, name, url, int(total or DEFAULT_TOTAL))
        except HarvestError as error:
            emit(f"Not added: {str(error).removeprefix('search 1: ')}")
            continue
        added += 1
        emit(f"Added {search.name}: {search.total} works -> links/{search.link_file}")


def main(
    argv: Sequence[str] | None = None,
    *,
    emit: Callable[[str], None] = print,
    runner: Callable[[Sequence[str]], int] | None = None,
    assume_yes: bool = False,
) -> int:
    """Show the setup check and the menu, and keep showing it until asked to stop."""

    render(screen(setup_checks()), emit)
    available = flows()
    titles = tuple(flow.title for flow in available)

    while True:
        chosen = prompts.choose("What would you like to do?", titles, assume_yes=assume_yes)
        if chosen is None:
            if not prompts.at_a_terminal() or assume_yes:
                # Nobody is choosing: list what there is and leave.
                render(("", "What this project does:", *(f"  - {title}" for title in titles), ""), emit)
            return 0
        flow = available[chosen]
        render(describe(flow), emit)
        emit("")
        if flow.adds_fandoms:
            add_fandoms(emit=emit)
        if flow.offer is None:
            continue
        if prompts.confirm(f"Run `{flow.offer}` now?", default=False, assume_yes=assume_yes):
            run_command(flow.offer, runner=runner)


def interactive() -> int:
    """Run jobs outside the full-screen menu, retaining choices between previews."""

    from ao3archiver.terminal import Launcher

    launcher = Launcher()
    available = flows()
    while True:
        choice = launcher.choose(available, setup_lines(setup_checks()))
        if choice is None:
            return 0
        flow, options = choice
        if flow.form is None:
            render((flow.title, *flow.explanation), print)
        if flow.adds_fandoms:
            add_fandoms()
            continue
        if flow.offer:
            command = [sys.executable, *shlex.split(flow.offer)[1:], *options]
            print(f"\n$ {shlex.join(command)}\n", flush=True)
            # The daily batch asks once itself, after saying how long it can take.
            if "--dry-run" in options or flow.form == "daily" or prompts.confirm("Run this command now?", default=False):
                result = run_command(command)
                if result:
                    print(f"Command exited with status {result}.")
        try:
            input("\nPress Enter to return. ")
        except EOFError:
            return 0


def full_screen_available() -> bool:
    if not prompts.at_a_terminal() or os.getenv("TERM") in (None, "", "dumb"):
        return False
    try:
        import curses
    except ImportError:
        print("This Python has no curses support. Using the numbered menu.")
        return False
    # Standalone Python builds can omit the system terminal database from
    # their search path. Respect an explicitly configured search path.
    if Path("/usr/share/terminfo").is_dir():
        os.environ.setdefault("TERMINFO_DIRS", "/usr/share/terminfo")
    try:
        curses.setupterm()
    except curses.error as error:
        print(f"Full-screen menu unavailable ({error}). Using the numbered menu.")
        return False
    return True


def run() -> None:
    """Command-line entry point used by ``start_here.py``."""

    try:
        parser = argparse.ArgumentParser(description="Choose an AO3 archiving task and its options.")
        parser.add_argument("--plain", action="store_true", help="use the numbered text menu")
        args = parser.parse_args()
        if not args.plain and full_screen_available():
            raise SystemExit(interactive())
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except ArchiverError as error:
        print(error)
        raise SystemExit(2) from error
