"""HTTP: small documents, sizes, resumable downloads, SHA-256."""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import stat
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urljoin, urlsplit

from . import __version__, disk
from .errors import DownloadError, XwaError
from .ui import Reporter, clean, human_size

USER_AGENT = f"xwa-drydock/{__version__}"
CHUNK = 1024 * 1024
DOWNLOAD_TIMEOUT = 60.0
# Seconds before each new attempt. The count starts again when an attempt gets further.
RETRY_WAITS = (1.0, 2.0, 5.0, 10.0)

# OSError includes URLError, HTTPError, socket and ssl errors; ValueError is a bad URL or header.
_NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError)


class _TemporaryError(DownloadError):
    """A failure that another attempt may not have."""


@dataclass(frozen=True)
class Response:
    body: bytes
    etag: str
    modified: str
    url: str      # after redirects


def _check_scheme(url: str) -> None:
    if urlsplit(url).scheme.lower() not in ("http", "https"):
        raise DownloadError(f"Can't open {clean(url)}: only http and https addresses are allowed.")


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows redirects to http and https only, and keeps the method."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_scheme(newurl)
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is not None:
            request.method = req.get_method()   # Python before 3.13 turns HEAD into GET
        return request

    def http_error_302(self, req, fp, code, msg, headers):
        # The standard handler has its own scheme check, with a less helpful message.
        location = headers.get("Location")
        if location:
            _check_scheme(urljoin(req.full_url, location))
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _reason(error: Exception) -> str:
    """Why a request failed, in a few words."""
    if isinstance(error, urllib.error.HTTPError):
        return f"the server answered {error.code} {clean(error.reason)}".rstrip()
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, Exception):
        return _reason(error.reason)
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"the server's certificate isn't trusted ({clean(error.verify_message)})"
    if isinstance(error, TimeoutError):
        return "the server didn't answer in time"
    if isinstance(error, ConnectionRefusedError):
        return "the server refused the connection"
    if isinstance(error, socket.gaierror):
        return "the server's name wasn't found. Check the address and your internet connection"
    if isinstance(error, (ConnectionError, http.client.IncompleteRead)):
        return "the connection was lost"
    if isinstance(error, OSError) and error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "the server can't be reached. Check your internet connection"
    return clean(error) or type(error).__name__


def _is_temporary(error: Exception) -> bool:
    if isinstance(error, urllib.error.HTTPError):
        return error.code >= 500 or error.code in (408, 429)
    if isinstance(error, urllib.error.URLError):
        return isinstance(error.reason, Exception) and _is_temporary(error.reason)
    return not isinstance(
        error, (ssl.SSLCertVerificationError, http.client.InvalidURL, ValueError))


def _failure(url: str, error: Exception) -> DownloadError:
    kind = _TemporaryError if _is_temporary(error) else DownloadError
    return kind(f"Can't download {clean(url)}: {_reason(error)}.")


def _open(url: str, headers: dict[str, str], timeout: float, *,
          method: str = "GET", accept: tuple[int, ...] = ()):
    """Send a request. An error status in accept is returned like a normal response."""
    try:
        _check_scheme(url)
        # Mod lists can have spaces and other unquoted characters in their URLs.
        request = urllib.request.Request(
            quote(url, safe="%/:=&?~#+!$,;'@()*[]"), method=method,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **headers})
        return urllib.request.build_opener(_Redirects).open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        if error.code in accept:
            return error
        error.close()
        raise _failure(url, error) from error
    except _NETWORK_ERRORS as error:
        raise _failure(url, error) from error


def _content_length(response) -> int | None:
    text = (response.headers.get("Content-Length") or "").strip()
    return int(text) if re.fullmatch(r"[0-9]{1,18}", text) else None


def fetch(url: str, *, etag: str = "", modified: str = "", timeout: float = 30,
          limit: int = 16 * 1024 * 1024) -> Response | None:
    """Get a small document. None when it hasn't changed since etag or modified."""
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    with _open(url, headers, timeout, accept=(304,)) as response:
        if response.status == 304:
            return None
        length = _content_length(response)
        try:
            body = response.read(limit + 1)
        except _NETWORK_ERRORS as error:
            raise _failure(url, error) from error
        if len(body) > limit:
            raise DownloadError(
                f"Can't download {clean(url)}: it is larger than {human_size(limit)}.")
        if length is not None and len(body) < length:
            raise DownloadError(f"Can't download {clean(url)}: the connection was lost.")
        return Response(body, response.headers.get("ETag") or "",
                        response.headers.get("Last-Modified") or "", response.url)


def remote_size(url: str, timeout: float = 10) -> int | None:
    """The size of a file on a server, or None when that can't be found out."""
    try:
        with _open(url, {}, timeout, method="HEAD") as response:
            return _content_length(response)
    except DownloadError:
        return None


