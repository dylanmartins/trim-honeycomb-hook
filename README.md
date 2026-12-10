# trim-honeycomb-hook

A Claude Code `PostToolUse` hook that makes Honeycomb MCP results smaller before Claude reads them.

Honeycomb's MCP `run_query` returns a results table plus ASCII time-series charts, a "Dataset semantics" block and
signed download URLs. The charts are most of the text (about 85% of a typical result), and Claude rarely needs them to
answer. Every character of a tool result is added to the conversation and re-read on every later request, so this
noise costs tokens for the rest of the session.

The hook:

- replaces each ASCII chart in the `# Time Series` section with its header line (min, max, last value, bucket size),
  the approximate times of the peak and the low, and a pointer to the query's summary resource, which still holds the
  full chart,
- removes the `Dataset semantics:` block,
- removes the `query_result_json` and `query_result_image` URL lines.

It keeps the results table, metadata, `query_url`, `query_run_pk` and any non-text blocks (resource links).

### Why the charts are summarised, not dropped

The results table is aggregated over the whole time window, so the chart is the only place a `run_query` result shows
change over time. Dropping it silently means Claude cannot answer "when did errors start?" or "was there a spike after
the deploy?" from the result, and does not know the data was there. The summary keeps that answer in about 250
characters instead of about 2,000 per chart:

```
# Time Series (chart trimmed by hook)
COUNT [757 - 15976] last 2685 (partial: 10min41s of 15min), 15min buckets
  peak 15976 ≈ 11:00Z, low 757 ≈ 06:15Z, 07:15Z
Full chart: read MCP resource honeycomb://query-run/example-team/ab-456/summary
```

Times are read from the chart's x axis and rounded to the nearest bucket, so they are accurate to about one bucket. If
the axis cannot be read, only the header line is kept. Reading an MCP resource is not a `mcp__` tool call, so the hook
does not trim the full chart when Claude asks for it.

## Evidence

The numbers below were measured when the hook still dropped the charts completely; the summary adds back about 250
characters per chart.

Measured with Claude Code's OpenTelemetry telemetry (per-request `input_tokens`, `cache_creation_tokens`, `cost_usd`).
The same 5 `run_query` calls (fixed past time window, so the results never change) were run in parallel, 4 times without
the hook and 5 times with it.

| | Without hook | With hook | Change |
|---|---|---|---|
| Characters returned by the 5 calls | about 84,000 | about 5,800 | -93% |
| Tokens added to the context per set of 5 | about 27,100 | about 6,200 | -77% |
| Cost per set of 5 (similar context size) | about $0.26 to $0.30 | about $0.07 to $0.08 | -72% |

- The runs within each group were within about 200 tokens of each other.
- Cost also includes re-reading the whole conversation on each request, so it is only comparable between runs at a
  similar context size. Compare runs on tokens added.
- Claude Code's telemetry records the tool result size before hooks run, so `tool_result_size_bytes` does not drop.

## Install

```sh
mkdir -p ~/.claude/hooks/honeycomb-trim
cp trim_honeycomb.py ~/.claude/hooks/honeycomb-trim/
echo trim > ~/.claude/hooks/honeycomb-trim/mode
```

Add this to `~/.claude/settings.json` (merge it with any `hooks` you already have):

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "mcp__honeycomb__.*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 ~/.claude/hooks/honeycomb-trim/trim_honeycomb.py",
            "timeout": 30
          }
        ]
      }
    ]
  }
}
```

Set `matcher` to your Honeycomb MCP server's tool prefix. MCP tools are named `mcp__<server>__<tool>`, so a server
registered as `honeycomb` is `mcp__honeycomb__.*`. A claude.ai connector shows up as `mcp__claude_ai_<Name>__.*`. To
cover several, use an alternation such as `mcp__(honeycomb|claude_ai_Honeycomb)__.*`.

Claude Code reloads settings automatically; new tool calls use the hook straight away.

## Modes

The `mode` file next to the script is read on every call, so switching needs no restart.

- `log` (the default when the file is missing): records sizes only, Claude sees the original output.
- `trim`: Claude sees the trimmed output.

```sh
echo log  > ~/.claude/hooks/honeycomb-trim/mode
echo trim > ~/.claude/hooks/honeycomb-trim/mode
```

Starting in `log` mode is a safe way to see how much a server's results would shrink before turning trimming on.

## Log

Each call appends one JSON line to `hook-log.jsonl` with the mode, tool name, response shape, original and trimmed
character counts, characters removed per rule and whether the output was replaced.

The log has a fixed size. At 200 KB (about 600 calls) it rotates into `hook-log.jsonl.1` to `.4` and the oldest file is
deleted, so it never uses more than about 1 MB. Change `LOG_MAX_BYTES` and `LOG_KEEP_FILES` at the top of the script.

Summarise one session across all log files:

```sh
cd ~/.claude/hooks/honeycomb-trim
python3 -c "import json,sys,glob;r=[json.loads(l) for f in glob.glob('hook-log.jsonl*') for l in open(f) if sys.argv[1] in l];o=sum(x.get('original_chars',0) for x in r);t=sum(x.get('trimmed_chars',0) for x in r);print(len(r),'calls',o,'->',t,'chars',round(100*(o-t)/max(o,1)),'% removable')" <session-id>
```

## Safety

The hook fails open. Invalid input, an unknown response shape or any error is logged and the original output is kept,
and it always exits 0, so it never blocks a tool call. It only changes text blocks it recognises.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Uninstall

Remove the `PostToolUse` entry from `~/.claude/settings.json` and delete `~/.claude/hooks/honeycomb-trim/`.
