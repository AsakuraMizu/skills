---
name: omp-sessions
description: Inspect, search, and extract Oh-My-Pi (omp) session transcripts, recaps, branches, tool calls, and artifacts. Use whenever prior context, design discussions, debugging history, or experiments live in omp sessions.
---

# Inspect OMP Sessions

Use the bundled read-only helper script to locate and read Oh-My-Pi (`omp`) sessions instead of manually parsing raw `.jsonl` files or writing ad-hoc SQLite queries.

```bash
# Resolve scripts/omp_sessions.py relative to this SKILL.md directory:
OMP_SESSIONS="<path-to-this-skill>/scripts/omp_sessions.py"
```

The script reads `$PI_CODING_AGENT_DIR` (default `~/.omp/agent`) strictly read-only. Filter and slice further by piping `--jsonl` / `--json` output into `jq` or `rg`.

## Workflow

1. **Locate sessions**: run `list [project]` (titles + latest recaps) or `search <query>` (FTS5 over indexed user/assistant text).
2. **Map a session**: run `info <id>` before dumping long transcripts to check turn count, compactions, branch leaves, tool error counts, and companion artifact files.
3. **Read selectively**: run `read <id>` along the active branch (or a specific `--leaf`), using `--view`, `--turns`, `--tail`, or `--jsonl | jq ...`.

