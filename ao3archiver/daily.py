"""One day's share of a large library: harvest, a limited download, then the send.

Sixty thousand works cannot be fetched politely in one sitting. This runs the
three steps with a daily limit, so the same command every day fills each fandom
to its ``total`` and brings in new chapters on the way. The steps are the
ordinary scripts, run one after another; the first that fails ends the batch.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import math
from pathlib import Path
import sys

from ao3archiver import prompts
from ao3archiver.ao3_client import MINIMUM_DELAY_SECONDS
from ao3archiver.common import ArchiverError
from ao3archiver.download import DEFAULT_LINKS_DIR
from ao3archiver.harvest import DEFAULT_SEARCHES_PATH, load_daily, load_searches
from ao3archiver.run_log import format_duration
from ao3archiver.welcome import run_command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Harvest, download a limited batch and send it: one day's share for every fandom in searches.toml.",
    )
    parser.add_argument("--limit", type=int, help="works to download or update today (default: [daily] limit, or 200)")
    parser.add_argument("--delay", type=float, help="seconds between download requests (default: [daily] delay, or 20)")
    parser.add_argument(
        "--only-search", action="append", default=[], metavar="NAME",
        help="include only this saved search by name (repeat to include more)",
    )
    parser.add_argument("--searches", type=Path, default=DEFAULT_SEARCHES_PATH, help="the searches file")
    parser.add_argument("--dry-run", action="store_true", help="show both plans without making AO3 requests")
    parser.add_argument("--yes", action="store_true", help="start without asking; the send still asks its own questions")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    links_dir: Path = DEFAULT_LINKS_DIR,
    runner: Callable[[Sequence[str]], int] = run_command,
    confirm: Callable[..., bool] = prompts.confirm,
    terminal_fn: Callable[[], bool] = prompts.at_a_terminal,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.delay is not None and not MINIMUM_DELAY_SECONDS <= args.delay < math.inf:
        parser.error(f"--delay must be at least {MINIMUM_DELAY_SECONDS:g} seconds")
    # Resolved here, because the steps run from the repository root.
    path = args.searches.resolve()
    settings = load_daily(path)
    limit, delay = args.limit or settings.limit, args.delay or settings.delay
    searches = load_searches(path, only_searches=args.only_search)
    ending = ["--dry-run"] if args.dry_run else ["--yes"]

    def step(title: str, script: str, *options: str) -> int:
        print(f"\n--- {title} ---", flush=True)
        status = runner([sys.executable, script, *options])
        if status:
            print(f"{title} stopped (status {status}), so the batch ends here. Run it again to carry on.")
        return status

    print(
        f"Today's batch: {len(searches)} search(es), then at most {limit} works to download or update, "
        f"{delay:g}s between requests (up to {format_duration(limit * 2 * delay)})."
    )
    if not args.dry_run and not confirm("Start today's batch now?", default=True, assume_yes=args.yes):
        return 0

    chosen = [f"--only-search={search.name}" for search in searches] if args.only_search else []
    if status := step("Harvest", "harvest_links.py", f"--searches={path}", *chosen, *ending):
        return status

    # Only the fandoms' own link files: a list written by hand is downloaded when asked for.
    queued = [f"--only-file={search.link_file}" for search in searches if (links_dir / search.link_file).is_file()]
    if not queued:
        print("\nNothing to download yet: no links have been harvested.")
        return 0
    if status := step("Download", "download_fics.py", f"--limit={limit}", f"--delay={delay:g}", *queued, *ending):
        return status

    if args.dry_run:
        return 0
    if not terminal_fn():
        print("\nDownloaded. Sending asks before it changes the server: run python3 send_to_server.py at a terminal.")
        return 0
    print("\nAnswer yes to \"Replace\" to put new chapters on the server.")
    return step("Send", "send_to_server.py")


def run() -> None:
    """Command-line entry point used by ``daily_batch.py``."""

    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except ArchiverError as error:
        print(error)
        raise SystemExit(2) from error
