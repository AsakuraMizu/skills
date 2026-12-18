#!/usr/bin/env python3
"""Spawn, place, and reap managed interactive omp workers in herdr-core/herdr-app."""

import argparse
import json
import os
import subprocess
import sys
import time
import uuid

DOC_NAME = "herdr-app"
MANAGED_VALUE = "omp-herdr"
SEEN_TTL_MS = 4 * 3600 * 1000
UNSEEN_TTL_MS = 24 * 3600 * 1000


class HcError(RuntimeError):
    pass


def run_hc(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(["hc", *args], text=True, capture_output=True)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise HcError(f"hc {' '.join(args)} failed (exit {proc.returncode}): {detail}")
    return proc


def rpc(method: str, params: dict) -> dict:
    proc = subprocess.Popen(
        ["hc", "connect"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"
    try:
        out, err = proc.communicate(req, timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    if proc.returncode != 0:
        raise RuntimeError(f"hc connect failed ({proc.returncode}): {err.strip()}")
    for line in out.splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        if msg.get("id") == 1:
            if "error" in msg:
                error = msg["error"]
                kind = (error.get("data") or {}).get("kind") if isinstance(error, dict) else None
                raise RpcError(kind, error)
            return msg["result"]
    raise RuntimeError(f"missing JSON-RPC response from hc connect: {out.strip()}")


class RpcError(RuntimeError):
    def __init__(self, kind: str | None, payload: object) -> None:
        super().__init__(f"RPC error ({kind}): {payload}")
        self.kind = kind


def canonical(path: str | None) -> str:
    if not path:
        return ""
    return os.path.realpath(os.path.expanduser(path))


def collect_terminals(node: object, out: set[str]) -> None:
    if not isinstance(node, dict):
        return
    term = (node.get("content") or {}).get("terminal")
    if isinstance(term, str):
        out.add(term)
    for child in node.get("children") or []:
        collect_terminals(child, out)
    for flt in node.get("floating") or []:
        collect_terminals(flt, out)


def prune_node(node: object, targets: set[str]) -> object | None:
    if not isinstance(node, dict):
        return node
    if (node.get("content") or {}).get("terminal") in targets:
        return None
    has_floating = False
    if "floating" in node and isinstance(node["floating"], list):
        kept_floats = []
        for flt in node["floating"]:
            pruned_flt = prune_node(flt, targets)
            if pruned_flt is not None:
                kept_floats.append(pruned_flt)
        node["floating"] = kept_floats
        has_floating = bool(kept_floats)
    if "children" in node and isinstance(node["children"], list):
        kept = []
        for child in node["children"]:
            pruned = prune_node(child, targets)
            if pruned is not None:
                kept.append(pruned)
        node["children"] = kept
        if not kept and not has_floating:
            return None
    return node


def update_doc(mutator) -> bool:
    """Apply mutator(doc) -> changed with optimistic CAS retries."""
    for _ in range(5):
        res = rpc("doc.get", {"name": DOC_NAME})
        version = res["version"]
        doc = res["value"] if isinstance(res.get("value"), dict) else {"spaces": []}
        if not mutator(doc):
            return False
        try:
            rpc("doc.set", {"name": DOC_NAME, "version": version, "value": doc})
            return True
        except RpcError as exc:
            if exc.kind == "conflict":
                continue
            raise
    raise RuntimeError("doc.set failed after 5 CAS retries")


def place_terminal(terminal: str, cwd: str | None = None, tab_name: str | None = None) -> dict:
    info = json.loads(run_hc("get", "--json", terminal).stdout)
    addr = info["address"]
    resolved_tab = tab_name or info.get("name") or addr
    raw_cwd = cwd or info.get("cwd") or ""
    repo_cwd = os.path.abspath(os.path.expanduser(raw_cwd)) if raw_cwd else ""
    repo_real = canonical(repo_cwd)

    all_terms = json.loads(run_hc("ls", "--all", "--json").stdout).get("terminals", [])
    cwd_by_addr = {
        t["address"]: canonical((t.get("foreground") or {}).get("cwd") or t.get("cwd"))
        for t in all_terms
    }

    def mutate(doc: dict) -> bool:
        spaces = doc.setdefault("spaces", [])
        placed: set[str] = set()
        for sp in spaces:
            for tab in sp.get("tabs") or []:
                collect_terminals(tab.get("root"), placed)
        if addr in placed:
            return False

        tab_id = "tb" + uuid.uuid4().hex
        pane_id = "p" + uuid.uuid4().hex
        new_tab = {
            "id": tab_id,
            "name": resolved_tab,
            "root": {
                "id": tab_id,
                "type": "row",
                "children": [
                    {
                        "id": pane_id,
                        "type": "block",
                        "content": {"terminal": addr},
                    }
                ],
            },
        }

        target_space = None
        if repo_real:
            for sp in spaces:
                if canonical(sp.get("folder")) == repo_real:
                    target_space = sp
                    break
            if target_space is None:
                for sp in spaces:
                    sp_terms: set[str] = set()
                    for tab in sp.get("tabs") or []:
                        collect_terminals(tab.get("root"), sp_terms)
                    if any(cwd_by_addr.get(t) == repo_real for t in sp_terms):
                        target_space = sp
                        break

        if target_space is not None:
            target_space.setdefault("tabs", []).append(new_tab)
        else:
            spaces.append(
                {
                    "id": "sp" + uuid.uuid4().hex,
                    "name": "",
                    "folder": repo_cwd,
                    "tabs": [new_tab],
                }
            )
        return True

    changed = update_doc(mutate)
    return {"address": addr, "placed": changed, "tab": resolved_tab, "cwd": repo_cwd}


def cmd_place(args: argparse.Namespace) -> int:
    result = place_terminal(args.terminal, cwd=args.cwd, tab_name=args.name)
    print(json.dumps(result))
    return 0


def remove_from_doc(targets: set[str]) -> bool:
    if not targets:
        return False

    def mutate(doc: dict) -> bool:
        spaces = doc.get("spaces")
        if not isinstance(spaces, list):
            return False
        before = json.dumps(spaces, sort_keys=True)
        new_spaces = []
        for sp in spaces:
            new_tabs = []
            for tab in sp.get("tabs") or []:
                pruned = prune_node(tab.get("root"), targets)
                if pruned is not None:
                    tab["root"] = pruned
                    new_tabs.append(tab)
            if new_tabs:
                sp["tabs"] = new_tabs
                new_spaces.append(sp)
        doc["spaces"] = new_spaces
        return json.dumps(new_spaces, sort_keys=True) != before

    return update_doc(mutate)


def cmd_unplace(args: argparse.Namespace) -> int:
    targets = set(args.terminals)
    changed = remove_from_doc(targets)
    print(json.dumps({"removed": sorted(targets), "changed": changed}))
    return 0


def sweep_workers(dry_run: bool = False) -> list[dict]:
    now = int(time.time() * 1000)
    terminals = json.loads(run_hc("ls", "--all", "--json").stdout).get("terminals", [])
    reaped: list[dict] = []
    to_unplace: set[str] = set()

    for t in terminals:
        labels = t.get("labels") or {}
        if labels.get("managed") != MANAGED_VALUE:
            continue
        addr = t["address"]
        name = t.get("name") or addr
        cwd = t.get("cwd") or ""

        if labels.get("herdr.pinned"):
            continue

        if t.get("state") != "live":
            if not dry_run:
                run_hc("rm", addr, check=False)
            to_unplace.add(addr)
            reaped.append({"address": addr, "name": name, "cwd": cwd, "reason": "exited"})
            continue

        st = (t.get("status") or {}).get("state")
        if st not in ("idle", "done"):
            continue

        status_ms = t.get("status_ms") or t.get("created_ms") or now
        age = now - status_ms
        turn = t.get("turn") or 0
        seen = labels.get("herdr.seen")
        seen_ok = isinstance(seen, str) and seen.isdigit() and int(seen) >= turn

        reason = None
        if seen_ok and age > SEEN_TTL_MS:
            reason = "seen_ttl"
        elif age > UNSEEN_TTL_MS:
            reason = "unseen_ttl"

        if reason:
            if not dry_run:
                run_hc("kill", addr, check=False)
                time.sleep(0.2)
                run_hc("rm", addr, check=False)
            to_unplace.add(addr)
            reaped.append({"address": addr, "name": name, "cwd": cwd, "reason": reason})

    if to_unplace and not dry_run:
        remove_from_doc(to_unplace)

    return reaped


def cmd_sweep(args: argparse.Namespace) -> int:
    reaped = sweep_workers(dry_run=args.dry_run)
    for item in reaped:
        prefix = "[dry-run] would reap" if args.dry_run else "reaped"
        print(f"{prefix} {item['address']} ({item['name']}, cwd={item['cwd']}, reason={item['reason']})")
    return 0


def cmd_spawn(args: argparse.Namespace) -> int:
    if args.wait and not args.prompt_stdin:
        print("error: --wait requires --prompt-stdin", file=sys.stderr)
        return 2
    if args.session_id and args.resume:
        print("error: --session-id and --resume are mutually exclusive", file=sys.stderr)
        return 2

    repo_cwd = os.path.abspath(os.path.expanduser(args.cwd))
    if not os.path.isdir(repo_cwd):
        print(f"error: --cwd does not exist or is not a directory: {repo_cwd}", file=sys.stderr)
        return 2

    prompt: str | None = None
    if args.prompt_stdin:
        prompt = sys.stdin.read()
        if not prompt.strip():
            print("error: --prompt-stdin set but stdin was empty", file=sys.stderr)
            return 2

    reaped: list[dict] = []
    if not args.no_sweep:
        reaped = sweep_workers(dry_run=False)
        for item in reaped:
            print(
                f"reaped {item['address']} ({item['name']}, cwd={item['cwd']}, reason={item['reason']})",
                file=sys.stderr,
                flush=True,
            )

    is_resume = bool(args.resume)
    session_id = args.resume if is_resume else (args.session_id or str(uuid.uuid4()))
    omp_cmd = ["omp", "--resume" if is_resume else "--session-id", session_id]
    if args.model:
        omp_cmd.extend(["--model", args.model])

    run_hc("run", "--bg", "--name", args.worker, "--cwd", repo_cwd, "--", *omp_cmd)
    run_hc("label", args.worker, f"managed={MANAGED_VALUE}", f"session={session_id}")
    place_info = place_terminal(args.worker, cwd=repo_cwd, tab_name=args.tab_name)

    ready_proc = run_hc(
        "wait",
        "--timeout",
        str(args.ready_timeout),
        "--json",
        args.worker,
        check=False,
    )
    try:
        ready_res = json.loads(ready_proc.stdout) if ready_proc.stdout.strip() else {}
    except json.JSONDecodeError:
        ready_res = {"raw_stdout": ready_proc.stdout}

    if (
        ready_proc.returncode != 0
        or not ready_res.get("ended")
        or ready_res.get("status") not in ("idle", "done")
    ):
        tail = run_hc("read", "--lines", "30", args.worker, check=False).stdout
        err_payload = {
            "error": "worker did not reach ready idle state",
            "worker": args.worker,
            "address": place_info["address"],
            "session_id": session_id,
            "wait_exit": ready_proc.returncode,
            "ready": ready_res,
            "tail": tail,
        }
        print(json.dumps(err_payload, ensure_ascii=False), file=sys.stderr)
        return 1

    print(
        f"spawned worker={args.worker} address={place_info['address']} session={session_id}",
        file=sys.stderr,
        flush=True,
    )

    result: dict = {
        "worker": args.worker,
        "address": place_info["address"],
        "session_id": session_id,
        "cwd": repo_cwd,
        "placed": place_info["placed"],
        "reaped": reaped,
        "ready": ready_res,
    }

    if prompt is not None:
        send_args = ["send", "--json"]
        if args.wait:
            send_args.extend(["--wait", "--timeout", str(args.timeout)])
        send_args.extend([args.worker, prompt])
        send_proc = run_hc(*send_args, check=False)
        if send_proc.returncode != 0:
            err_detail = (send_proc.stderr or send_proc.stdout or "").strip()
            print(
                f"error: hc send failed (exit {send_proc.returncode}): {err_detail}",
                file=sys.stderr,
            )
            result["send_error"] = err_detail
            print(json.dumps(result, ensure_ascii=False))
            return send_proc.returncode
        try:
            result["send"] = json.loads(send_proc.stdout)
        except json.JSONDecodeError:
            result["send"] = {"raw_stdout": send_proc.stdout}

    print(json.dumps(result, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Spawn, place, and reap managed omp-herdr workers."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_spawn = sub.add_parser(
        "spawn",
        help="Sweep stale workers, launch/resume omp in hc, place in herdr-app, wait ready, and optionally send stdin verbatim",
    )
    p_spawn.add_argument("worker", help="Worker terminal name (e.g. omp-topic)")
    p_spawn.add_argument("--cwd", required=True, help="Project directory")
    p_spawn.add_argument("--session-id", help="Explicit UUID for a new omp session")
    p_spawn.add_argument("--resume", help="Existing omp session UUID to resume")
    p_spawn.add_argument("--model", help="Optional omp --model override")
    p_spawn.add_argument("--tab-name", help="Tab label in herdr-app (defaults to worker name)")
    p_spawn.add_argument("--no-sweep", action="store_true", help="Skip global stale-worker sweep")
    p_spawn.add_argument(
        "--ready-timeout",
        type=int,
        default=60,
        help="Seconds to wait for omp boot to become idle (default: 60)",
    )
    p_spawn.add_argument(
        "--prompt-stdin",
        action="store_true",
        help="Read initial prompt from stdin and send it verbatim once omp is idle",
    )
    p_spawn.add_argument(
        "--wait",
        action="store_true",
        help="With --prompt-stdin, pass --wait to hc send",
    )
    p_spawn.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="With --wait, timeout in seconds for hc send --wait (default: 120)",
    )
    p_spawn.set_defaults(func=cmd_spawn)

    p_place = sub.add_parser("place", help="Place a live hc terminal into the matching project Space")
    p_place.add_argument("terminal", help="Terminal address or name")
    p_place.add_argument("--cwd", help="Project directory to match or create a Space for")
    p_place.add_argument("--name", help="Tab label (defaults to terminal name)")
    p_place.set_defaults(func=cmd_place)

    p_unplace = sub.add_parser("unplace", help="Remove terminal pane(s) from herdr-app layout")
    p_unplace.add_argument("terminals", nargs="+", help="Terminal address(es) to remove")
    p_unplace.set_defaults(func=cmd_unplace)

    p_sweep = sub.add_parser("sweep", help="Reap exited or stale managed=omp-herdr terminals globally")
    p_sweep.add_argument("--dry-run", action="store_true", help="Report candidates without killing or removing")
    p_sweep.set_defaults(func=cmd_sweep)

    args = parser.parse_args()
    try:
        return args.func(args)
    except (HcError, RpcError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
