import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# These functions are tested independently from infrastructure clients and
# application startup, so the test remains runnable before services are set up.
config_stub = types.ModuleType("config")
config_stub.BUGGLE_CLAUDE_TARGET = "local"
config_stub.BUGGLE_SPRITE_NAME = "bugle"
config_stub.CLAUDE_BIN = "claude"
sys.modules["config"] = config_stub

observability_stub = types.SimpleNamespace(
    list_app_snapshots=None,
    latest_logs=None,
    latest_summary=None,
    chat_history=None,
    list_fix_proposals=None,
)
telemetry_stub = types.SimpleNamespace(hit_aggregates=None)
repositories_stub = types.ModuleType("repositories")
repositories_stub.observability = observability_stub
repositories_stub.telemetry = telemetry_stub
sys.modules["repositories"] = repositories_stub
sys.modules["repositories.observability"] = observability_stub
sys.modules["repositories.telemetry"] = telemetry_stub

import claude_call
from bugle import context_builder
for module_name in (
    "config",
    "repositories",
    "repositories.observability",
    "repositories.telemetry",
):
    sys.modules.pop(module_name, None)


class ContextBuilderTests(unittest.TestCase):
    def test_context_has_fixed_section_order_and_trims_old_chat_first(self):
        snapshot = {"name": "demo", "repo_full_name": None, "machines": []}
        chat = [{"role": "user", "content": "old " + "x" * 8000}]
        with (
            patch.object(context_builder.observability, "list_app_snapshots", return_value=[snapshot]),
            patch.object(context_builder.telemetry, "hit_aggregates", return_value={"count": 1}),
            patch.object(context_builder.observability, "latest_logs", return_value=[]),
            patch.object(context_builder.observability, "latest_summary", return_value=None),
            patch.object(context_builder.observability, "chat_history", return_value=chat),
            patch.object(context_builder.observability, "list_fix_proposals", return_value=[]),
        ):
            prompt = context_builder.build_context("workspace", "demo", token_budget=900)

        sections = [
            "## system prompt",
            "## app snapshot",
            "## hit aggregates",
            "## log lines (errors first)",
            "## last summary",
            "## repository files",
            "## last 6 chat turns",
            "## open fix proposals",
        ]
        self.assertEqual([prompt.index(section) for section in sections], sorted(prompt.index(section) for section in sections))
        self.assertLessEqual(context_builder._token_estimate(prompt), 900)
        self.assertNotIn("old ", prompt)


class ClaudeStubTests(unittest.TestCase):
    def test_local_stub_receives_prompt_and_wrapper_json_is_parsed(self):
        stub = Path(__file__).parent / "stubs" / "claude"
        with patch.object(claude_call, "CLAUDE_BIN", str(stub)):
            result = claude_call.call_claude("check this plumbing", target="local", timeout=5)
        self.assertEqual(result["session_id"], "stub-session")
        self.assertIn("19 prompt characters", result["result"])
        self.assertEqual(result["num_turns"], 1)


if __name__ == "__main__":
    unittest.main()