def sha256_file(path: Path, reporter: Reporter, label: str = "Checking") -> str:
    """The SHA-256 of a file, in lower case hex."""
    digest = hashlib.sha256()
    done = 0
    try:
        with open(path, "rb") as file:
            total = os.fstat(file.fileno()).st_size
            while block := file.read(CHUNK):
                digest.update(block)
                done += len(block)
                reporter.progress(label, done, total)
    except OSError as error:
        raise XwaError(f"Can't read {path}: {error.strerror}.") from error
    return digest.hexdigest()


def download(url: str, target: Path, *, sha256: str, reporter: Reporter) -> bool:
    """Download url to target, resuming an earlier attempt when possible.

    True when the file was verified against sha256, False when that is empty.
    """
    expected = sha256.strip().lower()
    if expected and not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise DownloadError(
            f"The SHA-256 given for {clean(target.name)} is not valid: {clean(sha256)}")
    part = target.with_name(target.name + ".part")
    info_path = target.with_name(target.name + ".part.json")
    try:
        if target.exists():
            return _check_existing(target, expected, reporter)
        target.parent.mkdir(parents=True, exist_ok=True)
        with _open_private(part) as file:
            transfer = _Transfer(url, target, file, info_path, reporter)
            try:
                transfer.run()
            except BaseException:   # Ctrl+C too: keep what there is, but no empty files
                if transfer.size == 0:
                    part.unlink()
                    info_path.unlink()
                raise
            file.flush()
            os.fsync(file.fileno())
        if expected:
            actual = sha256_file(part, reporter, f"Checking {clean(target.name)}")
            if actual != expected:
                part.unlink()
                info_path.unlink(missing_ok=True)
                raise _wrong_hash(url, expected, actual, transfer.resumed)
        os.replace(part, target)
        info_path.unlink(missing_ok=True)
        if expected:
            _tell_match(target, reporter)
    except OSError as error:   # network errors are DownloadError by now
        raise DownloadError(f"Can't save {target}: {error.strerror or error}.") from error
    return bool(expected)


def _tell_match(target: Path, reporter: Reporter) -> None:
    reporter.info(f"Checksum matches: {clean(target.name)} is the published file (SHA-256).")


def _check_existing(target: Path, expected: str, reporter: Reporter) -> bool:
    if not target.is_file():
        raise DownloadError(f"{target} exists, but is not a file. Move or delete it.")
    if not expected:
        return False
    actual = sha256_file(target, reporter, f"Checking {clean(target.name)}")
    if actual != expected:
        raise DownloadError(
            f"Checksum doesn't match: {target} is not the published file. It was there before, so it was not "
            f"deleted. Move or delete it, then run the command again.\n"
            f"  expected SHA-256 {expected}\n  found SHA-256    {actual}")
    _tell_match(target, reporter)
    return True


def _wrong_hash(url: str, expected: str, actual: str, resumed: bool) -> DownloadError:
    if resumed:
        advice = ("It was deleted automatically. It was put together from more than one attempt; "
                  "run the command again to start afresh.")
    else:
        advice = ("It was deleted automatically. The file on the server may have changed, or the "
                  "download was damaged; run the command again to start afresh.")
    return DownloadError(
        f"Checksum doesn't match: the file from {clean(url)} is not the published one. {advice}\n"
        f"  expected SHA-256 {expected}\n  found SHA-256    {actual}")


def _open_private(path: Path) -> BinaryIO:
    """Open a file of ours for reading and writing, never through a symlink."""
    try:
        descriptor = os.open(
            path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o666)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise DownloadError(f"{path} is a symbolic link. Delete it first.") from error
        raise
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise DownloadError(f"{path} is not a normal file. Delete it first.")
    return os.fdopen(descriptor, "r+b")


@dataclass(frozen=True)
class _PartInfo:
    """What .part.json says about the .part next to it."""

    url: str
    etag: str = ""
    modified: str = ""
    total: int | None = None

    @property
    def validator(self) -> str:
        """The value for If-Range, "" when there is none. A weak ETag doesn't qualify."""
        return self.etag if self.etag.startswith('"') else self.modified

    def same_file(self, headers) -> bool:
        """False when a 206 answer is evidently about another version of the file."""
        if self.etag.startswith('"'):
            return (headers.get("ETag") or self.etag) == self.etag
        return (headers.get("Last-Modified") or self.modified) == self.modified


def _read_info(path: Path) -> _PartInfo | None:
    try:
        with _open_private(path) as file:
            info = _PartInfo(**json.loads(file.read(CHUNK)))
    except (ValueError, TypeError):
        return None
    texts_ok = all(isinstance(text, str) for text in (info.url, info.etag, info.modified))
    return info if texts_ok and isinstance(info.total, (int, type(None))) else None


def _write_info(path: Path, info: _PartInfo) -> None:
    with _open_private(path) as file:
        file.truncate()
        file.write(json.dumps(asdict(info)).encode())


