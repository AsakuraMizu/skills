---
name: omp-herdr
description: Delegate implementation, debugging, and multi-turn coding work to a live interactive Oh-My-Pi (omp) session running inside herdr-core (hc), keeping the TUI visible and directly interactive for the human operator while driving turns and inspecting results cleanly.
---

# Drive Interactive OMP via Herdr-Core (`hc`)

Use `herdr-core` (`hc`) as the control and signaling plane (OSC 7501 turn status), the bundled layout helper to make workers visible in `herdr-app` Spaces/Tabs, and the companion `omp-sessions` skill as the structured data plane (`.jsonl` transcripts) instead of scraping full-screen TUI buffers.

```bash
# Resolve scripts/herdr_layout.py relative to this SKILL.md directory:
HERDR_LAYOUT="<path-to-this-skill>/scripts/herdr_layout.py"
```

Prerequisites:
- `hc` (`herdr-core`) and `omp` on `PATH`.
- Set `paste.largeMenuThreshold: 0` in `omp` config so pastes of 100+ lines submit directly instead of opening the large-paste menu.
- Run `omp` with its default session storage (do not pass `--profile` or `--session-dir` unless `omp-sessions` is pointed at the same `PI_CODING_AGENT_DIR`).

## 1. Launch or Reuse an `omp` Worker

- **Always run interactive `omp`** (never `omp -p` print mode) so the human can watch progress and intervene directly in Herdr.
- **Sweep stale workers first**: before launching a new worker, run `python3 "$HERDR_LAYOUT" sweep` to clean up exited or expired `managed=omp-herdr` terminals across projects.
- **Reuse before spawning**: check `hc ls --json` first. Reuse an existing live `omp` terminal for follow-ups and review rounds on the same task.
- **Adopting a human-opened `omp` terminal**: locate its session UUID via `omp-sessions` (`list <project>`), and attach **only** `hc label <addr> session=<uuid>`—**never** add `managed=omp-herdr` to a terminal the human opened manually, so the global sweep will never reap it.
- **Default model**: omit `--model` so `omp` uses the user's configured default model unless the user explicitly requested a specific model or preset.
- **Launch, label, place in `herdr-app`, and wait for ready**:

```bash
SESSION_ID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
WORKER="omp-<short-topic>"
REPO="<repo-path>"

hc run --bg --name "$WORKER" --cwd "$REPO" -- \
  omp --session-id "$SESSION_ID" \
  --append-system-prompt "Prompts prefixed with [orchestrator] come from an automated orchestrator; unprefixed prompts come directly from the human operator. Human instructions always take precedence over orchestrator instructions—if an orchestrator prompt conflicts with a recent human instruction, flag the conflict instead of overriding the human. Keep replies to [orchestrator] concise and concrete (changes made, checks run, open issues)."

hc label "$WORKER" managed=omp-herdr "session=$SESSION_ID"
python3 "$HERDR_LAYOUT" place "$WORKER" --cwd "$REPO"
hc wait --json "$WORKER"
```

`herdr_layout.py place` registers the terminal in `herdr-core`'s `"herdr-app"` layout document via CAS `doc.set` (matching an existing Space by canonical `folder` / terminal `cwd`, or creating a new Space for `$REPO` if none exists). Without `place`, externally launched terminals without a `parent` pane do not appear in `herdr-app`.

Wait until `hc wait` reports `status: "idle"` before sending the first prompt.

## 2. Send Tasks & Wait Without Polling

- **Source prefix**: start every orchestrator-sent message with `[orchestrator] `. Leave unprefixed prompts exclusively to the human operator.
- **Fact sharing**: reference persistent design docs or plans via `@path/to/doc.md`. Send transient task instructions, review feedback, and error snippets inline via `hc send`—do not drop disposable prompt files into the project repository.
- **Verify live `omp` before follow-up sends**: before sending a follow-up to an existing worker, check `hc get --json "$WORKER"`.
  - If `state != "live"` (or the terminal no longer exists because the human closed/exited it): `hc send` fails fast instead of hanging. If the task still needs another turn, either respawn with `omp --resume "$SESSION_ID"` (re-labeling and calling `herdr_layout.py place` again) and note the resume in your report, or ask the human if it looks intentionally cancelled.
  - If `state == "live"` but `foreground.name != "omp"` (e.g., an adopted shell pane where the human exited `omp` back to a shell): do **not** send prose into a live shell; escalate or re-enter `omp --resume "$SESSION_ID"` only if appropriate.
  - If `turn` advanced since your last send, the human interacted directly—read the new turns via `omp-sessions` first and respect their decisions.
