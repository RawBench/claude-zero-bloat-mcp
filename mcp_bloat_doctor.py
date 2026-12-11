"""Inspect Claude Code MCP configuration and tool-result sizes without dependencies."""

import argparse
import html
import json
import os
from pathlib import Path


def redact(value):
    home = str(Path.home())
    return value.replace(home, "~").replace(home.replace("\\", "/"), "~")


def server_overlaps(servers):
    overlaps = {}
    for stem in ("search", "fetch", "read", "query", "browser"):
        matches = sorted(name for name in servers if stem in name.lower())
        if len(matches) > 1:
            overlaps[stem] = matches
    return overlaps


def observed_tool_collisions(root):
    tools = {}
    for path in root.rglob("*.jsonl"):
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    message = json.loads(line).get("message", {})
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict) or not isinstance(
                    message.get("content"), list
                ):
                    continue
                for item in message["content"]:
                    if not isinstance(item, dict) or item.get("type") != "tool_use":
                        continue
                    parts = item.get("name", "").split("__", 2)
                    if len(parts) == 3 and parts[0] == "mcp":
                        tools.setdefault(parts[2], set()).add(parts[1])
    return {
        name: sorted(servers) for name, servers in tools.items() if len(servers) > 1
    }


def cache_usage(root):
    messages = {}
    for path in root.rglob("*.jsonl"):
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream):
                try:
                    message = json.loads(line).get("message", {})
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict) and isinstance(message.get("usage"), dict):
                    messages[message.get("id") or f"{path}:{number}"] = message["usage"]
    keys = ("cache_read_input_tokens", "cache_creation_input_tokens")
    return {
        key: sum(int(usage.get(key) or 0) for usage in messages.values())
        for key in keys
    }


def scan_logs(root):
    messages = {}
    for path in root.rglob("*.jsonl"):
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream):
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = record.get("message", {})
                if not isinstance(message, dict):
                    continue
                key = message.get("id") or f"{path}:{number}"
                messages[key] = message
    names = {}
    for message in messages.values():
        for item in (
            message.get("content", [])
            if isinstance(message.get("content"), list)
            else []
        ):
            if isinstance(item, dict) and item.get("type") == "tool_use":
                names[item.get("id")] = item.get("name", "unknown")
    unique = {}
    for message in messages.values():
        for item in (
            message.get("content", [])
            if isinstance(message.get("content"), list)
            else []
        ):
            if not isinstance(item, dict) or item.get("type") != "tool_result":
                continue
            content = item.get("content", "")
            content = (
                content
                if isinstance(content, str)
                else json.dumps(content, ensure_ascii=False)
            )
            tool_id = str(item.get("tool_use_id", "unknown"))
            unique[tool_id] = {
                "tool_use_id": redact(tool_id),
                "tool": names.get(tool_id, "unknown"),
                "chars": len(content),
                "estimated_tokens": (len(content) + 3) // 4,
            }
    results = list(unique.values())
    return sorted(results, key=lambda item: item["chars"], reverse=True)[:5]


def read_servers(path):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return data.get("mcpServers", {})


def html_report(benchmark, destination):
    rows = benchmark.get("runs", {})
    cards = []
    labels = {"A": "Run A · Raw MCP", "B": "Run B · Raw CLI", "C": "Run C · Vault MCP"}
    max_total = (
        max((run.get("total_all_tokens", 0) for run in rows.values()), default=1) or 1
    )
    for name, run in rows.items():
        total = run.get("total_all_tokens", 0)
        pct = max(0, min(100, total / max_total * 100))
        cards.append(
            f'<section id="run-{html.escape(str(name).lower())}"><h2>{html.escape(labels.get(name, str(name)))}</h2>'
            f'<p class="metric">{total:,}</p><p>Total session tokens</p><div class="track"><div class="bar" style="width:{pct:.1f}%"></div></div>'
            f"<p>Estimated tool-result tokens: <strong>{run.get('cumulative_tool_result_est_tokens', 0):,}</strong></p>"
            f"<p>Wall clock: <strong>{run.get('wall_clock_sec', 0)} seconds</strong></p>"
            f"<p>Tests: <strong>{html.escape(str(run.get('tests_summary', 'unavailable')))}</strong></p></section>"
        )
    status = (
        "Measured comparison"
        if benchmark.get("valid_for_comparison")
        else "Invalid or unverified comparison"
    )
    page = (
        """<!doctype html><html><head><meta charset="utf-8"><title>MCP lab report</title>
<style>body{font:22px Arial;background:#fff;color:#111;margin:0}header{background:#facc15;padding:34px 6%}
main{display:flex;gap:24px;padding:40px 6%}section{border:2px solid #111;padding:24px;flex:1}
.metric{font-size:46px;font-weight:900;margin:28px 0 0}.track{height:18px;background:#e2e8f0}
.bar{height:100%;background:#111}footer{padding:0 6%;color:#475569}</style>
</head><body><header><h1>MCP lab report</h1><p>"""
        + html.escape(status)
        + """ · Claude Code</p></header><main>"""
        + "".join(cards)
        + "</main><footer>Tool-result tokens are estimated from characters. One run per lane; inspect traces for truncation and filtering.</footer></body></html>"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(redact(page), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-dir", type=Path, default=Path("."))
    parser.add_argument(
        "--global-config", type=Path, default=Path.home() / ".claude.json"
    )
    parser.add_argument(
        "--log-dir", type=Path, default=Path.home() / ".claude" / "projects"
    )
    parser.add_argument("--benchmark", type=Path, default=Path("benchmark_mcp.json"))
    parser.add_argument("--html-out", type=Path)
    args = parser.parse_args()
    global_servers = read_servers(args.global_config)
    project_servers = read_servers(args.project_dir / ".mcp.json")
    overlaps = server_overlaps({**global_servers, **project_servers})
    print(
        "Configured MCP servers: global",
        len(global_servers),
        "| project",
        len(project_servers),
    )
    print(
        "Tool Search:",
        os.environ.get("ENABLE_TOOL_SEARCH", "default (Claude Code decides)"),
    )
    print(
        "Inferred name-stem overlaps (not discovered tool names):",
        redact(json.dumps(overlaps)),
    )
    print(
        "Tool-name collisions observed in logs:",
        redact(json.dumps(observed_tool_collisions(args.log_dir))),
    )
    print("Recorded cache usage:", json.dumps(cache_usage(args.log_dir)))
    print("Largest tool results (token estimates use four characters per token):")
    for result in scan_logs(args.log_dir):
        print(redact(json.dumps(result)))
    if args.html_out:
        with args.benchmark.open(encoding="utf-8") as stream:
            html_report(json.load(stream), args.html_out)
        print("HTML report:", redact(str(args.html_out)))


if __name__ == "__main__":
    main()
