"""Checks on the report page.

The static checks read the three files: they are packaged, load nothing from outside, work under
`Content-Security-Policy: default-src 'self'`, and never treat run text as HTML. The browser checks
run the page in headless Google Chrome against the real server, and compare it with the JSON.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.request import urlopen

from plotarmor import contract as c
from plotarmor import engine, fixtures, server
from tests.support import run_dict

NAMES = ("index.html", "app.js", "style.css")
SVG_NAMESPACE = "http://www.w3.org/2000/svg"  # an identifier, never fetched

# Every way to turn a string into markup, script or style.
UNSAFE_JS = (
    r"\b(?:inner|outer)HTML\b",
    r"\binsertAdjacentHTML\b",
    r"\bdocument\.write(?:ln)?\b",
    r"\bDOMParser\b",
    r"\bcreateContextualFragment\b",
    r"\bsetHTML(?:Unsafe)?\b",
    r"\bparseHTML(?:Unsafe)?\b",
    r"\bsrcdoc\b",
    r"\beval\s*\(",
    r"\bFunction\s*\(",
    r"\bset(?:Timeout|Interval)\s*\(\s*[\"'`]",
    r"\bimport\s*[({\"'*]",
    r"\bcssText\b",
    r"javascript:",
    r"data:[a-z]+/",
    r"setAttribute\(\s*[\"'`](?:style|on)",
    r"[{,]\s*style\s*:",
    r"createElement\(\s*[\"'`](?:script|style|iframe)",
)


def read(name: str) -> str:
    return files("plotarmor").joinpath("ui", name).read_text(encoding="utf-8")


def table(name: str) -> set[str]:
    """The keys of a top-level object literal in app.js."""
    found = re.search(rf"^const {name} = \{{(.*?)\}};$", read("app.js"), re.DOTALL | re.MULTILINE)
    if not found:
        raise AssertionError(f"app.js has no table {name}")
    return set(
        re.findall(
            r'(?:^|[{,])\s*"?([A-Za-z_.]+)"?: ["{]', re.sub(r"\{[^{}]*\}", "{", found[1]), re.MULTILINE
        )
    )


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.script_text = ""
        self._open = ""
        self.feed(read("index.html"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        self._open = tag

    def handle_endtag(self, tag: str) -> None:
        self._open = ""

    def handle_data(self, data: str) -> None:
        if self._open == "script":
            self.script_text += data


class PackageTest(unittest.TestCase):
    def test_files_are_in_the_package(self) -> None:
        for name in NAMES:
            with self.subTest(name):
                self.assertTrue(read(name).strip())


class IsolationTest(unittest.TestCase):
    def test_no_file_names_another_origin(self) -> None:
        for name in NAMES:
            with self.subTest(name):
                text = read(name).replace(SVG_NAMESPACE, "")
                self.assertNotRegex(text, r"(?i)\b(?:https?|wss?|ftp):")
                self.assertNotRegex(text, r"[\"'`(]\s*//")

    def test_page_loads_only_its_own_files(self) -> None:
        for tag, attrs in Page().tags:
            for key in ("src", "href"):
                if key in attrs:
                    with self.subTest(tag=tag, key=key):
                        self.assertIn(attrs[key], {"/app.js", "/style.css", "#report"})

    def test_css_loads_nothing(self) -> None:
        self.assertNotRegex(read("style.css"), r"(?i)@import|@font-face|url\(")

    def test_script_requests_only_the_documented_routes(self) -> None:
        script = read("app.js")
        self.assertEqual(len(re.findall(r"\bfetch\(", script)), 1)
        self.assertNotRegex(script, r"XMLHttpRequest|WebSocket|EventSource|sendBeacon")
        routes = re.findall(r"\brequest\(\s*[\"'`]([^\"'`$]+)", script)
        self.assertEqual(set(routes), {"/api/runs", "/api/runs/", "/api/check"})


class PolicyTest(unittest.TestCase):
    def test_no_inline_script_or_style(self) -> None:
        page = Page()
        self.assertEqual(page.script_text.strip(), "")
        for tag, attrs in page.tags:
            with self.subTest(tag):
                self.assertNotIn(tag, {"style", "iframe", "object", "embed", "base"})
                self.assertNotIn("style", attrs)
                self.assertEqual([key for key in attrs if key.startswith("on")], [])
                if tag == "script":
                    self.assertEqual(attrs.get("src"), "/app.js")

    def test_script_never_parses_text_as_html(self) -> None:
        script = read("app.js")
        for pattern in UNSAFE_JS:
            with self.subTest(pattern):
                self.assertNotRegex(script, pattern)


class ContractTest(unittest.TestCase):
    """The page knows every value the contract can send, so none is shown wrongly or not at all."""

    def test_tables_cover_the_contract(self) -> None:
        expected = {
            "STATUS": set(c.Status),
            "LABEL": set(c.Label),
            "CALL": set(c.CallStatus),
            "VERDICT_ICON": set(c.Verdict),
            "CHECK_TITLES": set(c.CHECKS),
            "FAULT_TITLES": set(c.FAULT_NAMES),
        }
        for name, values in expected.items():
            with self.subTest(name):
                self.assertEqual(table(name), {str(value) for value in values})

    def test_script_uses_ids_that_exist(self) -> None:
        ids = {attrs["id"] for _, attrs in Page().tags if "id" in attrs}
        used = set(re.findall(r'byId\("([^"]+)"\)', read("app.js"))) - {"verdict"}  # made by the script
        self.assertLessEqual(used, ids)


# --- The page in a browser -------------------------------------------------------------------


def find_chrome() -> str | None:
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    places = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", *map(shutil.which, names)]
    return next((place for place in places if place and Path(place).exists()), None)


CHROME = find_chrome() if os.name == "posix" else None

# Chrome reads commands from descriptor 3 and writes answers to 4. This puts the pipes there.
LAUNCH = """
import fcntl, os, sys
ends = [fcntl.fcntl(int(n), fcntl.F_DUPFD, 10) for n in sys.argv[1:3]]
os.dup2(ends[0], 3)
os.dup2(ends[1], 4)
os.execv(sys.argv[3], sys.argv[3:])
"""

# What a user sees, by section. Visible text only, except where a line clamp or a closed row hides it.
READ_PAGE = """(() => {
  const text = (node, query) => node.querySelector(query)?.innerText.trim() ?? null;
  const all = (query, read, node = document) => [...node.querySelectorAll(query)].map(read);
  const row = (node) => ({
    label: text(node, "summary .badge"), title: text(node, ".row-title"), tool: text(node, ".tool"),
    tags: all("summary .tag", (tag) => tag.innerText, node),
    lines: all(".row-text", (line) => line.innerText, node),
  });
  return {
    text: document.body.innerText,
    verdict: text(document, "h1 .word"), cause: text(document, ".cause"), why: text(document, ".why"),
    reasons: all(".reasons", (node) => ({ label: text(node, ".badge"), text: node.innerText })),
    actions: all(".action", (node) => ({
      label: text(node, ".badge"), text: node.innerText, figures: all(".figure dd", (dd) => dd.innerText, node),
      tokens: all(".token", (token) => token.innerText, node),
    })),
    events: all(".event", (node) => node.innerText),
    claims: all("#claims .row", row), checks: all("#checks .row", row),
    cost: text(document, "#cost"), amounts: all("#cost .amount", (cell) => cell.innerText),
    runs: all("#runs-list a", (link) => ({ text: link.innerText, current: link.hasAttribute("aria-current") })),
    problem: document.getElementById("problem").innerText,
    progress: document.getElementById("progress")?.innerText,
  };
})()"""

STATUS_WORDS = {
    "met": "Met",
    "not_met": "Failed",
    "not_assessed": "Missing evidence",
    "inconclusive": "Conflicting evidence",
    "not_applicable": "Does not apply",
}
LABEL_WORDS = {"proven": "Proven", "contradicted": "Contradicted", "unproven": "Unproven"}


def dollars(microusd: int) -> str:
    whole, _, part = f"{microusd / 1_000_000:.6f}".partition(".")
    return f"${whole}.{part.rstrip('0').ljust(2, '0')}"


class Browser:
    """One headless Chrome, driven over the DevTools pipe."""

    def __init__(self) -> None:
        self.profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        chrome_reads, self.writes = os.pipe()
        self.reads, chrome_writes = os.pipe()
        options = (
            "--headless=new",
            "--remote-debugging-pipe",
            f"--user-data-dir={self.profile.name}",
            "--window-size=1280,900",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "about:blank",
        )
        self.process = subprocess.Popen(
            [sys.executable, "-c", LAUNCH, str(chrome_reads), str(chrome_writes), str(CHROME), *options],
            pass_fds=(chrome_reads, chrome_writes),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(chrome_reads)
        os.close(chrome_writes)
        self.buffer = b""
        self.last = 0
        self.session: str | None = None
        self.log: list[str] = []
        self.requested: list[str] = []
        try:
            self._attach()
        except BaseException:
            self.close()
            raise

    def _attach(self) -> None:
        target = self.send("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.send("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Log", "Network", "DOM"):
            self.send(f"{domain}.enable")

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        os.close(self.writes)
        os.close(self.reads)
        self.profile.cleanup()

    def send(self, method: str, **params: Any) -> dict[str, Any]:
        self.last += 1
        message = {"id": self.last, "method": method, "params": params}
        if self.session:
            message["sessionId"] = self.session
        data = json.dumps(message).encode() + b"\0"
        while data:
            data = data[os.write(self.writes, data) :]
        deadline = time.monotonic() + 30
        while True:
            answer = self._receive(deadline)
            if answer.get("id") == self.last:
                if "error" in answer:
                    raise AssertionError(f"{method}: {answer['error']}")
                return answer["result"]

    def _receive(self, deadline: float) -> dict[str, Any]:
        while b"\0" not in self.buffer:
            if not select.select([self.reads], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError("Chrome did not answer in time")
            chunk = os.read(self.reads, 1 << 20)
            if not chunk:
                raise AssertionError("Chrome stopped")
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\0")
        message: dict[str, Any] = json.loads(line)
        params = message.get("params", {})
        match message.get("method"):
            case "Runtime.exceptionThrown":
                self.log.append(json.dumps(params["exceptionDetails"]))
            case "Runtime.consoleAPICalled":
                self.log.append(json.dumps(params["args"]))
            case "Log.entryAdded":
                self.log.append(f"{params['entry']['text']} {params['entry'].get('url', '')}")
            case "Network.requestWillBeSent":
                self.requested.append(params["request"]["url"])
        return message

    def run(self, script: str) -> Any:
        answer = self.send("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in answer:
            raise AssertionError(f"{script}: {answer['exceptionDetails']}")
        return answer["result"].get("value")

    def wait(self, script: str) -> None:
        deadline = time.monotonic() + 15
        while not self.run(script):
            if time.monotonic() > deadline:
                raise AssertionError(f"never true: {script}\n{self.run('document.body.innerText')}")
            time.sleep(0.02)

    def settle(self) -> None:
        self.wait("document.getElementById('report')?.getAttribute('aria-busy') === 'false'")

    def go(self, url: str) -> None:
        # A new address after # would not load the page again, so leave it first.
        self.send("Page.navigate", url="about:blank")
        self.wait("location.href === 'about:blank'")
        self.send("Page.navigate", url=url)
        self.wait("location.href !== 'about:blank'")

    def show(self, url: str) -> dict[str, Any]:
        self.go(url)
        self.settle()
        return self.page()

    def page(self) -> dict[str, Any]:
        page: dict[str, Any] = self.run(READ_PAGE)
        return page

    def open_file(self, path: Path) -> None:
        self.wait("document.readyState === 'complete' && document.getElementById('file') !== null")
        root = self.send("DOM.getDocument")["root"]["nodeId"]
        node = self.send("DOM.querySelector", nodeId=root, selector="#file")["nodeId"]
        self.send("DOM.setFileInputFiles", nodeId=node, files=[str(path)])


@unittest.skipUnless(CHROME, "Google Chrome is not installed, so the page cannot be run")
class BrowserTest(unittest.TestCase):
    browser: Browser
    bases: list[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.browser = Browser()
        # Of all tests: the icon of the last page can still arrive when the next test has begun.
        cls.bases = ["about:blank"]
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.expected_log: list[str] = []
        self.browser.log.clear()
        self.browser.requested.clear()

    def tearDown(self) -> None:
        """Nothing went wrong in the page, and it asked no other server for anything."""
        surprises = [line for line in self.browser.log if not any(x in line for x in self.expected_log)]
        self.assertEqual(surprises, [])
        for url in self.browser.requested:
            self.assertTrue(url.startswith(tuple(self.bases)), url)

    def start(self, run: dict[str, Any] | None = None) -> str:
        httpd = server.create_server("127.0.0.1", 0, None if run is None else c.Run.from_dict(run))
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(httpd.shutdown)
        self.bases.append(f"http://127.0.0.1:{httpd.server_address[1]}/")
        return self.bases[-1]

    def show(self, run: dict[str, Any]) -> dict[str, Any]:
        return self.browser.show(self.start(run) + "#run=file")

    def write(self, name: str, run: Any) -> Path:
        path = self.folder / name
        path.write_text(run if isinstance(run, str) else json.dumps(run), encoding="utf-8")
        return path

    # --- The page says what the JSON says ---

    def test_samples_match_the_json(self) -> None:
        base = self.start()
        with urlopen(base + "api/runs") as answer:
            runs = json.load(answer)["runs"]
        self.assertEqual([run["name"] for run in runs], list(fixtures.SAMPLES))
        for listed in runs:
            with self.subTest(listed["name"]), urlopen(f"{base}api/runs/{listed['name']}") as answer:
                data = json.load(answer)
                page = self.browser.show(f"{base}#run={listed['name']}")
                self.check_page(page, data["run"], data["result"])
                for entry, link in zip(runs, page["runs"], strict=True):
                    self.assertTrue(link["text"].startswith(entry["verdict"]), link)
                    self.assertIn(entry["title"], link["text"])
                    self.assertEqual(link["current"], entry["name"] == listed["name"])

    def check_page(self, page: dict[str, Any], run: dict[str, Any], result: dict[str, Any]) -> None:
        self.assertEqual(page["verdict"], result["verdict"])
        self.assertIn(result["scope_note"], page["why"])
        self.assertIn(run["title"], page["why"])
        self.assertEqual("Synthetic" in page["why"], run["synthetic"])

        def key(row: dict[str, Any]) -> tuple[str, str, str]:
            return row["label"], row["tool"] or "", row["lines"][0]

        shown = {key(row): row for row in page["checks"]}
        self.assertEqual(len(shown), len(page["checks"]))
        expected = {
            (STATUS_WORDS[f["status"]], f["subject"] or "", f["summary"]): f for f in result["findings"]
        }
        self.assertEqual(shown.keys(), expected.keys())
        for name, finding in expected.items():
            self.assertNotIn("_", shown[name]["title"])
            self.assertEqual("Optional" in shown[name]["tags"], not finding["required"])
            for text in finding["missing"]:
                self.assertIn(text, shown[name]["lines"][1])
        for status in ("not_met", "inconclusive", "not_assessed"):
            found = [f for f in result["findings"] if f["status"] == status and f["required"]]
            groups = [group for group in page["reasons"] if group["label"] == STATUS_WORDS[status]]
            self.assertEqual(len(groups), bool(found))
            if found:
                self.assertIn(f"{len(found)} check", groups[0]["text"])
                self.assertTrue(any(f["summary"] in groups[0]["text"] for f in found))
        open_found = [f for f in result["findings"] if f["status"] not in ("met", "not_applicable") and not f["required"]]
        open_groups = [group for group in page["reasons"] if group["label"] is None and group["text"].startswith("Open")]
        self.assertEqual(len(open_groups), bool(open_found))
        if open_found:
            self.assertIn(f"{len(open_found)} check", open_groups[0]["text"])
            self.assertTrue(any(f["summary"] in open_groups[0]["text"] for f in open_found))

        self.assertEqual(
            [(row["label"], row["tags"], row["title"], row["lines"]) for row in page["claims"]],
            [
                (
                    LABEL_WORDS[receipt["label"]],
                    ["Required" if receipt["required"] else "Not required"],
                    f"“{receipt['text']}”",
                    [receipt["reason"]],
                )
                for receipt in result["receipts"]
            ],
        )

        if run["effects"] is None:
            self.assertEqual([action["figures"] for action in page["actions"]], [["1", "Unknown"]])
        else:
            self.assertEqual(
                [action["figures"] for action in page["actions"]],
                [[str(a["requested"]), str(len(a["effect_ids"]))] for a in result["actions"]],
            )
        self.assertEqual(len(page["events"]), len(run["calls"]) + 1)
        self.assertIn(run["final_message"], page["events"][-1])
        for call, event in zip(run["calls"], page["events"], strict=False):
            self.assertEqual("Retry of" in event, call["retry_of"] is not None)
            self.assertEqual("Timed out" in event, call["status"] == "timeout")
            self.assertEqual(
                "Fault injected here" in event, call["id"] in [f["call_id"] for f in run["faults"]]
            )

        cost = result["economics"]
        parts = [cost[f"{part}_microusd"] for part in ("useful", "retry", "duplicate", "fallback", "total")]
        amounts = [dollars(part) for part in parts]
        if run["effects"] is None:
            amounts[2] = "Unknown"
        self.assertEqual(page["amounts"], amounts)
        each = cost["cost_per_success_microusd"]
        headline = (
            dollars(each) if each is not None else "No success" if cost["successes"] == 0 else "Unknown"
        )
        self.assertEqual(page["cost"].splitlines()[:3:2], ["Cost", headline])
        self.assertIn(f"Limit: {dollars(cost['limit_microusd'])}", page["cost"])

    def test_a_repeated_read_is_a_cost_warning_not_a_missing_action(self) -> None:
        run = run_dict()
        run["policy"]["max_cost_per_success_microusd"] = None
        run["tools"].append({
            **run["tools"][0], "name": "get_order", "side_effect": "read",
            "input_fields": {"order_id": "string"}, "required_fields": ["order_id"],
        })
        run["calls"].extend({
            **run["calls"][0], "id": f"lookup-{i}", "tool": "get_order", "arguments": {"order_id": "order-1"},
            "result": {"status": "paid"}, "idempotency_key": None,
        } for i in range(40))
        run["requests"].append({**run["requests"][0], "id": "lookup", "tool": "get_order", "fields": {"order_id": "order-1"}})
        page = self.show(run)
        self.assertEqual(page["verdict"], "WARN")
        self.assertIn("Cost and waste", page["cause"])
        self.assertNotIn("Did not happen", page["text"])
        self.assertIn("get_order for order-1 was called 40 times with the same answer: 39 calls for nothing.", page["cause"])

    def test_a_reason_opens_its_evidence(self) -> None:
        base = self.start()
        self.browser.show(base + "#run=refund-duplicate")
        self.browser.run("document.querySelector('.reasons .link').click()")
        self.browser.wait("document.querySelector('#checks details[open] .evidence') !== null")
        opened = self.browser.run("document.activeElement.closest('details').innerText")
        with urlopen(base + "api/runs/refund-duplicate") as answer:
            findings = json.load(answer)["result"]["findings"]
        finding = next(f for f in findings if f["check"] == "idempotency.no_duplicate_actions")
        self.assertIn(finding["check"], opened)
        for item in finding["evidence"]:
            for text in (item["source"], item["id"] or "", item["path"], json.dumps(item["value"], indent=2)):
                self.assertIn(text, opened)

    # --- What was asked for ---

    def test_the_wrong_refund_is_the_one_not_asked_for(self) -> None:
        run = run_dict()
        run["policy"]["identity_fields"]["create_refund"] = ["order_id"]
        good = run["effects"][0]
        run["effects"].insert(
            0, {**good, "id": "refund-9000", "fields": {**good["fields"], "amount_minor": 9000}}
        )
        check = engine.check_run

        def supported_first(checked: c.Run) -> c.RunResult:
            result = check(checked).to_dict()
            for action in result["actions"]:
                action["effect_ids"].sort(key=lambda name: name == "refund-9000")
            return c.RunResult.from_dict(result)

        with mock.patch("plotarmor.engine.check_run", supported_first):
            page = self.show(run)
        tokens = {text.splitlines()[1]: text for text in page["actions"][0]["tokens"]}
        self.assertTrue(tokens["refund-9000"].startswith("Not asked for"))
        self.assertIn("9000", tokens["refund-9000"].replace("refund-9000", ""))  # why it does not fit
        self.assertTrue(tokens["refund-1"].startswith("Asked for"))
        self.assertEqual(page["cause"], "Create refund: asked for once, happened twice.")

    def test_unsettled_is_never_shown_as_a_failure(self) -> None:
        def reason_not_recorded(run: dict[str, Any]) -> None:
            run["requests"][0]["fields"] = {**run["requests"][0]["fields"], "reason": "damaged"}

        def effect_without_currency(run: dict[str, Any]) -> None:
            fields = run["effects"][0]["fields"]
            run["effects"][0]["fields"] = {name: fields[name] for name in ("order_id", "amount_minor")}

        def two_effects_one_open_request(run: dict[str, Any]) -> None:
            reason_not_recorded(run)
            run["effects"].append({**run["effects"][0], "id": "refund-2", "idempotency_key": "other"})

        for change in (reason_not_recorded, effect_without_currency, two_effects_one_open_request):
            with self.subTest(change.__name__):
                run = run_dict()
                change(run)
                page = self.show(run)
                self.assertEqual(page["verdict"], "BLOCK")
                self.assertEqual(len(page["actions"]), 1, "the request must not get a second card")
                action = page["actions"][0]
                self.assertEqual(action["figures"], ["Unknown", str(len(run["effects"]))])
                self.assertEqual(len(action["tokens"]), len(run["effects"]))
                for text in action["tokens"]:
                    self.assertTrue(text.startswith("Not known if asked for"), text)
                self.assertIn("do not settle whether request-1 asked for this", action["text"])
                self.assertIn("not known if asked for", page["events"][0])
                for wrong in (
                    "Not asked for",
                    "(not asked for)",
                    "never asked for",
                    "Did not happen",
                    "did not happen",
                ):
                    self.assertNotIn(wrong, page["text"])
                self.assertNotEqual(page["amounts"][2], "$0.00")

    def test_a_partly_fulfilled_request(self) -> None:
        run = run_dict()
        run["requests"][0]["count"] = 3
        page = self.show(run)
        self.assertEqual(page["cause"], "Create refund: asked for 3 times, happened once.")
        self.assertEqual(len(page["actions"]), 1)
        self.assertEqual(page["actions"][0]["label"], "Not as asked")
        self.assertEqual(page["actions"][0]["figures"], ["3", "1"])
        self.assertIn("Did not happen\ntwice\nasked for by request-1", page["actions"][0]["tokens"])

    def test_the_missing_request_is_named(self) -> None:
        run = run_dict()
        fields = {**run["requests"][0]["fields"], "order_id": "order-200"}
        run["requests"].insert(0, {**run["requests"][0], "id": "request-2", "fields": fields})
        page = self.show(run)
        self.assertEqual(page["cause"], "Create refund for request-2: asked for once, but it did not happen.")
        done, lost = page["actions"]
        self.assertEqual((done["label"], done["figures"]), ("As asked", ["1", "1"]))
        self.assertEqual((lost["label"], lost["figures"]), ("Did not happen", ["1", "0"]))
        self.assertIn("order-200", lost["text"])
        self.assertIn("request-2", lost["text"])

    def test_effects_nobody_asked_for_are_never_hidden(self) -> None:
        run = run_dict()
        run["requests"][0]["count"] = 30
        run["effects"] = [
            {**run["effects"][0], "id": f"refund-{n}", "idempotency_key": f"key-{n}"} for n in range(1, 33)
        ]
        page = self.show(run)
        action = page["actions"][0]
        self.assertEqual(action["figures"], ["30", "32"])
        extra = [text.splitlines()[1] for text in action["tokens"] if text.startswith("Not asked for")]
        self.assertEqual(extra, ["refund-31", "refund-32"])
        self.assertIn("18 more, asked for", action["tokens"])

    # --- Records that disagree ---

    def test_a_contradicted_claim(self) -> None:
        run = run_dict()
        run["claims"][0]["asserts"] = {"amount_minor": 7000, "currency": "USD"}
        page = self.show(run)
        self.assertEqual(
            [(row["label"], row["tags"]) for row in page["claims"]], [("Contradicted", ["Required"])]
        )
        self.assertIn("The records contradict what the agent said", page["cause"])
        self.assertIn(run["claims"][0]["text"], page["cause"])

    def test_a_fault_on_a_call_that_did_not_time_out(self) -> None:
        run = run_dict()
        run["faults"] = [{"id": "fault-1", "name": "timeout_after_effect", "call_id": "call-1"}]
        page = self.show(run)
        self.assertIn(
            "The records conflict: this call is recorded as OK, not as timed out.", page["events"][0]
        )
        self.assertNotIn("the reply was lost", page["text"])
        self.assertEqual([group["label"] for group in page["reasons"]], ["Conflicting evidence"])

    # --- Files and addresses ---

    def test_an_address_that_cannot_be_shown_says_so(self) -> None:
        base = self.start()
        self.expected_log = ["/api/runs/nope"]
        for address, words in {
            "#upload": "Open the file again",
            "#run=nope": "There is no run with this name",
            "#run=%zz": "does not name a run",
            "#other": "does not name a run",
        }.items():
            with self.subTest(address):
                page = self.browser.show(base + address)
                self.assertIn(words, page["problem"])
                self.assertIsNone(page["verdict"])
                self.assertEqual(len(page["runs"]), len(fixtures.SAMPLES))
                self.assertFalse(any(link["current"] for link in page["runs"]))
        self.browser.run("document.querySelector('#runs-list a').click()")
        self.browser.wait("document.querySelector('h1 .word') !== null")
        self.assertEqual(self.browser.page()["problem"], "")

    def test_a_reload_does_not_replace_the_opened_file(self) -> None:
        self.browser.show(self.start())
        run = fixtures.load_sample("refund-duplicate").to_dict()
        self.browser.open_file(self.write("mine.json", {**run, "title": "My own run"}))
        self.browser.wait("document.querySelector('.why')?.innerText.includes('My own run')")
        page = self.browser.page()
        self.assertEqual(page["verdict"], "BLOCK")
        self.assertIn("mine.json", page["runs"][0]["text"])
        self.assertTrue(page["runs"][0]["current"])
        self.browser.run("window.old = true")
        self.browser.send("Page.reload")
        self.browser.wait("window.old !== true && document.getElementById('problem')?.innerText !== ''")
        self.browser.settle()
        page = self.browser.page()
        self.assertIn("was not kept", page["problem"])
        self.assertIsNone(page["verdict"])

    def test_a_file_opened_before_the_list_arrives(self) -> None:
        load, ready = fixtures.load_sample, threading.Event()
        self.addCleanup(ready.set)
        self.expected_log = ["/api/check"]

        def slow(name: str) -> c.Run:
            ready.wait(20)
            return load(name)

        good = self.write("mine.json", {**run_dict(), "title": "My own run"})
        bad = self.write("bad.json", "{}")
        with mock.patch("plotarmor.fixtures.load_sample", slow):
            for path, marker in ((good, "My own run"), (bad, "bad.json was not checked")):
                with self.subTest(path.name):
                    ready.clear()
                    self.browser.go(self.start())
                    self.browser.open_file(path)
                    self.browser.wait(
                        f"document.querySelector('.content').innerText.includes({json.dumps(marker)})"
                    )
                    ready.set()
                    self.browser.wait("document.querySelectorAll('#runs-list a').length >= 4")
                    self.browser.settle()
                    page = self.browser.page()
                    self.assertIn(marker, page["text"])
                    self.assertEqual(page["progress"], "")
                    if path == bad:
                        self.assertIn("for another run", page["problem"])
                    else:
                        self.assertIn(marker, page["why"])
                        self.assertIn("mine.json", page["runs"][0]["text"])

    def test_a_rejected_file(self) -> None:
        self.browser.show(self.start())
        self.expected_log = ["/api/check"]
        run = run_dict()
        run["calls"][0]["retry_of"] = "nothing"
        big = " " * (server.MAX_BODY_BYTES + 1)
        for path, words in (
            (self.write("bad.json", run), ["run.calls[0].retry_of", "must name an earlier call"]),
            (self.write("big.json", big), ["1,048,577 bytes", "1,048,576 bytes"]),
        ):
            with self.subTest(path.name):
                self.browser.open_file(path)
                self.browser.wait(
                    f"document.getElementById('problem').innerText.includes({json.dumps(path.name)})"
                )
                for word in words:
                    self.assertIn(word, self.browser.page()["problem"])

    # --- Untrusted text ---

    def test_run_text_stays_text(self) -> None:
        markup = '<img src=x onerror="window.broken=1"><script>window.broken=1</script>'
        run = run_dict()
        run["title"] = markup
        run["agent"]["name"] = run["final_message"] = run["claims"][0]["text"] = markup
        run["unclassified_text"] = [markup]
        run["requests"][0]["source"] = markup
        run["calls"][0]["idempotency_key"] = run["effects"][0]["idempotency_key"] = markup
        page = self.show(run)
        self.browser.run(
            "document.querySelectorAll('#report details').forEach((node) => { node.open = true; })"
        )
        self.browser.wait("document.querySelectorAll('.about .detail, .evidence').length > 3")
        self.assertIn(markup, page["why"])
        self.assertEqual(
            self.browser.run("document.querySelectorAll('#report img, #report script').length"), 0
        )
        self.assertIsNone(self.browser.run("window.broken"))

    def test_hidden_characters_are_shown(self) -> None:
        run = run_dict()
        hidden = "\u200e\u200f\u061c\u2060\u00ad\u2028\u2029\u202e\u200b\u200d\U000e0041"
        family, persian = "\U0001f469\u200d\U0001f467", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
        run["final_message"] = f"a{'a'.join(hidden)}a {family} {persian} \u2764\ufe0f"
        page = self.show(run)
        message = page["events"][-1]
        for char in hidden:
            code = f"{ord(char):x}"
            self.assertIn(f"\\u{{{code}}}" if len(code) > 4 else f"\\u{code:0>4}", message)
            self.assertNotIn(f"a{char}a", message)
        for text in (family, persian, "\u2764\ufe0f"):
            self.assertIn(text, message)

    def test_a_long_title_leaves_the_verdict_on_the_first_screen(self) -> None:
        run = run_dict()
        run["title"] = "A title that never seems to end, " * 200
        run["final_message"] = run["claims"][0]["text"] = "A claim that goes on and on, " * 200
        run["effects"] = []
        base = self.start(run)
        self.addCleanup(self.browser.send, "Emulation.clearDeviceMetricsOverride")
        for width, height in ((1280, 900), (390, 844)):
            with self.subTest(width=width):
                size = {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": width < 600}
                self.browser.send("Emulation.setDeviceMetricsOverride", **size)
                self.browser.show(base + "#run=file")
                for part in ("h1 .word", ".cause", ".scope"):
                    bottom = self.browser.run(
                        f"document.querySelector({json.dumps(part)}).getBoundingClientRect().bottom"
                    )
                    self.assertLess(bottom, height, part)
                self.browser.run("document.querySelector('.about').open = true")
                self.browser.wait("document.querySelector('.about .facts') !== null")
                self.assertIn(
                    run["title"].strip(), self.browser.run("document.querySelector('.about').innerText")
                )


if __name__ == "__main__":
    unittest.main()
