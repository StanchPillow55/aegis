"""The web page is local-first: its files name no other host, so opening it calls none."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_FILES = {".html", ".css", ".js", ".svg", ".webmanifest"}
# "https://host/...", or "//host/..." right after a quote, a bracket or an equals sign.
OUTSIDE = re.compile(r"""(?:\b(?:https?|wss?)://|(?<=["'`(=])//(?=\w))[^\s"'`<>)]*""", re.IGNORECASE)
# An XML namespace is a name. Browsers do not fetch it.
NAMESPACES = {"http://www.w3.org/2000/svg"}


def test_page_files_name_no_other_host():
    files = [p for p in (ROOT / "frontend").rglob("*") if p.suffix in TEXT_FILES]
    assert {"index.html", "styles.css", "app.js", "sw.js"} <= {p.name for p in files}
    found = [
        f"{path.name}: {url}"
        for path in sorted(files)
        for url in OUTSIDE.findall(path.read_text(encoding="utf-8"))
        if url not in NAMESPACES
    ]
    assert found == []


def test_outside_pattern_catches_the_usual_forms():
    for text in (
        '<link href="https://fonts.example/css2?family=X" rel="stylesheet" />',
        '<script src="//cdn.example/x.js"></script>',
        "@import url(//cdn.example/x.css);",
        "fetch(`https://${host}/x`)",
    ):
        assert OUTSIDE.search(text), text
    assert not OUTSIDE.search('fetch("/api/sources"); // a comment')
