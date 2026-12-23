import re
import os
import json
import tempfile
from pathlib import Path
from agent.utils import exit_error
from dataclasses import dataclass, field



class Session:
    _DIR = Path("~/.agent/sessions").expanduser()

    def __init__(self, session_id: str = "", system_message: str = ""):
        os.makedirs(self._DIR, exist_ok=True)
        self.session_id = session_id or self.new_session_id()
        self.state = _SessionState()
        self.state.conversation_history.append({"role": "system", "content": system_message})

    def __getattr__(self, name):
        if name in self.__dict__:
            return self.__dict__[name]
        elif hasattr(self.state, name):
            return getattr(self.state, name)
        else:
            raise AttributeError(f"'Session' object has no attribute '{name}'")

    # logic

    def next_tool_call_id(self):
        next_id = f"{self.state.tool_call_id_prefix}{self.state.tool_call_id_counter}"
        self.state.tool_call_id_counter += 1
        return next_id

    def add_to_used_tool_call_id(self, tool_call_id: str):
        self.state.used_tool_call_ids.add(tool_call_id)

    # storage

    def new_session_id(self) -> str:
        from datetime import datetime
        import uuid
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{stamp}_{uuid.uuid4().hex[:6]}"

    @classmethod
    def load_session(cls, session_id: str = "") -> "Session":
        pattern = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{6}\.json$")
        files = [p for p in Path(cls._DIR).iterdir() if p.is_file() and pattern.match(p.name)]

        # no session exists
        if not files:
            exit_error(f"No session files found in {cls._DIR}.")

        # use latest
        if not session_id:
            latest_file = max(files, key=lambda f: f.stat().st_mtime)
            return cls.load_session_from_file(latest_file)

        found = next((f for f in files if f.stem == session_id), None)
        if not found:
            exit_error(f"Session file {session_id}.json not found in {cls._DIR}.")

        return cls.load_session_from_file(found)


    @staticmethod
    def _encode_extra(value):
        if isinstance(value, set):
            return {"__type__": "set", "items": list(value)}
        raise TypeError(f"Type {type(value).__name__} not serializable")

    @staticmethod
    def _decode_extra(value):
        if value.get("__type__") == "set" and set(value) == {"__type__", "items"}:
            return set(value["items"])
        return value


    @classmethod
    def load_session_from_file(cls, file_path: Path) -> "Session":
        with open(file_path, "r") as f:
            data = json.load(f, object_hook=cls._decode_extra)
        session = cls(session_id=file_path.stem)
        session.state = _SessionState(**data)
        return session


    def flush(self):
        target = Path(f"{self._DIR}/{self.session_id}.json")
        # 创建临时文件写入，然后替换
        tmp_path = None
        with tempfile.NamedTemporaryFile("w", delete=False, dir=target.parent) as tmp_file:
            tmp_path = Path(tmp_file.name)
            json.dump(self.state.__dict__, tmp_file, indent=4, default=self._encode_extra)
        os.replace(tmp_path, target)


@dataclass
class _SessionState:

    # conversation related
    conversation_history: list[dict] = field(default_factory=list)

    # tools related
    invalid_tool_retries: int = 0
    tool_call_id_prefix: str = "tool_call_"
    tool_call_id_counter: int = 0
    used_tool_call_ids: set[str] = field(default_factory=set)
