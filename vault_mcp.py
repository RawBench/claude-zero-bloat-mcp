"""Small local evidence vault, usable as an MCP server or a command line tool."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


def redact(value: str) -> str:
    return value.replace(str(Path.home()), "~").replace(
        str(Path.home()).replace("\\", "/"), "~"
    )


class SearchParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "a" and "result__a" in classes:
            self.results.append(
                {"title": "", "url": attrs.get("href", ""), "snippet": ""}
            )
            self.field = "title"
        elif self.results and "result__snippet" in classes:
            self.field = "snippet"

    def handle_endtag(self, tag):
        if tag in {"a", "div"}:
            self.field = None

    def handle_data(self, data):
        if self.field and self.results:
            self.results[-1][self.field] += data


def fetch_search(query, limit):
    endpoint = os.environ.get("VAULT_SEARCH_URL", "https://html.duckduckgo.com/html/")
    separator = "&" if "?" in endpoint else "?"
    request = Request(
        endpoint + separator + urlencode({"q": query}),
        headers={"User-Agent": "EvidenceVault/1.0"},
    )
    with urlopen(request, timeout=30) as response:
        body = response.read().decode("utf-8", errors="replace")
        content_type = response.headers.get("Content-Type", "")
    if "application/json" in content_type:
        results = json.loads(body)["results"]
    else:
        parser = SearchParser()
        parser.feed(body)
        results = parser.results
    return [
        {
            key: redact(str(item.get(key, ""))[:500])
            for key in ("title", "url", "snippet")
        }
        for item in results[:limit]
    ]


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.headings = []
        self.tables = []
        self.code = []
        self.title = ""
        self._hidden = 0
        self._heading = None
        self._title = False
        self._table = None
        self._row = None
        self._cell = None
        self._code = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self._hidden:
            if tag not in {
                "area",
                "base",
                "br",
                "col",
                "embed",
                "hr",
                "img",
                "input",
                "link",
                "meta",
                "param",
                "source",
                "track",
                "wbr",
            }:
                self._hidden += 1
            return
        if tag in {"script", "style", "nav", "footer", "noscript"} or any(
            "cookie" in attrs.get(key, "").lower() for key in ("id", "class")
        ):
            self._hidden = 1
            return
        if tag == "title":
            self._title = True
        if tag in {"h1", "h2", "h3"}:
            self._heading = []
        if tag == "table":
            self._table = []
        if tag == "tr" and self._table is not None:
            self._row = []
        if tag in {"td", "th"} and self._row is not None:
            self._cell = []
        if tag in {"pre", "code"} and self._code is None:
            self._code = []
        if tag in {"p", "div", "section", "h1", "h2", "h3", "tr", "br", "pre"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self._hidden:
            self._hidden -= 1
            return
        if tag == "title":
            self._title = False
        if tag in {"h1", "h2", "h3"} and self._heading is not None:
            self.headings.append(" ".join("".join(self._heading).split()))
            self._heading = None
        if tag in {"td", "th"} and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        if tag == "tr" and self._row is not None:
            self._table.append("| " + " | ".join(self._row) + " |")
            self._row = None
        if tag == "table" and self._table is not None:
            self.tables.append("\n".join(self._table))
            self._table = None
        if tag in {"pre", "code"} and self._code is not None:
            self.code.append("".join(self._code).strip())
            self._code = None
        if tag in {"p", "div", "section", "h1", "h2", "h3", "tr", "pre"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._hidden:
            return
        if self._title:
            self.title += data
            return
        self.parts.append(data)
        for target in (self._heading, self._cell, self._code):
            if target is not None:
                target.append(data)

    def text(self):
        return "\n".join(
            line.strip() for line in "".join(self.parts).splitlines() if line.strip()
        )


def _best_match(content: str, query: str, offset: int, size: int) -> int:
    """Start of the exact phrase, else of the window holding the most query words."""
    text = content.casefold()
    index = text.find(query.casefold(), offset)
    if index >= 0:
        return index
    words = {w for w in re.findall(r"[a-z0-9][a-z0-9-]+", query.casefold()) if len(w) > 2}
    hits = sorted(
        (m.start(), w) for w in words for m in re.finditer(re.escape(w), text) if m.start() >= offset
    )
    best, best_start = 0, -1
    for i, (start, _) in enumerate(hits):
        found = set()
        for pos, w in hits[i:]:
            if pos >= start + size:
                break
            found.add(w)
        if len(found) > best:
            best, best_start = len(found), start
    return best_start


class EvidenceVault:
    def __init__(self, db_path=None, report_path="evidence_report.md"):
        self.db_path = Path(
            db_path or os.environ.get("VAULT_DB_PATH", ".claude-vault/vault.sqlite3")
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path = Path(report_path)
        self.db = sqlite3.connect(self.db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sources (id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                location TEXT NOT NULL, title TEXT NOT NULL, sha256 TEXT NOT NULL,
                full_text TEXT NOT NULL, headings TEXT NOT NULL, tables TEXT NOT NULL, code TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS findings (id INTEGER PRIMARY KEY, source_id TEXT NOT NULL,
                claim TEXT NOT NULL, quote TEXT NOT NULL, created TEXT NOT NULL);
        """)

    def vault_search(self, query: str, limit: int = 5) -> dict:
        if not query.strip() or not 1 <= limit <= 25:
            raise ValueError(
                "query must be nonempty and limit must be between 1 and 25"
            )
        results = fetch_search(query, limit)
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()
        source_id = "src-" + digest[:8]
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source_id,
                    "search",
                    "",
                    redact(query),
                    digest,
                    json.dumps(results, ensure_ascii=False),
                    "[]",
                    "[]",
                    "[]",
                ),
            )
        return {
            "source_id": source_id,
            "query": redact(query),
            "results": results,
            "warning": "Search snippets are leads; ingest and quote the primary source before coding.",
        }

    def vault_ingest(self, url_or_path: str) -> dict:
        parsed = urlparse(url_or_path)
        if parsed.scheme in {"http", "https"}:
            with urlopen(
                Request(url_or_path, headers={"User-Agent": "EvidenceVault/1.0"}),
                timeout=30,
            ) as response:
                data = response.read()
        elif parsed.scheme and len(parsed.scheme) > 1:
            raise ValueError("only HTTP URLs and local files are supported")
        else:
            data = Path(url_or_path).read_bytes()
        try:
            structured = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            structured = None
        if (
            isinstance(structured, dict)
            and isinstance(structured.get("results"), list)
            and any(
                isinstance(item, dict) and "snippet" in item
                for item in structured["results"]
            )
        ):
            raise ValueError(
                "Search results are leads; ingest a primary source instead."
            )
        sha = hashlib.sha256(data).hexdigest()
        parser = PageParser()
        parser.feed(data.decode("utf-8", errors="replace"))
        full_text = parser.text()
        title = parser.title.strip() or (
            parser.headings[0] if parser.headings else Path(parsed.path).name
        )
        source_id = "src-" + sha[:8]
        with self.db:
            existing = self.db.execute(
                "SELECT sha256 FROM sources WHERE id = ?", (source_id,)
            ).fetchone()
            if existing and existing["sha256"] != sha:
                raise ValueError("source identifier collision")
            self.db.execute(
                "INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source_id,
                    "primary",
                    redact(url_or_path),
                    title,
                    sha,
                    full_text,
                    json.dumps(parser.headings),
                    json.dumps(parser.tables),
                    json.dumps(parser.code),
                ),
            )
        return {
            "source_id": source_id,
            "title": redact(title),
            "sha256": sha,
            "total_chars": len(full_text),
            "headings": [redact(heading) for heading in parser.headings[:8]],
            "table_count": len(parser.tables),
            "preview": redact(full_text[:400]),
        }

    def _source(self, source_id):
        source = self.db.execute(
            "SELECT * FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        if source is None:
            raise ValueError(f"unknown source: {source_id}")
        return source

    def vault_slice(
        self,
        source_id: str,
        query: str = "",
        section: Literal["text", "tables", "code"] = "text",
        offset: int = 0,
        max_chars: int = 2200,
    ) -> dict:
        if offset < 0 or max_chars <= 0 or section not in {"text", "tables", "code"}:
            raise ValueError("invalid slice bounds or section")
        source = self._source(source_id)
        content = (
            source["full_text"]
            if section == "text"
            else "\n\n".join(json.loads(source[section]))
        )
        size = min(max_chars, 4000)
        if query:
            index = _best_match(content, query, offset, size)
            if index < 0:
                return {
                    "source_id": source_id,
                    "section": section,
                    "offset": offset,
                    "content": "",
                    "next_offset": None,
                }
            offset = max(offset, index - size // 3)
        end = min(len(content), offset + size)
        return {
            "source_id": source_id,
            "section": section,
            "offset": offset,
            "content": redact(content[offset:end]),
            "next_offset": end if end < len(content) else None,
        }

    def vault_verify(self, source_id: str, claim: str, exact_quote: str) -> dict:
        source = self._source(source_id)
        if source["kind"] == "search":
            raise ValueError(
                "Search snippets are leads; ingest and quote the primary source first."
            )
        quote = exact_quote.strip()
        if not quote or quote not in source["full_text"]:
            raise ValueError(
                f"exact_quote must appear verbatim in saved source {source_id}"
            )
        if not claim.strip():
            raise ValueError("claim must not be empty")
        created = datetime.now(UTC).isoformat()
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO findings (source_id, claim, quote, created) VALUES (?, ?, ?, ?)",
                (source_id, claim, quote, created),
            )
        self.vault_report()
        return {
            "finding_id": cursor.lastrowid,
            "source_id": source_id,
            "sha256": source["sha256"],
            "verified": True,
        }

    def vault_report(self) -> dict:
        rows = self.db.execute("""SELECT f.*, s.location, s.sha256 FROM findings f
                                  JOIN sources s ON s.id=f.source_id ORDER BY f.id""").fetchall()
        lines = ["# Evidence report", ""]
        for row in rows:
            lines.extend(
                [
                    f"## Finding {row['id']}: {redact(row['claim'])}",
                    "",
                    f"- Source: {redact(row['location'])} ({row['source_id']})",
                    f"- SHA-256: {row['sha256']}",
                    f"- Recorded: {row['created']}",
                    "",
                    f"> {redact(row['quote'])}",
                    "",
                ]
            )
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.report_path.parent, delete=False
        ) as tmp:
            tmp.write("\n".join(lines))
            tmp_path = tmp.name
        os.replace(tmp_path, self.report_path)
        return {"findings": len(rows), "report": redact(str(self.report_path))}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("url_or_path")
    slice_cmd = sub.add_parser("slice")
    slice_cmd.add_argument("source_id")
    slice_cmd.add_argument("--query", default="")
    slice_cmd.add_argument(
        "--section", choices=["text", "tables", "code"], default="text"
    )
    slice_cmd.add_argument("--offset", type=int, default=0)
    slice_cmd.add_argument("--max-chars", type=int, default=2200)
    verify = sub.add_parser("verify")
    verify.add_argument("source_id")
    verify.add_argument("claim")
    verify.add_argument("exact_quote")
    sub.add_parser("report")
    args = vars(parser.parse_args())
    command = args.pop("command")
    try:
        result = getattr(EvidenceVault(), "vault_" + command)(**args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main()
    else:
        from mcp.server.fastmcp import FastMCP

        server = FastMCP("vault")
        vault = EvidenceVault()
        for method in (
            vault.vault_search,
            vault.vault_ingest,
            vault.vault_slice,
            vault.vault_verify,
        ):
            server.tool()(method)
        server.run(transport="stdio")
