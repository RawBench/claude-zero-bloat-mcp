import json
import tempfile
import unittest
from pathlib import Path

from mcp_bloat_doctor import (
    cache_usage,
    html_report,
    observed_tool_collisions,
    redact,
    scan_logs,
    server_overlaps,
)


class DoctorTests(unittest.TestCase):
    def test_duplicate_message_ids_are_counted_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            message = {
                "message": {
                    "id": "message-1",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tool-1",
                            "content": "x" * 400,
                        }
                    ],
                }
            }
            path.write_text(json.dumps(message) + "\n" + json.dumps(message) + "\n")
            result = scan_logs(Path(tmp))
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["chars"], 400)

    def test_same_tool_result_logged_twice_counts_once_and_names_its_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            call = {
                "message": {
                    "id": "m1",
                    "content": [
                        {"type": "tool_use", "id": "t1", "name": "mcp__docs__fetch"}
                    ],
                }
            }
            result = {
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t1", "content": "x" * 800}
                    ]
                }
            }
            lines = [call, result, result]
            (Path(tmp) / "session.jsonl").write_text(
                "\n".join(json.dumps(line) for line in lines)
            )
            found = scan_logs(Path(tmp))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["tool"], "mcp__docs__fetch")

    def test_server_name_overlap_is_identified_as_inferred(self):
        overlaps = server_overlaps({"search-web": {}, "search-docs": {}, "fetch": {}})
        self.assertCountEqual(overlaps["search"], ["search-web", "search-docs"])
        self.assertNotIn("fetch", overlaps)

    def test_home_path_is_redacted(self):
        self.assertEqual(redact(str(Path.home()) + "/project"), "~/project")

    def test_observed_collision_uses_tool_names_in_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            messages = [
                {
                    "message": {
                        "id": str(i),
                        "content": [{"type": "tool_use", "name": name}],
                    }
                }
                for i, name in enumerate(
                    ("mcp__web__search", "mcp__docs__search", "mcp__web__fetch")
                )
            ]
            path.write_text("\n".join(json.dumps(message) for message in messages))
            self.assertEqual(
                observed_tool_collisions(Path(tmp)), {"search": ["docs", "web"]}
            )

    def test_cache_usage_deduplicates_streamed_message_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            initial = {
                "message": {"id": "same", "usage": {"cache_read_input_tokens": 5}}
            }
            final = {
                "message": {
                    "id": "same",
                    "usage": {
                        "cache_read_input_tokens": 12,
                        "cache_creation_input_tokens": 9,
                    },
                }
            }
            path.write_text(json.dumps(initial) + "\n" + json.dumps(final))
            self.assertEqual(
                cache_usage(Path(tmp)),
                {"cache_read_input_tokens": 12, "cache_creation_input_tokens": 9},
            )

    def test_html_report_labels_the_three_measured_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.html"
            html_report(
                {
                    "valid_for_comparison": True,
                    "runs": {
                        "A": {"total_all_tokens": 100},
                        "B": {"total_all_tokens": 50},
                        "C": {"total_all_tokens": 75},
                    },
                },
                path,
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn("Raw MCP", text)
            self.assertIn("Raw CLI", text)
            self.assertIn("Vault MCP", text)
            self.assertIn("100", text)


if __name__ == "__main__":
    unittest.main()