class _Transfer:
    """Fills an open .part file, over as many requests as it takes."""

    def __init__(self, url: str, target: Path, file: BinaryIO, info_path: Path,
                 reporter: Reporter):
        self.url = url
        self.target = target
        self.file = file
        self.info_path = info_path
        self.reporter = reporter
        self.label = f"Downloading {clean(target.name)}"
        self.size = file.seek(0, os.SEEK_END)
        self.info = _read_info(info_path) or _PartInfo("")
        self.resumed = False
        if not self._can_resume():
            self._start_over()

    def _can_resume(self) -> bool:
        info = self.info
        return (self.size > 0 and info.url == self.url and info.validator != ""
                and (info.total is None or self.size <= info.total))

    def _start_over(self, info: _PartInfo | None = None) -> None:
        # Empty the file first, so that the new details never describe old content.
        self.file.seek(0)
        self.file.truncate()
        self.size = 0
        self.resumed = False
        self.info = info or _PartInfo(self.url)
        _write_info(self.info_path, self.info)

    def run(self) -> None:
        """Return when the file is complete. Retries what may be temporary."""
        furthest = self.size
        failures = 0
        while not self._is_complete():
            try:
                if self._attempt():
                    break
            except _TemporaryError as error:
                # Compared with the furthest point, not the last: a server that can't
                # resume and always drops the connection must not keep us here forever.
                failures = 1 if self.size > furthest else failures + 1
                furthest = max(furthest, self.size)
                if failures > len(RETRY_WAITS):
                    raise
                wait = RETRY_WAITS[failures - 1]
                self.reporter.info(f"{error} Trying again in {wait:g} s.")
                time.sleep(wait)
                if not self._can_resume():
                    self._start_over()
        self.reporter.progress(self.label, self.size, self.size)

    def _is_complete(self) -> bool:
        return self.size > 0 and self.size == self.info.total

    def _attempt(self) -> bool:
        """One request. False when the next one must start from the beginning."""
        headers = {}
        if self.size:
            headers = {"Range": f"bytes={self.size}-", "If-Range": self.info.validator}
        accept = (416,) if self.size else ()
        with _open(self.url, headers, DOWNLOAD_TIMEOUT, accept=accept) as response:
            if response.status == 416:
                if response.headers.get("Content-Range", "").strip() == f"bytes */{self.size}":
                    return True
                self._start_over()
                return False
            self._refuse_web_page(response)
            if response.status == 206 and self.size:
                total = self._resumed_total(response)
                if total is None:
                    self._start_over()
                    return False
                self.resumed = True
                self.reporter.info(f"Resuming at {human_size(self.size)}.")
            elif response.status == 200:
                total = _content_length(response)
                self._start_over(_PartInfo(
                    self.url, response.headers.get("ETag") or "",
                    response.headers.get("Last-Modified") or "", total))
            else:
                raise DownloadError(f"Can't download {clean(self.url)}: "
                                    f"unexpected answer {response.status} from the server.")
            self._check_space(total)
            self._receive(response, total)
        return True

    def _refuse_web_page(self, response) -> None:
        if (self.target.suffix.lower() == ".zip"
                and response.headers.get_content_type() == "text/html"):
            raise DownloadError(
                f"{clean(self.url)} gave a web page instead of a zip file. The file may have "
                "moved, or must be downloaded in a browser.")

    def _resumed_total(self, response) -> int | None:
        """The full size, from a 206 answer. None when it doesn't continue our file."""
        match = re.fullmatch(r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18}|\*)",
                             response.headers.get("Content-Range", "").strip())
        if not match or not self.info.same_file(response.headers):
            return None
        first, end = int(match[1]), int(match[2]) + 1
        known = self.info.total
        total = (known or end) if match[3] == "*" else int(match[3])
        if first != self.size or not first < end <= total or known not in (None, total):
            return None
        return total

    def _check_space(self, total: int | None) -> None:
        if total is None:
            return
        needed = total - self.size
        available = disk.free_space(self.target.parent)
        if available < needed:
            raise DownloadError(
                f"Not enough free space in {self.target.parent} for {clean(self.target.name)}: "
                f"{human_size(needed)} needed, {human_size(available)} available.")

    def _receive(self, response, total: int | None) -> None:
        """Append the body to the file."""
        self.file.seek(self.size)
        while total is None or self.size < total:
            try:
                # read1 hands over what has arrived, so little is lost with the connection.
                block = response.read1(CHUNK if total is None else min(CHUNK, total - self.size))
            except _NETWORK_ERRORS as error:
                raise _failure(self.url, error) from error
            if not block:
                break
            self.file.write(block)
            self.size += len(block)
            self.reporter.progress(self.label, self.size, total)
        if total is not None and self.size < total:
            raise _TemporaryError(
                f"Can't download {clean(self.url)}: the connection was lost after "
                f"{human_size(self.size)} of {human_size(total)}.")
