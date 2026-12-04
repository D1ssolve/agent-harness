import json
import unittest
from unittest.mock import patch

from harness.omo import chat_bridge


class ChatBridgeTests(unittest.TestCase):
    def setUp(self):
        self.messages = [{"role": "system", "content": "Use the saved rule."},
                         {"role": "user", "content": [{"type": "text", "text": "Remember B"}]}]
        self.tools = [{"type": "function", "function": {"name": name}} for name in ("memory", "todo")]

    def test_memory_call_retains_history_and_usage(self):
        def answer(prompt, *, engineering, usage, **kwargs):
            self.assertFalse(engineering)
            request = json.loads(prompt.split("\nHERMES_REQUEST\n")[1])
            self.assertEqual(request["messages"], [self.messages[0], {"role": "user", "content": "Remember B"}])
            self.assertEqual(request["tools"], self.tools)
            usage.update(total=12, output=4)
            return '```json\n{"type":"tool_call","name":"memory","arguments":{"content":"B"}}\n```'
        with patch.object(chat_bridge.omo_chat, "ask", side_effect=answer):
            reply = chat_bridge.complete(self.messages, self.tools)
        self.assertEqual(reply["usage"], {"total_tokens": 12, "prompt_tokens": 8, "completion_tokens": 4})
        choice = reply["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        call = choice["message"]["tool_calls"][0]
        self.assertEqual((call["function"]["name"], json.loads(call["function"]["arguments"])),
                         ("memory", {"content": "B"}))

    def test_rejects_unavailable_and_forced_tool_mismatch(self):
        for tool, choice in (("shell", "auto"), ("todo", {"function": {"name": "memory"}})):
            answer = json.dumps({"type": "tool_call", "name": tool, "arguments": {}})
            with self.subTest(tool=tool), patch.object(chat_bridge.omo_chat, "ask", return_value=answer):
                with self.assertRaisesRegex(ValueError, "Invalid OmO function"):
                    chat_bridge.complete(self.messages, self.tools, tool_choice=choice)

    def test_required_call_and_no_tools_auxiliary(self):
        answer = '{"type":"message","content":"ok"}'
        with patch.object(chat_bridge.omo_chat, "ask", return_value=answer):
            with self.assertRaises(ValueError):
                chat_bridge.complete(self.messages, self.tools, tool_choice="required")
            reply = chat_bridge.complete(self.messages, self.tools, tool_choice="none")
        self.assertEqual(reply["choices"][0]["message"]["content"], answer)
        self.assertNotIn("usage", reply)

    def test_rejects_images_before_dispatch(self):
        with patch.object(chat_bridge.omo_chat, "ask") as ask, self.assertRaisesRegex(ValueError, "text"):
            chat_bridge.complete([{"content": [{"type": "image_url"}]}])
        ask.assert_not_called()
