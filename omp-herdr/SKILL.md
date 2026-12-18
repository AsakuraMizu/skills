---
name: omp-herdr
description: Delegate implementation, debugging, and multi-turn coding work to a live interactive Oh-My-Pi (omp) session running inside herdr-core (hc), keeping the TUI visible and directly interactive for the human operator while driving turns and inspecting results cleanly.
---

# Drive Interactive OMP via Herdr-Core (`hc`)

Use `herdr-core` (`hc`) for terminal control and turn status (OSC 7501), `scripts/omp_herdr.py` (relative to this `SKILL.md`) for spawning/placing/sweeping workers in `herdr-app`, and `xhist` for transcript inspection.

Prerequisites: `hc`, `omp`, `xhist`, and `jq` on `PATH`; `paste.largeMenuThreshold: 0` in `omp` config so long pastes submit directly. For a custom OMP profile set `PI_CODING_AGENT_DIR` for `xhist`, or pass the transcript file directly to `xhist read`.

## 1. Collaboration Model

Treat `omp` as a peer senior engineer with full codebase access and session memory—not a micromanaged execution subagent:

- **Delegate outcomes, not line-by-line edits**: Give the goal, specs (`@path/to/doc.md`), hard constraints, and acceptance criteria. Leave internal decomposition to `omp` and do not re-paste context already in its active session.
- **Default `Plan → Review → Go` for non-trivial changes**: For non-trivial implementation, refactors, or schema/API changes, ask `omp` first for a **read-only engineering plan** (module boundaries, key data structures/schemas/contracts, edge cases, target files, verification). Review and challenge the plan directly between orchestrator and `omp` before greenlighting edits; escalate to the human only for product or external-contract trade-offs. Skip the plan round only for small localized fixes or read-only checks.
- **Subagent autonomy with guardrails**: Never blanket-ban subagents; instead set scope/budget guardrails against unbounded fan-out.
- **Clean file ownership**: Route follow-up fixes on delegated code back to the same live `omp` worker rather than alternating orchestrator-side edits.

## 2. Launch, Reuse, or Adopt a Worker

- Always run interactive `omp` (never `omp -p`) and omit `--model` unless the user requested a specific model/preset.
- Check `hc ls --json` first (note `ls`, not `list`) and reuse an existing live worker for the same task.
- **No `--append-system-prompt`**: keep collaboration rules in session history rather than process flags so new launches, adopted human terminals, and `omp -r` resumes behave identically. Start every orchestrator message with `[orchestrator] ` (unprefixed prompts belong to the human). In the **first `[orchestrator]` message** to any new or adopted session, include this header (and optional shared scratch dir):
  - `Protocol: [orchestrator] prompts come from an automated orchestrator; unprefixed prompts come from the human operator and take precedence (flag conflicts instead of overriding); keep replies concise and concrete.`
  - *(Optional, when sharing `$SCRATCH_DIR`)*: `Shared scratch dir: <dir> — keep cross-turn working files here instead of deleting/re-downloading; keep the repo clean.` (Avoid putting large build trees/clones in remote scratch.)
- **One-step spawn** (sweeps stale managed workers, starts/resumes `omp`, labels `managed=omp-herdr session=<uuid>`, places into the matching `herdr-app` Space, waits for `idle`, and sends stdin verbatim; prints JSON with `worker`, `address`, `session_id`, `reaped`, `send`):

```bash
OMP_HERDR="<path-to-this-skill>/scripts/omp_herdr.py"
python3 "$OMP_HERDR" spawn "omp-<topic>" --cwd "$REPO" --prompt-stdin --wait --timeout 120 <<'EOF'
[orchestrator] Protocol: [orchestrator] prompts come from an automated orchestrator; unprefixed prompts come from the human operator and take precedence (flag conflicts instead of overriding); keep replies concise and concrete.

Read @docs/design.md section 2 and produce a read-only engineering plan first (no edits yet): module boundaries, key data structures/contracts, edge cases, target files, and verification plan.
EOF
```

Omit `--prompt-stdin`/`--wait` to boot or resume (`--resume "$SESSION_ID"`) an idle worker without sending immediately.

- **Adopt a human-opened `omp` terminal**: find its session via `xhist list --provider omp --project "$REPO" --tail 1 --jsonl`, verify project and latest prompt, then attach only `hc label <addr> session=<uuid>` (never add `managed=omp-herdr`).

## 3. Follow-ups, Mid-Turn Steering & Waiting

