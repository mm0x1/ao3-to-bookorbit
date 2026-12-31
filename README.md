# ao3Archiver

Bulk-download works from Archive of Our Own as EPUBs with their AO3 statistics
baked in — kudos, hits, bookmarks, comments, word count, chapters, status and
category, plus a local word count and Gunning Fog readability score calculated
from the file itself — then send them to a self-hosted library server and back
that server up.

It started as a substitute for Calibre's FanFicFare plugin, which cannot get
past AO3's Cloudflare protection. The files still carry Calibre's column values,
so a book dropped into Calibre arrives with its columns filled in; the pipeline
itself now ends on a [BookOrbit](https://github.com/bookorbit/bookorbit) server.

When AO3 offers only HTML, the downloader converts the full export to a
chaptered EPUB locally. No extra software or flags are needed. Both download
formats carry AO3 tags into BookOrbit. See [HTML downloads](docs/DOWNLOADING.md#html-downloads)
and [sampling several fandoms](docs/HARVESTING.md#sampling-several-fandoms).

Downloads are built to be left alone: a run of tens of thousands of works takes
days, so a failed work is recorded and skipped, an AO3-wide problem pauses the
run instead of ending it, and rerunning the same command resumes from what is
already on disk.

**Search your library offline.** You or an AI assistant can find completed
works, rank overlooked stories, spot duplicate IDs and compare a saved queue
with a local EPUB backup. [The JSON CLI and optional read-only MCP server](docs/LIBRARY.md)
make no requests to AO3 or BookOrbit.

## The pipeline

| # | Step | Command | From → to | Runs |
| --- | --- | --- | --- | --- |
| 1 | Harvest links | `harvest_links.py` | the AO3 searches in `searches.toml` → `links/*.txt` | asks at the start, then unattended |
| 2 | Download | `download_fics.py` | `links/` → `downloaded/` | asks at the start, then unattended |
| 3 | Send | `send_to_server.py` | `downloaded/` → the server, then BookOrbit's fields | at a terminal |
| 4 | Scan | BookOrbit's folder watch | — | automatic |
| 5 | Back up | `backup_server.py` | the server → `BACKUP_DIR` on this PC | at a terminal |

The four pipeline commands need no flags in everyday use. At a terminal, each
prints its plan and asks before starting, never once per book. Settings come
from `.env`, which only you edit: a missing one stops the run with the exact
line to add, and nothing is guessed. Nothing is ever deleted, locally or on the
server; you empty `downloaded/` yourself.

- **A harvest counts only works you do not have.** Ask for 400 DCU works sorted
  by hits and `harvest_links.py` reads past the pages you already own until it
  has found 400 that are not on the server, in `downloaded/` or in `links/`,
  across as many fandoms as `searches.toml` lists, each work counted once.
- **A fandom can be kept at a total.** Give each one `total = 4000` and run
  `daily_batch.py` once a day: it fills the fandoms a little at a time, never past
  the total, and brings in new chapters
  ([how](docs/HARVESTING.md#keeping-fandoms-at-a-total)).
- **Identity is the AO3 work ID.** Before downloading, `download_fics.py` asks
  BookOrbit which works are already on the server. A work you own is downloaded
  again only when it is unfinished and AO3 has more chapters, or when you say so.
- **A send adds new works and replaces owned ones in place**, at the book's own
  path, so BookOrbit keeps it as the same book. Replacing is asked separately,
  and defaults to no.
- **The backup is a database dump and an rsync pull** of BookOrbit's folder,
  and of the library too when it lives elsewhere: no archive, nothing clever.

## What it looks like

```text
18:19:39  ========================================================================
18:19:39  AO3 download
18:19:39    link files                       1
18:19:39    link lines                       35596
18:19:39    unique works                     32525
18:19:39    duplicate lines                  3071
18:19:39    unparseable lines                0
18:19:39    already in downloaded/           0
18:19:39    unavailable on AO3               0
18:19:39    not on the server                32310
18:19:39    on the server, unfinished        180
18:19:39    on the server, complete          29
18:19:39    on the server, no chapter count  6
18:19:39  ========================================================================
180 of these works are unfinished on the server. Check AO3 for new chapters (one request each)? [Y/n]
35 of these works are on the server and finished, or have no chapter count. Download them again anyway? [y/N]
18:19:41  ========================================================================
18:19:41  Plan
18:19:41    to download                32310
18:19:41    to check for new chapters  180
18:19:41    to enrich only             0
18:19:41    output folder              /path/to/ao3-to-bookorbit/downloaded
18:19:41    delay                      10s between requests
18:19:41    estimated finish           7d12h (about 2026-09-25 07:02)
18:19:41    failure log                ~/.local/share/ao3-calibre-backfill/download-failures.jsonl
18:19:41  ========================================================================
Start this download now? [Y/n]
18:19:43  [    1/32490]   0.0% work=36776911 downloaded kudos=68 hits=1040 words=1315 gfog=7.42 | --/h | elapsed 2s | eta unknown
18:20:01  [    2/32490]   0.0% work=30033096 downloaded kudos=1204 hits=22194 words=48210 gfog=8.91 | 180/h | elapsed 20s | eta 09-25 07:02
```

Every line is also written to a timestamped log file as it happens, so the run
can be started with `nohup` and followed from anywhere. Off a terminal nobody is
asked anything: each question takes its default and the run starts.

## Quickstart

Use **Python 3.11 or newer**. The server commands also need `rsync` and `ssh`.

```sh
git clone https://github.com/mm0x1/ao3-to-bookorbit.git && cd ao3-to-bookorbit
python3 -m venv .venv && source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

### Search existing EPUBs offline

If you already have EPUBs enriched by ao3Archiver, you can skip the account
and server setup. Replace the example path with your local EPUB folder.

```sh
python3 library.py index "/path/to/your/epubs"
python3 library.py audit
python3 library.py search --status complete --sort gems --limit 5
```

These commands return JSON. For an AI assistant, follow the
[read-only MCP setup](docs/LIBRARY.md#optional-mcp-setup). The assistant
can search the snapshot without access to your AO3 account.

### Harvest, download and send

For the online pipeline, create the settings files on first setup.

```sh
cp .env.example .env        # then fill it in: see docs/CONFIGURATION.md
cp searches.example.toml searches.toml   # then list your AO3 searches: see docs/HARVESTING.md
```

Open the terminal menu to check your setup and fill in the options for a run.

```sh
python3 start_here.py
```

Use the arrow keys and **Enter**, or press a step's number. To keep whole
fandoms, choose **Add a fandom**, paste each AO3 link, then run **Daily batch for
my fandoms** once a day. The steps can also be run one at a time.

1. **Harvest links** shows the fandoms in [`searches.toml`](docs/HARVESTING.md#the-searches-file).
   Press **Space** to toggle a search or **A** to select or clear all. Press
   **Enter** on **New works per search** and type `5` to sample each one.
2. **Download** lets you choose link files the same way. **Batch limit** is
   the total across those files. Leave it blank for the whole queue.
3. **Send** and **Back up** use your server settings and ask before starting.
   Sending reads the entire `downloaded/` folder.

Press **P** to preview a harvest or download. It can check BookOrbit and makes
no requests to AO3. Press **Enter** to return with your choices intact, then
**R** to review the command and run it. **Esc** goes back and **Q** quits
from the main menu. **Ctrl+U** clears a field while editing.

Setup checks run offline. The forms share the links and EPUB folders and keep
your choices until you quit. They leave `.env` alone, and only **Add a fandom**
writes to `searches.toml`.
Use `python3 start_here.py --plain` for the numbered text menu.

You can also run each step directly.

```sh
python3 daily_batch.py        # the next three in a row, with a daily limit
python3 harvest_links.py      # searches.toml -> links/
python3 download_fics.py      # links/ -> downloaded/
python3 send_to_server.py     # downloaded/ -> the server, then BookOrbit's fields
python3 backup_server.py      # the server -> BACKUP_DIR
```

**Without a server**, `download_fics.py` works on its own: the plan says it
cannot tell what you already own, and downloads every work. Drag the EPUBs into
Calibre and its custom columns fill in on import —
[the tutorial](docs/TUTORIAL.md#without-a-server-calibre) has the columns to
create first.

## The guides

| Guide | What it covers |
| --- | --- |
| [docs/TUTORIAL.md](docs/TUTORIAL.md) | The whole pipeline end to end, once, and the Calibre route without a server |
| [docs/HARVESTING.md](docs/HARVESTING.md) | `harvest_links.py`: the searches file, what counts as a work you already have, and when a search stops |
| [docs/DOWNLOADING.md](docs/DOWNLOADING.md) | `download_fics.py`: the plan, works you already own, unattended runs, and what happens when a work or AO3 fails |
| [docs/SERVER.md](docs/SERVER.md) | `send_to_server.py` and `backup_server.py` |
| [docs/BOOKORBIT.md](docs/BOOKORBIT.md) | BookOrbit's custom fields, folder watch, and the things its own docs do not cover |
| [docs/LIBRARY.md](docs/LIBRARY.md) | Offline recommendations, catalog checks, queue previews and MCP setup |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Every `.env` key, the SSH alias, and the files kept outside the repository |
| [docs/BACKFILL.md](docs/BACKFILL.md) | The retired Calibre backfill, for a Calibre library that already holds AO3 EPUBs |

## What goes into each EPUB

AO3's EPUB export does not include the work's statistics, so they are read from
the work page and written into the file in three forms: Calibre column values
(`calibre:user_metadata`), which fill Calibre's custom columns on import;
portable `ao3:*` metadata and an `ao3` identifier, which travel with the file
anywhere; and a visible "AO3 statistics" block in the description. The work's
rating is written as a tag, so Calibre shows it as a Tag and BookOrbit as a
Genre, with nothing to configure. BookOrbit never reads custom values out of a
file, so `send_to_server.py` sends those to its API.

[docs/TUTORIAL.md](docs/TUTORIAL.md#what-goes-into-each-epub) lists every value
and where it comes from.

## Project layout

```text
start_here.py               entry point: the setup check and the menu
daily_batch.py              entry point: harvest, a limited download, then the send
harvest_links.py            entry point: collect links to works you do not have yet
download_fics.py            entry point: download works
send_to_server.py           entry point: send downloaded works to the server
backup_server.py            entry point: back the server up to this PC
library.py                  entry point: local EPUB catalog, JSON queries and optional MCP
retired/
  calibre_backfill.py       entry point: the retired one-time Calibre backfill
ao3archiver/
  ao3_client.py             everything that talks to AO3: login, request policy,
                            page classification, work downloads, run lock, work queue
  harvest.py                the harvest: searches.toml, listing pages, what counts as new
  fandoms.py                fandoms kept at a total: what counts, new chapters
  daily.py                  the daily batch
  download.py               the download workflow
  html_export.py            AO3 HTML export to EPUB conversion
  send.py                   the send: placing each file, rsync, then BookOrbit's fields
  server_backup.py          the backup
  server.py                 server settings from .env, and the ssh and rsync commands
  bookorbit.py              what BookOrbit holds, and publishing the numbers to it
  catalog.py                local SQLite snapshot, ranking, audits and queue comparison
  library_cli.py            JSON commands and the read-only MCP server
  metadata.py               AO3 page statistics and EPUB metadata
  metrics.py                local Words and Gunning Fog
  credentials.py            AO3 credentials from .env or the environment
  prompts.py                questions that never block an unattended run
  welcome.py                the front door behind start_here.py
  terminal.py               keyboard navigation, checkboxes and text fields
  batch_options.py          session settings and command arguments
  run_log.py                logging, progress and ETA, interrupts
  common.py                 shared paths, base error, small helpers
  backfill.py               the retired backfill workflow
  calibre_library.py        columns, calibredb, backups, process checks, verification
  calibre_scripts/
    bulk_write.py           run under calibre-debug, kept apart from the package:
    embed_metadata.py       column writes, and cover-free metadata embedding
docs/                       the guides above
tests/                      one test module per package module, fakes in support.py
```

## Development

```sh
python3 -m pip install pytest
python3 -m pytest
```

The suite runs offline against a fake AO3, a fake BookOrbit and a stand-in ssh,
and needs no credentials. The send and backup tests drive the real `rsync`
between temporary folders and skip themselves when it is not installed; a few
backfill tests do the same with `calibre-debug` and `calibredb`.
[CONTRIBUTING.md](CONTRIBUTING.md) has the house style.

## Being kind to AO3

The offline catalog and MCP tools send no requests to AO3. For live work,
harvesting and downloading share a lock and fetch one page at a time. The
default delay is 30 seconds for harvesting and 10 seconds for downloading.
Both enforce a five-second minimum, honor `Retry-After` and back off when AO3
is struggling. Please keep it that way.

## Licence

[MIT](LICENSE).

---

Built with [Claude Code](https://claude.com/claude-code). The code, tests and
documentation in this repository were written by Claude under human direction
and review.