`<session>` accepts a full session UUID, a unique UUID prefix, or any `.jsonl` path (including subagent transcripts inside a session's companion artifact directory).

## Commands & Output Schemas

### 1. `list [project] [--all] [--limit N] [--jsonl]`

Scans `sessions/*/*.jsonl` headers and enriches with `history.db` (`session_titles`, `session_recaps`). Sorted by `updated_at` descending. Pass `.` to match the current directory, or any path/name substring. Omit `--all` to hide orphan sessions whose `cwd` no longer exists.

`--jsonl` record schema (one JSON object per line):
```json
{
  "id": "019f0000-...",
  "cwd": "/path/to/project",
  "exists": true,
  "updated_at": "2026-01-01T00:00:00Z",
  "size_bytes": 1858322,
  "title": "Session title (empty string if absent)",
  "recap": "Latest session recap (empty string if absent)",
  "path": "~/.omp/agent/sessions/.../....jsonl"
}
```

### 2. `search <query> [--limit N] [--jsonl]`

Queries `transcripts.db` (`messages_fts`, SQLite FTS5) ordered by timestamp descending. Default `--limit` is `30`. Queries containing FTS operators like hyphens fall back to quoted literal matching automatically.

`--jsonl` record schema:
```json
{
  "session_id": "019f0000-...",
  "cwd": "/path/to/project",
  "role": "user | assistant",
  "at": "2026-01-01T00:00:00Z",
  "snippet": "...matched [query] context...",
  "path": "~/.omp/agent/sessions/.../....jsonl"
}
```

Note: `transcripts.db` indexes user/assistant plain text only (not tool arguments/outputs or unindexed brand-new sessions). For tool outputs or live sessions, use `read --jsonl` + `jq`/`rg` or `rg` over `~/.omp/agent/sessions/`.

### 3. `info <session> [--json]`

Parses the `.jsonl` tree and companion artifact directory (`<session-file-without-.jsonl>/`).

`--json` object schema:
```json
{
  "id": "string",
  "path": "string",
  "cwd": "string",
  "version": 3,
  "created_at": "ISO-8601 string",
  "updated_at": "ISO-8601 string",
  "size_bytes": 12345,
  "title": "string",
  "recaps": [{ "created_at": "ISO-8601", "recap": "string" }],
  "models": ["model-id"],
  "turns": 18,
  "entries": 412,
  "compactions": [{ "id": "string", "timestamp": "ISO-8601", "short_summary": "string" }],
  "leaves": [
    { "id": "string", "active": true, "timestamp": "ISO-8601", "depth": 320, "preview": "string" }
  ],
  "tools": {
    "bash": { "calls": 42, "errors": 3 }
  },
  "artifacts_dir": "/path/to/companion/dir or null",
  "artifacts": ["10.read.log", "subagent.jsonl"]
}
```

### 4. `read <session> [--view timeline|dialogue|full] [--leaf ID | --linear] [--turns A..B | --tail N] [--thinking] [--jsonl]`

Traces the `parentId` chain from `--leaf` (default: active leaf) to root, assigns 1-based user `turn` numbers, and joins `toolCall` entries with `toolResult.isError`.

Views:
- `timeline` (default): dialogue + `compaction` + one-line `tool_calls` summary (`intent` + `[ERR]`).
- `dialogue`: `user`/`assistant` text + `compaction` only (no `tool_calls`, no `custom_message`).
- `full`: expands `tool_calls[].arguments` and emits `tool_result` records.

`--jsonl` emits three record shapes distinguished by `kind`:

1. `kind == "message"`:
```json
{
  "kind": "message",
  "turn": 3,
  "id": "entry-id",
  "parent_id": "parent-entry-id or null",
  "timestamp": "ISO-8601",
  "role": "user | assistant | fileMention | custom:<type>",
  "text": "string",
  "thinking": "present only with --thinking when non-empty",
  "tool_calls": [
    {
      "id": "tool-call-id",
      "name": "bash",
      "intent": "string",
      "is_error": false,
      "summary": "bash: cargo test [ERR]",
      "arguments": { "present only with --view full": true }
    }
  ]
}
```

2. `kind == "compaction"`:
```json
{
  "kind": "compaction",
  "turn": 12,
  "id": "entry-id",
  "parent_id": "parent-entry-id or null",
  "timestamp": "ISO-8601",
  "short_summary": "string",
  "summary": "string"
}
```

3. `kind == "tool_result"` (only with `--view full`):
```json
{
  "kind": "tool_result",
  "turn": 3,
  "id": "entry-id",
  "parent_id": "parent-entry-id or null",
  "timestamp": "ISO-8601",
  "tool_call_id": "tool-call-id",
  "tool_name": "bash",
  "is_error": true,
  "text": "string"
}
```

## Common Pipe Patterns

```bash
# Sessions for a project updated after a date
python3 "$OMP_SESSIONS" list my-project --jsonl | jq -r 'select(.updated_at >= "2026-01-01") | [.id[:12], .updated_at[:10], .title] | @tsv'

# Filter FTS search hits to one project
python3 "$OMP_SESSIONS" search "keyword" --limit 100 --jsonl | jq -c 'select(.cwd | contains("my-project"))'

# Extract only user prompts from a session to trace decisions
python3 "$OMP_SESSIONS" read <id> --view dialogue --jsonl | jq -r 'select(.kind=="message" and .role=="user") | "[\(.turn)] \(.text)\n"'

# Inspect only failed tool calls and their results
python3 "$OMP_SESSIONS" read <id> --view full --jsonl | jq -c 'select(.kind=="tool_result" and .is_error)'

# List edited/written files in a session
python3 "$OMP_SESSIONS" read <id> --view full --jsonl | jq -r '.tool_calls[]? | select(.name=="edit" or .name=="write") | .arguments.path // .arguments.file_path // empty' | sort -u
```

## Handling OMP Schema Drift

`omp` updates frequently. Underlying storage under `~/.omp/agent/` consists of:
- `sessions/<encoded-cwd>/<timestamp>_<uuid>.jsonl`: authoritative append-only entry tree (`id`, `parentId`, `type`, `message`, `compaction`).
- `sessions/<encoded-cwd>/<timestamp>_<uuid>/`: externalized tool logs and subagent `.jsonl` files.
- `history.db`: optional metadata (`session_titles`, `session_recaps`).
- `transcripts.db`: optional FTS5 index (`files`, `messages`, `messages_fts`).

`omp_sessions.py` checks SQLite column names dynamically and degrades gracefully to `.jsonl` headers (with a stderr warning) if `history.db` changes. If `transcripts.db` or `.jsonl` entry formats change after an `omp` upgrade:
- Inspect raw entries directly with `head -n 5 <file.jsonl> | jq .` or `rg` over `~/.omp/agent/sessions/`.
- Inspect SQLite tables with `sqlite3 ~/.omp/agent/<db>.db ".schema"`.
- Update `scripts/omp_sessions.py` and the schemas above if the format change is permanent.
