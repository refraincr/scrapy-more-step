"""Run the Sunshine extension in a dedicated Chrome window."""

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from shutil import copytree
from tempfile import TemporaryDirectory
from threading import Lock, Thread

from .sources import SiteError
from .sunshine_uia import APP_DIRECTORY, browser_executable


EXTENSION_DIRECTORY = Path(__file__).with_name("sunshine_extension")
MAX_SNAPSHOT_BYTES = 512 * 1024


@dataclass(frozen=True)
class Row:
    title: str
    published: str
    category: str
    link: str


@dataclass(frozen=True)
class Listing:
    page: int
    rows: tuple[Row, ...]
    total: int | None
    last: bool
    descending: bool


def _decode_snapshot(data: object) -> Listing | str:
    if not isinstance(data, dict):
        raise ValueError("Invalid snapshot")
    if isinstance(waiting := data.get("waiting"), str):
        return waiting
    page, total = data.get("page"), data.get("total")
    last, descending, rows = data.get("last"), data.get("descending"), data.get("rows")
    if (type(page) is not int or page < 1 or (total is not None and (type(total) is not int or total < 0))
        or type(last) is not bool or type(descending) is not bool or not isinstance(rows, list)):
        raise ValueError("Invalid listing")
    fields = ("title", "published", "category", "link")
    listing_rows = []
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(field), str) for field in fields):
            raise ValueError("Invalid notice")
        listing_rows.append(Row(row["title"], row["published"], row["category"], row["link"]))
    return Listing(page, tuple(listing_rows), total, last, descending)


class _Bridge:
    def __init__(self) -> None:
        self.token = token_urlsafe(32)
        self._lock = Lock()
        self.latest: Listing | str = "浏览器尚未显示公告列表"
        self.target: int | None = None

    def receive(self, snapshot: Listing | str) -> int | None:
        with self._lock:
            self.latest = snapshot
            return self.target

    def read(self) -> Listing | str:
        with self._lock:
            return self.latest

    def advance(self, page: int) -> None:
        with self._lock:
            self.target = page


def _requests(bridge: _Bridge) -> type[BaseHTTPRequestHandler]:
    authorization = f"Bearer {bridge.token}".encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/snapshot" or not compare_digest(
                self.headers.get("Authorization", "").encode("latin-1"), authorization,
            ):
                self.send_error(403)
                return
            self.connection.settimeout(3)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_SNAPSHOT_BYTES:
                    raise ValueError("Invalid snapshot size")
                snapshot = _decode_snapshot(json.loads(self.rfile.read(size)))
            except (UnicodeError, ValueError, TimeoutError):
                self.send_error(400)
                return
            body = json.dumps({"page": bridge.receive(snapshot)}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return Handler


class Browser:
    def __init__(self, bridge: _Bridge, process: subprocess.Popen[bytes]) -> None:
        self._bridge = bridge
        self._process = process

    def read(self) -> Listing | str:
        if self._process.poll() is not None:
            raise SiteError("公告列表尚未读完，采集窗口已关闭。")
        return self._bridge.read()

    def advance(self, page: int) -> None:
        self._bridge.advance(page)


@contextmanager
def open_search(url: str) -> Iterator[Browser]:
    chrome = browser_executable().resolve()
    if not chrome.is_file():
        raise SiteError(f"找不到 Chrome for Testing（{chrome}）。请将完整浏览器目录放在程序目录的 browser 下。")
    assets = APP_DIRECTORY / EXTENSION_DIRECTORY.name if getattr(sys, "frozen", False) else EXTENSION_DIRECTORY
    if not (assets / "manifest.json").is_file():
        raise SiteError("缺少景德镇阳光采购平台的 Chrome 扩展，请核对程序目录。")

    bridge = _Bridge()
    try:
        with TemporaryDirectory(prefix="procurement-sunshine-", ignore_cleanup_errors=True) as directory:
            work = Path(directory)
            extension = work / "extension"
            copytree(assets, extension)
            with ThreadingHTTPServer(("127.0.0.1", 0), _requests(bridge)) as server:
                config = {"endpoint": f"http://127.0.0.1:{server.server_port}/snapshot", "token": bridge.token}
                (extension / "session.js").write_text(f"const session = {json.dumps(config)};\n", encoding="utf-8")
                worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
                worker.start()
                try:
                    process = subprocess.Popen(
                        [str(chrome), f"--user-data-dir={work / 'profile'}", "--no-first-run",
                         "--no-default-browser-check", f"--load-extension={extension}", "--new-window", url],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    try:
                        yield Browser(bridge, process)
                    finally:
                        if process.poll() is None:
                            process.terminate()
                        process.wait(timeout=5)
                finally:
                    server.shutdown()
                    worker.join()
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SiteError(f"景德镇阳光采购平台的浏览器或本地读取连接失败（{error}）") from error
