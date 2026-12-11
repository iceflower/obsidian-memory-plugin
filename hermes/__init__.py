"""obsidian-memory plugin for Hermes Agent.

Obsidian vault as persistent memory + LLM wiki, sharing the vault, tools and rules (wiki/AGENTS.md) with the
Claude Code / OpenCode / Antigravity / Codex / OMO plugins. Hermes hooks are in-process Python callbacks; the memory
logic lives in the shared Node core, reached through ``scripts/hook.js`` (one short subprocess per call):

  pre_llm_call          first turn (and first turn after a compaction) → inject the memory context; record the prompt
  pre_tool_call         terminal / write_file / patch on a protected vault path → escalate to human approval
  post_tool_call        record terminal commands and written/patched files
  transform_tool_result after `git push` → append a memory-update reminder to the terminal result
  post_llm_call         record the last assistant message
  on_session_end        (fires after every turn) refresh the session draft
  post_compaction       refresh the draft, re-inject the context on the next turn
  on_session_finalize   refresh the draft and drop the session log

Also registers the bundled skills (``obsidian-memory:<skill>``) and a ``/vault <args>`` command that runs the
memory CLI (``/memory`` is a Hermes built-in). Requires Node.js 18+ (``OBSIDIAN_NODE`` overrides the binary).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
SCRIPTS = PLUGIN_DIR / "scripts"
SKILLS = PLUGIN_DIR / "skills"

_PROMPT_CLIP, _COMMAND_CLIP = 400, 200
_MAX_PROMPTS, _MAX_COMMANDS, _MAX_FILES = 50, 50, 80
_FILE_TOOLS = ("write_file", "patch")

_lock = threading.Lock()
_reinject: set[str] = set()  # sessions that get the memory context again on their next turn (after compaction)
_ctx: Any = None


# ---------------------------------------------------------------------------
# environment
# ---------------------------------------------------------------------------


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser()


def _node() -> Optional[str]:
    return os.environ.get("OBSIDIAN_NODE") or shutil.which("node")


def _env() -> dict[str, str]:
    # The core resolves its config file from HERMES_HOME, so pass the active profile's home explicitly.
    return {**os.environ, "HERMES_HOME": str(_hermes_home()), "OBSIDIAN_RUNTIME": "hermes"}


def _cwd() -> str:
    """The calling session's cwd (hooks may run in the gateway process, whose own cwd is unrelated)."""
    try:
        cwd = _ctx.session_cwd() if _ctx is not None else ""
        if cwd:
            return str(cwd)
    except Exception:
        pass
    return os.getcwd()


def _call(mode: str, payload: dict, timeout: float = 10) -> dict:
    """Run ``scripts/hook.js <mode>`` with a JSON payload; {} on any failure (never break the agent)."""
    node = _node()
    if not node:
        logger.warning("obsidian-memory: node not found on PATH (set OBSIDIAN_NODE)")
        return {}
    try:
        proc = subprocess.run(
            [node, str(SCRIPTS / "hook.js"), mode],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_env(),
        )
        if proc.stderr.strip():
            logger.debug("obsidian-memory %s: %s", mode, proc.stderr.strip())
        out = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
        return out if isinstance(out, dict) else {}
    except Exception as e:  # timeout, bad JSON, OS error
        logger.warning("obsidian-memory %s failed: %s", mode, e)
        return {}


# ---------------------------------------------------------------------------
# per-session log (persisted so `hermes --resume` and gateway restarts keep the draft complete)
# ---------------------------------------------------------------------------


def _log_file(session_id: Any) -> Path:
    sid = re.sub(r"[^\w-]", "", str(session_id or "unknown")) or "unknown"
    return _hermes_home() / "obsidian-memory" / "sessions" / f"{sid}.json"


def _load(session_id: Any) -> dict:
    try:
        return json.loads(_log_file(session_id).read_text(encoding="utf-8"))
    except Exception:
        return {"prompts": [], "files": [], "commands": [], "lastAssistant": "", "cwd": ""}


def _save(session_id: Any, log: dict) -> None:
    f = _log_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


