"""Run with the Hermes runtime interpreter. Inference is provided by a local fixture."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = '''
def complete(messages, tools=None, **kwargs):
    assert messages == [{"role":"user", "content":"demo"}]
    assert tools[0]["function"]["name"] == "check"
    assert "extra_headers" not in kwargs
    return {"id":"c1", "model":"omo-native", "object":"chat.completion", "created":1,
        "choices":[{"index":0,"finish_reason":"tool_calls","message":{"role":"assistant",
        "tool_calls":[{"id":"call1","type":"function","function":{"name":"check","arguments":"{}"}}]}}],
        "usage":{"prompt_tokens":4,"completion_tokens":3,"total_tokens":7}}
'''


@unittest.skipUnless(importlib.util.find_spec("providers") and importlib.util.find_spec("openai"),
                     "Use the Hermes runtime Python for native provider contract tests.")
class ProviderContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        target = self.home / "plugins/model-providers/omo-native"
        shutil.copytree(ROOT / "integrations/hermes/model-providers/omo-native", target, ignore=shutil.ignore_patterns("__pycache__"))
        (target / "chat_bridge.py").write_text(BRIDGE)
        (self.home / "config.yaml").write_text(json.dumps({
            "model": {"provider": "omo-native", "default": "omo-native"},
            "security": {"allow_lazy_installs": False},
        }))
        self.enterContext(patch.dict(os.environ, {
            "HOME": temp.name, "HERMES_HOME": temp.name, "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "PATH": os.environ["PATH"],
        }, clear=True))
        self.request = dict(model="omo-native", messages=[{"role":"user", "content":"demo"}],
                            tools=[{"type":"function", "function":{"name":"check", "parameters":{"type":"object"}}}])

    def test_main_client_auth_and_tool_calls(self):
        from agent.agent_runtime_helpers import _provider_supplied_client
        from hermes_cli.auth import resolve_external_process_provider_credentials
        from types import SimpleNamespace
        creds = resolve_external_process_provider_credentials("omo-native")
        self.assertEqual((creds["source"], creds["api_key"]), ("process", "omo-native"))
        client = _provider_supplied_client(SimpleNamespace(provider="omo-native"), creds)
        reply = client.chat.completions.create(**self.request, extra_headers={"a": "never-forward"})
        self.assertEqual(reply.choices[0].message.tool_calls[0].function.name, "check")
        self.assertEqual(reply.usage.total_tokens, 7)
        with self.assertRaises(ValueError):
            _provider_supplied_client(SimpleNamespace(provider="omo-native"), {"api_key": "alien"})

    def test_auxiliary_sync_and_async(self):
        from agent.auxiliary_client import resolve_provider_client
        sync, model = resolve_provider_client("omo-native", "omo-native")
        self.assertEqual(model, "omo-native")
        self.assertEqual(sync.base_url, "omo://native")
        req = dict(self.request, stream=True, stream_options={"include_usage":True})
        chunks = list(sync.chat.completions.create(**req))
        self.assertEqual(chunks[0].choices[0].delta.tool_calls[0].id, "call1")
        self.assertEqual(chunks[1].choices[0].finish_reason, "tool_calls")
        self.assertEqual(chunks[2].usage.total_tokens, 7)

        async def check():
            client, _ = resolve_provider_client("omo-native", "omo-native", async_mode=True)
            self.assertEqual(client.base_url, "omo://native")
            reply = await client.chat.completions.create(**self.request)
            self.assertEqual(reply.choices[0].message.tool_calls[0].function.arguments, "{}")
            stream = await client.chat.completions.create(**req)
            self.assertEqual([c async for c in stream], chunks)
            await client.close()

        asyncio.run(check())
