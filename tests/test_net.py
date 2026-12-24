from __future__ import annotations

import hashlib
import json
import random
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from xwa_drydock import net
from xwa_drydock.errors import DownloadError, XwaError
from xwa_drydock.ui import Reporter

DATA = random.Random(1).randbytes(300_000)
SHA = hashlib.sha256(DATA).hexdigest()
ETAG = '"v1"'
DATE = "Wed, 01 Jan 2025 00:00:00 GMT"


class Site:
    """What the server does. Tests change the attributes."""

    def __init__(self):
        self.data = DATA
        self.headers = {"ETag": ETAG, "Last-Modified": DATE}
        self.requests = []          # (method, path, headers)
        self.statuses = []          # error statuses for the next requests
        self.drops = []             # for the next requests: bytes sent before the connection drops
        self.ranges = True
        self.send_length = True
        self.chunked = False
        self.content_range = None   # replaces the right value
        self.redirect = None        # Location for /redirect
        self.stall = threading.Event()

    @property
    def sent_ranges(self):
        return [headers.get("Range") for _, _, headers in self.requests]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        site = self.server.site
        site.requests.append((self.command, self.path, self.headers))
        if self.path == "/stall":
            site.stall.wait(5)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", site.redirect)
            self.end_headers()
            return
        if site.statuses:
            self.send_error(site.statuses.pop(0))
            return
        if self.headers.get("If-None-Match") == site.headers.get("ETag", ""):
            self.send_response(304)
            self.end_headers()
            return
        self.send_data(site)

    def send_data(self, site):
        body = site.data
        wanted = self.headers.get("Range")
        current = self.headers.get("If-Range") in (
            site.headers.get("ETag"), site.headers.get("Last-Modified"))
        if wanted and site.ranges and current:
            start = int(wanted.removeprefix("bytes=").rstrip("-"))
            if start >= len(body):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(body)}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", site.content_range
                             or f"bytes {start}-{len(body) - 1}/{len(body)}")
            body = body[start:]
        else:
            self.send_response(200)
        for name, value in site.headers.items():
            self.send_header(name, value)
        if site.chunked:
            self.send_header("Transfer-Encoding", "chunked")
        elif site.send_length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command == "HEAD":
            return
        drop = site.drops.pop(0) if site.drops else None
        if site.chunked:
            self.wfile.write(b"%x\r\n" % len(body) + body[:drop])
            if drop is None:
                self.wfile.write(b"\r\n0\r\n\r\n")
        else:
            self.wfile.write(body[:drop])


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(net, "RETRY_WAITS", (0.01, 0.01))


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.site = site = Site()
    site.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    yield site
    site.stall.set()
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def job(site, tmp_path):
    """A download of /mod.zip into a folder that doesn't exist yet."""
    target = tmp_path / "downloads" / "mod.zip"
    result = SimpleNamespace(
        url=site.url + "/mod.zip", target=target,
        part=target.with_name("mod.zip.part"), info=target.with_name("mod.zip.part.json"))

    def run(sha256=SHA, url=None):
        return net.download(url or result.url, target, sha256=sha256, reporter=Reporter(quiet=True))

    def leave_part(content, **changes):
        target.parent.mkdir()
        result.part.write_bytes(content)
        info = {"url": result.url, "etag": ETAG, "modified": DATE, "total": len(DATA)}
        result.info.write_text(json.dumps(info | changes))

    def assert_done():
        assert target.read_bytes() == DATA
        assert [path.name for path in target.parent.iterdir()] == ["mod.zip"]

    result.run, result.leave_part, result.assert_done = run, leave_part, assert_done
    return result


# fetch, remote_size, sha256_file

def test_fetch(site):
    site.data = b"{}"
    response = net.fetch(site.url + "/a list.json")
    assert response == net.Response(b"{}", ETAG, DATE, site.url + "/a%20list.json")
    assert site.requests[0][2]["User-Agent"].startswith("xwa-drydock/")


def test_fetch_unchanged(site):
    assert net.fetch(site.url, etag=ETAG, modified=DATE) is None
    assert site.requests[0][2]["If-Modified-Since"] == DATE


def test_fetch_limit(site):
    site.data = b"12345"
    assert net.fetch(site.url, limit=5).body == b"12345"
    with pytest.raises(DownloadError, match="larger than 4 B"):
        net.fetch(site.url, limit=4)


def test_fetch_cut_short(site):
    site.drops = [100]
    site.headers["Connection"] = "close"
    with pytest.raises(DownloadError, match="connection was lost"):
        net.fetch(site.url)


def test_fetch_errors(site):
    site.statuses = [404]
    with pytest.raises(DownloadError, match=r"127.0.0.1.*404 Not Found"):
        net.fetch(site.url)
    with pytest.raises(DownloadError, match="in time"):
        net.fetch(site.url + "/stall", timeout=0.1)


