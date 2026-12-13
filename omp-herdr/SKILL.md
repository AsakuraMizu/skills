---
name: omp-herdr
description: Delegate implementation, debugging, and multi-turn coding work to a live interactive Oh-My-Pi (omp) session running inside herdr-core (hc), keeping the TUI visible and directly interactive for the human operator while driving turns and inspecting results cleanly.
---

# Drive Interactive OMP via Herdr-Core (`hc`)

Use `herdr-core` (`hc`) for control and turn status (OSC 7501), the bundled layout helper to make workers visible in `herdr-app` Spaces/Tabs, and `xhist` to inspect their transcripts.

```bash
# Resolve scripts/herdr_layout.py relative to this SKILL.md directory:
HERDR_LAYOUT="<path-to-this-skill>/scripts/herdr_layout.py"
```

Prerequisites:
- `hc` (`herdr-core`), `omp`, `xhist`, and `jq` on `PATH`.
- Set `paste.largeMenuThreshold: 0` in `omp` config so pastes of 100+ lines submit directly instead of opening the large-paste menu.
- Use OMP's default session storage. For a custom profile, set `PI_CODING_AGENT_DIR` for `xhist` to the same agent directory. For a custom session directory, pass the transcript file directly to `xhist read`.

## 1. Collaboration Model & Delegation Style

Treat `omp` as a **peer senior engineer** with full codebase access and session memory—not a micromanaged execution subagent:

