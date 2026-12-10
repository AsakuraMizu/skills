#!/usr/bin/env python3
"""Read-only inspector for Oh-My-Pi (omp) session transcripts and indexes."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import signal
import sqlite3
import sys
from pathlib import Path
from typing import Any


def get_agent_dir() -> Path:
    env_dir = os.environ.get("PI_CODING_AGENT_DIR")
    return Path(env_dir).expanduser() if env_dir else Path.home() / ".omp" / "agent"


def warn(msg: str) -> None:
    print(f"omp-sessions: warning: {msg}", file=sys.stderr)


def iso_from_epoch(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return ""
    if ts > 1e12:
        ts /= 1000.0
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_ro_db(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error as exc:
        warn(f"cannot open {path.name} ({exc}); falling back to jsonl files")
        return None


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in con.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def load_history_meta(agent_dir: Path) -> tuple[dict[str, str], dict[str, list[dict[str, Any]]]]:
    """Return (titles_by_id, recaps_by_id) from history.db, degrading gracefully on schema drift."""
    titles: dict[str, str] = {}
    recaps: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    con = open_ro_db(agent_dir / "history.db")
    if con is None:
        return titles, recaps
    try:
        tcols = table_columns(con, "session_titles")
        if {"session_id", "title"} <= tcols:
            for sid, title in con.execute("SELECT session_id, title FROM session_titles"):
                if sid and title:
                    titles[sid] = title
        elif tcols:
            warn("history.db session_titles schema changed; reading titles from jsonl headers")

        rcols = table_columns(con, "session_recaps")
        if {"session_id", "recap"} <= rcols:
            order_col = "created_at" if "created_at" in rcols else "id"
            sel_ts = "created_at" if "created_at" in rcols else "NULL"
            for sid, recap, ts in con.execute(
                f"SELECT session_id, recap, {sel_ts} FROM session_recaps ORDER BY {order_col} ASC"
            ):
                if sid and recap:
                    recaps[sid].append({"created_at": iso_from_epoch(ts), "recap": recap})
        elif rcols:
            warn("history.db session_recaps schema changed; skipping recaps")
    except sqlite3.Error as exc:
        warn(f"history.db query failed ({exc}); falling back to jsonl headers")
    finally:
        con.close()
    return titles, recaps


def extract_session_id_from_filename(path: Path) -> str:
    stem = path.stem
    if "_" in stem:
        return stem.split("_", 1)[1]
    return stem


def peek_jsonl_header(path: Path) -> dict[str, Any]:
    """Read header lines of a session jsonl without parsing the entire file."""
    info: dict[str, Any] = {
        "id": extract_session_id_from_filename(path),
        "cwd": "",
        "title": "",
        "created_at": "",
        "version": None,
    }
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for _ in range(12):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = obj.get("type")
                if t == "title" and obj.get("title"):
                    info["title"] = str(obj["title"]).strip()
                elif t == "session":
                    if obj.get("id"):
                        info["id"] = str(obj["id"])
                    if obj.get("cwd"):
                        info["cwd"] = str(obj["cwd"])
                    if obj.get("timestamp"):
                        info["created_at"] = str(obj["timestamp"])
                    if obj.get("version") is not None:
                        info["version"] = obj["version"]
                    if obj.get("title") and not info["title"]:
                        info["title"] = str(obj["title"]).strip()
                elif t == "title_change" and obj.get("title"):
                    info["title"] = str(obj["title"]).strip()
    except OSError:
        pass
    return info


def iter_session_files(agent_dir: Path) -> list[Path]:
    sess_root = agent_dir / "sessions"
    if not sess_root.is_dir():
        return []
    files: list[Path] = []
    for sub in sess_root.iterdir():
        if not sub.is_dir():
            continue
        for item in sub.iterdir():
            if item.is_file() and item.suffix == ".jsonl":
                files.append(item)
    return files


def resolve_session(agent_dir: Path, target: str) -> Path:
    as_path = Path(target).expanduser()
    if as_path.is_file():
        return as_path.resolve()

    needle = target.strip().lower()
    matches: list[Path] = []
    for fp in iter_session_files(agent_dir):
        sid = extract_session_id_from_filename(fp).lower()
        if sid == needle or sid.startswith(needle) or fp.stem.lower() == needle:
            matches.append(fp)

    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        # Prefer exact ID match if present
        exact = [m for m in matches if extract_session_id_from_filename(m).lower() == needle]
        if len(exact) == 1:
            return exact[0]
        names = "\n  ".join(str(m) for m in sorted(matches)[:10])
        sys.exit(f"error: ambiguous session prefix '{target}' ({len(matches)} matches):\n  {names}")
    sys.exit(f"error: session not found: '{target}'")


def extract_text_and_blocks(content: Any) -> tuple[str, str, list[dict[str, Any]]]:
    """Return (text, thinking, tool_calls) from a message content field."""
    if isinstance(content, str):
        return content, "", []
    if not isinstance(content, list):
        return "", "", []

    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            t = block.get("text")
            if isinstance(t, str) and t:
                texts.append(t)
        elif btype == "thinking":
            t = block.get("thinking") or block.get("text")
            if isinstance(t, str) and t:
                thinkings.append(t)
        elif btype == "toolCall":
            tool_calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "name": str(block.get("name") or "unknown"),
                    "intent": str(block.get("intent") or "").strip(),
                    "arguments": block.get("arguments") if isinstance(block.get("arguments"), dict) else {},
                }
            )
        else:
            # Preserve unknown text-like blocks gracefully
            t = block.get("text")
            if isinstance(t, str) and t:
                texts.append(t)
    return "\n".join(texts).strip(), "\n".join(thinkings).strip(), tool_calls


def extract_tool_result_text(msg: dict[str, Any]) -> str:
    text, _, _ = extract_text_and_blocks(msg.get("content"))
    if text:
        return text
    details = msg.get("details")
    if details:
        try:
            return json.dumps(details, ensure_ascii=False)
        except TypeError:
            return str(details)
    return ""


def summarize_tool_call(tc: dict[str, Any], is_error: bool | None) -> str:
    name = tc["name"]
    intent = tc["intent"]
    args = tc["arguments"]
    hint = ""
    if intent:
        hint = intent
    else:
        for key in ("command", "path", "file_path", "pattern", "query", "description", "url", "task"):
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                hint = val.strip().splitlines()[0]
                break
    if len(hint) > 120:
        hint = hint[:117] + "..."
    err = " [ERR]" if is_error else ""
    return f"{name}: {hint}{err}" if hint else f"{name}{err}"


def parse_session_file(path: Path) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    nodes: dict[str, dict[str, Any]] = {}
    children: dict[str, list[str]] = collections.defaultdict(list)
    meta: dict[str, Any] = {
        "id": extract_session_id_from_filename(path),
        "path": str(path),
        "cwd": "",
        "version": None,
        "created_at": "",
        "title": "",
    }
    models: list[str] = []
    seen_models: set[str] = set()
    active_leaf_hint: str | None = None
    last_node_id: str | None = None
    bad_lines = 0

    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                bad_lines += 1
                continue
            if not isinstance(obj, dict):
                continue

            entries.append(obj)
            t = obj.get("type")
            if t == "session":
                if obj.get("id"):
                    meta["id"] = str(obj["id"])
                if obj.get("cwd"):
                    meta["cwd"] = str(obj["cwd"])
                if obj.get("timestamp"):
                    meta["created_at"] = str(obj["timestamp"])
                if obj.get("version") is not None:
                    meta["version"] = obj["version"]
                if obj.get("title") and not meta["title"]:
                    meta["title"] = str(obj["title"]).strip()
            elif t in ("title", "title_change") and obj.get("title"):
                meta["title"] = str(obj["title"]).strip()
            elif t == "model_change":
                m = obj.get("model")
                if isinstance(m, str) and m and m not in seen_models:
                    seen_models.add(m)
                    models.append(m)
            elif t == "model_usage":
                m = obj.get("model")
                if isinstance(m, str) and m and m not in seen_models:
                    seen_models.add(m)
                    models.append(m)
                leaf_id = obj.get("activeLeafId")
                if isinstance(leaf_id, str) and leaf_id:
                    active_leaf_hint = leaf_id

            eid = obj.get("id")
            if t not in ("session", "title") and isinstance(eid, str) and eid:
                nodes[eid] = obj
                last_node_id = eid
                pid = obj.get("parentId")
                if isinstance(pid, str) and pid:
                    children[pid].append(eid)

    if bad_lines:
        warn(f"skipped {bad_lines} malformed jsonl line(s) in {path.name}")

    # Collect raw leaf nodes, then deduplicate pure metadata tails sharing the same last content node
    raw_leaves: list[str] = [eid for eid in nodes if not children.get(eid)]
    content_types = {"message", "compaction", "custom_message"}
    leaf_by_content: dict[str, str] = {}
    ordered_keys: list[str] = []
    for lid in raw_leaves:
        cur: str | None = lid
        seen: set[str] = set()
        anchor = lid
        while cur and cur in nodes and cur not in seen:
            seen.add(cur)
            if nodes[cur].get("type") in content_types:
                anchor = cur
                break
            pid = nodes[cur].get("parentId")
            cur = pid if isinstance(pid, str) and pid else None
        if anchor not in leaf_by_content:
            ordered_keys.append(anchor)
        leaf_by_content[anchor] = lid

    leaves = [leaf_by_content[k] for k in ordered_keys]

    # Resolve active leaf: follow activeLeafId downward to a deduplicated leaf if possible
    active_leaf: str | None = None
    if active_leaf_hint and active_leaf_hint in nodes:
        if active_leaf_hint in leaf_by_content:
            active_leaf = leaf_by_content[active_leaf_hint]
        else:
            cur = active_leaf_hint
            seen = set()
            while cur and cur not in seen:
                seen.add(cur)
                kids = children.get(cur)
                if not kids:
                    break
                cur = kids[-1]
            active_leaf = cur if cur in nodes else None
    if active_leaf is None or active_leaf not in leaves:
        active_leaf = leaves[-1] if leaves else last_node_id

    return {
        "meta": meta,
        "entries": entries,
        "nodes": nodes,
        "children": children,
        "leaves": leaves,
        "active_leaf": active_leaf,
        "models": models,
    }


def trace_branch(nodes: dict[str, dict[str, Any]], leaf_id: str | None) -> list[dict[str, Any]]:
    if not leaf_id or leaf_id not in nodes:
        return []
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur: str | None = leaf_id
    while cur and cur in nodes and cur not in seen:
        seen.add(cur)
        entry = nodes[cur]
        chain.append(entry)
        pid = entry.get("parentId")
        cur = pid if isinstance(pid, str) and pid else None
    chain.reverse()
    return chain


def normalize_entries(
    raw_entries: list[dict[str, Any]],
    view: str,
    include_thinking: bool,
) -> list[dict[str, Any]]:
    """Convert raw omp entries into clean, normalized records with turn numbers and tool error flags."""
    # Map toolCallId -> toolResult metadata across the selected sequence
    tool_results: dict[str, dict[str, Any]] = {}
    for entry in raw_entries:
        if entry.get("type") == "message":
            msg = entry.get("message") or {}
            if msg.get("role") == "toolResult":
                tcid = str(msg.get("toolCallId") or "")
                if tcid:
                    tool_results[tcid] = {
                        "tool_name": str(msg.get("toolName") or ""),
                        "is_error": bool(msg.get("isError", False)),
                        "text": extract_tool_result_text(msg),
                    }

    records: list[dict[str, Any]] = []
    turn = 0

    for entry in raw_entries:
        etype = entry.get("type")
        eid = str(entry.get("id") or "")
        pid = entry.get("parentId")
        ts = str(entry.get("timestamp") or "")

        if etype == "compaction":
            records.append(
                {
                    "kind": "compaction",
                    "turn": turn,
                    "id": eid,
                    "parent_id": pid,
                    "timestamp": ts,
                    "short_summary": str(entry.get("shortSummary") or "").strip(),
                    "summary": str(entry.get("summary") or "").strip(),
                }
            )
            continue

        if etype == "custom_message":
            if view == "dialogue":
                continue
            text, _, _ = extract_text_and_blocks(entry.get("content"))
            if text:
                records.append(
                    {
                        "kind": "message",
                        "turn": turn,
                        "id": eid,
                        "parent_id": pid,
                        "timestamp": ts,
                        "role": f"custom:{entry.get('customType') or 'message'}",
                        "text": text,
                        "tool_calls": [],
                    }
                )
            continue

        if etype != "message":
            continue

        msg = entry.get("message") or {}
        role = str(msg.get("role") or "")

        if role == "toolResult":
            if view == "full":
                tcid = str(msg.get("toolCallId") or "")
                records.append(
                    {
                        "kind": "tool_result",
                        "turn": turn,
                        "id": eid,
                        "parent_id": pid,
                        "timestamp": ts or iso_from_epoch(msg.get("timestamp")),
                        "tool_call_id": tcid,
                        "tool_name": str(msg.get("toolName") or ""),
                        "is_error": bool(msg.get("isError", False)),
                        "text": extract_tool_result_text(msg),
                    }
                )
            continue

        if role in ("user", "fileMention"):
            turn += 1

        text, thinking, tool_calls = extract_text_and_blocks(msg.get("content"))

        enriched_tcs: list[dict[str, Any]] = []
        if view != "dialogue":
            for tc in tool_calls:
                res = tool_results.get(tc["id"])
                is_err = res["is_error"] if res is not None else None
                item: dict[str, Any] = {
                    "id": tc["id"],
                    "name": tc["name"],
                    "intent": tc["intent"],
                    "is_error": bool(is_err) if is_err is not None else False,
                    "summary": summarize_tool_call(tc, is_err),
                }
                if view == "full":
                    item["arguments"] = tc["arguments"]
                enriched_tcs.append(item)

        if not text and not enriched_tcs and not (include_thinking and thinking):
            continue

        rec: dict[str, Any] = {
            "kind": "message",
            "turn": turn,
            "id": eid,
            "parent_id": pid,
            "timestamp": ts or iso_from_epoch(msg.get("timestamp")),
            "role": role,
            "text": text,
            "tool_calls": enriched_tcs,
        }
        if include_thinking and thinking:
            rec["thinking"] = thinking
        records.append(rec)

    return records


def parse_turn_range(spec: str) -> tuple[int, int | None]:
    if ".." in spec:
        a, b = spec.split("..", 1)
        start = int(a) if a.strip() else 0
        end = int(b) if b.strip() else None
        return start, end
    val = int(spec)
    return val, val


def format_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "K", "M", "G"):
        if size < 1024 or unit == "G":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{num}B"


def cmd_list(args: argparse.Namespace) -> None:
    agent_dir = get_agent_dir()
    titles, recaps = load_history_meta(agent_dir)
    proj_filter = args.project.lower() if args.project else None
    if proj_filter == ".":
        proj_filter = os.path.realpath(os.getcwd()).lower()

    rows: list[dict[str, Any]] = []
    for fp in iter_session_files(agent_dir):
        hdr = peek_jsonl_header(fp)
        sid = hdr["id"]
        cwd = hdr["cwd"]
        exists = bool(cwd and os.path.exists(cwd))
        if not args.all and not exists:
            continue
        if proj_filter:
            hay = f"{cwd} {fp.parent.name}".lower()
            if proj_filter not in hay:
                continue
        st = fp.stat()
        title = titles.get(sid) or hdr["title"] or ""
        recap_list = recaps.get(sid) or []
        latest_recap = recap_list[-1]["recap"] if recap_list else ""
        rows.append(
            {
                "id": sid,
                "cwd": cwd,
                "exists": exists,
                "updated_at": iso_from_epoch(st.st_mtime),
                "size_bytes": st.st_size,
                "title": title,
                "recap": latest_recap,
                "path": str(fp),
            }
        )

    rows.sort(key=lambda r: r["updated_at"], reverse=True)
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]

    if args.jsonl:
        for r in rows:
            print(json.dumps(r, ensure_ascii=False))
        return

    if not rows:
        print("No matching sessions found.")
        return

    for r in rows:
        status = "" if r["exists"] else " [orphan]"
        title = f" — {r['title']}" if r["title"] else ""
        print(f"{r['id'][:12]}  {r['updated_at'][:16]}  {format_size(r['size_bytes']):>6}  {r['cwd']}{status}{title}")
        if r["recap"]:
            snippet = r["recap"].replace("\n", " ")
            print(f"    recap: {snippet}")


def cmd_search(args: argparse.Namespace) -> None:
    agent_dir = get_agent_dir()
    db_path = agent_dir / "transcripts.db"
    con = open_ro_db(db_path)
    if con is None:
        sys.exit(f"error: transcripts.db unavailable at {db_path}; use rg over {agent_dir / 'sessions'} instead")

    try:
        fcols = table_columns(con, "files")
        mcols = table_columns(con, "messages")
        if not ({"id", "path", "session_id", "cwd"} <= fcols and {"id", "file", "role", "at"} <= mcols):
            sys.exit(
                f"error: transcripts.db schema changed; fall back to rg over {agent_dir / 'sessions'}"
            )

        sql = (
            "SELECT f.session_id, f.cwd, m.role, m.at, "
            "snippet(messages_fts, 0, '[', ']', '...', 18), f.path "
            "FROM messages_fts "
            "JOIN messages m ON m.id = messages_fts.rowid "
            "JOIN files f ON f.id = m.file "
            "WHERE messages_fts MATCH ? "
            "ORDER BY m.at DESC LIMIT ?"
        )
        query = args.query
        try:
            cur = con.execute(sql, (query, args.limit))
            hits = cur.fetchall()
        except sqlite3.OperationalError:
            # Quote query literally if FTS5 rejected syntax like hyphens (e.g., omp-tuned)
            escaped = '"' + query.replace('"', '""') + '"'
            cur = con.execute(sql, (escaped, args.limit))
            hits = cur.fetchall()
    finally:
        con.close()

    if args.jsonl:
        for sid, cwd, role, at_ms, snip, fpath in hits:
            print(
                json.dumps(
                    {
                        "session_id": sid,
                        "cwd": cwd,
                        "role": role,
                        "at": iso_from_epoch(at_ms),
                        "snippet": snip,
                        "path": fpath,
                    },
                    ensure_ascii=False,
                )
            )
        return

    if not hits:
        print("No matches in transcripts.db.")
        return

    for sid, cwd, role, at_ms, snip, _ in hits:
        clean_snip = " ".join(str(snip).split())
        print(f"{sid[:12]}  {iso_from_epoch(at_ms)[:16]}  [{role}]  {cwd}")
        print(f"    {clean_snip}")


def cmd_info(args: argparse.Namespace) -> None:
    agent_dir = get_agent_dir()
    fp = resolve_session(agent_dir, args.session)
    parsed = parse_session_file(fp)
    titles, recaps = load_history_meta(agent_dir)
    meta = parsed["meta"]
    sid = meta["id"]
    st = fp.stat()

    active_branch = trace_branch(parsed["nodes"], parsed["active_leaf"]) if parsed["nodes"] else parsed["entries"]

    # Summarize leaves
    leaf_summaries: list[dict[str, Any]] = []
    for lid in parsed["leaves"]:
        branch = trace_branch(parsed["nodes"], lid)
        preview = ""
        for e in reversed(branch):
            if e.get("type") == "message":
                txt, _, _ = extract_text_and_blocks((e.get("message") or {}).get("content"))
                if txt:
                    preview = " ".join(txt.split())[:100]
                    break
        leaf_summaries.append(
            {
                "id": lid,
                "active": lid == parsed["active_leaf"],
                "timestamp": str(parsed["nodes"][lid].get("timestamp") or ""),
                "depth": len(branch),
                "preview": preview,
            }
        )

    # Tool stats and compactions on active branch
    tool_results_err: dict[str, bool] = {}
    for e in active_branch:
        if e.get("type") == "message":
            msg = e.get("message") or {}
            if msg.get("role") == "toolResult":
                tcid = str(msg.get("toolCallId") or "")
                if tcid:
                    tool_results_err[tcid] = bool(msg.get("isError", False))

    tools: dict[str, dict[str, int]] = {}
    compactions: list[dict[str, Any]] = []
    turns = 0
    for e in active_branch:
        t = e.get("type")
        if t == "compaction":
            compactions.append(
                {
                    "id": str(e.get("id") or ""),
                    "timestamp": str(e.get("timestamp") or ""),
                    "short_summary": str(e.get("shortSummary") or "").strip(),
                }
            )
        elif t == "message":
            msg = e.get("message") or {}
            if msg.get("role") in ("user", "fileMention"):
                turns += 1
            _, _, tcs = extract_text_and_blocks(msg.get("content"))
            for tc in tcs:
                stat = tools.setdefault(tc["name"], {"calls": 0, "errors": 0})
                stat["calls"] += 1
                if tool_results_err.get(tc["id"]):
                    stat["errors"] += 1

    # Companion artifacts directory
    art_dir = fp.with_suffix("")
    artifacts: list[str] = []
    if art_dir.is_dir():
        artifacts = sorted(p.name for p in art_dir.iterdir())

    out = {
        "id": sid,
        "path": str(fp),
        "cwd": meta["cwd"],
        "version": meta["version"],
        "created_at": meta["created_at"],
        "updated_at": iso_from_epoch(st.st_mtime),
        "size_bytes": st.st_size,
        "title": titles.get(sid) or meta["title"] or "",
        "recaps": recaps.get(sid) or [],
        "models": parsed["models"],
        "turns": turns,
        "entries": len(parsed["entries"]),
        "compactions": compactions,
        "leaves": leaf_summaries,
        "tools": dict(sorted(tools.items(), key=lambda kv: -kv[1]["calls"])),
        "artifacts_dir": str(art_dir) if art_dir.is_dir() else None,
        "artifacts": artifacts,
    }

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print(f"Session:   {out['id']}")
    print(f"Title:     {out['title'] or '(none)'}")
    print(f"CWD:       {out['cwd'] or '(unknown)'}")
    print(f"File:      {out['path']} ({format_size(out['size_bytes'])}, v{out['version']})")
    print(f"Time:      {out['created_at']} .. {out['updated_at']}")
    print(f"Models:    {', '.join(out['models']) or '(none)'}")
    print(f"Activity:  {out['turns']} user turns, {out['entries']} raw entries, {len(out['leaves'])} branch leaf(s)")

    if out["recaps"]:
        print("\nRecaps:")
        for r in out["recaps"]:
            print(f"  - [{r['created_at'][:16]}] {r['recap']}")

    if out["compactions"]:
        print("\nCompactions (active branch):")
        for c in out["compactions"]:
            print(f"  - {c['id']} [{c['timestamp'][:16]}] {c['short_summary']}")

    if out["tools"]:
        parts = [
            f"{k}:{v['calls']}" + (f"({v['errors']}err)" if v["errors"] else "")
            for k, v in out["tools"].items()
        ]
        print("\nTools (active branch): " + ", ".join(parts))

    if len(out["leaves"]) > 1:
        print("\nBranch Leaves:")
        for lf in out["leaves"]:
            mark = "*" if lf["active"] else " "
            print(f"  {mark} {lf['id']}  depth={lf['depth']}  [{lf['timestamp'][:16]}]  {lf['preview']}")

    if out["artifacts_dir"]:
        subagents = [a for a in out["artifacts"] if a.endswith(".jsonl")]
        print(f"\nArtifacts: {out['artifacts_dir']} ({len(out['artifacts'])} files, {len(subagents)} subagent jsonl)")
        if subagents:
            print("  subagents: " + ", ".join(subagents[:10]))


def cmd_read(args: argparse.Namespace) -> None:
    agent_dir = get_agent_dir()
    fp = resolve_session(agent_dir, args.session)
    parsed = parse_session_file(fp)

    if args.linear or not parsed["nodes"]:
        seq = parsed["entries"]
    else:
        leaf = args.leaf or parsed["active_leaf"]
        if leaf not in parsed["nodes"]:
            sys.exit(f"error: leaf id '{leaf}' not found in {fp.name}; run 'info' to list leaves")
        seq = trace_branch(parsed["nodes"], leaf)

    records = normalize_entries(seq, view=args.view, include_thinking=args.thinking)

    if args.turns:
        start, end = parse_turn_range(args.turns)
        records = [r for r in records if r["turn"] >= start and (end is None or r["turn"] <= end)]
    elif args.tail and args.tail > 0:
        max_turn = max((r["turn"] for r in records), default=0)
        min_turn = max(0, max_turn - args.tail + 1)
        records = [r for r in records if r["turn"] >= min_turn]

    if args.jsonl:
        for rec in records:
            print(json.dumps(rec, ensure_ascii=False))
        return

    meta = parsed["meta"]
    print(f"# Session {meta['id']} ({meta['cwd']})")
    if meta["title"]:
        print(f"Title: {meta['title']}")
    print()

    for rec in records:
        kind = rec["kind"]
        if kind == "compaction":
            print(f"## [Turn {rec['turn']}] Compaction ({rec['timestamp'][:16]})")
            if rec["short_summary"]:
                print(f"> {rec['short_summary']}\n")
            if rec["summary"]:
                print(rec["summary"])
                print()
        elif kind == "tool_result":
            err = " [ERR]" if rec["is_error"] else ""
            print(f"### Tool Result: {rec['tool_name']} ({rec['tool_call_id']}){err}")
            print("```")
            print(rec["text"])
            print("```\n")
        elif kind == "message":
            role = rec["role"]
            print(f"## [Turn {rec['turn']}] {role} ({rec['timestamp'][:16]}) `{rec['id']}`")
            if rec.get("thinking"):
                print("<thinking>")
                print(rec["thinking"])
                print("</thinking>\n")
            if rec["text"]:
                print(rec["text"])
                print()
            for tc in rec["tool_calls"]:
                if args.view == "full":
                    err = " [ERR]" if tc["is_error"] else ""
                    print(f"- **tool** `{tc['name']}` (`{tc['id']}`){err}: {tc['intent']}")
                    if tc.get("arguments"):
                        print("  ```json")
                        print("  " + json.dumps(tc["arguments"], ensure_ascii=False))
                        print("  ```")
                else:
                    print(f"- `{tc['summary']}`")
            if rec["tool_calls"]:
                print()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="omp_sessions.py",
        description="Read-only inspector for Oh-My-Pi (omp) sessions and indexes.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="List sessions with titles and recaps")
    p_list.add_argument("project", nargs="?", help="Optional project path/substring filter ('.' for cwd)")
    p_list.add_argument("--all", action="store_true", help="Include orphan sessions whose cwd no longer exists")
    p_list.add_argument("--limit", type=int, default=0, help="Limit number of rows (0 = unlimited)")
    p_list.add_argument("--jsonl", action="store_true", help="Output one JSON object per line")
    p_list.set_defaults(func=cmd_list)

    p_search = sub.add_parser("search", help="Full-text search across transcripts.db (FTS5)")
    p_search.add_argument("query", help="FTS5 search query")
    p_search.add_argument("--limit", type=int, default=30, help="Maximum hits (default: 30)")
    p_search.add_argument("--jsonl", action="store_true", help="Output one JSON object per line")
    p_search.set_defaults(func=cmd_search)

    p_info = sub.add_parser("info", help="Show session structure, branches, tools, recaps, and artifacts")
    p_info.add_argument("session", help="Session ID (or unique prefix) or path to a .jsonl file")
    p_info.add_argument("--json", action="store_true", help="Output a single JSON object")
    p_info.set_defaults(func=cmd_info)

    p_read = sub.add_parser("read", help="Read normalized session transcript along a branch")
    p_read.add_argument("session", help="Session ID (or unique prefix) or path to a .jsonl file")
    p_read.add_argument(
        "--view",
        choices=("timeline", "dialogue", "full"),
        default="timeline",
        help="Output detail level (default: timeline)",
    )
    p_read.add_argument("--leaf", help="Branch leaf entry ID (default: active leaf)")
    p_read.add_argument("--linear", action="store_true", help="Read all entries in raw file order instead of one branch")
    p_read.add_argument("--turns", help="Turn range filter, e.g. '1..10', '20..', or '5'")
    p_read.add_argument("--tail", type=int, help="Show only the last N user turns")
    p_read.add_argument("--thinking", action="store_true", help="Include assistant thinking blocks")
    p_read.add_argument("--jsonl", action="store_true", help="Output normalized JSONL for jq/rg")
    p_read.set_defaults(func=cmd_read)

    return p


def main() -> None:
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
