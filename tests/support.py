"""Shared fakes and fixtures: a stand-in AO3 and server, sample EPUBs, and scan reports."""

from collections.abc import Callable, Sequence
import io
import logging
from pathlib import Path
import re
import shlex
import zipfile

from ao3archiver import ao3_client, backfill, server
from ao3archiver.credentials import AO3Credentials
from ao3archiver.run_log import ROOT_LOGGER_NAME


# The transformation that produced the library's unreadable files: valid XML,
# and every OPF element prefixed. Applied here so the fixtures have the same
# shape as the real ones.
PREFIXED_ELEMENTS = re.compile(
    r"<(/?)(package|metadata|manifest|item|spine|itemref|guide|reference|meta)\b"
)


def prefix_opf_elements(package: str) -> str:
    """Rewrite an OPF the way the old serialiser did, with an ``opf:`` prefix on every element."""

    return PREFIXED_ELEMENTS.sub(r"<\1opf:\2", package).replace(
        'xmlns="http://www.idpf.org/2007/opf"', 'xmlns:opf="http://www.idpf.org/2007/opf"'
    )


def front_page(rating: str | None = None, work_id: str = "111") -> str:
    """An AO3 export preface, which states the rating in a labelled row."""

    rating_row = f"<dt>Rating:</dt><dd>{rating}</dd>" if rating else ""
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body><div id="preface">'
        f'<dl class="tags">{rating_row}<dt>Archive Warning:</dt>'
        "<dd>No Archive Warnings Apply</dd></dl>"
        f'<p><a href="https://archiveofourown.org/works/{work_id}">Work</a></p>'
        "</div></body></html>"
    )


AO3_PAGE = """
<html><title>Archive of Our Own</title>
<h2 class="title heading">Example Work</h2>
<h3 class="byline heading"><a rel="author">Example Author</a></h3>
<dl class="stats">
  <dd class="category tags"><a>F/F</a><a>M/M</a></dd>
  <dd class="words">1,315</dd>
  <dd class="chapters">1/1</dd>
  <dd class="comments">0</dd>
  <dd class="kudos">68</dd>
  <dd class="bookmarks"><a>6</a></dd>
  <dd class="hits">1,040</dd>
</dl></html>
"""


def create_epub(
    path: Path,
    preface: str,
    chapter: str = "<html><body>chapter</body></html>",
    *,
    subjects: Sequence[str] = (),
    rating_page: str | None = None,
    prefixed: bool = False,
) -> None:
    container = b"""<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    tags = "".join(f"<dc:subject>{subject}</dc:subject>" for subject in subjects)
    package = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>Example</dc:title>
    <dc:creator opf:role="aut" opf:file-as="Author">Author</dc:creator>{tags}
  </metadata>
  <manifest>
    <item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>
    <item id="preface" href="preface.xhtml" media-type="application/xhtml+xml"/>
    <item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="cover"/><itemref idref="preface"/><itemref idref="chapter"/></spine>
</package>"""
    if prefixed:
        package = prefix_opf_elements(package)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("content.opf", package.encode("utf-8"))
        archive.writestr("cover.xhtml", "<html><body>cover</body></html>")
        archive.writestr("preface.xhtml", preface)
        archive.writestr("chapter.xhtml", chapter)
        if rating_page is not None:
            archive.writestr("Example_split_000.xhtml", rating_page)


class FakeResponse:
    def __init__(
        self,
        status_code: int,
        text: str,
        headers: dict[str, str] | None = None,
        url: str | None = None,
        json_value: object | None = None,
        history: list["FakeResponse"] | None = None,
    ) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.url = url
        self.json_value = json_value
        self.history = history or []

    def json(self) -> object:
        if isinstance(self.json_value, Exception):
            raise self.json_value
        return self.json_value


class FakeCookie:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeSession:
    def __init__(
        self,
        responses: list[FakeResponse],
        post_responses: list[FakeResponse] | None = None,
    ) -> None:
        self.headers: dict[str, str] = {}
        self.responses = responses
        self.post_responses = post_responses or []
        self.urls: list[str] = []
        self.post_urls: list[str] = []
        self.post_data: list[dict[str, str]] = []
        self.cookies: list[FakeCookie] = []

    def get(
        self,
        url: str,
        timeout: float,
        allow_redirects: bool = True,
    ) -> FakeResponse:
        self.urls.append(url)
        return self.responses.pop(0)

    def post(
        self,
        url: str,
        data: dict[str, str],
        timeout: float,
        allow_redirects: bool = True,
    ) -> FakeResponse:
        self.post_urls.append(url)
        self.post_data.append(data)
        response = self.post_responses.pop(0)
        if response.status_code == 200 and "logout" in response.text.casefold():
            self.cookies.append(FakeCookie("user_session"))
        return response