- **Quoting & refs**: build prompts with single-quoted heredocs (`<<'EOF'`). Reference persistent docs via `@path/to/doc.md`; never drop throwaway prompt files in the repo.
- **Check live state before follow-ups** (`hc get --json "$WORKER"`):
  - `state != "live"` (or missing): respawn with `python3 "$OMP_HERDR" spawn "$WORKER" --cwd "$REPO" --resume "$SESSION_ID"` (or ask the human if it looks intentionally cancelled).
  - `state == "live"` and `foreground.name != "omp"`: do not send prose into a shell; escalate or re-enter `omp --resume "$SESSION_ID"` if appropriate.
  - `turn` advanced since your last send: read new turns with `xhist read "omp/$SESSION_ID" --tail 3 --view dialogue` first and respect human decisions.
- **Mid-turn updates while `working`**: to add scope, share new context, or adjust slightly, send directly with `hc send` without waiting for turn end (`omp` delivers per user's `interruptMode`). Omit `--wait` if a background waiter is already running for `$WORKER`. Reserve `hc interrupt "$WORKER"` for hard stops (off-scope work, unwanted edits, excessive fan-out).
- **Staged check-in (never `sleep` or timer-poll)**: run `hc send --wait` / `hc wait` as a blocking background command (`90–120s` first wait; `180–300s` routine follow-ups):

```bash
PROMPT=$(cat <<'EOF'
[orchestrator] Plan looks good. Implement it, run standard repo checks, and report changed files, check results, and open questions.
EOF
)
hc send --wait --timeout 120 --json "$WORKER" "$PROMPT"
```

Handle the JSON result (`hc send` auto-yields to unfinished human drafts):
- `wait.status == "done"` (or `"idle"` with `turn` incremented): inspect results.
- `wait.reason == "timeout"`: inspect progress via `xhist read "omp/$SESSION_ID" --tail 1 --view timeline --jsonl | tail -n 15` (plus `xhist calls "omp/$SESSION_ID" --active --tail 1 --limit 3 --jsonl`, or subagents via `xhist list --provider omp --subagents --limit 100 --jsonl | jq -c --arg id "$SESSION_ID" 'select(.parent == $id) | {id, title, updated}'`).
  - **Healthy**: wait longer (`--timeout 300`) and **emit no user-facing chat text** when yielding for the async wait (update only a collapsible status indicator if the host has one). Speak to the human only on completion, error/blocker, or a real decision.
  - **Off-scope / excessive fan-out**: `hc interrupt "$WORKER"` and send a concise correction.
- **Stale `last_send` quirk on standalone `hc wait`**: after a completed `hc send --wait`, if `omp` resumes `working`, the first standalone `hc wait` returns immediately with `ended: true, status: "working"` while clearing stale turn state. Call `hc wait` once more:

```bash
out="$(hc wait --timeout 300 --json "$WORKER")"
echo "$out"
if echo "$out" | jq -e '.ended == true and .status == "working"' >/dev/null 2>&1; then
  hc wait --timeout 300 --json "$WORKER"
fi
```

- `blocked` / `error` / `started == false`: run `hc get --json "$WORKER"` and `hc read --lines 40 "$WORKER"` to diagnose before retrying or escalating.

## 4. Inspect Results & Verification Split

Inspect via `xhist` using `SESSION_ID="$(hc get --json "$WORKER" | jq -r '.labels.session // empty')"` (reserve `hc read` for boot errors/crashes):

```bash
xhist read "omp/$SESSION_ID" --tail 1 --view timeline --jsonl
xhist calls "omp/$SESSION_ID" --active --tail 1 --error --jsonl
```

After human intervention or `/new`/`/fork`, verify the `session` label against `xhist list --provider omp --project "$REPO" --tail 1 --jsonl` before attributing replies or sending follow-ups.

- **Standard repo CI/tests**: let `omp` run them; verify via `xhist calls "omp/$SESSION_ID" --active --tail 1 --tool bash --jsonl` and do not rerun identical checks on unchanged files.
- **Orchestrator review**: focus on `git diff` vs. requirements/edge cases and uncovered integration/visual checks; route concrete fixes back to `$WORKER`.

## 5. Retention & Cleanup

Never kill a managed terminal right after task completion. `python3 "$OMP_HERDR" sweep [--dry-run]` reaps **only** `managed=omp-herdr` terminals (never `working` or `herdr.pinned=1`): removes/unplaces exited ones, and reaps `idle`/`done` ones after **4h** if `herdr.seen >= turn` or **24h** otherwise. Reaped sessions remain on disk for `omp --resume <uuid>`.