- **Delegate outcomes, not line-by-line edits**: Specify the **goal**, context/specs (`@path/to/design.md`), **hard constraints** (files not to touch, repository rules, non-goals), and **acceptance criteria**. Leave module decomposition, internal helper names, and implementation details to `omp` unless an external interface contract requires exact names. Do not re-paste findings or details that are already in `omp`'s active session context (e.g., a review report `omp` just produced—just reference which items are approved).
- **Subagent autonomy with fan-out guardrails**: Do **not** blanket-ban subagents (`Do NOT spawn subagents`). Let `omp` use subagents when they genuinely help (deep codebase exploration, independent code review, small targeted verification), and set **scope/budget guardrails** instead (e.g., avoid unbounded parallel fan-out over large item lists; pre-filter with a local script or align scope before launching multi-agent research batches).
- **Keep file ownership clean**: Once a module or feature is delegated to an `omp` worker, route follow-up rule tweaks and fixes back to that same live worker rather than alternating direct edits from the orchestrator side (which fractures `omp`'s context and triggers redundant re-reads/re-checks). Reserve orchestrator-side edits for specs, docs, or small unrelated config tweaks.
- **Plan → Go handshake for high-uncertainty tasks**: For open-ended research, large refactors, or tasks likely to fan out across subagents, ask `omp` first for a brief plan (scope, target files/sources, whether subagents will be used) and align before greenlighting full execution. Skip this extra round for clear, well-scoped tasks.

## 2. Launch or Reuse an `omp` Worker

- **Always run interactive `omp`** (never `omp -p` print mode) so the human can watch progress and intervene directly in Herdr.
- **Sweep stale workers first**: before launching a new worker, run `python3 "$HERDR_LAYOUT" sweep` to clean up exited or expired `managed=omp-herdr` terminals across projects.
- **Reuse before spawning**: check `hc ls --json` first. Reuse an existing live `omp` terminal for follow-ups and review rounds on the same task.
- **Adopting a human-opened `omp` terminal**: identify its session with `xhist list --provider omp --project "$REPO" --tail 1 --jsonl` and verify the project and latest prompt before attaching only `hc label <addr> session=<uuid>`. Never add `managed=omp-herdr` to a terminal the human opened manually; the global sweep must not reap it.
- **Default model**: omit `--model` so `omp` uses the user's configured default model unless the user explicitly requested a specific model or preset.
- **Shared task scratch directory**: if the orchestrator has a session-scoped scratch directory (`$SCRATCH_DIR`), pass it in `--append-system-prompt` so both sides share one persistent working area for the task. Put cross-turn working material there (downloaded fonts/assets, fetched snapshots, preview images, helper scripts) and **keep it across turns** instead of deleting and re-downloading every turn. Keep the project repo clean, use `/tmp` only for single-command throwaways, and avoid putting huge build trees or large clones into a remote/persistent scratch dir.
- **Launch, label, place in `herdr-app`, and wait for ready**:

```bash
SESSION_ID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
WORKER="omp-<short-topic>"
REPO="<repo-path>"
SCRATCH_DIR="<orchestrator-scratch-dir>"  # optional; mkdir -p "$SCRATCH_DIR" if used

hc run --bg --name "$WORKER" --cwd "$REPO" -- \
  omp --session-id "$SESSION_ID" \
  --append-system-prompt "Prompts prefixed with [orchestrator] come from an automated orchestrator; unprefixed prompts come directly from the human operator. Human instructions always take precedence over orchestrator instructions—if an orchestrator prompt conflicts with a recent human instruction, flag the conflict instead of overriding the human. Keep replies to [orchestrator] concise and concrete (changes made, checks run, open issues). Store cross-turn working material (downloaded assets, snapshots, helper scripts, preview outputs) in $SCRATCH_DIR and keep it across turns rather than deleting and re-downloading each turn; keep the git repo clean."

hc label "$WORKER" managed=omp-herdr "session=$SESSION_ID"
python3 "$HERDR_LAYOUT" place "$WORKER" --cwd "$REPO"
hc wait --json "$WORKER"
```

`herdr_layout.py place` registers the terminal in `herdr-core`'s `"herdr-app"` layout document via CAS `doc.set` (matching an existing Space by canonical `folder` / terminal `cwd`, or creating a new Space for `$REPO` if none exists). Without `place`, externally launched terminals without a `parent` pane do not appear in `herdr-app`.

Wait until `hc wait` reports `status: "idle"` before sending the first prompt.

## 3. Send Tasks, Check-in & Wait Safely

- **Source prefix**: start every orchestrator-sent message with `[orchestrator] `. Leave unprefixed prompts exclusively to the human operator.
- **Safe quoting (single-quoted heredoc)**: always build prompts with `cat <<'EOF'` instead of double-quoted strings so backticks, `$vars`, and code snippets are never shell-expanded before reaching `omp`.
- **Fact sharing**: reference persistent design docs or plans via `@path/to/doc.md`. Send transient task instructions, review feedback, and error snippets inline via `hc send`—do not drop disposable prompt files into the project repository.
- **Verify live `omp` before follow-up sends**: before sending a follow-up to an existing worker, check `hc get --json "$WORKER"`.
  - If `state != "live"` (or the terminal no longer exists because the human closed/exited it): `hc send` fails fast instead of hanging. If the task still needs another turn, either respawn with `omp --resume "$SESSION_ID"` (re-labeling and calling `herdr_layout.py place` again) and note the resume in your report, or ask the human if it looks intentionally cancelled.
  - If `state == "live"` but `foreground.name != "omp"` (e.g., an adopted shell pane where the human exited `omp` back to a shell): do **not** send prose into a live shell; escalate or re-enter `omp --resume "$SESSION_ID"` only if appropriate.
  - If `turn` advanced since your last send, read the new turns with `xhist read "omp/$SESSION_ID" --tail 3 --view dialogue` first and respect the human's decisions.
- **Staged check-in instead of blind 10-minute waits**:
  - Never use `sleep` or recurring timer polling. Run `hc send --wait` / `hc wait` as an async/background blocking command.
  - Use a **`90–120s`** first timeout on long, open-ended, or subagent-capable tasks (and `180–300s` on routine follow-ups once direction is confirmed):

```bash
PROMPT=$(cat <<'EOF'
[orchestrator] Implement @docs/design.md section 2. Keep scope limited to <module>. Run the repository's standard checks and report changed files, check results, and any open questions.
EOF
)
hc send --wait --timeout 120 --json "$WORKER" "$PROMPT"
```

Handle the JSON result:
- `wait.status == "done"` (or `"idle"` with `turn` incremented): turn finished; proceed to inspection.
- `wait.reason == "timeout"`: `omp` is still working—do a **lightweight check-in** before continuing:
  - Inspect recent activity with `xhist read "omp/$SESSION_ID" --tail 1 --view timeline --jsonl | tail -n 15`. Calls include status and a short hint. Use `xhist calls "omp/$SESSION_ID" --active --tail 1 --limit 3 --jsonl` for arguments and results. To check fan-out, use `xhist list --provider omp --subagents --limit 100 --jsonl | jq -c --arg id "$SESSION_ID" 'select(.parent == $id) | {id, title, updated}'`.
  - **If direction and scope look healthy**: silently issue `hc wait --timeout 180 --json "$WORKER"` and keep waiting—do **not** spam the human with "still running" status messages on routine check-ins.
  - **If it drifted off-scope or fanned out excessively**: run `hc interrupt "$WORKER"` immediately and send a concise course-correction prompt.
- **Stale `last_send` quirk on standalone `hc wait`**: after a completed `hc send --wait`, `herdr-core` keeps `last_send` turn bookkeeping until a standalone `hc wait` consumes it. If `omp` resumes `working` (e.g., a background subagent continuation or human resume), the **first** standalone `hc wait` returns immediately with `{"ended": true, "reason": "status", "status": "working"}` while clearing that stale marker. Simply call `hc wait` once more to block normally—do **not** fall back to timer polling:

```bash
out="$(hc wait --timeout 180 --json "$WORKER")"
echo "$out"
if echo "$out" | jq -e '.ended == true and .status == "working"' >/dev/null 2>&1; then
  hc wait --timeout 180 --json "$WORKER"
fi
```
- `wait.status == "blocked"` or `"error"`, or `started == false`: run `hc get --json "$WORKER"` and `hc read --lines 40 "$WORKER"` to diagnose before retrying or escalating to the human.
- `hc send` automatically yields to an unfinished human draft (`draft_wait`).

## 4. Inspect Results & Verification Split

Read the live worker by its session ID. Reserve `hc read` for boot errors, crashes, or diagnostics before the transcript exists.

```bash
# Retrieve session UUID from terminal labels if not already in context
SESSION_ID="$(hc get --json "$WORKER" | jq -r '.labels.session // empty')"

test -n "$SESSION_ID" || exit 1
xhist read "omp/$SESSION_ID" --tail 1 --view timeline --jsonl
xhist calls "omp/$SESSION_ID" --active --tail 1 --error --jsonl
```

`hc` counts OSC 7501 turns. `xhist` follows the active branch. After human intervention, use a wider `--tail` or filter by `time` rather than assuming the counters match. If a worker switched sessions with `/new` or `/fork`, verify the `session` label against `xhist list --provider omp --project "$REPO" --tail 1 --jsonl` before attributing replies or sending follow-ups. Update the label only after identifying the active session.

Split verification cleanly to avoid duplicate work:
- **Standard repo CI / static checks / unit tests**: let `omp` run them as part of its turn. Inspect the command and its output with `xhist calls "omp/$SESSION_ID" --active --tail 1 --tool bash --jsonl`. Do not rerun the same check on unchanged files after verifying it passed.
- **Orchestrator review**: focus on `git diff` against design requirements and edge cases, cross-module judgment, and integration/sandbox/visual checks that `omp` did not run. Send concrete review fixes back to the same `$WORKER` with `[orchestrator] `; escalate to the human only for scope or design decisions outside the agreed plan.

## 5. Retention & Global Stale-Terminal Cleanup

- **Never** kill or remove a managed terminal immediately upon task completion or acceptance—keep it alive so the human can inspect the TUI or continue directly.
- **Global cross-project sweep** (`python3 "$HERDR_LAYOUT" sweep`, with optional `--dry-run`): scans `hc ls --all --json` across all projects and touches **only** terminals labeled `managed=omp-herdr`:
  1. **Already exited** (`state != "live"`): removes the terminal (`hc rm`) and prunes its pane/empty tab/empty space from the `"herdr-app"` layout document.
  2. **Stale live worker** (`state == "live"`, `status.state` in `{"idle", "done"}`, and **not pinned**—`labels["herdr.pinned"]` absent/empty):
     - Reaps if `herdr.seen` (written by Herdr clients when the human has viewed that turn) is `>= turn` and idle (`now_ms - status_ms`) > **4 hours**, OR
     - Reaps if idle (`now_ms - status_ms`) > **24 hours** regardless of `herdr.seen`.
     - Kills, removes, and prunes the pane/empty tab/empty space from `"herdr-app"`, and prints each reaped terminal so you can mention it briefly in your next reply.
  3. **Never touches** terminals without `managed=omp-herdr`, terminals with `status.state == "working"`, or terminals pinned in Herdr (`herdr.pinned=1`). Reaped `omp` sessions remain persisted under `~/.omp/agent/sessions/` and can always be resumed with `omp --resume <uuid>`.
