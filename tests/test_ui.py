"""Static checks on the report page: it is packaged, loads nothing from outside, works under
`Content-Security-Policy: default-src 'self'`, and never treats run text as HTML."""

from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser
from importlib.resources import files

from plotarmor import contract as c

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
    found = re.search(rf"^const {name} = \{{(.*?)\}};$", read("app.js"), re.S | re.M)
    if not found:
        raise AssertionError(f"app.js has no table {name}")
    return set(re.findall(r'(?:^|[{,])\s*"?([A-Za-z_.]+)"?: ["{]', re.sub(r"\{[^{}]*\}", "{", found[1]), re.M))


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


if __name__ == "__main__":
    unittest.main()