def sample_report() -> backfill.ScanReport:
    return backfill.ScanReport(
        library="/library",
        library_uuid="library-uuid",
        generated_at="2026-01-01T00:00:00+00:00",
        book_count=1,
        epub_count=1,
        existing_ao3_identifier_count=0,
        mappings=(
            backfill.EpubMapping(
                book_id=7,
                epub_path="Author/Example (7)/Example.epub",
                work_id="64805",
                work_url="https://archiveofourown.org/works/64805",
                preface_entry="preface.xhtml",
            ),
        ),
        missing_work_ids=(),
        malformed_epubs=(),
        unmatched_books=(),
    )


CREDENTIALS = AO3Credentials("reader", "hunter22", "test")


TOKEN_URL = "https://archiveofourown.org/token_dispenser.json"


def work_page(
    work_id: str,
    *,
    epub_href: str | None = None,
    kudos: str = "68",
    rating: str | None = None,
    chapters: str = "3/3",
) -> str:
    href = epub_href or f"/downloads/{work_id}/Example.epub?updated_at=1700000000&amp;view=full"
    rating_row = (
        f'<dd class="rating tags"><ul class="commas"><li><a class="tag">{rating}</a></li></ul></dd>'
        if rating
        else ""
    )
    return f"""<html><head><title>Example - Author | Archive of Our Own</title></head>
<body class="logged-in"><div id="main" class="works-show region">
<ul class="work navigation actions"><li class="download"><a href="#">Download</a><ul>
<li><a href="/downloads/{work_id}/Example.azw3?updated_at=1700000000">AZW3</a></li>
<li><a href="{href}">EPUB</a></li></ul></li></ul>
<div id="workskin"><div class="preface group"><h2 class="title heading">Example</h2></div></div>
<dl class="stats">
<dt class="published">Published:</dt><dd class="published">2018-06-01</dd>
<dt class="status">Completed:</dt><dd class="status">2018-09-14</dd>
<dt class="words">Words:</dt><dd class="words">1,315</dd>
<dt class="chapters">Chapters:</dt><dd class="chapters">{chapters}</dd>
<dt class="comments">Comments:</dt><dd class="comments">4</dd>
<dt class="kudos">Kudos:</dt><dd class="kudos">{kudos}</dd>
<dt class="bookmarks">Bookmarks:</dt><dd class="bookmarks"><a>6</a></dd>
<dt class="hits">Hits:</dt><dd class="hits">1,040</dd>
</dl><dd class="category tags"><ul><li><a>F/F</a></li></ul></dd>{rating_row}
</div></body></html>"""


MYSTERY_PAGE = """<html><head><title>Mystery Work | Archive of Our Own</title></head>
<body class="logged-in"><div id="main" class="works-show region">
<p class="notice">This work is part of an ongoing challenge and will be revealed soon!
You can find details here: <a href="/collections/Secret_Fest">Secret Fest</a></p>
</div></body></html>"""


