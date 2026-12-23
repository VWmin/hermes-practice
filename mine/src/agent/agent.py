from agent.model_tools import tools_schema, run_tool
from agent.client import Client, DeepseekClient
from agent.session import Session
from typing import Any


class Agent:
    """暂时接deepseek"""
    MAX_ITERATIONS = 5

    def __init__(self, system_message: str, resume: bool, resume_id: str = "" ):
        self.tools = tools_schema()
        self.client: Client = DeepseekClient(tools=self.tools)
        self.session = Session.load_session(resume_id) if resume else Session(
            system_message=system_message
        )

    def __getattr__(self, name):
        if name in self.__dict__:
            return self.__dict__[name]
        elif hasattr(self.session, name):
            return getattr(self.session, name)
        else:
            raise AttributeError(f"'Agent' object has no attribute '{name}'")

    def append_message(self, role: str, content: str, extra=None):
        extra = extra or {}
        self.conversation_history.append({"role": role, "content": content, **extra})

    def persist_session(self):
        self.session.flush()

    def api_call(self):
        response = self.client.chat(messages=self.conversation_history)
        return response

    def run_conversation(self, user_message: str) -> str:
        self.append_message("user", user_message)
        # self.persist_session()
        cur_iteration = 0
        while cur_iteration < self.MAX_ITERATIONS:
            response = self.api_call()
            tool_calls = response.get("tool_calls", [])
            # append assistant message
            self.conversation_history.append(response)

            if tool_calls:
                self.tool_calls(tool_calls)
            else:
                break

            cur_iteration += 1
        else:
            raise RuntimeError("Max iterations reached without a final response.")

        self.persist_session()
        return self.last_message()

    def last_message(self) -> str:
        return self.conversation_history[-1]["content"] if self.conversation_history else ""

    def tool_calls(self, tool_calls: list[dict[str, Any]]):
        # ensure tool_call id
        used_ids = self.used_tool_call_ids
        for tool_call in tool_calls:
            if "id" not in tool_call or not tool_call["id"] or tool_call["id"] in used_ids:
                while True:
                    next_id = self.session.next_tool_call_id()
                    if next_id not in used_ids:
                        tool_call["id"] = next_id
                        break
            self.session.add_to_used_tool_call_id(tool_call["id"])

        for tool_call in tool_calls:
            tool_call_id = tool_call["id"]
            tool_name = tool_call["function"]["name"]
            tool_args: str = tool_call["function"]["arguments"]
            tool_message = run_tool(tool_name, tool_args)
            self.append_message("tool", tool_message, {"tool_call_id": tool_call_id})
            # self.persist_session()
