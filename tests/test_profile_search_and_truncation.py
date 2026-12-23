"""Profile-scoped search settings and finish_reason alignment (Hermes catalog review).

Hermes's plugin LLM result carries no ``finish_reason`` attribute, and the plugin
used to read STORM_SEARCH_* straight from ``os.environ`` while writing its search
cache into the process working directory. These tests pin the fixed contract:
settings come from this profile, the key from ``agent.secret_scope.get_secret``,
the cache under ``ctx.state.data_dir``, and truncation is still caught without a
``finish_reason`` attribute.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from helpers import FakeCtx, FakeLLM
from retrieval import Source

import panel

SOURCES = [
    Source(title="Station throughput", url="https://ops.example.test/throughput", snippet="numbers"),
]


class FakeRetriever:
    def __init__(self):
        self.calls = []

    def search(self, query, top_k=5):
        self.calls.append((query, top_k))
        return SOURCES[:top_k]


class SettingsCtx:
    """Stand-in for the Hermes PluginContext pieces the retrieval path touches."""

    def __init__(self, llm, settings=None, data_dir=None):
        self.llm = llm
        self._settings = settings or {}
        self.state = SimpleNamespace(data_dir=data_dir)

    def get_config(self, key, default=None):
        return self._settings.get(key, default)


def install_fake_scope(monkeypatch, values):
    calls = []

    class UnscopedSecretError(Exception):
        pass

    mod = types.ModuleType("agent.secret_scope")

    def get_secret(name, default=None):
        calls.append(name)
        return values.get(name, default)

    mod.get_secret = get_secret
    mod.UnscopedSecretError = UnscopedSecretError
    pkg = types.ModuleType("agent")
    pkg.secret_scope = mod
    monkeypatch.setitem(sys.modules, "agent", pkg)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", mod)
    return calls


class HermesResult:
    """Mirrors PluginLlmCompleteResult: no finish_reason attribute."""

    def __init__(self, text="", parsed=None, output_tokens=None, total_tokens=10):
        self.text = text
        self.parsed = parsed
        self.provider = "fake"
        self.model = "fake-model"
        self.usage = SimpleNamespace(total_tokens=total_tokens, output_tokens=output_tokens)


class HermesNoFinishLLM:
    def __init__(self, seat_text="Throughput rises 12% [S1].", seat_out=None, judge_parsed=None, judge_out=None):
        self.seat_text = seat_text
        self.seat_out = seat_out
        self.judge_parsed = judge_parsed
        self.judge_out = judge_out

    def complete(self, messages, **kwargs):
        return HermesResult(text=self.seat_text, output_tokens=self.seat_out)

    def complete_structured(self, **kwargs):
        return HermesResult(parsed=self.judge_parsed, output_tokens=self.judge_out)


def test_plugin_path_reads_search_key_from_profile_scope(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.setenv("STORM_SEARCH_API_KEY", "ENV-LEAK")
    calls = install_fake_scope(monkeypatch, {"STORM_SEARCH_API_KEY": "SCOPED-KEY"})
    seen = {}

    def fake_make_retriever(**kwargs):
        seen.update(kwargs)
        return FakeRetriever()

    monkeypatch.setattr(panel, "make_retriever", fake_make_retriever)
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(
        llm,
        settings={"search_provider": "searx", "search_url": "https://search.example.test"},
        data_dir=tmp_path,
    )

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is True, res
    assert seen["api_key"] == "SCOPED-KEY"
    assert "STORM_SEARCH_API_KEY" in calls
    assert seen["provider"] == "searx"
    assert seen["url"] == "https://search.example.test"
    assert Path(seen["cache_dir"]) == tmp_path / "search-cache"


def test_settings_fall_back_to_this_profiles_scoped_env(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.setenv("STORM_SEARCH_PROVIDER", "brave")
    install_fake_scope(
        monkeypatch,
        {
            "STORM_SEARCH_PROVIDER": "ddg",
            "STORM_SEARCH_URL": "https://scope.example.test",
            "STORM_SEARCH_API_KEY": "",
        },
    )
    seen = {}

    def fake_make_retriever(**kwargs):
        seen.update(kwargs)
        return FakeRetriever()

    monkeypatch.setattr(panel, "make_retriever", fake_make_retriever)
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(llm, settings={}, data_dir=tmp_path)

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is True, res
    assert seen["provider"] == "ddg"
    assert seen["url"] == "https://scope.example.test"


def test_seat_truncation_detected_without_finish_reason_attr(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=100, judge_parsed=valid_panel, judge_out=10)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))({**panel_args, "max_tokens": 100})
    )

    assert res["success"] is False
    assert res["code"] == "seat_truncated"


def test_judge_truncation_detected_without_finish_reason_attr(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=10, judge_parsed=valid_panel, judge_out=512)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))(
            {**panel_args, "judge_max_tokens": 512}
        )
    )

    assert res["success"] is False
    assert res["code"] == "judge_truncated"


def test_below_the_cap_is_not_truncated(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=99, judge_parsed=valid_panel, judge_out=511)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))(
            {**panel_args, "max_tokens": 100, "judge_max_tokens": 512}
        )
    )

    assert res["success"] is True, res
