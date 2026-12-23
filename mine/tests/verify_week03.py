"""Offline session checks; no credentials, real model, or user state directory.

Run: python3 mine/tests/verify_week03.py
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MINE_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MINE_DIR.parent
sys.path.insert(0, str(MINE_DIR / "src"))

from agent.agent import Agent  # noqa: E402
from agent.session import Session  # noqa: E402


class ScriptedClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def chat(self, messages):
        self.requests.append(deepcopy(messages))
        try:
            reply = next(self.replies)
        except StopIteration as exc:
            raise AssertionError("Unexpected model request") from exc
        if isinstance(reply, BaseException):
            raise reply
        return deepcopy(reply)


def final(content="synthetic answer"):
    return {"role": "assistant", "content": content,
            "reasoning_content": "synthetic reasoning", "tool_calls": None}


def tool_reply():
    return {"role": "assistant", "content": None,
            "reasoning_content": "synthetic tool reasoning", "tool_calls": [
                {"type": "function", "function": {
                    "name": "add", "arguments": '{"a":1,"b":2}'}}
            ]}


def make_agent(client, session_id=None):
    with patch("agent.agent.DeepseekClient", return_value=client):
        return Agent("synthetic system", resume=session_id is not None,
                     resume_id=session_id or "")


def checkpoint_path(agent):
    return Path(Session._DIR) / f"{agent.session_id}.json"


def verify_roundtrip():
    with tempfile.TemporaryDirectory(prefix="w3-roundtrip-") as directory, \
            patch.object(Session, "_DIR", Path(directory)):
        first_client = ScriptedClient([final(), tool_reply(), final("3")])
        first = make_agent(first_client)
        first.run_conversation("synthetic first")
        first.run_conversation("synthetic second")
        saved = deepcopy(first.conversation_history)
        restored = Session.load_session(first.session_id)
        assert restored.state == first.session.state
        assert restored.conversation_history == saved
        assert restored.tool_call_id_counter == 1
        assert restored.used_tool_call_ids == {"tool_call_0"}
        second_client = ScriptedClient([tool_reply(), final("3 again")])
        second = make_agent(second_client, first.session_id)
        second.run_conversation("synthetic followup")
        assert second.session_id == first.session_id
        assert second_client.requests[0][:-1] == saved
        request = second_client.requests[1]
        assistant_calls = [call["id"] for message in request
                           for call in message.get("tool_calls") or []]
        result_ids = [message["tool_call_id"] for message in request
                      if message["role"] == "tool"]
        assert assistant_calls == result_ids == ["tool_call_0", "tool_call_1"]
        assert all("reasoning_content" in message for message in request
                   if message["role"] == "assistant")
        assert second.session.state.tool_call_id_counter == 2
        return {"scenario": "roundtrip", "model_calls": [3, 2],
                "same_session_id": True, "history_equal": True,
                "tool_ids": result_ids, "next_counter": 2,
                "reasoning_preserved": True, "stop_reason": "final_response"}


def verify_failed_turns():
    with tempfile.TemporaryDirectory(prefix="w3-failures-") as directory, \
            patch.object(Session, "_DIR", Path(directory)):
        baseline = make_agent(ScriptedClient([final()]))
        baseline.run_conversation("synthetic completed")
        path = checkpoint_path(baseline)
        original = path.read_bytes()
        saved = deepcopy(baseline.conversation_history)
        outcomes = []
        for name, replies, error in (
            ("api_error", [RuntimeError("synthetic API failure")], RuntimeError),
            ("interrupt", [KeyboardInterrupt()], KeyboardInterrupt),
            ("budget", [tool_reply(), tool_reply()], RuntimeError),
        ):
            client = ScriptedClient(replies)
            agent = make_agent(client, baseline.session_id)
            agent.MAX_ITERATIONS = 2
            try:
                agent.run_conversation("synthetic unfinished")
            except error as exc:
                if name == "budget":
                    assert str(exc) == "Max iterations reached without a final response."
            else:
                raise AssertionError(f"{name} did not fail")
            assert len(client.requests) == (2 if name == "budget" else 1)
            assert path.read_bytes() == original
            assert Session.load_session(baseline.session_id).conversation_history == saved
            outcomes.append({"reason": name, "model_calls": len(client.requests),
                             "checkpoint_unchanged": True})
        batch = tool_reply()
        batch["tool_calls"].append(deepcopy(batch["tool_calls"][0]))
        interrupted_client = ScriptedClient([batch])
        interrupted = make_agent(interrupted_client, baseline.session_id)
        with patch("agent.agent.run_tool", side_effect=["synthetic result", RuntimeError("synthetic tool interruption")]):
            try:
                interrupted.run_conversation("synthetic interrupted batch")
            except RuntimeError:
                pass
            else:
                raise AssertionError("Tool batch did not fail")
        assert path.read_bytes() == original
        assert Session.load_session(baseline.session_id).conversation_history == saved
        outcomes.append({"reason": "tool_batch_interrupt", "model_calls": 1,
                         "checkpoint_unchanged": True})
        return {"scenario": "failed_turns", "outcomes": outcomes,
                "recovery_boundary": "previous_complete_turn"}


def verify_write_failures():
    with tempfile.TemporaryDirectory(prefix="w3-write-") as directory, \
            patch.object(Session, "_DIR", Path(directory)):
        agent = make_agent(ScriptedClient([final()]))
        agent.run_conversation("synthetic completed")
        path = checkpoint_path(agent)
        original = path.read_bytes()

        def partial_dump(data, stream, **kwargs):
            stream.write("partial synthetic JSON")
            raise OSError("synthetic write failure")

        for target, failure in (
            ("agent.session.json.dump", partial_dump),
            ("agent.session.os.replace", OSError("synthetic replace failure")),
        ):
            with patch(target, side_effect=failure):
                try:
                    agent.persist_session()
                except OSError:
                    pass
                else:
                    raise AssertionError("Injected write failure was not raised")
            assert path.read_bytes() == original
            assert Session.load_session(agent.session_id).state == agent.session.state
        return {"scenario": "write_failures", "partial_write": "OSError",
                "replace_failure": "OSError", "checkpoint_unchanged": True,
                "checkpoint_json_valid": True}


def verify_load_errors():
    # Subprocesses exercise the accepted bare-traceback/nonzero-exit behavior.
    with tempfile.TemporaryDirectory(prefix="w3-load-errors-") as directory:
        root = Path(directory)
        corrupt_id = "20260101_000000_aaaaaa"
        corrupt = root / "corrupt"
        corrupt.mkdir()
        (corrupt / f"{corrupt_id}.json").write_text("{broken synthetic JSON")
        empty = root / "empty"
        empty.mkdir()
        outcomes = []
        for name, state_dir, session_id, expected in (
            ("missing_directory", root / "absent", "", "FileNotFoundError"),
            ("corrupt_json", corrupt, corrupt_id, "JSONDecodeError"),
            ("missing_id", corrupt, "20260101_000000_bbbbbb", "not found"),
            ("empty_directory", empty, "", "No session files found"),
        ):
            code = (
                "import sys; from pathlib import Path; "
                f"sys.path.insert(0, {str(MINE_DIR / 'src')!r}); "
                "from agent.session import Session; "
                f"Session._DIR=Path({str(state_dir)!r}); "
                f"Session.load_session({session_id!r})"
            )
            child = subprocess.run([sys.executable, "-B", "-c", code],
                                   capture_output=True, text=True, timeout=10)
            assert child.returncode != 0
            assert expected in child.stderr + child.stdout
            assert (corrupt / f"{corrupt_id}.json").read_text() == "{broken synthetic JSON"
            outcomes.append({"reason": name, "exit_code": child.returncode})
        return {"scenario": "load_errors", "outcomes": outcomes,
                "silent_new_session": False}


def verify_cli():
    with patch.dict(sys.modules, {"dotenv": SimpleNamespace(load_dotenv=lambda **kw: None)}):
        import main as cli
    with tempfile.TemporaryDirectory(prefix="w3-cli-") as directory, \
            patch.object(Session, "_DIR", Path(directory)):
        first = ScriptedClient([final()])
        output = io.StringIO()
        with patch("agent.agent.DeepseekClient", return_value=first), \
                patch.object(sys, "argv", ["main.py"]), \
                patch("builtins.input", side_effect=["synthetic first", "exit"]), \
                redirect_stdout(output):
            cli.main()
        path = next(Path(directory).glob("*.json"))
        session_id = path.stem
        saved = Session.load_session(session_id).conversation_history
        assert session_id in output.getvalue()
        resumed = ScriptedClient([final()])
        output = io.StringIO()
        with patch("agent.agent.DeepseekClient", return_value=resumed), \
                patch.object(sys, "argv", ["main.py", "--resume", session_id]), \
                patch("builtins.input", side_effect=["synthetic followup", "exit"]), \
                redirect_stdout(output):
            cli.main()
        assert session_id in output.getvalue()
        assert resumed.requests[0][:-1] == saved
        return {"scenario": "cli", "new_id_displayed": True,
                "resume_id_displayed": True, "saved_history_in_request": True}


def verify_storage_scope():
    default = Path(Session._DIR)
    assert default.is_absolute() and not default.is_relative_to(REPO_DIR)
    tracked = subprocess.run(
        ["git", "ls-files", "--", "mine/sessions", "mine/~", ".env", "mine/src/.env"],
        cwd=REPO_DIR, capture_output=True, text=True, check=True,
    )
    assert not tracked.stdout.strip()
    ignored = subprocess.run(["git", "check-ignore", "--", "mine/src/.env"],
                             cwd=REPO_DIR, capture_output=True, text=True)
    assert ignored.returncode == 0
    return {"scenario": "storage_scope", "default_state_outside_repo": True,
            "tracked_private_state_or_env": False, "env_ignored": True}


if __name__ == "__main__":
    for verification in (verify_roundtrip, verify_failed_turns, verify_write_failures,
                         verify_load_errors, verify_cli, verify_storage_scope):
        print(json.dumps(verification(), ensure_ascii=False))
