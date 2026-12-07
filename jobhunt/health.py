"""Daily system health checks and safe mechanical auto-fix watchdog for JobHunt."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request

DEFAULT_DASHBOARD_URL = (os.environ.get("DASHBOARD_URL") or "").strip() or "https://shubhaammm08.github.io/Job-Hunt/"
DEFAULT_FIRESTORE_DOC_URL = (
    "https://firestore.googleapis.com/v1/projects/jobhunt-sync-shubham/"
    "databases/(default)/documents/jobhunt_sync/applied_state?key=AIzaSyDWHsOFEIi6lZ1oB7r4Z43_S1l7UhQB1lY"
)
DEFAULT_GH_RUNS_URL = "https://api.github.com/repos/shubhaammm08/Job-Hunt/actions/runs?per_page=20"
DEFAULT_LOCAL_API_URL = "http://127.0.0.1:8080/api/data"


def _http_get_json(url: str, timeout: int = 20, retries: int = 2) -> tuple[int, Any]:
    last_exc: Exception | None = None
    for _ in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "JobHunt-HealthWatch/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read().decode("utf-8", errors="replace")
                return status, json.loads(raw)
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    assert last_exc is not None
    raise last_exc


def _http_get_text(url: str, timeout: int = 25, retries: int = 2) -> tuple[int, str]:
    last_exc: Exception | None = None
    for _ in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "JobHunt-HealthWatch/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                return status, resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    assert last_exc is not None
    raise last_exc


def _list_windows_python_daemons() -> dict[str, list[int]]:
    """Return all PIDs and root-instance PIDs for local gui.server and jobhunt bot on Windows."""
    result: dict[str, list[int]] = {"gui": [], "bot": [], "gui_roots": [], "bot_roots": []}
    if os.name != "nt":
        return result
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='python3.exe'\" "
        "| Select-Object ProcessId, ParentProcessId, CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        if not out:
            return result
        rows = json.loads(out)
        if isinstance(rows, dict):
            rows = [rows]
        gui_rows: list[tuple[int, int]] = []
        bot_rows: list[tuple[int, int]] = []
        for row in rows:
            pid = row.get("ProcessId")
            ppid = row.get("ParentProcessId") or 0
            cmd = str(row.get("CommandLine") or "")
            if not pid:
                continue
            if "gui.server" in cmd:
                gui_rows.append((int(pid), int(ppid)))
            elif "-m jobhunt bot" in cmd:
                bot_rows.append((int(pid), int(ppid)))

        gui_all = {p for p, _ in gui_rows}
        bot_all = {p for p, _ in bot_rows}
        result["gui"] = [p for p, _ in gui_rows]
        result["bot"] = [p for p, _ in bot_rows]
        result["gui_roots"] = [p for p, pp in gui_rows if pp not in gui_all]
        result["bot_roots"] = [p for p, pp in bot_rows if pp not in bot_all]
    except Exception:
        pass
    return result


def _stop_pids(pids: list[int]) -> None:
    if not pids or os.name != "nt":
        return
    pid_csv = ",".join(str(p) for p in pids)
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {pid_csv} -Force -ErrorAction SilentlyContinue"],
        capture_output=True,
        timeout=10,
    )


def _spawn_detached(python_exe: str, module_args: list[str], cwd: Path) -> None:
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([python_exe, *module_args], **kwargs)


def _resolve_python(root: Path) -> str:
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return sys.executable


def check_local_services(root: Path, fix: bool = False, api_url: str = DEFAULT_LOCAL_API_URL) -> dict[str, Any]:
    """Verify local GUI server and Telegram bot daemon; restart cleanly if hung or duplicated."""
    fixes: list[str] = []
    gui_ok = False
    gui_err = ""
    stats: dict[str, Any] = {}
    try:
        status, data = _http_get_json(api_url, timeout=4)
        gui_ok = (status == 200) and isinstance(data, dict) and isinstance(data.get("stats"), dict)
        stats = data.get("stats") or {}
    except Exception as exc:
        gui_err = str(exc)

    daemons = _list_windows_python_daemons()
    gui_pids = daemons.get("gui", [])
    bot_pids = daemons.get("bot", [])
    gui_roots = daemons.get("gui_roots", gui_pids)
    bot_roots = daemons.get("bot_roots", bot_pids)

    needs_gui_fix = (not gui_ok) or (os.name == "nt" and len(gui_roots) != 1)
    needs_bot_fix = os.name == "nt" and len(bot_roots) != 1

    if fix and (needs_gui_fix or needs_bot_fix):
        py_exe = _resolve_python(root)
        if needs_gui_fix:
            _stop_pids(gui_pids)
            time.sleep(0.4)
            _spawn_detached(py_exe, ["-m", "gui.server", "8080"], root)
            time.sleep(1.2)
            try:
                status, data = _http_get_json(api_url, timeout=5)
                gui_ok = (status == 200) and isinstance(data, dict)
                stats = data.get("stats") or {}
                gui_err = ""
                fixes.append("Restarted local gui.server on port 8080")
            except Exception as exc:
                gui_ok = False
                gui_err = str(exc)

        if needs_bot_fix:
            _stop_pids(bot_pids)
            time.sleep(0.3)
            _spawn_detached(py_exe, ["-m", "jobhunt", "bot"], root)
            time.sleep(0.6)
            fixes.append("Restarted local jobhunt Telegram bot daemon")

        daemons = _list_windows_python_daemons()
        gui_pids = daemons.get("gui", [])
        bot_pids = daemons.get("bot", [])
        gui_roots = daemons.get("gui_roots", gui_pids)
        bot_roots = daemons.get("bot_roots", bot_pids)

    ok = gui_ok and (os.name != "nt" or (len(gui_roots) == 1 and len(bot_roots) == 1))
    status_label = "FIXED" if (fixes and ok) else ("OK" if ok else "ERROR")
    detail = (
        f"GUI HTTP 200 ({stats.get('tracked', '?')} tracked), bot PIDs={bot_roots}"
        if ok
        else f"GUI ok={gui_ok} ({gui_err or 'ok'}), gui_roots={gui_roots}, bot_roots={bot_roots}"
    )
    return {"name": "local_services", "status": status_label, "detail": detail, "fixes": fixes}


def _merge_state_branch_into_seen(root: Path, seen_path: Path) -> int:
    """Safely merge missing/newer applied entries from origin/state/jobhunter into seen.json."""
    fetch = subprocess.run(
        ["git", "-C", str(root), "fetch", "origin", "state/jobhunter", "--depth=1"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if fetch.returncode != 0:
        return 0
    show = subprocess.run(
        ["git", "-C", str(root), "show", "origin/state/jobhunter:seen.json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    if show.returncode != 0 or not show.stdout.strip():
        return 0
    remote_seen = json.loads(show.stdout)
    local_seen = json.loads(seen_path.read_text(encoding="utf-8")) if seen_path.exists() else {}
    if not isinstance(remote_seen, dict) or not isinstance(local_seen, dict):
        return 0

    cutoff_14d = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
    merged_count = 0
    for jid, row in remote_seen.items():
        if not isinstance(row, dict):
            continue
        if jid not in local_seen:
            ts = str(row.get("posted_at") or row.get("first_seen") or "")
            if row.get("applied") or ts >= cutoff_14d:
                local_seen[jid] = row
                merged_count += 1
        elif row.get("applied") and not local_seen[jid].get("applied"):
            local_seen[jid]["applied"] = True
            local_seen[jid]["applied_on"] = row.get("applied_on")
            merged_count += 1

    if merged_count > 0:
        seen_path.write_text(json.dumps(local_seen, indent=2, ensure_ascii=False), encoding="utf-8")
    return merged_count


def check_data_and_bundle(root: Path, fix: bool = False, cloud: bool = False) -> dict[str, Any]:
    """Validate seen.json freshness/integrity and root index.html synchronization."""
    fixes: list[str] = []
    seen_path = root / "seen.json"
    gui_html = root / "gui" / "index.html"
    root_html = root / "index.html"

    seen: dict[str, Any] = {}
    if seen_path.exists():
        try:
            loaded = json.loads(seen_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                seen = loaded
        except Exception as exc:
            return {"name": "data_and_bundle", "status": "ERROR", "detail": f"Invalid seen.json: {exc}", "fixes": fixes}
    elif not cloud:
        seen_path.write_text("{}", encoding="utf-8")

    if fix and not cloud:
        try:
            merged = _merge_state_branch_into_seen(root, seen_path)
            if merged > 0:
                seen = json.loads(seen_path.read_text(encoding="utf-8"))
                fixes.append(f"Merged {merged} updates from origin/state/jobhunter into seen.json")
        except Exception:
            pass

    newest_ts = ""
    for row in seen.values():
        if isinstance(row, dict):
            ts = str(row.get("first_seen") or "")
            if ts > newest_ts:
                newest_ts = ts

    fresh_ok = False
    if newest_ts:
        try:
            dt = datetime.fromisoformat(newest_ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            fresh_ok = (datetime.now(timezone.utc) - dt) <= timedelta(hours=30)
        except Exception:
            fresh_ok = False

    bundle_stale = (not root_html.exists()) or (
        gui_html.exists() and root_html.stat().st_mtime < gui_html.stat().st_mtime
    ) or (
        seen_path.exists() and root_html.stat().st_mtime < seen_path.stat().st_mtime
    )

    if fix and (bundle_stale or fixes) and (root / "build_mobile_gui.py").exists():
        res = subprocess.run(
            [_resolve_python(root), str(root / "build_mobile_gui.py")],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode == 0:
            fixes.append("Rebuilt index.html via build_mobile_gui.py")
            bundle_stale = False

    if cloud and not seen:
        detail = "Cloud check mode (no local seen.json required)"
        return {"name": "data_and_bundle", "status": "OK", "detail": detail, "fixes": fixes}

    ok = bool(seen) and fresh_ok and (not bundle_stale)
    status_label = "FIXED" if (fixes and ok) else ("OK" if ok else "WARN")
    detail = f"{len(seen)} jobs in seen.json, newest={newest_ts[:19] or 'none'}, bundle_stale={bundle_stale}"
    return {"name": "data_and_bundle", "status": status_label, "detail": detail, "fixes": fixes}


def check_sources_and_llm(root: Path, fix: bool = False) -> dict[str, Any]:
    """Check LLM failover preflight, source_health.json counts, and Playwright Chromium binary."""
    fixes: list[str] = []
    issues: list[str] = []

    try:
        from .providers import LLMError, resolve
        provider, model = resolve("screen", check=True)
        llm_info = f"{provider.name}/{model}"
    except Exception as exc:
        llm_info = f"error: {exc}"
        issues.append(f"LLM preflight failed ({exc})")

    sh_path = root / "out" / "source_health.json"
    healthy_cnt = 0
    if sh_path.exists():
        try:
            sh = json.loads(sh_path.read_text(encoding="utf-8"))
            if isinstance(sh, list):
                healthy_cnt = sum(1 for row in sh if isinstance(row, dict) and row.get("status") in ("HEALTHY", "OK"))
        except Exception:
            healthy_cnt = 0

    chromium_ok = True
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            exe = p.chromium.executable_path
            chromium_ok = bool(exe and Path(exe).exists())
    except Exception:
        chromium_ok = False

    if fix and not chromium_ok:
        inst = subprocess.run(
            [_resolve_python(root), "-m", "playwright", "install", "chromium"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=120,
        )
        if inst.returncode == 0:
            chromium_ok = True
            fixes.append("Installed Playwright Chromium browser binary")

    if not chromium_ok:
        issues.append("Playwright Chromium binary missing")

    if issues:
        return {"name": "sources_and_llm", "status": "ERROR", "detail": "; ".join(issues), "fixes": fixes}
    status_label = "FIXED" if fixes else "OK"
    detail = f"LLM={llm_info}, healthy_sources={healthy_cnt}, chromium=ready"
    return {"name": "sources_and_llm", "status": status_label, "detail": detail, "fixes": fixes}


def check_production_and_firestore(
    pages_url: str = DEFAULT_DASHBOARD_URL,
    firestore_url: str = DEFAULT_FIRESTORE_DOC_URL,
) -> dict[str, Any]:
    """Verify GitHub Pages serves HTTP 200 and Firestore cloud sync document is accessible."""
    issues: list[str] = []
    pages_size = 0
    applied_count = 0

    try:
        status, html = _http_get_text(pages_url, timeout=25)
        pages_size = len(html)
        if status != 200 or "window.INITIAL_DATA" not in html:
            issues.append(f"Pages unexpected response HTTP {status}")
    except Exception as exc:
        issues.append(f"Pages unreachable ({exc})")

    try:
        status, doc = _http_get_json(firestore_url, timeout=10)
        fields = (doc or {}).get("fields") or {}
        vals = ((fields.get("applied_ids") or {}).get("arrayValue") or {}).get("values") or []
        applied_count = len(vals)
        if status != 200:
            issues.append(f"Firestore HTTP {status}")
    except Exception as exc:
        issues.append(f"Firestore error ({exc})")

    if issues:
        return {"name": "production_and_cloud", "status": "ERROR", "detail": "; ".join(issues), "fixes": []}
    return {
        "name": "production_and_cloud",
        "status": "OK",
        "detail": f"Pages HTTP 200 ({pages_size} bytes), Firestore synced ({applied_count} applied_ids)",
        "fixes": [],
    }


def check_github_actions(runs_url: str = DEFAULT_GH_RUNS_URL) -> dict[str, Any]:
    """Inspect latest completed run conclusion per GitHub Actions workflow."""
    try:
        _, payload = _http_get_json(runs_url, timeout=12)
    except Exception as exc:
        return {"name": "github_actions", "status": "WARN", "detail": f"GitHub API unreachable ({exc})", "fixes": []}

    latest: dict[str, dict[str, Any]] = {}
    for run in payload.get("workflow_runs") or []:
        name = run.get("name") or "unknown"
        if name not in latest and run.get("status") == "completed":
            latest[name] = run

    failures = [
        f"{name} ({r.get('html_url')})"
        for name, r in latest.items()
        if r.get("conclusion") not in ("success", "skipped", "neutral")
    ]
    if failures:
        return {
            "name": "github_actions",
            "status": "WARN",
            "detail": f"{len(failures)} workflow(s) failing: " + "; ".join(failures),
            "fixes": [],
        }
    return {
        "name": "github_actions",
        "status": "OK",
        "detail": f"{len(latest)} workflows green on latest completed runs",
        "fixes": [],
    }


def run_health_check(root: Path | None = None, fix: bool = False, cloud: bool = False) -> dict[str, Any]:
    """Run all configured health probes and optionally apply deterministic self-healing fixes."""
    root_dir = Path(root or Path(__file__).resolve().parent.parent)
    checks: list[dict[str, Any]] = []

    if not cloud:
        checks.append(check_local_services(root_dir, fix=fix))
    checks.append(check_data_and_bundle(root_dir, fix=fix, cloud=cloud))
    checks.append(check_sources_and_llm(root_dir, fix=fix))
    checks.append(check_production_and_firestore())
    checks.append(check_github_actions())

    fixes: list[str] = []
    for chk in checks:
        fixes.extend(chk.get("fixes") or [])

    statuses = [chk.get("status", "OK") for chk in checks]
    if "ERROR" in statuses:
        overall = "FAILED"
    elif "WARN" in statuses:
        overall = "DEGRADED"
    elif "FIXED" in statuses:
        overall = "FIXED"
    else:
        overall = "HEALTHY"

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "mode": "cloud" if cloud else "local",
        "auto_fix": fix,
        "status": overall,
        "checks": checks,
        "fixes": fixes,
    }


def write_report(report: dict[str, Any], out_path: str | Path = "out/health_report.json") -> Path:
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def format_telegram_report(report: dict[str, Any]) -> str:
    """Format a compact Telegram summary of daily health and any applied auto-fixes."""
    status = report.get("status", "UNKNOWN")
    badge = {
        "HEALTHY": "✅ *JobHunt Daily Health: ALL GREEN*",
        "FIXED": "🛠️ *JobHunt Daily Health: AUTO-FIXED*",
        "DEGRADED": "⚠️ *JobHunt Daily Health: WARNING*",
        "FAILED": "🚨 *JobHunt Daily Health: ACTION NEEDED*",
    }.get(status, f"ℹ️ *JobHunt Health: {status}*")

    lines = [badge, f"_Mode: {report.get('mode', 'local')} · {str(report.get('timestamp', ''))[:19]} UTC_", ""]
    icon_map = {"OK": "✅", "FIXED": "🛠️", "WARN": "⚠️", "ERROR": "❌"}
    for chk in report.get("checks") or []:
        ic = icon_map.get(chk.get("status", "OK"), "•")
        lines.append(f"{ic} *{chk.get('name')}*: {chk.get('detail')}")

    fixes = report.get("fixes") or []
    if fixes:
        lines.append("")
        lines.append("*Auto-Fixes Applied:*")
        for fx in fixes:
            lines.append(f"• {fx}")

    return "\n".join(lines)


def notify_telegram(report: dict[str, Any], only_on_issue: bool = False) -> bool:
    """Send health summary or issue/fix alert to Telegram when credentials exist."""
    status = report.get("status", "HEALTHY")
    if only_on_issue and status == "HEALTHY":
        return False
    if not (os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")):
        return False
    from .telegram import send_telegram
    msg = format_telegram_report(report)
    return bool(send_telegram(msg, kind="health"))
