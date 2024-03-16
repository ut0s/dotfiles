#!/usr/bin/env python3
"""Save and restore Rex window (tab) and session pane layouts."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

REX_CONFIG_DIR = Path.home() / ".config" / "rex"
LAYOUTS_DIR = REX_CONFIG_DIR / "layouts"
SESSIONS_DIR = REX_CONFIG_DIR / "sessions"
MAX_LABEL_LEN = 128
SAVED_LABEL_PREFIX = "• "
IGNORED_SHELLS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "fish",
        "dash",
        "ash",
        "ksh",
        "mksh",
        "oksh",
        "pdksh",
        "yash",
        "csh",
        "tcsh",
        "nu",
        "nushell",
        "login",
    }
)


def run_rex(args: list[str], stdin_data: str | None = None) -> Any:
    """Run a rex CLI command and return parsed JSON output."""
    cmd = ["rex", *args]
    result = subprocess.run(
        cmd,
        input=stdin_data,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        err = result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"`{' '.join(cmd)}` failed: {err}")
    output = result.stdout.strip()
    if not output:
        return None
    return json.loads(output)


def resolve_file_path(base_dir: Path, name: str) -> Path:
    """Resolve and validate a JSON file path under base_dir."""
    clean = name.strip()
    if clean.endswith(".json"):
        clean = clean[:-5]
    if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
        raise ValueError(f"Invalid name: {name!r}")
    return base_dir / f"{clean}.json"


def sanitize_default_name(label: str) -> str:
    """Convert a window or session label into a safe default file name."""
    sanitized = re.sub(r"[\\/\0]+", "-", label).strip()
    if not sanitized or sanitized in {".", ".."}:
        return "default"
    return sanitized


def strip_saved_prefix(label: str) -> str:
    """Remove leading saved-layout indicator prefixes from a tab label."""
    cleaned = label.strip()
    while cleaned.startswith(SAVED_LABEL_PREFIX):
        cleaned = cleaned[len(SAVED_LABEL_PREFIX) :].lstrip()
    return cleaned


def format_saved_label(label: str) -> str:
    """Format a tab label with the saved-layout indicator prefix."""
    cleaned = strip_saved_prefix(label)
    if not cleaned:
        return ""
    max_body_len = MAX_LABEL_LEN - len(SAVED_LABEL_PREFIX)
    return f"{SAVED_LABEL_PREFIX}{cleaned[:max_body_len]}"


def set_window_label_safe(session_id: str, window_id: str, label: str) -> bool:
    """Set a window's label without failing the whole operation on error."""
    try:
        run_rex(
            ["api", "call", "-s", session_id, "session.set_window_label", "-"],
            stdin_data=json.dumps({"window_id": window_id, "label": label[:MAX_LABEL_LEN]}),
        )
    except RuntimeError:
        return False
    return True


def load_saved_layout_labels(base_dir: Path) -> set[str]:
    """Return normalized layout names (file stems and window_labels) saved in base_dir."""
    if not base_dir.exists():
        return set()
    names: set[str] = set()
    for path in base_dir.glob("*.json"):
        if not path.is_file():
            continue
        names.add(path.stem)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        window_label = data.get("window_label")
        if isinstance(window_label, str):
            cleaned = strip_saved_prefix(window_label)
            if cleaned:
                names.add(cleaned)
                names.add(sanitize_default_name(cleaned))
    return names


def resolve_target_session_and_window() -> tuple[str, str | None]:
    """Get the current Rex session_id and optional window_id."""
    whoami = run_rex(["whoami", "--json"])
    session_id = whoami.get("session_id")
    window_id = whoami.get("window_id")

    if not session_id:
        sessions = run_rex(["ls", "--json"]).get("sessions", [])
        if len(sessions) == 1:
            session_id = sessions[0]["session_id"]
        else:
            raise RuntimeError(
                "Could not determine current Rex session (REX_BLOCK is not set and multiple sessions exist)."
            )

    return session_id, window_id


