# Search a local library with an agent

Give an assistant access to a snapshot of your enriched EPUBs. The catalog
commands and MCP tools make **zero AO3 or BookOrbit requests**. They need no
credentials, never open a browser and leave the books and link files alone.

## Choose what to share

From the repo root, pick one local folder. A local backup of the BookOrbit
library gives broader coverage if you clear `downloaded/` after each send.

```sh
python3 library.py index downloaded/
python3 library.py audit
python3 library.py terms --contains fluff
python3 library.py search --status complete --tag Fluff --max-words 25000 --sort gems --max-kudos 500
python3 library.py work 12345
```

Use a real ID from the search for the last command. Each command prints one
JSON object. A command error returns a nonzero exit code and an `error` field.

Indexing looks inside subfolders, skipping hidden entries and symlinks. It
checks the EPUB container and embedded AO3 metadata. It does not verify chapter
bodies or fetch missing information. The index report gives up to 20 relative
filenames for rejected files. Only the person running the index sees those paths.

Each successful index **replaces** the previous snapshot. An empty folder,
a folder with no usable EPUBs or an interrupted build leaves the previous one
in place. Run the same index command again after changing the library. Check
`indexed_at` before relying on a result. A missing ID only means it wasn't
identified in this snapshot.

## Ask better questions

| JSON command | MCP tool | Result |
| --- | --- | --- |
| `audit` | `audit_library` | Coverage, rejected file count, duplicate IDs, missing ratings and unknown chapter counts |
| `terms` | `list_terms` | Most frequent tags or authors. Try `--kind author` or `--contains` with part of a name |
| `search` | `search_library` | Ranked matches and total count. Duplicate IDs are excluded |
| `work ID` | `get_work` | Number of copies and, for a single match, metadata including tags |
| `queue` | `preview_queue` | Optional saved queue comparison |

- Repeat `--tag` to require all listed tags and `--exclude-tag` to reject
  any of those tags. Tags and `--author` match whole names regardless of case.
  Tags come from EPUB subjects. A missing tag cannot guarantee the absence of content.
- `--status` accepts `complete`, `wip`, `unknown` or `any`. Completion requires
  matching positive chapter counts. `--min-words` and `--max-words` use AO3's
  word count where present and the local count otherwise.
- Sort by `kudos` (default), `shortest` or `gems`. The last uses the saved
  stats and ranks by `kudos / (hits + 100)` with at least 100 hits. The extra
  100 reduces the influence of small samples. This measures engagement. Use
  `--max-kudos` to focus on less popular titles.
- Terms, search and queue return 10 results by default. Use `--limit` (1–50)
  and `--offset` to page through them.

To include an existing queue, opt in at index time.

```sh
python3 library.py index downloaded/ --links links/
python3 library.py queue --limit 5
```

This reads the selected link files and the default local download failure log.
It counts duplicates, invalid lines, indexed IDs (including unfinished works)
and works marked unavailable. Remaining IDs appear in queue order. BookOrbit
may already hold them. The preview never queues or downloads anything.
Indexing again without `--links` drops the queue from the snapshot.

## Optional MCP setup

Install the [Python MCP SDK](https://py.sdk.modelcontextprotocol.io/) in a
virtual environment. Skip this step for the JSON commands.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-mcp.txt
```

Configure your MCP client to launch a local **stdio** server under the same
user who built the snapshot. Replace the paths with absolute paths on your PC.

```json
{
  "mcpServers": {
    "ao3-library": {
      "command": "/path/to/ao3-to-bookorbit/.venv/bin/python",
      "args": ["/path/to/ao3-to-bookorbit/library.py", "serve"]
    }
  }
}
```

Try asking the assistant to use only the local library tools.

> Find five completed works under 25,000 words tagged Fluff. Favor hidden
> gems, choose different authors and explain each choice using the saved
> statistics. If there are fewer than five, show what you found.

The server opens `~/.local/share/ao3-calibre-backfill/library.sqlite3` read-only.
It exposes no file selection, indexing, downloading, sending or shell tools.
It returns metadata and IDs, without chapter text or canonical work URLs.
Titles, tags and reading interests can still be private. A cloud assistant may
send results to its provider. Use a trusted client and leave separate browser,
network and shell tools disabled for an offline session.