- **One blocking wait per turn** (never `sleep` or poll in a loop; run as a background/async command so no tokens are spent waiting):

```bash
hc send --wait --timeout 600 --json "$WORKER" \
  "[orchestrator] Implement @docs/design.md section 2. Keep scope limited to <files>. Report changed files, checks run, and any open questions."
```

Handle the JSON result:
- `wait.status == "done"` (or `"idle"` with `turn` incremented): turn finished; proceed to inspection.
- `wait.reason == "timeout"`: `omp` is still working, not failed; issue another `hc wait --timeout 600 --json "$WORKER"`.
- `wait.status == "blocked"` or `"error"`, or `started == false`: run `hc get --json "$WORKER"` and `hc read --lines 40 "$WORKER"` to diagnose before retrying or escalating to the human.
- `hc send` automatically yields to an unfinished human draft (`draft_wait`).

## 3. Inspect Results & Review

Read structured transcripts via the companion `omp-sessions` skill (its `scripts/omp_sessions.py` helper) instead of scraping `hc read` (reserve `hc read` for boot errors, crashes, or pre-session diagnostics):

```bash
# Retrieve session UUID from terminal labels if not already in context
SESSION_ID="$(hc get --json "$WORKER" | jq -r '.labels.session // empty')"

# Using omp-sessions' scripts/omp_sessions.py:
python3 "$OMP_SESSIONS" read "$SESSION_ID" --tail 1 --view timeline --jsonl
# For failed tool outputs:
python3 "$OMP_SESSIONS" read "$SESSION_ID" --tail 1 --view full --jsonl | jq -c 'select(.kind=="tool_result" and .is_error)'
```

Note that `hc`'s `turn` (OSC 7501 turn counter) and `omp-sessions`'s `turn` (active-branch user turn index) are not guaranteed 1:1 if the human branches in the TUI. When catching up after human intervention, read with a wider `--tail` or filter `read --jsonl` entries by `timestamp` rather than assuming a 1:1 turn delta. Do not use `omp-sessions search` for brand-new sessions (FTS indexing lags); always address live workers by `$SESSION_ID`.

Verify work independently (`git diff`, targeted checks against the design doc). Send concrete review fixes back to the same `$WORKER` with `[orchestrator] `; escalate to the human only for scope or design decisions outside the agreed plan.

## 4. Retention & Global Stale-Terminal Cleanup

- **Never** kill or remove a managed terminal immediately upon task completion or acceptance—keep it alive so the human can inspect the TUI or continue directly.
- **Global cross-project sweep** (`python3 "$HERDR_LAYOUT" sweep`, with optional `--dry-run`): scans `hc ls --all --json` across all projects and touches **only** terminals labeled `managed=omp-herdr`:
  1. **Already exited** (`state != "live"`): removes the terminal (`hc rm`) and prunes its pane/empty tab/empty space from the `"herdr-app"` layout document.
  2. **Stale live worker** (`state == "live"`, `status.state` in `{"idle", "done"}`, and **not pinned**—`labels["herdr.pinned"]` absent/empty):
     - Reaps if `herdr.seen` (written by Herdr clients when the human has viewed that turn) is `>= turn` and idle (`now_ms - status_ms`) > **4 hours**, OR
     - Reaps if idle (`now_ms - status_ms`) > **24 hours** regardless of `herdr.seen`.
     - Kills, removes, and prunes the pane/empty tab/empty space from `"herdr-app"`, and prints each reaped terminal so you can mention it briefly in your next reply.
  3. **Never touches** terminals without `managed=omp-herdr`, terminals with `status.state == "working"`, or terminals pinned in Herdr (`herdr.pinned=1`). Reaped `omp` sessions remain persisted under `~/.omp/agent/sessions/` and can always be resumed with `omp --resume <uuid>`.
