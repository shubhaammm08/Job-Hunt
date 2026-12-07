"""Unit tests for daily health checks, auto-fix helpers, and Telegram formatting."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from jobhunt import cli as cli_mod
from jobhunt import health as health_mod


def test_format_telegram_report_includes_status_checks_and_fixes():
    report = {
        "status": "FIXED",
        "mode": "local",
        "timestamp": "2026-12-07T05:00:00+00:00",
        "checks": [
            {"name": "local_services", "status": "FIXED", "detail": "GUI HTTP 200", "fixes": ["Restarted gui.server"]},
            {"name": "production_and_cloud", "status": "OK", "detail": "Pages 200", "fixes": []},
        ],
        "fixes": ["Restarted gui.server"],
    }
    text = health_mod.format_telegram_report(report)
    assert "AUTO-FIXED" in text
    assert "local_services" in text
    assert "Restarted gui.server" in text


def test_notify_telegram_respects_only_on_issue_flag(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.setattr("jobhunt.telegram.send_telegram", lambda msg, **kw: sent.append(msg) or True)

    ok_report = {"status": "HEALTHY", "mode": "cloud", "timestamp": "2026-12-07T05:00:00+00:00", "checks": [], "fixes": []}
    assert health_mod.notify_telegram(ok_report, only_on_issue=True) is False
    assert sent == []

    assert health_mod.notify_telegram(ok_report, only_on_issue=False) is True
    assert len(sent) == 1

    fail_report = {"status": "FAILED", "mode": "cloud", "timestamp": "2026-12-07T05:00:00+00:00", "checks": [], "fixes": []}
    assert health_mod.notify_telegram(fail_report, only_on_issue=True) is True
    assert len(sent) == 2


def test_check_local_services_restarts_hung_server(tmp_path, monkeypatch):
    calls = {"http": 0, "spawned": []}

    def fake_http_get(url, timeout=4):
        calls["http"] += 1
        if calls["http"] == 1:
            raise ConnectionResetError("hung")
        return 200, {"stats": {"tracked": 42}}

    def fake_daemons():
        if not calls["spawned"]:
            return {"gui": [111, 222], "bot": [333], "gui_roots": [111, 222], "bot_roots": [333]}
        return {"gui": [444], "bot": [333], "gui_roots": [444], "bot_roots": [333]}

    monkeypatch.setattr(health_mod, "_http_get_json", fake_http_get)
    monkeypatch.setattr(health_mod, "_list_windows_python_daemons", fake_daemons)
    stopped = []
    monkeypatch.setattr(health_mod, "_stop_pids", lambda pids: stopped.extend(pids))
    monkeypatch.setattr(health_mod, "_spawn_detached", lambda py, args, cwd: calls["spawned"].append(args))
    monkeypatch.setattr(health_mod.time, "sleep", lambda s: None)

    res = health_mod.check_local_services(tmp_path, fix=True)
    assert res["status"] == "FIXED"
    assert stopped == [111, 222]
    assert ["-m", "gui.server", "8080"] in calls["spawned"]
    assert "Restarted local gui.server on port 8080" in res["fixes"]


def test_check_github_actions_detects_failures(monkeypatch):
    sample_runs = {
        "workflow_runs": [
            {"name": "Deploy Dashboard", "status": "completed", "conclusion": "success", "html_url": "https://example.com/1"},
            {"name": "Daily Pipeline", "status": "completed", "conclusion": "failure", "html_url": "https://example.com/2"},
        ]
    }
    monkeypatch.setattr(health_mod, "_http_get_json", lambda url, timeout=12: (200, sample_runs))
    res = health_mod.check_github_actions()
    assert res["status"] == "WARN"
    assert "Daily Pipeline" in res["detail"]


def test_cli_health_subcommand_writes_report(tmp_path, monkeypatch):
    report_path = tmp_path / "health.json"
    fake_report = {
        "timestamp": "2026-12-07T05:00:00+00:00",
        "mode": "cloud",
        "auto_fix": False,
        "status": "HEALTHY",
        "checks": [{"name": "production_and_cloud", "status": "OK", "detail": "OK", "fixes": []}],
        "fixes": [],
    }
    monkeypatch.setattr(health_mod, "run_health_check", lambda **kw: fake_report)

    rc = cli_mod.main(["health", "--cloud", "--out", str(report_path)])
    assert rc == 0
    assert report_path.exists()
    written = json.loads(report_path.read_text(encoding="utf-8"))
    assert written["status"] == "HEALTHY"


def test_windows_shim_parent_child_counts_as_single_instance(tmp_path, monkeypatch):
    monkeypatch.setattr(health_mod, "_http_get_json", lambda url, timeout=4: (200, {"stats": {"tracked": 10}}))
    monkeypatch.setattr(
        health_mod,
        "_list_windows_python_daemons",
        lambda: {"gui": [100, 101], "bot": [200, 201], "gui_roots": [100], "bot_roots": [200]},
    )
    res = health_mod.check_local_services(tmp_path, fix=True)
    assert res["status"] == "OK"
    assert res["fixes"] == []