def _update(session_id: Any, fn) -> dict:
    with _lock:
        log = _load(session_id)
        fn(log)
        log["prompts"] = log["prompts"][-_MAX_PROMPTS:]
        log["commands"] = log["commands"][-_MAX_COMMANDS:]
        log["files"] = list(dict.fromkeys(log["files"]))[-_MAX_FILES:]
        _save(session_id, log)
        return log


def _draft(session_id: Any, trigger: str, *, require_threshold: bool = True, skip_auto_apply: bool = False) -> None:
    if not session_id:
        return
    with _lock:
        log = _load(session_id)
    if log["prompts"]:
        _call(
            "draft",
            {
                "session_id": session_id,
                "cwd": log.get("cwd") or _cwd(),
                "trigger": trigger,
                "log": log,
                "require_threshold": require_threshold,
                "skip_auto_apply": skip_auto_apply,
            },
            timeout=20 if not skip_auto_apply else 10,
        )


def _clip(text: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------------------
# tool argument helpers
# ---------------------------------------------------------------------------


def _patch_paths(args: dict) -> list[str]:
    """Paths a ``patch`` call touches: ``path`` (replace mode) or V4A ``*** ... File:`` / ``*** Move to:`` lines."""
    paths = [args["path"]] if args.get("path") else []
    body = str(args.get("patch") or "")
    paths += re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to):\s*(.+?)\s*$", body, re.M)
    return paths


def _file_paths(tool_name: str, args: dict, cwd: str) -> list[str]:
    raw = _patch_paths(args) if tool_name == "patch" else [args.get("path") or ""]
    return [os.path.abspath(os.path.join(cwd, os.path.expanduser(p))) for p in raw if p]


def _terminal(args: dict) -> tuple[str, str]:
    command = args.get("command") or ""
    if isinstance(command, list):
        command = shlex.join(str(c) for c in command)
    return str(command), str(args.get("workdir") or "")


# ---------------------------------------------------------------------------
# hooks
# ---------------------------------------------------------------------------


def _extract_user_text(user_message: Any) -> str:
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        parts: list[str] = []
        for item in user_message:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    if isinstance(user_message, dict) and isinstance(user_message.get("text"), str):
        return user_message["text"]
    return ""


def _on_pre_llm_call(session_id: str = "", user_message: Any = "", is_first_turn: bool = False, **_: Any):
    cwd = _cwd()
    text = _extract_user_text(user_message)

    def rec(log: dict) -> None:
        log["cwd"] = cwd
        if text.strip():
            clipped = _clip(text, _PROMPT_CLIP)
            if clipped and (not log["prompts"] or log["prompts"][-1] != clipped):
                log["prompts"].append(clipped)

    if session_id:
        _update(session_id, rec)
    with _lock:
        again = session_id in _reinject
        _reinject.discard(session_id)
    if not (is_first_turn or again):
        return None
    context = _call("context", {"cwd": cwd}).get("context")
    return {"context": context} if context else None


def _on_pre_tool_call(tool_name: str = "", args: Any = None, **_: Any):
    if tool_name not in ("terminal", *_FILE_TOOLS) or not isinstance(args, dict):
        return None
    cwd = _cwd()
    if tool_name == "terminal":
        command, workdir = _terminal(args)
        if not command:
            return None
        payload = {"command": command, "cwd": workdir or cwd}
    else:
        payload = {"paths": _file_paths(tool_name, args, cwd), "cwd": cwd}
    reason = _call("guard", payload, timeout=8).get("reason")
    if not reason:
        return None
    return {
        "action": "approve",
        "message": f"[obsidian-memory] {reason} Approve only if the user explicitly asked for exactly this change.",
    }


def _on_post_tool_call(tool_name: str = "", args: Any = None, session_id: str = "", status: str = "", **_: Any):
    if not session_id or tool_name not in ("terminal", *_FILE_TOOLS) or not isinstance(args, dict):
        return None
    if status and status != "ok":  # skip blocked / failed calls
        return None
    cwd = _cwd()

    def rec(log: dict) -> None:
        if tool_name == "terminal":
            command, _workdir = _terminal(args)
            if command:
                log["commands"].append(_clip(command, _COMMAND_CLIP))
        else:
            log["files"].extend(_file_paths(tool_name, args, cwd))

    _update(session_id, rec)
    return None


