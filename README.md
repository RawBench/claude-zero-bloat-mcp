# Claude zero-bloat MCP

An MIT-licensed local evidence vault and a small diagnostic for Claude Code.
The vault saves source text in SQLite and returns bounded receipts and slices.
It records a claim only when its quote occurs verbatim in a saved primary source.
Search results are leads, not primary-source evidence.

## Setup

Install Python 3.12 or newer and the official `mcp` Python package in the Python
environment used by Claude Code (`python -m pip install mcp==1.30.0`). Copy `vault_mcp.py`, `templates/.mcp.json`,
and the launcher for your shell into your project. The sample config uses the
`python` executable on PATH; select an interpreter that has `mcp` installed.
Run the launcher from the directory containing `.mcp.json` and `vault_mcp.py`.

The server runs over stdio; it does not listen on a network port. It retrieves
HTTP sources only when requested. Set `VAULT_DB_PATH` to change the SQLite path.
`VAULT_SEARCH_URL` optionally points to a search endpoint returning a JSON
object containing a `results` list with `title`, `url`, and `snippet` fields.
The default search endpoint is DuckDuckGo's HTML search.

## Command line

```sh
python vault_mcp.py search "example API"
python vault_mcp.py ingest https://example.com/docs
python vault_mcp.py slice src-12345678 --section tables --query signature
python vault_mcp.py verify src-12345678 "Claim" "Exact text from the saved source"
python vault_mcp.py report
python mcp_bloat_doctor.py --project-dir .
```

Replace the example source ID and quote with the receipt and text from your own
source. The report is written to `evidence_report.md`. Hashes identify the raw
bytes fetched, not the trustworthiness of the site or correctness of a claim.
Tool-result token counts in the doctor are estimates based on character count.
Server-name overlaps are hints, not proof that tools actually collide. The
doctor reads local Claude Code configuration and logs; review its output before
sharing it. `--global-config` and `--log-dir` can restrict what it reads.

Run tests with `python -m unittest discover -s tests -v` from this directory.