def get_block_process(block_id: str) -> dict[str, Any] | None:
    """Fetch process information for a terminal block."""
    try:
        proc = run_rex(["block", "call", "-b", block_id, "process", "{}"])
    except RuntimeError:
        return None
    return proc if isinstance(proc, dict) else None


def get_block_cwd(block_id: str, proc: dict[str, Any] | None = None) -> str | None:
    """Fetch the working directory of a terminal block."""
    if proc is None:
        proc = get_block_process(block_id)

    if isinstance(proc, dict):
        fg = proc.get("foreground")
        if isinstance(fg, dict) and fg.get("cwd"):
            return fg["cwd"]
        for ancestor in proc.get("ancestors") or []:
            if isinstance(ancestor, dict) and ancestor.get("cwd"):
                return ancestor["cwd"]

    try:
        pwd_res = run_rex(["block", "call", "-b", block_id, "pwd", "{}"])
    except RuntimeError:
        return None

    if isinstance(pwd_res, dict) and pwd_res.get("pwd"):
        raw = pwd_res["pwd"]
        if raw.startswith("file://"):
            parsed = urlparse(raw)
            return unquote(parsed.path) or None
        return raw
    return None


def get_process_cmdline(pid: int) -> str | None:
    """Return the full command line for a running process via ps."""
    try:
        result = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            text=True,
            capture_output=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    cmdline = result.stdout.strip()
    return cmdline or None


def should_ignore_command(name: str, cmdline: str) -> bool:
    """Return True for bare shells or the layout save command itself."""
    base_name = Path(name).name.lstrip("-").lower()
    if base_name in IGNORED_SHELLS:
        return True
    if "layout.py" in cmdline and (" save" in cmdline or " save-session" in cmdline):
        return True
    if "g:rex:save" in cmdline or "g:rex:session:save" in cmdline:
        return True
    return False


def get_block_command(proc: dict[str, Any] | None) -> str | None:
    """Extract the foreground command line for a terminal block, if non-shell."""
    if not isinstance(proc, dict):
        return None
    fg = proc.get("foreground")
    if not isinstance(fg, dict):
        return None

    name = fg.get("name") or fg.get("argv0") or fg.get("path") or ""
    if not isinstance(name, str) or not name:
        return None

    cmdline: str | None = None
    pid = fg.get("pid")
    if isinstance(pid, int) and pid > 0:
        cmdline = get_process_cmdline(pid)
    if not cmdline:
        fallback = fg.get("argv0") or fg.get("invoked_path") or name
        cmdline = fallback if isinstance(fallback, str) and fallback.strip() else None
    if not cmdline:
        return None

    if should_ignore_command(name, cmdline):
        return None
    return cmdline


def convert_layout_node(
    node: dict[str, Any],
    blocks_by_id: dict[str, dict[str, Any]],
    leaf_block_ids: list[str],
) -> dict[str, Any]:
    """Recursively convert a Rex inspect layout node into a create/new_window layout node."""
    if "split" in node and node["split"]:
        split = node["split"]
        out_split: dict[str, Any] = {
            "direction": split["direction"],
            "before": convert_layout_node(split["before"], blocks_by_id, leaf_block_ids),
            "after": convert_layout_node(split["after"], blocks_by_id, leaf_block_ids),
        }
        if split.get("ratio") is not None:
            out_split["ratio"] = split["ratio"]
        return {"split": out_split}

    block_id = node.get("block_id")
    if not block_id or block_id not in blocks_by_id:
        raise RuntimeError(f"Layout references unknown block_id: {block_id!r}")

    leaf_block_ids.append(block_id)
    blk = blocks_by_id[block_id]
    flavor = blk["flavor"]
    block_spec: dict[str, Any] = {"flavor": flavor}

    label = blk.get("label")
    if isinstance(label, str) and label:
        block_spec["label"] = label[:MAX_LABEL_LEN]

    if flavor.startswith("com.superlogical.terminal."):
        proc = get_block_process(block_id)
        cwd = get_block_cwd(block_id, proc=proc)
        if cwd:
            block_spec["options"] = {"cwd": cwd}
        command = get_block_command(proc)
        if command:
            block_spec["command"] = command

    return {"block": block_spec}


