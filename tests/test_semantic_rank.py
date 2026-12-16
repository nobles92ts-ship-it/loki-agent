"""Optional semantic ranking cannot grant access or supply excerpts."""
import json
import subprocess

import pytest

from loki.core import allowread, config, searchindex
from tests.test_searchindex import _index, _rel, indexed, tree  # noqa: F401


@pytest.fixture
def extra(indexed, monkeypatch):
    monkeypatch.setattr(config, "SEARCH_RANKER", str(indexed["page"].with_suffix(".py")))
    monkeypatch.setattr(config, "SEARCH_PYTHON", str(indexed["page"].with_suffix(".exe")))
    monkeypatch.setattr(config, "SEARCH_INDEX_SOURCE", "kb")
    path = _rel(indexed["page"])
    private = _rel(indexed["private"] / "secret.md")
    rows = [(f"[D] {path} > Rules", "hidden", "kb"),
            (f"[D] {path} > Other", "hidden", "other"),
            (f"[D] {private}", "hidden", "kb"),
            (f"[D] {path} > Penalty", "revival", "kb")]
    _index(indexed["db"], rows)
    return indexed, [r[0] for r in rows]


def test_ranker_only_nominates_titles_in_scope(extra, monkeypatch):
    item, names = extra
    def run(cmd, **kw):
        assert "return" not in cmd
        assert json.loads(kw["input"]) == ["return"]
        assert "SLACK_BOT_TOKEN" not in kw["env"]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(names + ["CANARY"]))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "fake")
    monkeypatch.setattr(searchindex.subprocess, "run", run)
    out = allowread.search(item["roots"], ["return"])
    assert "revive at 50% HP" in out
    assert all(term not in out for term in ("hidden", "secret.md", "unrelated", "CANARY"))


@pytest.mark.parametrize("bad", ["timeout", "garbage", "{}", "[1]", "failure"])
def test_ranker_failure_keeps_original(extra, monkeypatch, bad):
    item, names = extra
    with monkeypatch.context() as original:
        original.setattr(config, "SEARCH_RANKER", "")
        baseline = searchindex.places(["revival"])
    assert baseline and baseline[0] == (_rel(item["page"]), ["Penalty"])
    def run(*a, **kw):
        if bad == "timeout":
            raise subprocess.TimeoutExpired("fake", 1)
        return subprocess.CompletedProcess([], int(bad == "failure"), bad)
    monkeypatch.setattr(searchindex.subprocess, "run", run)
    assert searchindex.places(["revival"]) == baseline


def test_no_index_does_not_call_helper(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_INDEX", "")
    monkeypatch.setattr(searchindex.subprocess, "run", lambda *a, **k: pytest.fail())
    assert searchindex.places(["unavailable"]) == []