def epub_bytes(
    body: str = "the quick brown fox jumped over the lazy dog. " * 60,
    *,
    rating_page: str | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as epub:
        epub.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        epub.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        epub.writestr(
            "content.opf",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Example</dc:title>'
            "<dc:creator>Author</dc:creator><dc:description>Summary.</dc:description></metadata>"
            '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        epub.writestr("c1.xhtml", f"<html xmlns='http://www.w3.org/1999/xhtml'><body><p>{body}</p></body></html>")
        if rating_page is not None:
            epub.writestr("Example_split_000.xhtml", rating_page)
    return buffer.getvalue()


class Reply:
    def __init__(self, status: int = 200, text: str = "", *, content: bytes | None = None,
                 headers: dict[str, str] | None = None, url: str | None = None,
                 json_value: object | None = None) -> None:
        self.status_code = status
        self.text = text
        self.content = content if content is not None else text.encode("utf-8")
        self.headers = headers or {}
        self.url = url
        self.history: list[Reply] = []
        self._json = json_value

    def json(self) -> object:
        return self._json


def html(status: int = 200, text: str = "", **kwargs) -> Reply:
    return Reply(status, text, headers={"Content-Type": "text/html; charset=utf-8", **kwargs.pop("headers", {})}, **kwargs)


def epub_reply(body: str | None = None, *, rating_page: str | None = None) -> Reply:
    content = epub_bytes(body, rating_page=rating_page) if body else epub_bytes(rating_page=rating_page)
    return Reply(200, "", content=content, headers={"Content-Type": "application/epub+zip"})


def redirect(location: str, **headers: str) -> Reply:
    return Reply(302, "", headers={"Location": location, **headers})


class FakeJar(list):
    pass


class RoutedSession:
    """A fake AO3: each URL answers from its own queue, and every request is recorded."""

    def __init__(self, routes: dict[str, list[Reply]] | None = None, posts: list[Reply] | None = None) -> None:
        self.routes = {url: list(replies) for url, replies in (routes or {}).items()}
        self.posts = list(posts or [])
        self.requests: list[str] = []
        self.headers: dict[str, str] = {}
        self.cookies = FakeJar()
        self.closed = False

    def add(self, url: str, *replies: Reply) -> None:
        self.routes.setdefault(url, []).extend(replies)

    def get(self, url: str, timeout: float | None = None, allow_redirects: bool = True) -> Reply:
        self.requests.append(f"GET {url}")
        queue = self.routes.get(url)
        if not queue:
            raise AssertionError(f"unexpected GET {url}")
        reply = queue.pop(0)
        if reply.url is None:
            reply.url = url
        return reply

    def post(self, url: str, data: object = None, timeout: float | None = None, allow_redirects: bool = True) -> Reply:
        self.requests.append(f"POST {url}")
        if not self.posts:
            raise AssertionError(f"unexpected POST {url}")
        return self.posts.pop(0)

    def close(self) -> None:
        self.closed = True


def sign_in_replies(session: RoutedSession) -> None:
    session.add(TOKEN_URL, Reply(200, "", json_value={"token": "rotating"}))
    session.posts.append(html(200, '<body class="logged-in"><a href="/users/logout">Log out</a></body>',
                              url="https://archiveofourown.org/users/reader"))


def serve_work(session: RoutedSession, work_id: str, page: str | None = None) -> None:
    session.add(f"https://archiveofourown.org/works/{work_id}", redirect(f"/works/{work_id}/chapters/9"))
    session.add(f"https://archiveofourown.org/works/{work_id}/chapters/9", html(200, page or work_page(work_id)))


def make_client(session: RoutedSession, credentials: AO3Credentials | None = CREDENTIALS):
    clock = [1000.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(round(seconds, 3))
        clock[0] += seconds

    client = ao3_client.AO3DownloadClient(
        credentials, delay_seconds=10.0, sleep_fn=sleep, session=session, monotonic_fn=lambda: clock[0]
    )
    return client, sleeps


class Answers:
    """Stands in for a person at a terminal, one typed line at a time."""

    def __init__(self, *lines: str):
        self.lines = list(lines)
        self.questions: list[str] = []

    def __call__(self, question: str) -> str:
        self.questions.append(question)
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


RSYNC_STATS = """\
Number of files: 3 (reg: 1, dir: 2)
Number of regular files transferred: 1
Total file size: 6 bytes

sent 47 bytes  received 147 bytes  388.00 bytes/sec
total size is 6  speedup is 0.03
"""


class FakeServer:
    """Stands in for ssh and rsync: answers the folder check and records every command."""

    def __init__(self, *, folders: Sequence[str] = (), ssh_exit: int | None = None,
                 rsync_exit: int = 0, rsync_output: str = RSYNC_STATS) -> None:
        self.folders = set(folders)
        self.ssh_exit = ssh_exit
        self.rsync_exit = rsync_exit
        self.rsync_output = rsync_output
        self.calls: list[list[str]] = []

    @property
    def rsync_calls(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "rsync"]

    def __call__(self, args: Sequence[str], *, echo: Callable[[str], None] | None = None) -> server.RunResult:
        self.calls.append(list(args))
        if args[0] == "ssh":
            if self.ssh_exit is not None:
                return server.RunResult(self.ssh_exit, "ssh: connect to host myserver port 22: No route to host\n")
            folder = shlex.split(args[-1])[-1]
            return server.RunResult(0 if folder in self.folders else 1, "")
        for line in self.rsync_output.splitlines(keepends=True):
            if echo is not None:
                echo(line)
        return server.RunResult(self.rsync_exit, self.rsync_output)


FAKE_SSH = """\
#!/bin/sh
# Stands in for ssh on this machine: skip ssh's options, drop the host, and
# hand the rest to a shell, the way the server's sshd would.
while [ "$1" = "-o" ]; do shift 2; done
shift
exec sh -c "$*"
"""


def local_ssh(directory: Path) -> Path:
    """A fake ssh that runs the "server's" commands here, for real rsync to talk to.

    Point ``RSYNC_RSH`` at it too, so ``myserver:/some/path`` is this machine.
    """

    script = directory / "fake-ssh"
    script.write_text(FAKE_SSH, encoding="utf-8")
    script.chmod(0o755)
    return script


def local_runner(fake_ssh: Path) -> server.Runner:
    """The real runner, with ssh swapped for :func:`local_ssh`."""

    def run(args: Sequence[str], *, echo: Callable[[str], None] | None = None) -> server.RunResult:
        if args[0] == "ssh":
            args = [str(fake_ssh), *args[1:]]
        return server.default_runner(args, echo=echo)

    return run


def close_run_logs() -> None:
    """Detach the handlers a command's ``configure_logging`` left behind, closing its log file."""

    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def work_blurb(
    work_id: str, chapters: str = "1/1", *, summary_link: str | None = None, updated: str = "09 Jun 2025",
) -> str:
    """One work as an AO3 listing shows it, nested tag lists and all."""

    if "/" in chapters and not chapters.startswith("1/"):
        written, planned = chapters.split("/")
        chapters_html = f'<a href="/works/{work_id}/chapters/9">{written}</a>/{planned}'
    else:
        chapters_html = chapters
    summary = f'<p>Sequel to <a href="{summary_link}">another work</a>.</p>' if summary_link else "<p>Summary.</p>"
    return f"""
  <li id="work_{work_id}" class="work blurb group work-{work_id} user-1" role="article">
  <div class="header module">
    <h4 class="heading"><a href="/works/{work_id}">Work {work_id}</a> by
      <a rel="author" href="/users/someone/pseuds/someone">someone</a></h4>
    <h5 class="fandoms heading"><span class="landmark">Fandoms:</span>
      <a class="tag" href="/tags/Example/works">Example</a></h5>
    <ul class="required-tags">
<li><a class="help symbol question modal" href="/help/symbols_key"><span class="rating-general-audience rating" title="General Audiences"><span class="text">General Audiences</span></span></a></li>
<li><a class="help symbol question modal" href="/help/symbols_key"><span class="complete-no iswip" title="Work in Progress"><span class="text">Work in Progress</span></span></a></li>
</ul>
    <p class="datetime">{updated}</p>
  </div>
  <ul class="tags commas">
    <li class='warnings'><strong><a class="tag" href="/tags/No%20Archive%20Warnings%20Apply/works">No Archive Warnings Apply</a></strong></li><li class='freeforms'><a class="tag" href="/tags/Fluff/works">Fluff</a></li>
  </ul>
  <blockquote class="userstuff summary">{summary}</blockquote>
  <dl class="stats">
    <dt class="language">Language:</dt><dd class="language" lang="en">English</dd>
    <dt class="words">Words:</dt><dd class="words">4,712</dd>
    <dt class="chapters">Chapters:</dt><dd class="chapters">{chapters_html}</dd>
    <dt class="kudos">Kudos:</dt><dd class="kudos"><a href="/works/{work_id}#kudos">24</a></dd>
    <dt class="hits">Hits:</dt><dd class="hits">94</dd>
  </dl>
  </li>"""


SERIES_BLURB = """
  <li id="series_15213" class="series blurb group series-15213 user-2" role="article">
  <div class="header module"><h4 class="heading"><a href="/series/15213">A Series</a></h4></div>
  <ul class="series"><li><a href="/works/777">Part 1</a></li></ul>
  </li>"""


def listing_page(*blurbs: str, page: int = 1, next_href: str | None = None, logged_in: bool = True) -> str:
    """An AO3 listing page: its blurbs between two copies of the pagination, as AO3 renders it."""

    next_item = (
        f'<li class="next" title="next"><a rel="next" href="{next_href}">Next &#8594;</a></li>'
        if next_href
        else '<li class="next" title="next"><span class="disabled">Next &#8594;</span></li>'
    )
    pagination = (
        '<ol class="pagination actions" role="navigation" title="pagination">'
        '<li class="previous" title="previous"><span class="disabled">&#8592; Previous</span></li>'
        f'<li><span class="current">{page}</span></li>{next_item}</ol>'
    )
    return f"""<html><head><title>Works in Example | Archive of Our Own</title></head>
<body class="{'logged-in' if logged_in else 'logged-out'}"><div id="main" class="works-index dashboard region">
<h2 class="heading">1 - 20 of 12,345 Works in <a class="tag" href="/tags/Example/works">Example</a></h2>
<h4 class="landmark heading">Pages Navigation</h4>{pagination}
<ol class="work index group">{''.join(blurbs)}</ol>
<h4 class="landmark heading">Pages Navigation</h4>{pagination}
</div></body></html>"""
