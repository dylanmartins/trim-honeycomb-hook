import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "trim_honeycomb.py"
REAL_CHART = (Path(__file__).resolve().parent / "fixtures" / "run_query_time_series.md").read_text()

SAMPLE = """# Results

| count | service.name |
| --- | --- |
| 42 | api |


# Time Series

```
count - api [1 - 9] last 3, 1h buckets
9┤   ·
 │  · ·
1┤·     ·
```

---
Metadata:
  query_result_image: "https://example.invalid/img/abc"
  query_result_json: "https://example.invalid/json/abc"
  query_run_pk: ab-123
  query_url: "https://example.invalid/result/ab-123"
---
Dataset semantics:
  kind: events (tracing)
  notes:
    - Each row is a span.
"""


class TrimHoneycombTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        shutil.copy(SCRIPT, self.dir / "trim_honeycomb.py")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def run_hook(self, payload, mode=None):
        if mode:
            (self.dir / "mode").write_text(mode)
        result = subprocess.run(
            [sys.executable, str(self.dir / "trim_honeycomb.py")],
            input=payload if isinstance(payload, str) else json.dumps(payload),
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)
        return result.stdout

    def payload(self, response):
        return {"session_id": "s1", "tool_name": "mcp__honeycomb__run_query", "tool_response": response}

    def output(self, response, mode, tool_name="mcp__honeycomb__run_query"):
        payload = {**self.payload(response), "tool_name": tool_name}
        return json.loads(self.run_hook(payload, mode=mode))["hookSpecificOutput"]["updatedMCPToolOutput"]

    def test_trim_mode_keeps_results_and_drops_noise(self):
        text = self.output([{"type": "text", "text": SAMPLE}], "trim")[0]["text"]
        self.assertIn("| 42 | api |", text)
        self.assertIn("query_run_pk: ab-123", text)
        self.assertIn("query_url:", text)
        self.assertNotIn("count - api [1 - 9]", text)
        self.assertNotIn("9┤", text)
        self.assertNotIn("Dataset semantics", text)
        self.assertNotIn("query_result_json", text)

    def test_trim_mode_counts_the_series_and_points_to_the_summary(self):
        text = self.output([{"type": "text", "text": REAL_CHART}], "trim")[0]["text"]
        self.assertIn(
            "# Time Series: 1 series omitted by hook. For trends or exact points, read MCP resource "
            "honeycomb://query-run/example-team/ab-456/summary from MCP server honeycomb (not trimmed).",
            text,
        )
        self.assertNotIn("COUNT [757 - 15976]", text)
        self.assertNotIn("peak", text)

    def test_pointer_names_the_server_from_the_tool_name(self):
        text = self.output([{"type": "text", "text": REAL_CHART}], "trim", "mcp__my_hc__run_query")[0]["text"]
        self.assertIn("/summary from MCP server my_hc (not trimmed).", text)

    def test_string_response_is_trimmed(self):
        text = self.output(SAMPLE, "trim")
        self.assertIn("1 series omitted by hook", text)
        self.assertNotIn("9┤", text)

    def test_dict_content_response_is_trimmed(self):
        text = self.output({"content": [{"type": "text", "text": SAMPLE}]}, "trim")[0]["text"]
        self.assertNotIn("9┤", text)

    def test_unknown_shape_fails_open(self):
        self.assertEqual(self.run_hook(self.payload({"other": 1}), mode="trim"), "")
        entry = json.loads((self.dir / "hook-log.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["note"], "unrecognised shape")

    def test_compact_mode_keeps_the_chart_header(self):
        text = self.output([{"type": "text", "text": SAMPLE}], "compact")[0]["text"]
        self.assertIn("count - api [1 - 9] last 3, 1h buckets", text)
        self.assertNotIn("9┤", text)
        self.assertNotIn("Dataset semantics", text)

    def test_log_mode_is_the_default_and_changes_nothing(self):
        self.assertEqual(self.run_hook(self.payload(SAMPLE)), "")
        entry = json.loads((self.dir / "hook-log.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["mode"], "log")
        self.assertFalse(entry["applied"])
        self.assertGreater(entry["original_chars"], entry["trimmed_chars"])

    def compact_text(self, text):
        return self.output([{"type": "text", "text": text}], "compact")[0]["text"]

    def test_chart_is_replaced_by_its_header_and_peak_and_low_times(self):
        text = self.compact_text(REAL_CHART)
        self.assertIn("COUNT [757 - 15976] last 2685 (partial: 10min41s of 15min), 15min buckets", text)
        self.assertIn("peak 15976 ≈ 11:00Z", text)
        self.assertIn("low 757 ≈ 06:15Z, 07:15Z", text)
        self.assertNotIn("┤", text)
        self.assertNotIn("Each point is one bucket", text)
        self.assertLess(len(text), len(REAL_CHART) / 3)

    def test_pointer_names_the_summary_resource_of_this_run(self):
        text = self.compact_text(REAL_CHART)
        self.assertIn(
            "Full chart: read MCP resource honeycomb://query-run/example-team/ab-456/summary"
            " from MCP server honeycomb (not trimmed).",
            text,
        )

    def test_pointer_without_run_pk_still_says_where_the_chart_is(self):
        text = self.compact_text(REAL_CHART.split("---\nMetadata:")[0])
        self.assertIn("Full chart: re-run the query, or read its summary resource.", text)

    def test_every_series_keeps_its_own_summary(self):
        chart = REAL_CHART.split("```\n")[1]
        second = chart.replace("COUNT [757 - 15976] last 2685", "P99(duration_ms) [757 - 15976] last 12")
        text = self.compact_text(REAL_CHART.replace(chart, chart + second))
        self.assertIn("COUNT [757 - 15976] last 2685", text)
        self.assertIn("P99(duration_ms) [757 - 15976] last 12", text)
        self.assertEqual(text.count("peak 15976 ≈ 11:00Z"), 2)

    def test_unreadable_axis_keeps_the_header_without_times(self):
        text = self.compact_text(REAL_CHART.replace("2026-12-10T08:00Z", "Dec 10 08:00"))
        self.assertIn("COUNT [757 - 15976] last 2685", text)
        self.assertNotIn("peak", text)
        self.assertNotIn("┤", text)

    def test_axis_crossing_midnight_moves_to_the_next_day(self):
        text = self.compact_text(
            REAL_CHART.replace("2026-12-10T08:00Z", "2026-12-10T22:00Z")
            .replace("10:00Z", "00:00Z")
            .replace("12:00Z", "02:00Z")
        )
        self.assertIn("peak 15976 ≈ 01:00Z", text)

    def test_log_mode_changes_nothing_when_set(self):
        self.assertEqual(self.run_hook(self.payload(SAMPLE), mode="log"), "")

    def test_non_text_blocks_are_kept(self):
        link = {"type": "resource_link", "uri": "honeycomb://query-run/x"}
        out = json.loads(self.run_hook(self.payload([{"type": "text", "text": SAMPLE}, link]), mode="trim"))
        self.assertIn(link, out["hookSpecificOutput"]["updatedMCPToolOutput"])

    def test_invalid_input_fails_open(self):
        self.assertEqual(self.run_hook("not json", mode="trim"), "")

    def test_log_rotates_into_at_most_five_files(self):
        script = self.dir / "trim_honeycomb.py"
        script.write_text(script.read_text().replace("LOG_MAX_BYTES = 200_000", "LOG_MAX_BYTES = 500"))
        for _ in range(30):
            self.run_hook(self.payload(SAMPLE), mode="trim")
        logs = sorted(p.name for p in self.dir.glob("hook-log.jsonl*"))
        self.assertEqual(logs, ["hook-log.jsonl"] + [f"hook-log.jsonl.{n}" for n in range(1, 5)])
        self.assertTrue(all(p.stat().st_size < 1000 for p in self.dir.glob("hook-log.jsonl*")))


if __name__ == "__main__":
    unittest.main()
