#!/usr/bin/env python3
"""PostToolUse hook for the Honeycomb MCP: logs, and optionally trims, tool results.

Mode is read on every call. A call made inside a subagent uses that agent's entry in `agent-modes.json`, keyed by
the hook input's `agent_type`; every other call uses the `mode` file next to this script, and `log` when neither is set:
- `log` (default) never changes the output; it records what `trim` would remove.
- `trim` drops each time-series chart and leaves a pointer to the untrimmed summary resource (largest saving).
- `compact` keeps each chart's header line plus its peak and low times, and the same pointer.
An unknown mode falls back to the next source and is noted in the log.
Both change the output via `updatedMCPToolOutput`. Any failure leaves the original output untouched (fail open).
"""

import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODE_FILE = HERE / "mode"
AGENT_MODES_FILE = HERE / "agent-modes.json"
LOG_FILE = HERE / "hook-log.jsonl"
LOG_MAX_BYTES = 200_000
LOG_KEEP_FILES = 5

TIME_SERIES = re.compile(r"^# Time Series\n.*?(?=^# |^---$|\Z)", re.MULTILINE | re.DOTALL)
SERIES_HEADER = re.compile(r"\[[^\]]* - [^\]]*\].*\bbuckets?\b")
BUCKET_SIZE = re.compile(r"(\d+)\s*(s|sec|min|m|h|hr|d|day)s?\s+buckets?\b")
RUN_PK = re.compile(r"^\s*query_run_pk:\s*\"?([\w-]+)\"?\s*$", re.MULTILINE)
QUERY_URL_TEAM = re.compile(r"query_url:\s*\"?https?://[^/\s]+/([\w-]+)/")
FULL_LABEL = re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})Z$")
TIME_LABEL = re.compile(r"^(\d{2}):(\d{2})Z$")
UNIT_SECONDS = {"s": 1, "sec": 1, "min": 60, "m": 60, "h": 3600, "hr": 3600, "d": 86400, "day": 86400}
PLOT_DOT = "·"
MAX_TIMES_LISTED = 3
DATASET_SEMANTICS = re.compile(r"^---\nDataset semantics:\n(?:[ \t].*(?:\n|\Z))*", re.MULTILINE)
RESULT_URLS = re.compile(r"^[ \t]*query_result_(?:json|image): .*(?:\n|\Z)", re.MULTILINE)
COLUMNS_TABLE = re.compile(
    r"^# Columns\n+\| Name \| Type \| Expression \| Description \| LastWritten \| SampleValues \|\n"
    r"\|(?: --- \|)+\n((?:\|.*\|(?:\n|\Z))+)",
    re.MULTILINE,
)
FOUND_COLUMNS_TABLE = re.compile(
    r"^# Columns\n+\| Name \| Type \| MetricInfo \| Description \| DatasetSlug \| LastWritten \|\n"
    r"\|(?: --- \|)+\n((?:\|.*\|(?:\n|\Z))+)",
    re.MULTILINE,
)


def bucket_seconds(header):
    match = BUCKET_SIZE.search(header)
    return int(match.group(1)) * UNIT_SECONDS[match.group(2)] if match else None


