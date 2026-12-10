#!/usr/bin/env python3
"""Place managed omp terminals into herdr-app's layout document and reap stale ones."""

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


def run_hc(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["hc", *args], text=True, capture_output=True, check=check)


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


def cmd_place(args: argparse.Namespace) -> int:
    info = json.loads(run_hc("get", "--json", args.terminal).stdout)
    addr = info["address"]
    tab_name = args.name or info.get("name") or addr
    raw_cwd = args.cwd or info.get("cwd") or ""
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
            "name": tab_name,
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
    print(json.dumps({"address": addr, "placed": changed, "tab": tab_name, "cwd": repo_cwd}))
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


def cmd_sweep(args: argparse.Namespace) -> int:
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
            if not args.dry_run:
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
            if not args.dry_run:
                run_hc("kill", addr, check=False)
                time.sleep(0.2)
                run_hc("rm", addr, check=False)
            to_unplace.add(addr)
            reaped.append({"address": addr, "name": name, "cwd": cwd, "reason": reason})

    if to_unplace and not args.dry_run:
        remove_from_doc(to_unplace)

    for item in reaped:
        prefix = "[dry-run] would reap" if args.dry_run else "reaped"
        print(f"{prefix} {item['address']} ({item['name']}, cwd={item['cwd']}, reason={item['reason']})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage herdr-app layout and stale omp-herdr workers.")
    sub = parser.add_subparsers(dest="cmd", required=True)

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
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
