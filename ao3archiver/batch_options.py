"""Map session-only form choices to the public harvest and download options."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path

from ao3archiver import download, harvest
from ao3archiver.ao3_client import MINIMUM_DELAY_SECONDS
from ao3archiver.common import ArchiverError


@dataclass(frozen=True)
class Option:
    flag: str
    label: str
    hint: str
    default: str | None = None  # Checkboxes have no text field.


@dataclass
class Form:
    """One run's settings. Both forms share the links and EPUB directories."""

    root: Path
    paths: dict[str, str]
    harvesting: bool
    values: dict[str, str] = field(default_factory=dict)
    flags: set[str] = field(default_factory=set)
    sources: dict[str, str] = field(default_factory=dict)
    selected: set[str] = field(default_factory=set)
    problem: str = ""
    cursor: int = 0
    # The daily batch: a selection of searches, but the limits of a download.
    daily: bool = False
    settings: harvest.DailySettings = field(default_factory=harvest.DailySettings)

    @property
    def options(self) -> list[Option]:
        if self.daily:
            return [
                Option("--limit", "Works today", "New works and updates, across all selected fandoms.",
                       f"{self.settings.limit}"),
                Option("--delay", "Delay in seconds", "Time between download requests to AO3.",
                       f"{self.settings.delay:g}"),
                Option("--searches", "Searches file", "Load another TOML file for this session.",
                       harvest.DEFAULT_SEARCHES_PATH.name),
            ]
        if self.harvesting:
            options = [
                Option("--works", "New works per search", "Leave blank to use each saved target.", "Saved targets"),
                Option("--searches", "Searches file", "Load another TOML file for this session.",
                       harvest.DEFAULT_SEARCHES_PATH.name),
            ]
            delay = harvest.DEFAULT_DELAY_SECONDS
        else:
            options = [
                Option("--limit", "Batch limit", "Maximum works across all selected files.", "All planned works"),
                Option("--metadata-only", "Metadata only", "Update EPUBs on disk without fetching new books."),
                Option("--refresh-metadata", "Refresh metadata", "Recheck AO3 even for already enriched EPUBs."),
                Option("--retry-unavailable", "Retry unavailable", "Include works previously deleted or hidden."),
            ]
            delay = download.DEFAULT_DELAY_SECONDS
        return options + [
            Option("--delay", "Delay in seconds", "Time between requests to AO3.", f"{delay:g}"),
            Option("--links", "Links folder", "Shared by harvest and download for this session.",
                   download.DEFAULT_LINKS_DIR.name),
            Option("--output", "EPUB folder", "Send to server reads only downloaded/.",
                   download.DEFAULT_OUTPUT_DIR.name),
        ]

    def value(self, flag: str) -> str:
        return self.paths.get(flag, self.values.get(flag, ""))

    def refresh(self) -> None:
        """Read the available choices when entering a form or changing its source."""
        all_selected = self.selected == self.sources.keys()
        self.sources = {}
        self.problem = ""
        try:
            if self.harvesting:
                path = self.root / (self.value("--searches") or harvest.DEFAULT_SEARCHES_PATH.name)
                if not path.is_file():
                    raise ValueError("Choose a TOML file or copy searches.example.toml to searches.toml.")
                target = self.value("--works")
                searches = harvest.load_searches(path, works=int(target) if target else None)
                if self.daily:
                    self.settings = harvest.load_daily(path)
                self.sources = {
                    s.name: (f"{s.works} new" if s.total is None else f"keep {s.total}") + f"  /  {s.link_file}"
                    for s in searches
                }
            else:
                folder = self.root / (self.value("--links") or download.DEFAULT_LINKS_DIR.name)
                self.sources = {path.name: "" for path in download.link_files(folder)}
                if not self.sources:
                    self.problem = "No .txt files here. Harvest links first or change the links folder."
        except (ArchiverError, OSError, ValueError) as error:
            self.problem = str(error)
        if all_selected:
            self.selected = set(self.sources)
        else:
            self.selected.intersection_update(self.sources)

    def edit(self, flag: str, value: str) -> None:
        value = value.strip()
        if flag in ("--works", "--limit"):
            if value and (not value.isdecimal() or int(value) < 1):
                raise ValueError("Enter a whole number above zero or leave blank.")
        elif flag == "--delay":
            if value:
                try:
                    seconds = float(value)
                except ValueError:
                    seconds = math.nan
                if not math.isfinite(seconds) or seconds < MINIMUM_DELAY_SECONDS:
                    raise ValueError(f"Allow at least {MINIMUM_DELAY_SECONDS:g} seconds between requests.")
        elif value:
            try:
                value = str(Path(value).expanduser())
            except RuntimeError as error:
                raise ValueError("No home directory for this path.") from error
        target = self.paths if flag in ("--links", "--output") else self.values
        target[flag] = value
        if flag in ("--works", "--searches") or (flag == "--links" and not self.harvesting):
            self.refresh()

    def toggle(self, source: str) -> None:
        self.selected ^= {source}

    def toggle_all(self) -> None:
        self.selected = set() if self.selected == self.sources.keys() else set(self.sources)

    def arguments(self, *, preview: bool) -> list[str]:
        chosen = [name for name in self.sources if name in self.selected]
        if self.problem or not chosen:
            raise ValueError(self.problem or "Select at least one item first.")
        args = []
        for option in self.options:
            if option.flag in self.flags:
                args.append(option.flag)
            elif value := self.value(option.flag):
                args.append(f"{option.flag}={value}")
        flag = "--only-search" if self.harvesting else "--only-file"
        args.extend(f"{flag}={name}" for name in chosen)
        if preview:
            args.append("--dry-run")
        return args
