# trim-honeycomb-hook

A Claude Code `PostToolUse` hook that makes Honeycomb MCP results smaller before Claude reads them.

Honeycomb's MCP `run_query` returns a results table plus ASCII time-series charts, a "Dataset semantics" block and
signed download URLs. The charts are most of the text (about 85% of a typical result), and Claude rarely needs them to
answer. Every character of a tool result is added to the conversation and re-read on every later request, so this
noise costs tokens for the rest of the session.

## What it does

In every mode that changes the output, the hook:

- removes the `Dataset semantics:` block,
- removes the `query_result_json` and `query_result_image` URL lines,
- handles the `# Time Series` section as the mode says (below).
- rewrites a `get_dataset_columns` schema table into a shorter form that keeps every value: columns with only a
  name, type and last-written time are listed together on one line per type and time, and the others keep their
  description, sample values and expression whole. If the table does not parse cleanly, it is left as it is.
- does the same for a `find_columns` table: columns without a description are grouped by type, metric info, datasets
  and last-written time, in order of best match, and the others keep every value whole.

It keeps the results table, metadata, `query_url`, `query_run_pk` and any non-text blocks (resource links).

## Modes

The `mode` file next to the script is read on every call, so switching needs no restart.

| Mode | Charts | Saving on the query results | Best for |
|---|---|---|---|
| `log` (default when the file is missing) | unchanged, sizes are only logged | none | seeing what would be removed |
| `trim` (recommended) | dropped, one pointer line left | 76% | most use |
| `compact` | header plus peak and low times, and the pointer | 57% | sessions that mostly ask about trends |

`trim` leaves one line in place of all the charts:

```
# Time Series: 5 series omitted by hook. For trends or exact points, read MCP resource honeycomb://query-run/example-team/ab-456/summary from MCP server honeycomb (not trimmed).
```

`compact` keeps each chart's header and the approximate times of its peak and low:

```
# Time Series (chart trimmed by hook)
COUNT [757 - 15976] last 2685 (partial: 10min41s of 15min), 15min buckets
  peak 15976 ≈ 11:00Z, low 757 ≈ 06:15Z, 07:15Z
Full chart: read MCP resource honeycomb://query-run/example-team/ab-456/summary from MCP server honeycomb (not trimmed).
```

The server name in the pointer comes from the tool name (`mcp__<server>__<tool>`). Reading an MCP resource is not a
tool call the hook matches, so the summary resource always returns the full chart. `get_query_results` is matched,
so its output is trimmed too.

In `compact`, times are read from the chart's x axis and rounded to the nearest bucket, so they are accurate to about
one bucket. If the axis cannot be read, only the header line is kept.

```sh
echo log     > ~/.claude/hooks/honeycomb-trim/mode
echo trim    > ~/.claude/hooks/honeycomb-trim/mode
echo compact > ~/.claude/hooks/honeycomb-trim/mode
```

Starting in `log` mode is a safe way to see how much a server's results would shrink before turning trimming on.

An unknown mode is ignored: the hook falls back to `log` and notes the bad value in the log.

### A mode per agent

Subagents can use a different mode from the rest of the session. A common setup is `trim` for everything and `compact`
for an agent that answers trend questions, so it reads peaks and lows without an extra call.

When a subagent makes the tool call, Claude Code adds its name to the hook input as `agent_type` (for example
`Explore`, or the `name` of an agent in `.claude/agents/`). The hook looks that name up in `agent-modes.json` next to
the script:

```json
{
  "honeycomb-trends": "compact",
  "Explore": "trim"
}
```

The mode is chosen in this order:

1. the subagent's entry in `agent-modes.json`,
2. the `mode` file,
3. `log`.

The main session has no `agent_type`, so it always uses the `mode` file. The file is read on every call, like `mode`,
and is optional. An agent can also be set to `log` to see its charts untouched.

Use this file rather than a `hooks:` entry in the agent's frontmatter. Frontmatter hooks run alongside the global
one, so both would try to replace the same result.

## Evidence

