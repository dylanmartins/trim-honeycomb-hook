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

COLUMNS = """# Columns

| Name | Type | Expression | Description | LastWritten | SampleValues |
| --- | --- | --- | --- | --- | --- |
| event.name | string |  | Identifies the class of event.<br> | 2026-12-20T23:10:00Z | api_request, tool_result |
| service.name | string |  |  | 2026-12-20T23:10:00Z |  |
| app.version | string |  |  | 2026-12-20T23:10:00Z |  |
| cost_usd | float |  |  | 2026-12-20T22:20:00Z |  |
| cost | derived | $cost_usd | cost in usd |  |  |

---
Metadata:
  dataset: example
  total_items: 5
"""
COLUMN_VALUES = ["event.name", "Identifies the class of event.<br>", "api_request, tool_result", "service.name",
                 "app.version", "cost_usd", "2026-12-20T22:20:00Z", "cost", "derived", "$cost_usd", "cost in usd"]

FOUND_COLUMNS = """# Columns

| Name | Type | MetricInfo | Description | DatasetSlug | LastWritten |
| --- | --- | --- | --- | --- | --- |
| requests_total | float | sum(cumulative,monotonic) |  | example-metrics | 2026-12-20T23:10:00Z |
| request.size | integer |  |  | shop-api | 2026-12-20T23:10:00Z |
| errors_total | float | sum(cumulative,monotonic) |  | example-metrics | 2026-12-20T23:10:00Z |
| request.id | string |  | Unique id of the request. | shop-api, cart-api | 2026-12-19T10:00:00Z |
| request.bytes | integer |  |  | shop-api | 2026-12-20T23:10:00Z |
| request.rate | calculated |  |  | shop-api |  |

---
Metadata:
  find_input: request
  total_items: 6
"""
FOUND_COLUMN_VALUES = {cell.strip() for line in FOUND_COLUMNS.splitlines()[4:10] for cell in line.strip("|").split("|")} - {""}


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

    def last_log_entry(self):
        return json.loads((self.dir / "hook-log.jsonl").read_text().splitlines()[-1])

    def agent_payload(self, agent_type):
        return {**self.payload(SAMPLE), "agent_id": "a1", "agent_type": agent_type}

    def write_agent_modes(self, content):
        (self.dir / "agent-modes.json").write_text(content if isinstance(content, str) else json.dumps(content))

    def test_subagent_uses_its_own_mode(self):
        self.write_agent_modes({"honeycomb-trends": "compact"})
        out = json.loads(self.run_hook(self.agent_payload("honeycomb-trends"), mode="trim"))
        self.assertIn("count - api [1 - 9] last 3, 1h buckets", out["hookSpecificOutput"]["updatedMCPToolOutput"])
        entry = self.last_log_entry()
        self.assertEqual((entry["mode"], entry["mode_source"]), ("compact", "agent"))
        self.assertEqual((entry["agent_id"], entry["agent_type"]), ("a1", "honeycomb-trends"))

    def test_subagent_without_an_entry_uses_the_mode_file(self):
        self.write_agent_modes({"honeycomb-trends": "compact"})
        out = json.loads(self.run_hook(self.agent_payload("Explore"), mode="trim"))
        self.assertIn("1 series omitted by hook", out["hookSpecificOutput"]["updatedMCPToolOutput"])
        self.assertEqual(self.last_log_entry()["mode_source"], "file")

    def test_main_session_ignores_agent_modes(self):
        self.write_agent_modes({"honeycomb-trends": "compact"})
        self.run_hook(self.payload(SAMPLE), mode="trim")
        entry = self.last_log_entry()
        self.assertEqual((entry["mode"], entry["mode_source"], entry["agent_type"]), ("trim", "file", None))

    def test_subagent_can_turn_trimming_off(self):
        self.write_agent_modes({"raw-charts": "log"})
        self.assertEqual(self.run_hook(self.agent_payload("raw-charts"), mode="trim"), "")
        self.assertEqual(self.last_log_entry()["mode_source"], "agent")

    def test_unknown_agent_mode_falls_back_to_the_mode_file(self):
        self.write_agent_modes({"honeycomb-trends": "compactt"})
        self.run_hook(self.agent_payload("honeycomb-trends"), mode="trim")
        entry = self.last_log_entry()
        self.assertEqual((entry["mode"], entry["mode_source"]), ("trim", "file"))
        self.assertIn("unknown mode 'compactt' for agent 'honeycomb-trends'", entry["mode_notes"])

    def test_invalid_agent_modes_file_falls_back_to_the_mode_file(self):
        self.write_agent_modes("{not json")
        self.run_hook(self.agent_payload("honeycomb-trends"), mode="trim")
        entry = self.last_log_entry()
        self.assertEqual((entry["mode"], entry["mode_source"]), ("trim", "file"))
        self.assertIn("agent-modes.json is not valid JSON", entry["mode_notes"])

    def test_unknown_mode_file_value_falls_back_to_log(self):
        self.assertEqual(self.run_hook(self.payload(SAMPLE), mode="trimm"), "")
        entry = self.last_log_entry()
        self.assertEqual((entry["mode"], entry["mode_source"]), ("log", "default"))
        self.assertIn("unknown mode 'trimm' in mode file", entry["mode_notes"])

    def test_dataset_columns_are_compacted_without_losing_values(self):
        text = self.output([{"type": "text", "text": COLUMNS}], "trim", "mcp__honeycomb__get_dataset_columns")[0]["text"]
        self.assertIn("string @ 2026-12-20T23:10:00Z: service.name, app.version", text)
        self.assertIn("float @ 2026-12-20T22:20:00Z: cost_usd", text)
        self.assertIn("cost | derived\n  desc: cost in usd\n  expr: $cost_usd", text)
        for value in COLUMN_VALUES:
            self.assertIn(value, text)
        self.assertIn("total_items: 5", text)
        self.assertNotIn("| --- |", text)

    def test_dataset_columns_table_that_does_not_parse_is_kept(self):
        broken = COLUMNS.replace("| cost_usd | float |", "| cost_usd | float | extra |")
        stdout = self.run_hook(
            {**self.payload([{"type": "text", "text": broken}]), "tool_name": "mcp__honeycomb__get_dataset_columns"},
            mode="trim",
        )
        self.assertEqual(stdout, "")

    def test_dataset_columns_are_unchanged_in_log_mode(self):
        payload = {**self.payload([{"type": "text", "text": COLUMNS}]), "tool_name": "mcp__honeycomb__get_dataset_columns"}
        self.assertEqual(self.run_hook(payload, mode="log"), "")

    def test_found_columns_are_compacted_without_losing_values(self):
        text = self.output([{"type": "text", "text": FOUND_COLUMNS}], "trim", "mcp__honeycomb__find_columns")[0]["text"]
        self.assertIn("float sum(cumulative,monotonic) in example-metrics @ 2026-12-20T23:10:00Z: requests_total, errors_total", text)
        self.assertIn("integer in shop-api @ 2026-12-20T23:10:00Z: request.size, request.bytes", text)
        self.assertIn("calculated in shop-api @ never: request.rate", text)
        self.assertIn("request.id | string | in shop-api, cart-api | written 2026-12-19T10:00:00Z\n  desc: Unique id of the request.", text)
        for value in FOUND_COLUMN_VALUES:
            self.assertIn(value, text)
        self.assertIn("total_items: 6", text)
        self.assertNotIn("| --- |", text)

    def test_found_columns_table_that_does_not_parse_is_kept(self):
        for broken in (FOUND_COLUMNS.replace("| request.size | integer |", "| request.size | integer | extra |"),
                       FOUND_COLUMNS.replace("Unique id of the request.", "Unique id \\| of the request.")):
            stdout = self.run_hook(
                {**self.payload([{"type": "text", "text": broken}]), "tool_name": "mcp__honeycomb__find_columns"},
                mode="trim",
            )
            self.assertEqual(stdout, "")

    def test_found_columns_are_unchanged_in_log_mode(self):
        payload = {**self.payload([{"type": "text", "text": FOUND_COLUMNS}]), "tool_name": "mcp__honeycomb__find_columns"}
        self.assertEqual(self.run_hook(payload, mode="log"), "")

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
