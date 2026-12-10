#!/usr/bin/env python3
"""PostToolUse hook for the Honeycomb MCP: logs, and optionally trims, tool results.

Mode is read from the `mode` file next to this script on every call: `log` (default) never changes the output,
`trim` replaces it via `updatedMCPToolOutput`. Any failure leaves the original output untouched (fail open).
"""

import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODE_FILE = HERE / "mode"
LOG_FILE = HERE / "hook-log.jsonl"
LOG_MAX_BYTES = 200_000
LOG_KEEP_FILES = 5

TIME_SERIES = re.compile(r"^# Time Series\n.*?(?=^# |^---$|\Z)", re.MULTILINE | re.DOTALL)
DATASET_SEMANTICS = re.compile(r"^---\nDataset semantics:\n(?:[ \t].*(?:\n|\Z))*", re.MULTILINE)
RESULT_URLS = re.compile(r"^[ \t]*query_result_(?:json|image): .*(?:\n|\Z)", re.MULTILINE)

RULES = [
    ("time_series", TIME_SERIES),
    ("dataset_semantics", DATASET_SEMANTICS),
    ("result_urls", RESULT_URLS),
]


def read_mode():
    try:
        return MODE_FILE.read_text().strip() or "log"
    except OSError:
        return "log"


def trim_text(text, removed):
    for name, pattern in RULES:
        before = len(text)
        text = pattern.sub("", text)
        removed[name] = removed.get(name, 0) + before - len(text)
    return re.sub(r"\n{3,}", "\n\n", text)


def trim_blocks(blocks, removed):
    trimmed = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            trimmed.append({**block, "text": trim_text(block["text"], removed)})
        else:
            trimmed.append(block)
    return trimmed


def text_length(value):
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(len(b.get("text", "")) for b in value if isinstance(b, dict) and isinstance(b.get("text"), str))
    return 0


def describe_shape(response):
    if isinstance(response, str):
        return "string"
    if isinstance(response, list):
        types = sorted({b.get("type", "?") if isinstance(b, dict) else type(b).__name__ for b in response})
        return "list[" + ",".join(types) + "]"
    if isinstance(response, dict):
        return "dict{" + ",".join(sorted(response.keys())) + "}"
    return type(response).__name__


def trim_response(response, removed):
    """Returns (original_text_chars, trimmed_output) or None when the shape is not recognised."""
    if isinstance(response, str):
        return len(response), trim_text(response, removed)
    if isinstance(response, list):
        return text_length(response), trim_blocks(response, removed)
    if isinstance(response, dict) and isinstance(response.get("content"), list):
        return text_length(response["content"]), trim_blocks(response["content"], removed)
    return None


def rotated(n):
    return LOG_FILE.with_name(f"{LOG_FILE.name}.{n}")


def rotate_log():
    try:
        if LOG_FILE.stat().st_size < LOG_MAX_BYTES:
            return
        oldest = rotated(LOG_KEEP_FILES - 1)
        if oldest.exists():
            oldest.unlink()
        for n in range(LOG_KEEP_FILES - 2, 0, -1):
            if rotated(n).exists():
                rotated(n).replace(rotated(n + 1))
        LOG_FILE.replace(rotated(1))
    except OSError:
        pass


def log(entry):
    rotate_log()
    with LOG_FILE.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def main():
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "mode": read_mode()}
    try:
        payload = json.load(sys.stdin)
        response = payload.get("tool_response")
        entry.update(
            session_id=payload.get("session_id"),
            tool_name=payload.get("tool_name"),
            shape=describe_shape(response),
        )
        removed = {}
        result = trim_response(response, removed)
        if result is None:
            entry["applied"] = False
            entry["note"] = "unrecognised shape"
            log(entry)
            return
        original_chars, trimmed = result
        trimmed_chars = text_length(trimmed)
        changed = trimmed_chars < original_chars
        entry.update(original_chars=original_chars, trimmed_chars=trimmed_chars, removed=removed)
        entry["applied"] = entry["mode"] == "trim" and changed
        log(entry)
        if entry["applied"]:
            output = {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedMCPToolOutput": trimmed}}
            json.dump(output, sys.stdout)
    except Exception as exc:
        entry["applied"] = False
        entry["error"] = repr(exc)
        try:
            log(entry)
        except OSError:
            pass


if __name__ == "__main__":
    main()
    sys.exit(0)