def test_fetch_refused():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        with pytest.raises(DownloadError, match="refused the connection"):
            net.fetch(f"http://127.0.0.1:{unused.getsockname()[1]}/")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/a", "", "a.json", "http://[", "http://", "http://a:b/"])
def test_bad_urls(url):
    with pytest.raises(DownloadError):
        net.fetch(url)
    assert net.remote_size(url) is None


@pytest.mark.parametrize("location", ["ftp://127.0.0.1/a", "file:///etc/passwd"])
def test_redirect_to_other_scheme(site, location):
    site.redirect = location
    with pytest.raises(DownloadError, match="only http and https"):
        net.fetch(site.url + "/redirect")


def test_remote_size(site):
    site.redirect = "/mod.zip"
    assert net.remote_size(site.url + "/redirect") == len(DATA)
    assert [method for method, _, _ in site.requests] == ["HEAD", "HEAD"]
    site.send_length = False
    assert net.remote_size(site.url) is None
    site.statuses = [500]
    assert net.remote_size(site.url) is None


def test_sha256_file(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(DATA)
    assert net.sha256_file(path, Reporter(quiet=True)) == SHA
    with pytest.raises(XwaError):
        net.sha256_file(tmp_path / "missing", Reporter(quiet=True))


# download

def test_download(site, job):
    assert job.run(SHA.upper()) is True
    job.assert_done()
    assert site.requests[0][2]["Accept-Encoding"] == "identity"


def test_download_through_redirect(site, job):
    site.redirect = "/mod.zip"
    assert job.run(url=site.url + "/redirect") is True
    job.assert_done()


def test_no_hash(site, job):
    assert job.run("") is False
    job.assert_done()


def test_malformed_hash(site, job):
    with pytest.raises(DownloadError, match="not valid"):
        job.run("abc")
    assert site.requests == []


def test_wrong_hash(site, job):
    with pytest.raises(DownloadError, match="Checksum doesn't match.*deleted automatically"):
        job.run("0" * 64)
    assert list(job.target.parent.iterdir()) == []


def test_dropped_connections_resume(site, job):
    site.headers["Connection"] = "close"
    site.drops = [1000, 70_000, 5, 5]     # more drops than attempts without progress
    assert job.run() is True
    job.assert_done()
    assert site.sent_ranges == [
        None, "bytes=1000-", "bytes=71000-", "bytes=71005-", "bytes=71010-"]
    assert site.requests[1][2]["If-Range"] == ETAG


def test_weak_etag_uses_date(site, job):
    site.headers |= {"Connection": "close", "ETag": 'W/"v1"'}
    site.drops = [1000]
    job.run()
    job.assert_done()
    assert site.requests[1][2]["If-Range"] == DATE


def test_no_validator_starts_over(site, job):
    site.headers = {"Connection": "close"}
    site.drops = [1000]
    job.run()
    job.assert_done()
    assert site.sent_ranges == [None, None]


@pytest.mark.parametrize("ranges", [True, False])
def test_gives_up_without_progress(site, job, ranges):
    site.headers["Connection"] = "close"
    site.ranges = ranges
    site.drops = [1000] + [0 if ranges else 1000] * 50
    with pytest.raises(DownloadError, match="connection was lost"):
        job.run()
    assert len(site.requests) == 1 + len(net.RETRY_WAITS)
    assert not job.target.exists()
    assert job.part.read_bytes() == DATA[:1000]


def test_second_run_resumes(site, job):
    job.leave_part(DATA[:5000])
    assert job.run() is True
    job.assert_done()
    assert site.sent_ranges == ["bytes=5000-"]


@pytest.mark.parametrize("change", [
    {"url": "http://example.org/other"}, {"etag": "", "modified": ""}, {"total": 10}, {"total": "x"},
    {"extra": 1}])
def test_part_that_does_not_fit(site, job, change):
    job.leave_part(b"x" * 5000, **change)
    job.run()
    job.assert_done()
    assert site.sent_ranges == [None]


def test_part_without_details(site, job):
    job.leave_part(b"x" * 5000)
    job.info.unlink()
    job.run()
    job.assert_done()


def test_changed_on_server(site, job):
    job.leave_part(b"x" * 5000, etag='"v0"', modified="", total=6000)
    job.run()
    job.assert_done()
    assert site.sent_ranges == ["bytes=5000-"]


@pytest.mark.parametrize("value", [
    "bytes 0-299999/300000", "bytes 5000-299999/400000", "bytes 5000-10/300000", "nonsense"])
def test_wrong_content_range(site, job, value):
    job.leave_part(DATA[:5000])
    site.content_range = value
    job.run()
    job.assert_done()
    assert site.sent_ranges == ["bytes=5000-", None]


def test_content_range_without_total(site, job):
    job.leave_part(DATA[:5000], total=None)
    site.content_range = "bytes 5000-299999/*"
    job.run()
    job.assert_done()
    assert site.sent_ranges == ["bytes=5000-"]


def test_complete_part(site, job):
    job.leave_part(DATA)
    job.run()
    job.assert_done()
    assert site.requests == []


def test_416_for_complete_part(site, job):
    job.leave_part(DATA, total=None)
    job.run()
    job.assert_done()
    assert site.sent_ranges == [f"bytes={len(DATA)}-"]


def test_416_for_too_long_part(site, job):
    job.leave_part(DATA + b"more", total=None)
    job.run()
    job.assert_done()
    assert site.sent_ranges == [f"bytes={len(DATA) + 4}-", None]


def test_resumed_file_with_wrong_hash(site, job):
    job.leave_part(b"x" * 5000)
    with pytest.raises(DownloadError, match="start afresh"):
        job.run()
    assert list(job.target.parent.iterdir()) == []
    job.run()
    job.assert_done()


def test_no_content_length(site, job):
    site.send_length = False
    site.headers["Connection"] = "close"
    assert job.run() is True
    job.assert_done()


def test_chunked_with_drop(site, job):
    site.chunked = True
    site.headers["Connection"] = "close"
    site.drops = [1000]
    assert job.run("") is False
    job.assert_done()
    assert site.sent_ranges == [None, "bytes=1000-"]


def test_empty_file(site, job):
    site.data = b""
    assert job.run(hashlib.sha256(b"").hexdigest()) is True
    assert job.target.read_bytes() == b""


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_temporary_status(site, job, status):
    site.statuses = [status, status]
    job.run()
    job.assert_done()


def test_permanent_status(site, job):
    site.statuses = [404]
    with pytest.raises(DownloadError, match="404"):
        job.run()
    assert len(site.requests) == 1
    assert list(job.target.parent.iterdir()) == []


def test_timeout(site, job, monkeypatch):
    monkeypatch.setattr(net, "DOWNLOAD_TIMEOUT", 0.05)
    with pytest.raises(DownloadError, match="in time"):
        job.run(url=site.url + "/stall")
    assert len(site.requests) == 1 + len(net.RETRY_WAITS)


def test_ctrl_c_keeps_part(site, job, monkeypatch):
    monkeypatch.setattr(net, "CHUNK", 4096)

    class Interrupting(Reporter):
        def progress(self, label, done, total):
            if done > 20_000:
                raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        net.download(job.url, job.target, sha256=SHA, reporter=Interrupting(quiet=True))
    assert not job.target.exists()
    size = job.part.stat().st_size
    assert size > 20_000 and job.part.read_bytes() == DATA[:size]
    job.run()
    job.assert_done()
    assert site.sent_ranges == [None, f"bytes={size}-"]


def test_existing_target(site, job):
    job.target.parent.mkdir()
    job.target.write_bytes(DATA)
    assert job.run() is True
    assert job.run("") is False
    with pytest.raises(DownloadError, match=r"doesn't match: .*mod\.zip.* not deleted\. Move or delete"):
        job.run("0" * 64)
    assert job.target.read_bytes() == DATA
    assert site.requests == []


@pytest.mark.parametrize("name", ["part", "info"])
def test_symlink_is_not_followed(site, job, tmp_path, name):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    job.target.parent.mkdir()
    getattr(job, name).symlink_to(victim)
    with pytest.raises(DownloadError, match="symbolic link"):
        job.run()
    assert victim.read_text() == "keep"


def test_free_space(site, job, monkeypatch):
    monkeypatch.setattr(net.disk, "free_space", lambda path: 294_999)
    with pytest.raises(DownloadError, match="293.0 KiB needed, 288.1 KiB available"):
        job.run()
    assert list(job.target.parent.iterdir()) == []
    job.part.write_bytes(DATA[:5001])
    job.info.write_text(json.dumps(
        {"url": job.url, "etag": ETAG, "modified": DATE, "total": len(DATA)}))
    job.run()        # only the rest has to fit
    job.assert_done()


def test_web_page(site, job):
    job.leave_part(DATA[:5000])
    site.headers["Content-Type"] = "text/html; charset=utf-8"
    with pytest.raises(DownloadError, match="web page"):
        job.run()
    assert not job.target.exists()
    assert job.part.read_bytes() == DATA[:5000]


def test_folder_cannot_be_made(site, job):
    job.target.parent.write_text("a file")
    with pytest.raises(DownloadError, match="Can't save"):
        job.run()
