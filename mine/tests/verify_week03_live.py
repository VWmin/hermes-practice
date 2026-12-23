"""Paid, synthetic cross-process session verification (at most 3 + 2 model calls).

Run with the project interpreter: mine/src/.venv/bin/python mine/tests/verify_week03_live.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

MINE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MINE_DIR / "src"))
MARKER = "MAPLE_CEDAR_73"
SENTINEL = ".synthetic-w3-verification"


def worker(args):
    state_dir = Path(args.state_dir).resolve()
    if not (state_dir / SENTINEL).is_file():
        raise ValueError("Expected the temporary synthetic verification directory")
    from dotenv import load_dotenv
    load_dotenv(MINE_DIR / "src" / ".env", override=True)
    from agent.session import Session
    import agent.agent as agent_module

    Session._DIR = state_dir
    agent = agent_module.Agent(
        "This session contains synthetic verification data only. Use add for arithmetic "
        "when requested, retain the user's synthetic marker, and answer concisely.",
        resume=args.worker == "resume", resume_id=args.session_id or "",
    )
    # Restrict this run to deterministic arithmetic, including hallucinated tool names.
    original_run_tool = agent_module.run_tool

    def add_only(name, arguments):
        if name != "add":
            return "Tool unavailable in this synthetic verification"
        return original_run_tool(name, arguments)

    agent_module.run_tool = add_only
    agent.tools = [schema for schema in agent.tools
                   if schema.get("function", {}).get("name") == "add"]
    agent.client.tools = agent.tools
    agent.MAX_ITERATIONS = 3 if args.worker == "create" else 2
    agent.client.openai_client = agent.client.openai_client.with_options(
        timeout=90.0, max_retries=0
    )
    before = deepcopy(agent.conversation_history)
    requests = []
    chat = agent.client.chat

    def tracked_chat(*, messages):
        requests.append(deepcopy(messages))
        return chat(messages=messages)

    agent.client.chat = tracked_chat
    prompt = (
        f"这是合成测试。请记住标记 {MARKER}，调用 add 计算 17+25，"
        "最后用一行回复标记和结果。"
        if args.worker == "create" else
        "上一轮的合成标记和加法结果是什么？只回答它们，不要重新调用工具。"
    )
    try:
        answer = agent.run_conversation(prompt)
    except Exception as exc:
        return {"phase": args.worker, "ok": False, "model_calls": len(requests),
                "stop_reason": "request_error", "error_type": type(exc).__name__,
                "http_status": getattr(exc, "status_code", None),
                "transport_cause": type(exc.__cause__).__name__}
    history = agent.conversation_history
    current = history[len(before):]
    calls = [{"name": call["function"]["name"], "id": call["id"]}
             for message in current for call in message.get("tool_calls") or []]
    results = [message for message in current if message["role"] == "tool"]
    reloaded = Session.load_session(agent.session_id)
    exact_roundtrip = reloaded.state == agent.session.state
    paired = [call["id"] for call in calls] == [m["tool_call_id"] for m in results]
    history_preserved = requests[0][:-1] == before
    answer_matches = MARKER in (answer or "") and "42" in (answer or "")
    if args.worker == "create":
        phase_ok = bool(calls) and all(call["name"] == "add" for call in calls)
        phase_ok = phase_ok and all(
            message["content"].startswith("Tool add returned:")
            and float(message["content"].split(":", 1)[1].strip()) == 42
            for message in results
        )
    else:
        # Resuming must not automatically replay the previous tool invocation.
        phase_ok = not calls and any(message["role"] == "tool" for message in before)
    ok = (phase_ok and paired and exact_roundtrip and history_preserved and answer_matches
          and 1 <= len(requests) <= agent.MAX_ITERATIONS)
    return {
        "phase": args.worker, "pid": os.getpid(), "session_id": agent.session_id,
        "model_calls": len(requests), "limit": agent.MAX_ITERATIONS,
        "roles": [message["role"] for message in current],
        "tool_calls": calls, "result_ids": [m["tool_call_id"] for m in results],
        "saved_history_exactly_in_request": history_preserved,
        "saved_state_roundtrip_equal": exact_roundtrip,
        "saved_assistant_reasoning_present": [
            bool(message.get("reasoning_content"))
            for message in reloaded.conversation_history if message["role"] == "assistant"
        ],
        "answer_matches_synthetic_marker_and_sum": answer_matches,
        "stop_reason": "final_response", "ok": bool(ok),
    }


def run_parent():
    phases = []
    with tempfile.TemporaryDirectory(prefix="hermes-practice-w3-live-") as directory:
        (Path(directory) / SENTINEL).write_text("Synthetic verification only\n")
        session_id = ""
        for phase in ("create", "resume"):
            command = [sys.executable, "-B", str(Path(__file__).resolve()),
                       "--worker", phase, "--state-dir", directory]
            if session_id:
                command.extend(["--session-id", session_id])
            try:
                child = subprocess.run(command, capture_output=True, text=True, timeout=290)
                result = json.loads(child.stdout)
            except (subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
                print(json.dumps({"scenario": "live_resume", "phase": phase,
                                  "stop_reason": "verification_error",
                                  "error_type": type(exc).__name__}))
                return 1
            if child.returncode != 0 or not result.get("ok"):
                result.pop("session_id", None)
                print(json.dumps(result, ensure_ascii=False))
                return 1
            if phase == "create":
                session_id = result["session_id"]
            else:
                assert result["session_id"] == session_id
            result.pop("session_id")
            phases.append(result)
    separate = phases[0]["pid"] != phases[1]["pid"]
    assert separate and sum(phase["model_calls"] for phase in phases) <= 5
    print(json.dumps({"scenario": "live_resume", "separate_processes": separate,
                      "same_session_id": True, "total_model_calls": sum(
                          phase["model_calls"] for phase in phases),
                      "total_limit": 5, "phases": phases,
                      "temporary_state_cleaned": True}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", choices=("create", "resume"), help=argparse.SUPPRESS)
    parser.add_argument("--state-dir", help=argparse.SUPPRESS)
    parser.add_argument("--session-id", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.worker:
        try:
            summary = worker(options)
            print(json.dumps(summary, ensure_ascii=False))
            raise SystemExit(0 if summary["ok"] else 1)
        except Exception as exc:
            print(json.dumps({"phase": options.worker, "ok": False,
                              "error_type": type(exc).__name__,
                              "http_status": getattr(exc, "status_code", None)}))
            raise SystemExit(1)
    raise SystemExit(run_parent())
