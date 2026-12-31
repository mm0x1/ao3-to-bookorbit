# Configuration

This guide covers pipeline credentials, server paths, SSH and local data.
The [offline catalog](LIBRARY.md) works without `.env`, `searches.toml` or
a server. Choose the EPUB folder when you run `library.py index`.

1. [.env](#env)
2. [The server](#the-server)
3. [Where each value can come from](#where-each-value-can-come-from)
4. [Environment variables](#environment-variables)
5. [The SSH alias](#the-ssh-alias)
6. [Files outside the repository](#files-outside-the-repository)
7. [Questions, and running unattended](#questions-and-running-unattended)

## .env

Copy `.env.example` to `.env` and fill in what you need. `.env` is ignored by
Git, and no tool here prints, logs or stores its values: credentials are
registered with the logger on load, which redacts them from every later line,
including the ones written to the failure log.

```sh
# AO3, for harvest_links.py and download_fics.py
AO3_USERNAME=
AO3_PASSWORD=

# BookOrbit, for send_to_server.py, harvest_links.py and download_fics.py
BOOKORBIT_URL=
BOOKORBIT_USERNAME=
BOOKORBIT_PASSWORD=
# BOOKORBIT_TOKEN=
# BOOKORBIT_LIBRARY_ID=

# The server, for send_to_server.py and backup_server.py
SERVER=
SERVER_BOOKORBIT_DIR=
SERVER_LIBRARY_DIR=
BOOKORBIT_LIBRARY_PATH_IN_CONTAINER=
BACKUP_DIR=
```

| Key | Needed by | Notes |
| --- | --- | --- |
| `AO3_USERNAME`, `AO3_PASSWORD` | `harvest_links.py`, `download_fics.py`, and the retired backfill's `fetch` and `check-auth` | An ordinary AO3 account. Nothing here posts, comments or kudos. |
| `BOOKORBIT_URL` | `send_to_server.py`, `harvest_links.py`, `download_fics.py`, `bookorbit-sync` | A bare host (`myserver:8080`) or a full API root. Empty means BookOrbit is simply not in use: `send_to_server.py` then stops, and `harvest_links.py` and `download_fics.py` treat every work as new. |
| `BOOKORBIT_USERNAME`, `BOOKORBIT_PASSWORD` | `send_to_server.py`, `harvest_links.py`, `download_fics.py`, `bookorbit-sync` | A dedicated account with **Edit metadata** and **Download**, nothing more. See [docs/BOOKORBIT.md](BOOKORBIT.md#credentials). |
| `BOOKORBIT_TOKEN` | `send_to_server.py`, `harvest_links.py`, `download_fics.py`, `bookorbit-sync` | An `accessToken` instead of an account. Expires after `JWT_EXPIRES_IN`, 15 minutes by default. |
| `BOOKORBIT_LIBRARY_ID` | `send_to_server.py`, `harvest_links.py`, `download_fics.py`, `bookorbit-sync` | Look at one BookOrbit library only. Optional. |
| `SERVER` | `send_to_server.py`, `backup_server.py` | The server's alias in `~/.ssh/config`, such as `myserver`. See [the SSH alias](#the-ssh-alias). |
| `SERVER_BOOKORBIT_DIR` | `send_to_server.py`, `backup_server.py` | BookOrbit's folder on the server, the one holding its `docker-compose.yml`, as an absolute path such as `/path/to/bookorbit`. The backup copies all of it. |
| `SERVER_LIBRARY_DIR` | `send_to_server.py`, `backup_server.py` | The folder on the server that new books are added to, such as `/path/to/books/fanfiction`. It can be inside `SERVER_BOOKORBIT_DIR` or anywhere else, such as another drive; the backup copies it either way. |
| `BOOKORBIT_LIBRARY_PATH_IN_CONTAINER` | `send_to_server.py` | `SERVER_LIBRARY_DIR` as BookOrbit sees it from inside its container, such as `/books/fanfiction`: the start of the file paths BookOrbit reports. It is how a book BookOrbit holds is found on the server to be replaced in place. |
| `BACKUP_DIR` | `backup_server.py` | The folder on this PC that holds the backup, such as `~/Backups`. The backup is a folder in it named like `SERVER_BOOKORBIT_DIR`'s own, `~/Backups/bookorbit`, and one named like `SERVER_LIBRARY_DIR`'s when that is elsewhere, beside the database dump `~/Backups/bookorbit-database.sql`. `~` is expanded. |

A line must be `KEY=value`. Quotes around a value are stripped, a line whose
first character is `#` is a comment, and any key not listed above is ignored — one file can hold settings
for several tools and each caller only ever sees its own. A comment must have a
line of its own: `SERVER=myserver  # my server` sets `SERVER` to everything after
the `=`.

## The server

`send_to_server.py` reads `SERVER`, `SERVER_BOOKORBIT_DIR`, `SERVER_LIBRARY_DIR`
and `BOOKORBIT_LIBRARY_PATH_IN_CONTAINER`, and the BookOrbit settings above;
`backup_server.py` reads `SERVER`, `SERVER_BOOKORBIT_DIR`, `SERVER_LIBRARY_DIR` and `BACKUP_DIR`.
Three rules hold for all of them:

- **Only you write them.** No command here ever writes `.env`.
- **Nothing is guessed.** There are no defaults. A command missing a setting
  stops before it touches anything and prints the exact lines to add, each
  under a comment saying what it is for.
- **Every run prints the values it is using**, and the exact rsync command it
  will run, before it asks to start.

Paths on the server must be absolute; `~` is expanded only in `BACKUP_DIR`,
which is on this PC. [docs/SERVER.md](SERVER.md) covers both commands.

## Where each value can come from

In order of precedence:

1. **The process environment.** `AO3_USERNAME=… AO3_PASSWORD=… python3 download_fics.py`
   overrides the file, which is useful for a one-off run or a systemd unit.
2. **`.env`** in the repository root.

There is no third place: the legacy `personal.ini` is no longer read. Move its
username and password into `.env`.

Whichever wins, every run logs *which source* supplied the pair — never the
values:

```text
using credentials from /path/to/ao3-to-bookorbit/.env
```

`python3 start_here.py` prints the same thing as a setup check.

## Environment variables

| Variable | Effect |
| --- | --- |
| `AO3_USERNAME`, `AO3_PASSWORD` | Override the credentials from `.env`. |
| `BOOKORBIT_*` | Override the BookOrbit settings from `.env`. |
| `SERVER`, `SERVER_*`, `BACKUP_DIR` | Override the server settings from `.env`. |
| `AO3_PROTECTED_PATHS` | Extra directories a cache, report or backup may never be written inside, separated by `:`. The Calibre library and this repository are always protected. Useful if you keep a sibling clone of the link harvester next door. |

## The SSH alias

`send_to_server.py` and `backup_server.py` talk to the server with plain `ssh`
and `rsync`. Define the server once in `~/.ssh/config` so no host, user or key
ever appears in a command — or in a shell history, or in anything you paste into
a bug report. That alias is what `SERVER` in `.env` names:

```sshconfig
Host myserver
    HostName 192.0.2.10
    User reader
    IdentityFile ~/.ssh/myserver
```

Check that `ssh myserver` works on its own first. The commands check the server
with `ssh -o BatchMode=yes`, which cannot type a password or a key passphrase,
so use a key that is unlocked or held by `ssh-agent`.

## Files outside the repository

Logs, caches and backups live in `~/.local/share/ao3-calibre-backfill/`, so
nothing personal ends up in the repository:

| Path | Contents |
| --- | --- |
| `logs/` | Timestamped logs for pipeline runs. |
| `library.sqlite3` | [Offline library snapshot](LIBRARY.md) created by `library.py index`, with optional queue IDs. |
| `download-failures.jsonl` | Works that failed or are unavailable. Permanent entries (deleted, unrevealed) are skipped by later runs. |
| `scan.json` | The backfill's map of library EPUBs to AO3 works. |
| `ao3-cache.jsonl` | Fetched AO3 statistics. Append-only; the latest record per work wins. |
| `ao3-cache.jsonl.failures.jsonl` | Works the backfill could not fetch. |
| `ao3-cache.jsonl.fetch.lock` | Held by whichever AO3 run is active. |
| `metadata.db.<timestamp>.backup` | Verified `metadata.db` backups, each with a checksum manifest. Never overwritten. |
| `write-result-*.json` | Per-book results of each Calibre write and EPUB bake. |
| `repair-plan-*.json`, `repair-result-*.json` | What `repair-epubs` found, and what it rewrote. |
| `epub-originals/` | The EPUBs as they were before `enrich-epubs`, when passed as `--epub-backup-dir`. |
| `epub-originals-repair/` | The EPUBs as they were before `repair-epubs`, when passed as `--epub-backup-dir`. |

That path is Linux/XDG-shaped and has no macOS or Windows fallback. The offline
library uses this fixed location so the CLI and MCP server read the same snapshot.

`links/` (with `fandoms.json`, [what harvests remember](HARVESTING.md#keeping-fandoms-at-a-total))
and `downloaded/` live in the repository and are both gitignored, along
with `.env`, `searches.toml` ([docs/HARVESTING.md](HARVESTING.md)) and `*.log`. So is `personal.ini`, which is no longer read, so that
an old one holding a password can never be committed by accident.

## Questions, and running unattended

The pipeline asks before making changes. The optional `library.py index` command
refreshes its own local snapshot immediately. Two rules hold everywhere:

1. **A question is asked only before work starts**, never once per book.
2. **Nobody is ever asked a question they cannot see.** What happens off a
   terminal — under `nohup`, cron or a pipe — depends on the command:

| Command | Off a terminal |
| --- | --- |
| `harvest_links.py` | Starts: a harvest only adds lines to `links/`. `--yes` does the same at a terminal. |
| `download_fics.py` | Takes each question's default, logs it, and starts, so a run meant to last days never blocks. `--yes` does the same at a terminal. The defaults never download a finished work you already own. |
| `daily_batch.py` | Harvests and downloads up to the daily limit, then stops before sending. |
| `send_to_server.py`, `backup_server.py` | Refuse to start and say why. They take no flags, so their questions are the only way to say yes, and a yes to changing the server is never assumed. |
| `start_here.py` | Lists what the project does and exits. |
| `library.py` | `index` builds the local snapshot. Queries print JSON. `serve` waits for an MCP client on standard input and output. |
| The retired backfill | Keeps its `--approve-…` flags, which stay authoritative; `--yes` answers its questions in advance, and `--dry-run` needs nothing. |

---

Built with [Claude Code](https://claude.com/claude-code). The code, tests and
documentation in this repository were written by Claude under human direction
and review.
