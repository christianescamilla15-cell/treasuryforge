"""A headless Chrome that sees the demo as a visitor does, under the headers it is published with.

Chrome takes orders through file descriptors 3 and 4 (`--remote-debugging-pipe`), one JSON per message, so there is
nothing to install. It cannot resolve any name: like the rest of the suite, it never leaves the machine.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHROME = shutil.which("google-chrome") or shutil.which("chromium")
DEADLINE_S = 60


class _Published(SimpleHTTPRequestHandler):
    """Serves the folder with the headers in its `vercel.json`: the page has to work under its own CSP."""

    def end_headers(self) -> None:
        rules = json.loads((Path(self.directory) / "vercel.json").read_text(encoding="utf-8"))["headers"]
        for header in next(rule["headers"] for rule in rules if rule["source"] == "/(.*)"):
            self.send_header(header["key"], header["value"])
        super().end_headers()

    def log_message(self, *_) -> None:
        """What the page asks for is noise in the test output."""


@contextmanager
def _serve(folder: Path) -> Iterator[str]:
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(_Published, directory=str(folder))) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/"
        server.shutdown()


@contextmanager
def _chrome(profile: Path) -> Iterator[tuple[Callable[..., dict], list[dict]]]:
    """Yields `ask(method, **params)` and the list of everything Chrome has said."""
    chrome = subprocess.Popen(
        ["sh", "-c", 'exec "$@" 3<&0 4>&1 >/dev/null 2>&1', "sh", CHROME, "--headless=new",
         "--remote-debugging-pipe", f"--user-data-dir={profile}", "--no-first-run",
         "--force-prefers-reduced-motion", "--disable-background-networking",
         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    deadline = threading.Timer(DEADLINE_S, chrome.kill)      # if it hangs, its output ends and the test fails
    deadline.start()
    said: list[dict] = []
    session: dict[str, str] = {}

    def messages() -> Iterator[dict]:
        rest = b""
        while chunk := chrome.stdout.read1():
            *complete, rest = (rest + chunk).split(b"\0")
            yield from map(json.loads, complete)
        raise AssertionError(f"Chrome closed, or took more than {DEADLINE_S} s")

    pending = messages()

    def ask(method: str, until: str | None = None, **params) -> dict:
        number = len(said) + 1
        order = {"id": number, "method": method, "params": params, **session}
        chrome.stdin.write(json.dumps(order).encode() + b"\0")
        chrome.stdin.flush()
        answer, arrived = None, until is None
        while answer is None or not arrived:
            said.append(message := next(pending))
            answer = message if message.get("id") == number else answer
            arrived = arrived or message.get("method") == until
        return answer["result"]

    try:
        page = ask("Target.createTarget", url="about:blank")["targetId"]
        session["sessionId"] = ask("Target.attachToTarget", targetId=page, flatten=True)["sessionId"]
        yield ask, said
    finally:
        deadline.cancel()
        chrome.kill()
        chrome.communicate()


def visit(folder: Path, visits: list[tuple[str, str]], profile: Path) -> tuple[list, list[str]]:
    """In one tab, opens the page with each query and evaluates its script. The same query again is a reload.

    Returns what each script answered and the errors left in the console."""
    with _serve(folder) as root, _chrome(profile) as (ask, said):
        for domain in ("Page", "Runtime", "Log"):
            ask(f"{domain}.enable")
        answers, at = [], None
        for query, script in visits:
            if query == at:
                ask("Page.reload", until="Page.loadEventFired")
            else:
                ask("Page.navigate", until="Page.loadEventFired", url=root + query)
            at = query
            seen = ask("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True)
            assert "exceptionDetails" not in seen, seen["exceptionDetails"]
            answers.append(seen["result"]["value"])
        errors = [m["params"]["entry"]["text"] for m in said
                  if m.get("method") == "Log.entryAdded" and m["params"]["entry"]["level"] == "error"]
        errors += [m["params"]["exceptionDetails"]["exception"]["description"] for m in said
                   if m.get("method") == "Runtime.exceptionThrown"]
        return answers, errors