def _on_transform_tool_result(tool_name: str = "", args: Any = None, result: Any = None, **_: Any):
    if tool_name != "terminal" or not isinstance(args, dict) or not isinstance(result, str):
        return None
    command, _workdir = _terminal(args)
    if not re.search(r"\bgit\b[\s\S]*\bpush\b", command):  # cheap prefilter; the core does the real parse
        return None
    reminder = _call("push", {"command": command}).get("reminder")
    return f"{result}\n\n{reminder}" if reminder else None


def _on_post_llm_call(session_id: str = "", assistant_response: Any = "", **_: Any):
    if session_id and assistant_response:
        _update(session_id, lambda log: log.__setitem__("lastAssistant", str(assistant_response)))
    return None


def _on_session_end(session_id: str = "", interrupted: bool = False, **_: Any):
    _draft(session_id, "turn end (interrupted)" if interrupted else "turn end")
    return None


def _on_post_compaction(session_id: str = "", old_session_id: str = "", kind: str = "", **_: Any):
    if old_session_id and old_session_id != session_id:
        # Compaction forked a new session id: carry the log over so the draft stays whole.
        with _lock:
            log = _load(old_session_id)
            if log["prompts"] or log["files"]:
                _save(session_id, log)
    _draft(session_id, f"compaction ({kind or 'auto'})", require_threshold=False, skip_auto_apply=False)
    if session_id:
        with _lock:
            _reinject.add(session_id)
    return None


def _on_session_finalize(session_id: Optional[str] = None, reason: str = "", **_: Any):
    if not session_id:
        return None
    _draft(session_id, f"session-end ({reason or 'finalize'})", require_threshold=True, skip_auto_apply=True)
    with _lock:
        _log_file(session_id).unlink(missing_ok=True)
        _reinject.discard(session_id)
    return None


# ---------------------------------------------------------------------------
# /vault command
# ---------------------------------------------------------------------------


def _vault_command(raw_args: str = "", **_: Any) -> str:
    """``/vault status``, ``/vault search <q>``, ``/vault done "..."`` → the memory CLI's output."""
    node = _node()
    if not node:
        return "obsidian-memory: node not found on PATH (set OBSIDIAN_NODE)."
    try:
        argv = shlex.split(raw_args or "status")
    except ValueError as e:
        return f"obsidian-memory: {e}"
    cmd_env = _env()
    if argv and argv[0] == "MEMORY_OPERATOR_APPROVED=1":
        argv = argv[1:] or ["status"]
        cmd_env["MEMORY_OPERATOR_APPROVED"] = "1"
    try:
        from agent.runtime_cwd import resolve_agent_cwd

        cwd = str(resolve_agent_cwd())
    except Exception:
        cwd = _cwd()
    try:
        proc = subprocess.run(
            [node, str(SCRIPTS / "memory.js"), *argv], capture_output=True, text=True, timeout=120, cwd=cwd, env=cmd_env
        )
    except Exception as e:
        return f"obsidian-memory: {e}"
    return (proc.stdout + (f"\n{proc.stderr}" if proc.returncode else "")).strip() or "(no output)"


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def register(ctx) -> None:
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("transform_tool_result", _on_transform_tool_result)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
    ctx.register_hook("on_session_end", _on_session_end)
    ctx.register_hook("post_compaction", _on_post_compaction)
    ctx.register_hook("on_session_finalize", _on_session_finalize)
    ctx.register_command("vault", _vault_command, "Obsidian memory CLI (status, search, done, focus, decision, ...)", args_hint="<command> [args]")
    for skill_md in sorted(SKILLS.glob("*/SKILL.md")):
        try:
            ctx.register_skill(skill_md.parent.name, skill_md)
        except Exception as e:
            logger.warning("obsidian-memory: skill %s not registered: %s", skill_md.parent.name, e)