def prepare_layout_for_api(node: dict[str, Any]) -> dict[str, Any]:
    """Convert a saved layout tree into a Rex API layout tree using initial_input."""
    if "split" in node and node["split"]:
        split = node["split"]
        out_split: dict[str, Any] = {
            "direction": split["direction"],
            "before": prepare_layout_for_api(split["before"]),
            "after": prepare_layout_for_api(split["after"]),
        }
        if split.get("ratio") is not None:
            out_split["ratio"] = split["ratio"]
        return {"split": out_split}

    blk = node.get("block") or {}
    out_blk = {k: v for k, v in blk.items() if k != "command"}
    options = dict(out_blk.get("options") or {})

    command = blk.get("command")
    if isinstance(command, str) and command.strip() and "initial_input" not in options:
        options["initial_input"] = f"{command.rstrip()}\n"

    if options:
        out_blk["options"] = options

    return {"block": out_blk}


def extract_window_payload(window: dict[str, Any], fallback_label: str) -> tuple[dict[str, Any], int]:
    """Extract a serializable window layout payload and its pane count."""
    layers = window.get("layers") or []
    tiled_layer = next((l for l in layers if l.get("kind") == "tiled"), None)
    if tiled_layer is None or not tiled_layer.get("layout"):
        raise RuntimeError(f"Window {window.get('label') or window.get('window_id')} has no tiled layout.")

    blocks_by_id = {b["block_id"]: b for b in tiled_layer.get("blocks") or []}
    leaf_block_ids: list[str] = []
    layout = convert_layout_node(tiled_layer["layout"], blocks_by_id, leaf_block_ids)

    focused_index = 0
    focused_id = window.get("focused_block_id")
    if focused_id in leaf_block_ids:
        focused_index = leaf_block_ids.index(focused_id)

    window_label = strip_saved_prefix(window.get("label") or fallback_label) or fallback_label
    payload = {
        "window_label": window_label[:MAX_LABEL_LEN],
        "focused_index": focused_index,
        "layout": layout,
    }
    return payload, len(leaf_block_ids)


def list_saved_items(base_dir: Path) -> list[str]:
    """Return sorted stems of saved JSON files under base_dir."""
    if not base_dir.exists():
        return []
    return sorted(p.stem for p in base_dir.glob("*.json") if p.is_file())