def tick_times(axis_line, label_line):
    """Maps tick columns on the x axis to the times printed under them."""
    ticks = [i for i, ch in enumerate(axis_line) if ch == "┬"]
    labels = label_line.split()
    if len(ticks) < 2 or len(labels) != len(ticks):
        return None
    points, day, previous = [], None, None
    for column, label in zip(ticks, labels):
        full, short = FULL_LABEL.match(label), TIME_LABEL.match(label)
        if full:
            day = datetime.strptime(full.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            hour, minute = int(full.group(2)), int(full.group(3))
        elif short and day is not None:
            hour, minute = int(short.group(1)), int(short.group(2))
        else:
            return None
        moment = day + timedelta(hours=hour, minutes=minute)
        if previous is not None and moment <= previous:
            day += timedelta(days=1)
            moment += timedelta(days=1)
        points.append((column, moment))
        previous = moment
    return points


def column_time(column, points, bucket):
    (c0, t0), (c1, t1) = points[0], points[-1]
    seconds = (t1 - t0).total_seconds() * (column - c0) / (c1 - c0)
    moment = t0 + timedelta(seconds=seconds)
    if bucket:
        epoch = moment.timestamp()
        moment = datetime.fromtimestamp(round(epoch / bucket) * bucket, tz=timezone.utc)
    return moment


def row_times(row, gutter, points, bucket, long_range):
    fmt = "%m-%dT%H:%MZ" if long_range else "%H:%MZ"
    times = []
    for column in (i for i, ch in enumerate(row) if ch == PLOT_DOT and i > gutter):
        label = column_time(column, points, bucket).strftime(fmt)
        if label not in times:
            times.append(label)
    if not times:
        return None
    listed = ", ".join(times[:MAX_TIMES_LISTED])
    return listed + (", ..." if len(times) > MAX_TIMES_LISTED else "")


def summarise_chart(header, lines):
    """Peak and low times of one ASCII chart, or None when its axis cannot be read."""
    value_rows = [line for line in lines if "┤" in line]
    axis_index = next((i for i, line in enumerate(lines) if "└" in line), None)
    if len(value_rows) < 2 or axis_index is None or axis_index + 1 >= len(lines):
        return None
    points = tick_times(lines[axis_index], lines[axis_index + 1])
    if not points:
        return None
    long_range = (points[-1][1] - points[0][1]) >= timedelta(days=1)
    bucket = bucket_seconds(header)
    parts = []
    for name, row in (("peak", value_rows[0]), ("low", value_rows[-1])):
        gutter = row.index("┤")
        value = row[:gutter].strip()
        times = row_times(row, gutter, points, bucket, long_range)
        if times:
            parts.append(f"{name} {value} ≈ {times}")
    return ", ".join(parts) or None


def split_charts(block):
    charts, current = [], None
    for line in block.splitlines():
        if SERIES_HEADER.search(line) and "┤" not in line:
            current = (line.strip(), [])
            charts.append(current)
        elif current is not None:
            current[1].append(line)
    return charts


def summary_pointer(text, server):
    run_pk = RUN_PK.search(text)
    if not run_pk:
        return "Full chart: re-run the query, or read its summary resource."
    team = QUERY_URL_TEAM.search(text)
    prefix = f"honeycomb://query-run/{team.group(1)}/" if team else "honeycomb://query-run/"
    source = f" from MCP server {server}" if server else ""
    return f"Full chart: read MCP resource {prefix}{run_pk.group(1)}/summary{source} (not trimmed)."


def omit_time_series(text, server=None):
    """Drops every ASCII chart, leaving a count of series and a pointer to the untrimmed charts."""

    def replace(match):
        blocks = re.findall(r"```[^\n]*\n(.*?)```", match.group(0), re.DOTALL)
        series = sum(len(split_charts(block)) for block in blocks)
        if not series:
            return ""
        return (
            f"# Time Series: {series} series omitted by hook. For trends or exact points, "
            + summary_pointer(text, server)[len("Full chart: "):]
            + "\n\n"
        )

    return TIME_SERIES.sub(replace, text)


def compact_time_series(text, server=None):
    """Replaces each ASCII chart with its header line plus peak and low times, keeping the trend readable."""

    def replace(match):
        section = match.group(0)
        blocks = re.findall(r"```[^\n]*\n(.*?)```", section, re.DOTALL)
        charts = [chart for block in blocks for chart in split_charts(block)]
        if not charts:
            return ""
        lines = ["# Time Series (chart trimmed by hook)"]
        for header, chart_lines in charts:
            lines.append(header)
            summary = summarise_chart(header, chart_lines)
            if summary:
                lines.append(f"  {summary}")
        lines.append(summary_pointer(text, server))
        return "\n".join(lines) + "\n\n"

    return TIME_SERIES.sub(replace, text)


def table_rows(body, width):
    """Splits a markdown table body into rows of `width` cells, or returns None if any row does not parse."""
    rows = []
    for line in body.splitlines():
        if "\\|" in line:
            return None
        cells = [cell.strip() for cell in line.strip()[1:-1].split(" | ")]
        if len(cells) != width:
            return None
        rows.append(cells)
    return rows


def keeps_every_value(rows, text):
    return all(not cell or cell in text for row in rows for cell in row)


def compact_columns_table(match):
    """Rewrites a get_dataset_columns table without losing any value, or returns it unchanged."""
    rows = table_rows(match.group(1), 6)
    if rows is None:
        return match.group(0)
    plain = {}
    detailed = []
    for name, kind, expression, description, last_written, samples in rows:
        if not (expression or description or samples):
            plain.setdefault((kind, last_written), []).append(name)
            continue
        lines = [f"{name} | {kind}" + (f" | written {last_written}" if last_written else "")]
        lines += [f"  {label}: {value}" for label, value in
                  (("desc", description), ("samples", samples), ("expr", expression)) if value]
        detailed.append("\n".join(lines))
    out = [f"# Columns ({len(rows)}, compacted by hook; every value kept)", "Plain columns, as type @ last written: names"]
    out += [f"{kind} @ {last or 'never'}: " + ", ".join(names) for (kind, last), names in plain.items()]
    if detailed:
        out += ["", "Columns with a description, samples or an expression:"] + detailed
    text = "\n".join(out) + "\n"
    return text if keeps_every_value(rows, text) else match.group(0)


def compact_found_columns_table(match):
    """Rewrites a find_columns table without losing any value, or returns it unchanged."""
    rows = table_rows(match.group(1), 6)
    if rows is None:
        return match.group(0)
    plain = {}
    detailed = []
    for name, kind, metric, description, datasets, last_written in rows:
        if not description:
            plain.setdefault((kind, metric, datasets, last_written), []).append(name)
            continue
        fields = [name, kind, metric, f"in {datasets}" if datasets else "", f"written {last_written}" if last_written else ""]
        detailed.append(" | ".join(f for f in fields if f) + f"\n  desc: {description}")
    out = [f"# Columns ({len(rows)}, compacted by hook; every value kept; groups in order of best match)",
           "Columns without a description, as type [metric info] in datasets @ last written: names"]
    for (kind, metric, datasets, last), names in plain.items():
        label = " ".join(part for part in (kind, metric, f"in {datasets}" if datasets else "") if part)
        out.append(f"{label} @ {last or 'never'}: " + ", ".join(names))
    if detailed:
        out += ["", "Columns with a description:"] + detailed
    text = "\n".join(out) + "\n"
    return text if keeps_every_value(rows, text) else match.group(0)


def compact_dataset_columns(text):
    return COLUMNS_TABLE.sub(compact_columns_table, text)


def compact_found_columns(text):
    return FOUND_COLUMNS_TABLE.sub(compact_found_columns_table, text)


CHART_RULES = {"log": omit_time_series, "trim": omit_time_series, "compact": compact_time_series}
MODES = tuple(CHART_RULES)
OTHER_RULES = [
    ("dataset_semantics", partial(DATASET_SEMANTICS.sub, "")),
    ("result_urls", partial(RESULT_URLS.sub, "")),
    ("dataset_columns", compact_dataset_columns),
    ("found_columns", compact_found_columns),
]


def agent_mode(agent_type):
    """Mode set for this subagent in agent-modes.json, or None when it has none."""
    if not agent_type:
        return None
    try:
        modes = json.loads(AGENT_MODES_FILE.read_text())
    except OSError:
        return None
    mode = modes.get(agent_type) if isinstance(modes, dict) else None
    return mode.strip() if isinstance(mode, str) else None


def read_mode(agent_type=None):
    """Returns (mode, source, notes): the subagent's mode from agent-modes.json, else the mode file, else log."""
    notes = []
    mode = None
    try:
        mode = agent_mode(agent_type)
    except ValueError:
        notes.append("agent-modes.json is not valid JSON")
    if mode in MODES:
        return mode, "agent", notes
    if mode:
        notes.append(f"unknown mode {mode!r} for agent {agent_type!r}")
    try:
        mode = MODE_FILE.read_text().strip()
    except OSError:
        return "log", "default", notes
    if mode in MODES:
        return mode, "file", notes
    if mode:
        notes.append(f"unknown mode {mode!r} in mode file")
    return "log", "default", notes


def server_name(tool_name):
    parts = (tool_name or "").split("__")
    return parts[1] if len(parts) >= 3 and parts[0] == "mcp" else None


def trim_text(text, removed, chart_rule, server):
    rules = [("time_series", partial(chart_rule, server=server))] + OTHER_RULES
    for name, rule in rules:
        before = len(text)
        text = rule(text)
        removed[name] = removed.get(name, 0) + before - len(text)
    return re.sub(r"\n{3,}", "\n\n", text)


def trim_blocks(blocks, removed, chart_rule, server):
    trimmed = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            trimmed.append({**block, "text": trim_text(block["text"], removed, chart_rule, server)})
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


def trim_response(response, removed, chart_rule, server):
    """Returns (original_text_chars, trimmed_output) or None when the shape is not recognised."""
    if isinstance(response, str):
        return len(response), trim_text(response, removed, chart_rule, server)
    if isinstance(response, list):
        return text_length(response), trim_blocks(response, removed, chart_rule, server)
    if isinstance(response, dict) and isinstance(response.get("content"), list):
        return text_length(response["content"]), trim_blocks(response["content"], removed, chart_rule, server)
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
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "mode": "log"}
    try:
        payload = json.load(sys.stdin)
        response = payload.get("tool_response")
        agent_type = payload.get("agent_type")
        mode, source, notes = read_mode(agent_type)
        entry.update(
            mode=mode,
            mode_source=source,
            session_id=payload.get("session_id"),
            agent_id=payload.get("agent_id"),
            agent_type=agent_type,
            tool_name=payload.get("tool_name"),
            shape=describe_shape(response),
        )
        if notes:
            entry["mode_notes"] = notes
        removed = {}
        chart_rule = CHART_RULES.get(entry["mode"], omit_time_series)
        result = trim_response(response, removed, chart_rule, server_name(payload.get("tool_name")))
        if result is None:
            entry["applied"] = False
            entry["note"] = "unrecognised shape"
            log(entry)
            return
        original_chars, trimmed = result
        trimmed_chars = text_length(trimmed)
        changed = trimmed_chars < original_chars
        entry.update(original_chars=original_chars, trimmed_chars=trimmed_chars, removed=removed)
        entry["applied"] = entry["mode"] in ("trim", "compact") and changed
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
