import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "trim_honeycomb.py"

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

    def test_trim_mode_keeps_results_and_drops_noise(self):
        out = json.loads(self.run_hook(self.payload([{"type": "text", "text": SAMPLE}]), mode="trim"))
        text = out["hookSpecificOutput"]["updatedMCPToolOutput"][0]["text"]
        self.assertIn("| 42 | api |", text)
        self.assertIn("query_run_pk: ab-123", text)
        self.assertIn("query_url:", text)
        self.assertNotIn("# Time Series", text)
        self.assertNotIn("Dataset semantics", text)
        self.assertNotIn("query_result_json", text)

    def test_string_response_is_trimmed(self):
        out = json.loads(self.run_hook(self.payload(SAMPLE), mode="trim"))
        self.assertNotIn("# Time Series", out["hookSpecificOutput"]["updatedMCPToolOutput"])

    def test_log_mode_is_the_default_and_changes_nothing(self):
        self.assertEqual(self.run_hook(self.payload(SAMPLE)), "")
        entry = json.loads((self.dir / "hook-log.jsonl").read_text().splitlines()[-1])
        self.assertEqual(entry["mode"], "log")
        self.assertFalse(entry["applied"])
        self.assertGreater(entry["original_chars"], entry["trimmed_chars"])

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


if __name__ == "__main__":
    unittest.main()