def collect_layout_panes(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect block specs from a layout tree in display order."""
    if "split" in node and node["split"]:
        split = node["split"]
        return collect_layout_panes(split["before"]) + collect_layout_panes(split["after"])
    if "block" in node and node["block"]:
        return [node["block"]]
    return []


def print_pane_summary(panes: list[dict[str, Any]], indent: str = "  ") -> None:
    """Print numbered pane labels, cwds, and saved commands."""
    for idx, pane in enumerate(panes, start=1):
        label = pane.get("label") or pane.get("flavor", "block")
        cwd = (pane.get("options") or {}).get("cwd")
        loc = f"  ({cwd})" if cwd else ""
        print(f"{indent}{idx}. {label}{loc}")
        command = pane.get("command")
        if isinstance(command, str) and command.strip():
            print(f"{indent}   $ {command}")


def fuzzy_fallback_matches(query: str, candidates: list[str]) -> list[str]:
    """Case-insensitive subsequence fuzzy matching when fzf is unavailable."""
    q = query.lower()
    matches: list[str] = []
    for item in candidates:
        it = item.lower()
        pos = 0
        for ch in q:
            pos = it.find(ch, pos)
            if pos == -1:
                break
            pos += 1
        else:
            matches.append(item)
    return matches


def select_item_fuzzy(
    query: str | None,
    saved: list[str],
    prompt: str,
    preview_cmd: str,
    usage_cmd: str,
) -> str | None:
    """Select an item using fzf (or fallback fuzzy match). Returns None if cancelled."""
    fzf_bin = shutil.which("fzf")
    is_tty = sys.stdin.isatty() and sys.stdout.isatty()

    if fzf_bin and is_tty:
        script_path = Path(__file__).resolve()
        cmd = [
            fzf_bin,
            "--prompt",
            prompt,
            "--height",
            "40%",
            "--reverse",
            "--preview",
            f"{sys.executable} {script_path} {preview_cmd} {{}}",
        ]
        if query:
            cmd.extend(["--query", query, "--select-1", "--exit-0"])
        proc = subprocess.run(
            cmd,
            input="\n".join(saved) + "\n",
            text=True,
            stdout=subprocess.PIPE,
        )
        if proc.returncode in (1, 130):
            return None
        if proc.returncode != 0:
            raise RuntimeError(f"fzf failed with exit code {proc.returncode}")
        selected = proc.stdout.strip()
        return selected or None

    if fzf_bin and query:
        proc = subprocess.run(
            [fzf_bin, "--filter", query],
            input="\n".join(saved) + "\n",
            text=True,
            capture_output=True,
        )
        matches = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    elif query:
        matches = fuzzy_fallback_matches(query, saved)
    else:
        print("Available items:")
        for item in saved:
            print(f"  - {item}")
        print(f"\nUsage: {usage_cmd} <name>")
        return None

    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RuntimeError(f"No match for {query!r}. Available: {', '.join(saved)}")
    raise RuntimeError(f"Multiple matches for {query!r}: {', '.join(matches)}")


def resolve_target_file(
    name: str | None,
    base_dir: Path,
    prompt: str,
    preview_cmd: str,
    usage_cmd: str,
    save_hint: str,
) -> Path | None:
    """Resolve a target JSON file from an exact name or fuzzy selection."""
    saved = list_saved_items(base_dir)
    if not saved:
        print(f"No saved items in {base_dir}. Run `{save_hint}` first.")
        return None

    if name:
        try:
            direct_path = resolve_file_path(base_dir, name)
        except ValueError:
            direct_path = None
        if direct_path and direct_path.exists():
            return direct_path
        target_name = select_item_fuzzy(name, saved, prompt, preview_cmd, usage_cmd)
    else:
        target_name = select_item_fuzzy(None, saved, prompt, preview_cmd, usage_cmd)

    if not target_name:
        return None
    return resolve_file_path(base_dir, target_name)


def focus_block_safe(session_id: str, block_id: str) -> None:
    """Focus a block without failing the whole operation if focus is rejected."""
    try:
        run_rex(
            ["api", "call", "-s", session_id, "session.focus_block", "-"],
            stdin_data=json.dumps({"block_id": block_id}),
        )
    except RuntimeError:
        pass


def cmd_save(name: str | None) -> int:
    """Save or update the current window's pane layout."""
    session_id, whoami_window_id = resolve_target_session_and_window()
    session = run_rex(["session", "inspect", session_id, "--json"])
    windows = session.get("windows") or []
    if not windows:
        raise RuntimeError("Current session has no windows.")

    target_window_id = whoami_window_id or session.get("active_window_id")
    window = next((w for w in windows if w.get("window_id") == target_window_id), None) or windows[0]

    raw_window_label = window.get("label") or ""
    clean_window_label = strip_saved_prefix(raw_window_label)
    layout_name = name if name else sanitize_default_name(clean_window_label)
    layout_path = resolve_file_path(LAYOUTS_DIR, layout_name)

    win_payload, pane_count = extract_window_payload(window, layout_path.stem)
    payload: dict[str, Any] = {
        "version": 1,
        "kind": "window",
        **win_payload,
    }

    existed = layout_path.exists()
    LAYOUTS_DIR.mkdir(parents=True, exist_ok=True)
    layout_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    window_id = window.get("window_id")
    if isinstance(window_id, str) and window_id:
        desired_label = format_saved_label(clean_window_label or layout_path.stem)
        if desired_label and raw_window_label != desired_label:
            set_window_label_safe(session_id, window_id, desired_label)

    action = "Updated" if existed else "Saved"
    print(f"{action} layout '{layout_path.stem}' ({pane_count} panes) -> {layout_path}")
    return 0


def confirm_delete(label: str) -> bool:
    """Prompt the user to confirm deletion. Returns True only on explicit yes."""
    try:
        answer = input(f"Delete {label}? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in {"y", "yes"}


def cmd_open(name: str | None, window_label_override: str | None) -> int:
    """Open a saved layout as a new window (tab) in the current session."""
    layout_path = resolve_target_file(
        name=name,
        base_dir=LAYOUTS_DIR,
        prompt="Rex layout> ",
        preview_cmd="preview",
        usage_cmd="mise run rex:open",
        save_hint="mise run rex:save <name>",
    )
    if layout_path is None:
        return 0 if list_saved_items(LAYOUTS_DIR) else 1

    data = json.loads(layout_path.read_text(encoding="utf-8"))
    layout = data.get("layout")
    if not isinstance(layout, dict):
        raise RuntimeError(f"Invalid layout file (missing 'layout'): {layout_path}")

    session_id, _ = resolve_target_session_and_window()
    base_label = strip_saved_prefix(window_label_override or data.get("window_label") or layout_path.stem)
    window_label = format_saved_label(base_label or layout_path.stem)

    req = {
        "session_id": session_id,
        "window_label": window_label[:MAX_LABEL_LEN],
        "layout": prepare_layout_for_api(layout),
        "focus": True,
    }
    res = run_rex(["api", "call", "-s", session_id, "session.new_window", "-"], stdin_data=json.dumps(req))

    block_ids = (res or {}).get("block_ids") or []
    focused_index = data.get("focused_index", 0)
    if isinstance(focused_index, int) and 0 <= focused_index < len(block_ids) and block_ids[focused_index]:
        focus_block_safe(session_id, block_ids[focused_index])

    print(f"Opened layout '{layout_path.stem}' as tab '{window_label}' ({len(block_ids)} panes)")
    return 0


def cmd_delete(name: str | None, yes: bool = False) -> int:
    """Delete a saved layout file and sync saved-layout tab prefixes."""
    layout_path = resolve_target_file(
        name=name,
        base_dir=LAYOUTS_DIR,
        prompt="Delete layout> ",
        preview_cmd="preview",
        usage_cmd="mise run g:rex:delete",
        save_hint="mise run g:rex:save <name>",
    )
    if layout_path is None:
        return 0 if list_saved_items(LAYOUTS_DIR) else 1

    if not yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise RuntimeError(
                f"Refusing to delete layout '{layout_path.stem}' without a TTY. Pass --yes to confirm."
            )
        if not confirm_delete(f"layout '{layout_path.stem}'"):
            print("Cancelled.")
            return 0

    layout_path.unlink()
    print(f"Deleted layout '{layout_path.stem}' ({layout_path})")
    try:
        cmd_sync_labels(quiet=True)
    except RuntimeError:
        pass
    return 0


def cmd_preview(name: str) -> int:
    """Print a human-readable summary of a saved layout for fzf preview."""
    layout_path = resolve_file_path(LAYOUTS_DIR, name)
    if not layout_path.exists():
        print(f"Not found: {layout_path}")
        return 1
    data = json.loads(layout_path.read_text(encoding="utf-8"))
    panes = collect_layout_panes(data.get("layout") or {})
    print(f"Layout: {layout_path.stem}")
    print(f"Tab:    {data.get('window_label') or layout_path.stem}")
    print(f"Panes:  {len(panes)}")
    print()
    print_pane_summary(panes)
    return 0


def cmd_save_session(name: str | None) -> int:
    """Save or update the entire current Rex session (all tabs and panes)."""
    session_id, _ = resolve_target_session_and_window()
    session = run_rex(["session", "inspect", session_id, "--json"])
    windows = session.get("windows") or []
    if not windows:
        raise RuntimeError("Current session has no windows.")

    session_label = session.get("label") or ""
    save_name = name if name else sanitize_default_name(session_label)
    session_path = resolve_file_path(SESSIONS_DIR, save_name)

    saved_windows: list[dict[str, Any]] = []
    total_panes = 0
    active_window_id = session.get("active_window_id")
    active_window_index = 0

    for idx, win in enumerate(windows):
        if win.get("window_id") == active_window_id:
            active_window_index = len(saved_windows)
        win_payload, pane_count = extract_window_payload(win, f"tab-{idx + 1}")
        saved_windows.append(win_payload)
        total_panes += pane_count

    payload: dict[str, Any] = {
        "version": 1,
        "kind": "session",
        "session_label": (session_label or session_path.stem)[:MAX_LABEL_LEN],
        "active_window_index": active_window_index,
        "windows": saved_windows,
    }

    existed = session_path.exists()
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    session_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    action = "Updated" if existed else "Saved"
    print(
        f"{action} session '{session_path.stem}' ({len(saved_windows)} tabs, {total_panes} panes) -> {session_path}"
    )
    return 0


def cmd_open_session(name: str | None, session_label_override: str | None) -> int:
    """Open a saved session layout as a new Rex session."""
    session_path = resolve_target_file(
        name=name,
        base_dir=SESSIONS_DIR,
        prompt="Rex session> ",
        preview_cmd="preview-session",
        usage_cmd="mise run rex:session:open",
        save_hint="mise run rex:session:save <name>",
    )
    if session_path is None:
        return 0 if list_saved_items(SESSIONS_DIR) else 1

    data = json.loads(session_path.read_text(encoding="utf-8"))
    windows = data.get("windows")
    if not isinstance(windows, list) or not windows:
        raise RuntimeError(f"Invalid session file (missing 'windows'): {session_path}")

    session_label = session_label_override or data.get("session_label") or session_path.stem
    initial_windows = [
        {
            "window_label": (w.get("window_label") or f"tab-{i + 1}")[:MAX_LABEL_LEN],
            "layout": prepare_layout_for_api(w["layout"]),
        }
        for i, w in enumerate(windows)
    ]

    req = {
        "label": session_label[:MAX_LABEL_LEN],
        "initial_windows": initial_windows,
    }
    res = run_rex(["api", "call", "session.create", "-"], stdin_data=json.dumps(req))

    new_session_id = (res or {}).get("session_id")
    created_windows = (res or {}).get("initial_windows") or []
    total_panes = sum(len(w.get("block_ids") or []) for w in created_windows)

    if new_session_id:
        for saved_win, created_win in zip(windows, created_windows):
            block_ids = created_win.get("block_ids") or []
            focused_index = saved_win.get("focused_index", 0)
            if isinstance(focused_index, int) and 0 <= focused_index < len(block_ids) and block_ids[focused_index]:
                focus_block_safe(new_session_id, block_ids[focused_index])

        active_idx = data.get("active_window_index", 0)
        if isinstance(active_idx, int) and 0 <= active_idx < len(created_windows):
            active_wid = created_windows[active_idx].get("window_id")
            if active_wid:
                try:
                    run_rex(
                        ["api", "call", "-s", new_session_id, "session.focus_window", "-"],
                        stdin_data=json.dumps({"window_id": active_wid}),
                    )
                except RuntimeError:
                    pass

    print(
        f"Opened session '{session_path.stem}' as '{session_label}' "
        f"({len(created_windows)} tabs, {total_panes} panes, {new_session_id})"
    )
    return 0


def cmd_delete_session(name: str | None, yes: bool = False) -> int:
    """Delete a saved session file."""
    session_path = resolve_target_file(
        name=name,
        base_dir=SESSIONS_DIR,
        prompt="Delete session> ",
        preview_cmd="preview-session",
        usage_cmd="mise run g:rex:session:delete",
        save_hint="mise run g:rex:session:save <name>",
    )
    if session_path is None:
        return 0 if list_saved_items(SESSIONS_DIR) else 1

    if not yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise RuntimeError(
                f"Refusing to delete session '{session_path.stem}' without a TTY. Pass --yes to confirm."
            )
        if not confirm_delete(f"session '{session_path.stem}'"):
            print("Cancelled.")
            return 0

    session_path.unlink()
    print(f"Deleted session '{session_path.stem}' ({session_path})")
    return 0


def cmd_preview_session(name: str) -> int:
    """Print a human-readable summary of a saved session for fzf preview."""
    session_path = resolve_file_path(SESSIONS_DIR, name)
    if not session_path.exists():
        print(f"Not found: {session_path}")
        return 1
    data = json.loads(session_path.read_text(encoding="utf-8"))
    windows = data.get("windows") or []
    print(f"Session: {session_path.stem}")
    print(f"Label:   {data.get('session_label') or session_path.stem}")
    print(f"Tabs:    {len(windows)}")
    print()
    for idx, win in enumerate(windows, start=1):
        panes = collect_layout_panes(win.get("layout") or {})
        wlabel = win.get("window_label") or f"tab-{idx}"
        print(f"[{idx}] {wlabel} ({len(panes)} panes)")
        print_pane_summary(panes, indent="    ")
    return 0


def cmd_sync_labels(quiet: bool = False) -> int:
    """Add or remove the saved-layout prefix on all tabs in the current session."""
    session_id, _ = resolve_target_session_and_window()
    session = run_rex(["session", "inspect", session_id, "--json"])
    windows = session.get("windows") or []
    if not windows:
        if not quiet:
            print("Current session has no windows.")
        return 0

    saved_names = load_saved_layout_labels(LAYOUTS_DIR)
    updated = 0
    for win in windows:
        window_id = win.get("window_id")
        current_label = win.get("label") or ""
        if not isinstance(window_id, str) or not window_id or not current_label:
            continue
        clean_label = strip_saved_prefix(current_label)
        is_saved = clean_label in saved_names or sanitize_default_name(clean_label) in saved_names
        desired_label = format_saved_label(clean_label) if is_saved else clean_label
        if current_label != desired_label:
            if set_window_label_safe(session_id, window_id, desired_label):
                print(f"Renamed: '{current_label}' -> '{desired_label}'")
                updated += 1
            else:
                print(f"Failed:  '{current_label}' -> '{desired_label}'", file=sys.stderr)

    if updated == 0:
        if not quiet:
            print("All tab labels are already in sync.")
    else:
        print(f"Synced {updated} tab label(s).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Save and open Rex window and session layouts.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_save = sub.add_parser("save", help="Save or update the current window layout")
    p_save.add_argument("name", nargs="?", help="Layout name (defaults to current tab label)")

    p_open = sub.add_parser("open", help="Open a saved layout as a new tab")
    p_open.add_argument("name", nargs="?", help="Layout name or fuzzy query")
    p_open.add_argument("--label", help="Override the new tab label")

    p_delete = sub.add_parser("delete", help="Delete a saved layout")
    p_delete.add_argument("name", nargs="?", help="Layout name or fuzzy query")
    p_delete.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    p_preview = sub.add_parser("preview", help="Preview a saved layout")
    p_preview.add_argument("name", help="Layout name")

    p_save_sess = sub.add_parser("save-session", help="Save or update the entire current session")
    p_save_sess.add_argument("name", nargs="?", help="Session name (defaults to current session label)")

    p_open_sess = sub.add_parser("open-session", help="Open a saved session as a new Rex session")
    p_open_sess.add_argument("name", nargs="?", help="Session name or fuzzy query")
    p_open_sess.add_argument("--label", help="Override the new session label")

    p_delete_sess = sub.add_parser("delete-session", help="Delete a saved session")
    p_delete_sess.add_argument("name", nargs="?", help="Session name or fuzzy query")
    p_delete_sess.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")

    p_preview_sess = sub.add_parser("preview-session", help="Preview a saved session")
    p_preview_sess.add_argument("name", help="Session name")

    sub.add_parser("sync", help="Sync saved-layout prefixes on current session tabs")

    args = parser.parse_args()
    try:
        if args.command == "save":
            return cmd_save(args.name)
        if args.command == "open":
            return cmd_open(args.name, args.label)
        if args.command == "delete":
            return cmd_delete(args.name, args.yes)
        if args.command == "preview":
            return cmd_preview(args.name)
        if args.command == "save-session":
            return cmd_save_session(args.name)
        if args.command == "open-session":
            return cmd_open_session(args.name, args.label)
        if args.command == "delete-session":
            return cmd_delete_session(args.name, args.yes)
        if args.command == "preview-session":
            return cmd_preview_session(args.name)
        if args.command == "sync":
            return cmd_sync_labels()
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