Measured with Claude Code's OpenTelemetry telemetry (per-request `input_tokens`, `cache_creation_tokens`, `cost_usd`)
and headless benchmark sessions: each run is a fresh `claude -p` session with the same model (Sonnet) that makes the
same 5 `run_query` calls in parallel. The calls use a fixed past time window, so the results never change. 5 runs per
mode (one `trim` run that made no calls is left out).

### The request that receives the 5 results

| Mode | Tokens added (mean, min to max) | Saving | Cost |
|---|---|---|---|
| `log` (hook off) | 27,127 (27,023 to 27,289) | | $0.11 |
| `trim` | 6,516 (6,509 to 6,521) | 76% | $0.03 |
| `compact` | 11,667 (11,646 to 11,687) | 57% | $0.05 |

The 5 results go from about 84,000 to about 6,700 characters in `trim` mode (92% less).

### The whole session

Each session also carries its own system prompt (about 45,000 tokens, the same in every mode), so the saving per
session is smaller in percent:

| Mode | Cost per session (mean) | Saving |
|---|---|---|
| `log` (hook off) | $0.294 | |
| `trim` | $0.207 | 30% |
| `compact` | $0.231 | 22% |

A trimmed result keeps saving on every later request in the session, because Claude re-reads the whole conversation
each time.

### Trend questions still get answered

Trend check: one `run_query` and the question "on which day did this series peak?", whose answer is only in the chart.

| Mode | Correct | How | Cost per session (mean) |
|---|---|---|---|
| `log` (hook off) | 3/3 | read the chart | $0.229 |
| `trim` | 3/3 (and 3/3 on a repeat) | read the summary resource from the pointer | $0.224 |
| `compact` | 3/3 | read the peak from the compact line, no extra call | $0.163 |

So `trim` gives the largest saving and Claude still finds the chart when it needs one. `compact` is cheaper when most
questions are about trends, because no extra call is needed.

### Notes

- Runs within each mode were within about 300 tokens of each other.
- Cost includes re-reading the whole conversation on each request, so compare runs on tokens added.
- Claude Code's telemetry records the tool result size before hooks run, so `tool_result_size_bytes` does not drop.

## Install

```sh
mkdir -p ~/.claude/hooks/honeycomb-trim
cp trim_honeycomb.py ~/.claude/hooks/honeycomb-trim/
echo trim > ~/.claude/hooks/honeycomb-trim/mode
```

Optionally, give some subagents another mode (see [A mode per agent](#a-mode-per-agent)):

```sh
echo '{"honeycomb-trends": "compact"}' > ~/.claude/hooks/honeycomb-trim/agent-modes.json
```

To upgrade, copy only `trim_honeycomb.py` again. `mode` and `agent-modes.json` are kept, and settings need no change.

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

### Tag sessions in telemetry (optional)

If you export Claude Code's [OpenTelemetry telemetry](https://docs.claude.com/en/docs/claude-code/monitoring-usage),
you can mark the sessions that have the hook installed. Then you can compare cost with and without it in your
backend. Add a resource attribute to the `env` section of `~/.claude/settings.json`:

```json
{
  "env": {
    "OTEL_RESOURCE_ATTRIBUTES": "trim_honeycomb_hook=installed"
  }
}
```

If `OTEL_RESOURCE_ATTRIBUTES` is already set, add the new pair to it after a comma, for example
`team=platform,trim_honeycomb_hook=installed`. Every metric and event from those sessions then carries
`trim_honeycomb_hook`, so you can group `cost_usd` or token usage by it, or by it and the user.

The attribute only records that the hook is installed. It doesn't record the mode, and Claude Code reads it when a
session starts, so a session that is already running keeps its old value. For the mode used on each call, see the
[log](#log). The hook itself adds nothing to Claude's context for this, so tagging costs no tokens.

## Log

Each call appends one JSON line to `hook-log.jsonl` with the mode and where it came from (`mode_source`: `agent`,
`file` or `default`), the subagent's `agent_id` and `agent_type` when there is one, tool name, response shape, original
and trimmed character counts, characters removed per rule and whether the output was replaced. In `log` mode the counts
show what `trim` would remove. A bad mode value or an invalid `agent-modes.json` is listed under `mode_notes`.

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
