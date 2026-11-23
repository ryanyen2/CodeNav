"""The provider layer with the `claude` CLI faked (no model is called)."""
from __future__ import annotations

from codoc.llm import provider
from tests.helpers import fake_claude


def test_a_call_keeps_the_cost_it_reports_and_adds_nothing_when_it_reports_none(monkeypatch):
    fake_claude(monkeypatch, {"result": "a", "total_cost_usd": 0.0125}, {"result": "b"})
    cfg = provider.LLMConfig("claude", "haiku")
    mark = provider.spent()
    assert provider.complete("p", cfg) == "a" and provider.cost_since(mark) == 0.0125
    mark = provider.spent()
    assert provider.complete("p", cfg) == "b" and provider.cost_since(mark) is None


def test_a_claude_call_loads_none_of_the_users_own_setup(monkeypatch):
    """The user's CLAUDE.md, plugin hooks, MCP servers and skills stay out of
    every call: they were most of each call's input."""
    import json
    import shutil
    import subprocess
    from types import SimpleNamespace
    seen = {}
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/claude")

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=0, stdout=json.dumps({"result": "ok"}), stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    assert provider.complete("p", provider.LLMConfig("claude", "haiku")) == "ok"
    cmd = seen["cmd"]
    assert cmd[cmd.index("--setting-sources") + 1] == "project"
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in cmd, flag


def test_every_pass_defaults_to_the_small_model_and_a_foreign_pin_is_ignored(monkeypatch):
    """A repository .env written for OpenAI pins CODOC_MODEL to a GPT model;
    on the claude provider that pin is ignored, so every pass stays on the
    default small model. CODOC_MODEL_FAST moves only the high-volume passes."""
    monkeypatch.setenv("CODOC_PROVIDER", "claude")
    monkeypatch.setenv("CODOC_MODEL", "gpt-5.6-luna")
    monkeypatch.delenv("CODOC_MODEL_FAST", raising=False)
    assert provider.get_llm_config().model == provider.fast_llm_config().model == "haiku"
    monkeypatch.setenv("CODOC_MODEL", "sonnet")
    assert provider.fast_llm_config().model == "sonnet"
    monkeypatch.setenv("CODOC_MODEL_FAST", "haiku")
    assert (provider.get_llm_config().model, provider.fast_llm_config().model) == ("sonnet", "haiku")
