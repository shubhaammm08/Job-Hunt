"""Lightweight, zero-dependency local web server for Shubham's JobHunt GUI.
Serves modern responsive dashboard and provides REST APIs for live tracking and actions.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
GUI_DIR = Path(__file__).resolve().parent
HOST = os.environ.get("JOBHUNT_HOST", "0.0.0.0")
PORT = 8080
REQUEST_TIMEOUT = 30

SEEN_LOCK = threading.Lock()
LINKEDIN_STATUS_LOCK = threading.Lock()
LINKEDIN_STATUS = {
    "status": "idle",              # "idle" | "running" | "completed" | "error" | "auth_required"
    "is_running": False,
    "jobs_found": 0,
    "jobs_added": 0,
    "duplicates_filtered": 0,
    "last_scan": None,
    "started_at": None,
    "finished_at": None,
    "current_keyword": None,
    "current_location": None,
    "progress_percent": 0,
    "error": None,
    "auth_valid": True,
}

PIPELINE_STATUS_LOCK = threading.Lock()
PIPELINE_STATUS: dict[str, Any] = {
    "status": "idle",
    "is_running": False,
    "started_at": None,
    "finished_at": None,
    "exit_code": 0,
    "message": "Ready",
    "error": None,
}


def reset_linkedin_status():
    """Reset LINKEDIN_STATUS to initial idle state (useful for tests)."""
    with LINKEDIN_STATUS_LOCK:
        LINKEDIN_STATUS.update({
            "status": "idle",
            "is_running": False,
            "jobs_found": 0,
            "jobs_added": 0,
            "duplicates_filtered": 0,
            "last_scan": None,
            "started_at": None,
            "finished_at": None,
            "current_keyword": None,
            "current_location": None,
            "progress_percent": 0,
            "error": None,
            "auth_valid": True,
        })


def load_json_safe(path: Path) -> dict | list:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        try:
            return json.loads(path.read_text(encoding="cp1252", errors="replace"))
        except Exception:
            return {}


def _launch_external_browser(url: str, browser: str = "edge") -> bool:
    """Launch a URL in a separate browser software (Edge, Brave, Chrome)."""
    browser = (browser or "edge").lower()
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    brave_paths = [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expanduser("~") + r"\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe",
    ]
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]

    target_exe = None
    if browser in ("edge", "msedge"):
        for p in edge_paths:
            if os.path.exists(p):
                target_exe = p
                break
    elif browser == "brave":
        for p in brave_paths:
            if os.path.exists(p):
                target_exe = p
                break
    elif browser == "chrome":
        for p in chrome_paths:
            if os.path.exists(p):
                target_exe = p
                break

    if target_exe:
        try:
            # Auto-Tile Window Splitter: Snap to the right half of the screen
            cmd = [target_exe, "--new-window"]
            try:
                import ctypes
                user32 = ctypes.windll.user32
                sw = user32.GetSystemMetrics(0)
                sh = user32.GetSystemMetrics(1)
                half_w = sw // 2
                cmd.extend([f"--window-position={half_w},0", f"--window-size={half_w},{sh}"])
            except Exception:
                pass
            cmd.append(url)
            subprocess.Popen(cmd)
            return True
        except Exception as e:
            print("Browser launch error:", e)

    # Windows native protocol fallback for Edge
    if browser in ("edge", "msedge"):
        try:
            webbrowser.open(f"microsoft-edge:{url}")
            return True
        except Exception:
            pass

    webbrowser.open(url)
    return True


class JobHuntHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class JobHuntHandler(SimpleHTTPRequestHandler):
    timeout = REQUEST_TIMEOUT

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(GUI_DIR), **kwargs)

    def setup(self):
        if getattr(self, "request", None) is not None:
            self.request.settimeout(self.timeout)
        super().setup()

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: dict | list,
        extra_headers: dict[str, str] | None = None,
        content_type: str = "application/json",
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, content_type, body, extra_headers=extra_headers)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("", "/", "/index.html"):
            root_index = ROOT / "index.html"
            if root_index.exists():
                self._send_bytes(200, "text/html; charset=utf-8", root_index.read_bytes())
                return
            self.path = "/index.html"
            return super().do_GET()

        if path == "/api/data":
            with SEEN_LOCK:
                seen_data = load_json_safe(ROOT / "seen.json")
            if not isinstance(seen_data, dict):
                seen_data = {}

            profile_data = load_json_safe(ROOT / "profile.json")
            health_data = load_json_safe(ROOT / "out" / "source_health.json")
            if not isinstance(health_data, list):
                health_data = []

            # Format jobs list
            jobs_list = []
            for jid, row in seen_data.items():
                if isinstance(row, dict):
                    job_entry = {"job_id": jid, **row}
                    jid_str = str(jid).lower()
                    if jid_str.startswith("linkedin") or str(job_entry.get("platform", "")).lower() == "linkedin":
                        url_str = str(job_entry.get("url") or "")
                        if not url_str or not url_str.startswith("https://www.linkedin.com/jobs/view/"):
                            import re
                            m = re.search(r"(\d{6,})", jid_str + " " + url_str)
                            if m:
                                job_entry["url"] = f"https://www.linkedin.com/jobs/view/{m.group(1)}"
                    elif jid_str.startswith("naukri") or str(job_entry.get("platform", "")).lower() == "naukri":
                        url_str = str(job_entry.get("url") or "")
                        if not url_str or not url_str.startswith("http"):
                            import re
                            clean = re.sub(r"[^\w]", "", jid_str.replace("naukri:", ""))
                            job_entry["url"] = f"https://www.naukri.com/job-listings-{clean}"
                    jobs_list.append(job_entry)

            # Sort descending by score then date
            jobs_list.sort(key=lambda j: (j.get("score") or 0.0, j.get("first_seen") or ""), reverse=True)

            applied_count = sum(1 for j in jobs_list if j.get("applied"))
            unapplied_count = len(jobs_list) - applied_count
            recommended_unapplied = sum(
                1 for j in jobs_list
                if not j.get("applied") and (j.get("score") or 0.0) >= 6.0
            )
            payload = {
                "jobs": jobs_list,
                "stats": {
                    "total": len(jobs_list),
                    "unapplied": unapplied_count,
                    "tracked": unapplied_count,
                    "applied": applied_count,
                    "emailed": sum(1 for j in jobs_list if j.get("emailed")),
                    "recommended": sum(1 for j in jobs_list if (j.get("score") or 0.0) >= 6.0),
                    "recommended_unapplied": recommended_unapplied,
                    "sources_count": len(health_data),
                },
                "profile": profile_data,
                "source_health": health_data,
            }
            self._send_json(
                200,
                payload,
                extra_headers={"Cache-Control": "no-store"},
                content_type="application/json; charset=utf-8",
            )
            return

        if path == "/api/digest":
            digest_file = ROOT / "out" / "digest.html"
            content = digest_file.read_text(encoding="utf-8") if digest_file.exists() else "<h3>No digest generated yet today.</h3>"
            self._send_bytes(200, "text/html; charset=utf-8", content.encode("utf-8"))
            return

        if path == "/api/pipeline/status":
            with PIPELINE_STATUS_LOCK:
                status_copy = dict(PIPELINE_STATUS)
            self._send_json(200, status_copy, content_type="application/json; charset=utf-8")
            return

        if path == "/api/sources/linkedin/status":
            with LINKEDIN_STATUS_LOCK:
                if LINKEDIN_STATUS.get("last_scan") is None and not LINKEDIN_STATUS.get("is_running"):
                    # Optionally inspect out/linkedin_status.json or out/source_health.json to load previous status
                    out_status_file = ROOT / "out" / "linkedin_status.json"
                    saved = load_json_safe(out_status_file)
                    if isinstance(saved, dict) and saved:
                        for k, v in saved.items():
                            if k in LINKEDIN_STATUS and k != "is_running":
                                LINKEDIN_STATUS[k] = v
                    else:
                        health_file = ROOT / "out" / "source_health.json"
                        health_data = load_json_safe(health_file)
                        if isinstance(health_data, list):
                            for h in health_data:
                                if isinstance(h, dict) and h.get("source_name") == "LinkedIn":
                                    LINKEDIN_STATUS["last_scan"] = h.get("last_scan")
                                    LINKEDIN_STATUS["jobs_found"] = h.get("jobs_found", 0)
                                    LINKEDIN_STATUS["jobs_added"] = h.get("new_jobs", 0)
                                    LINKEDIN_STATUS["duplicates_filtered"] = h.get("duplicates_removed", 0)
                                    status_val = h.get("status")
                                    if status_val == "HEALTHY":
                                        LINKEDIN_STATUS["status"] = "completed"
                                    elif status_val == "CONFIG_REQUIRED":
                                        LINKEDIN_STATUS["status"] = "auth_required"
                                        LINKEDIN_STATUS["auth_valid"] = False
                                    break
                status_copy = dict(LINKEDIN_STATUS)

            # SECURITY: Ensure no credentials, tokens, or cookie secrets are ever leaked in the response.
            safe_keys = {
                "status", "is_running", "jobs_found", "jobs_added", "duplicates_filtered",
                "last_scan", "started_at", "finished_at", "current_keyword", "current_location",
                "progress_percent", "error", "auth_valid",
            }
            safe_status = {k: status_copy[k] for k in safe_keys if k in status_copy}
            self._send_json(200, safe_status, content_type="application/json; charset=utf-8")
            return

        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        raw_cl = self.headers.get("Content-Length")
        if raw_cl is None:
            content_len = 0
        else:
            try:
                content_len = int(raw_cl)
            except (TypeError, ValueError):
                self._send_json(400, {"success": False, "error": "Invalid Content-Length"})
                return
            if content_len < 0:
                self._send_json(400, {"success": False, "error": "Invalid Content-Length"})
                return
        body = self.rfile.read(content_len).decode("utf-8", errors="replace") if content_len > 0 else ""
        json_error = False
        try:
            req_data = json.loads(body) if body else {}
        except Exception:
            req_data = {}
            json_error = True

        if path == "/api/toggle-applied":
            if json_error or not body.strip() or not isinstance(req_data, dict):
                self._send_json(400, {"success": False, "error": "Invalid JSON body"})
                return

            job_id = req_data.get("job_id")
            if not job_id or not isinstance(job_id, str):
                self._send_json(400, {"success": False, "error": "Missing job_id"})
                return

            seen_file = ROOT / "seen.json"
            from jobhunt.store import Store
            target = False
            found = False
            with SEEN_LOCK:
                store = Store(seen_file)
                if job_id in store.data and isinstance(store.data[job_id], dict):
                    curr = bool(store.data[job_id].get("applied", False))
                    if "applied" in req_data and isinstance(req_data["applied"], bool):
                        target = req_data["applied"]
                    else:
                        target = not curr

                    store.data[job_id]["applied"] = target
                    if target:
                        if not curr or not store.data[job_id].get("applied_on"):
                            store.data[job_id]["applied_on"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    else:
                        store.data[job_id]["applied_on"] = None

                    store.save()

                    # Also update tracker.csv
                    try:
                        store.export_csv(ROOT / "out" / "tracker.csv")
                    except Exception:
                        pass
                    found = True

            if found:
                self._send_json(200, {"success": True, "job_id": job_id, "applied": target})
                return

            self._send_json(404, {"success": False, "error": "Job not found"})
            return

        if path == "/api/run-pipeline":
            if json_error or (body.strip() and not isinstance(req_data, dict)):
                self._send_json(400, {"success": False, "error": "Invalid JSON body"})
                return

            allowed_platforms = {"naukri", "linkedin", "ats", "remote"}
            selected_platforms: list[str] = []
            if "platforms" in req_data:
                raw_platforms = req_data.get("platforms")
                if not isinstance(raw_platforms, list) or not all(
                    isinstance(p, str) and p.strip().lower() in allowed_platforms for p in raw_platforms
                ):
                    self._send_json(400, {"success": False, "error": "Invalid platforms list"})
                    return
                selected_platforms = sorted({p.strip().lower() for p in raw_platforms})

            with PIPELINE_STATUS_LOCK:
                if PIPELINE_STATUS.get("is_running"):
                    self._send_json(409, {
                        "success": False,
                        "status": "already_running",
                        "message": "Pipeline scan is already running in background."
                    })
                    return

                with SEEN_LOCK:
                    pre_seen = load_json_safe(ROOT / "seen.json")
                pre_ids = set(pre_seen.keys()) if isinstance(pre_seen, dict) else set()

                plat_label = ", ".join(selected_platforms) if selected_platforms else "all platforms"
                PIPELINE_STATUS["is_running"] = True
                PIPELINE_STATUS["status"] = "running"
                PIPELINE_STATUS["started_at"] = datetime.now(timezone.utc).isoformat()
                PIPELINE_STATUS["finished_at"] = None
                PIPELINE_STATUS["error"] = None
                PIPELINE_STATUS["platforms"] = selected_platforms
                PIPELINE_STATUS["new_jobs"] = []
                PIPELINE_STATUS["new_count"] = 0
                PIPELINE_STATUS["message"] = f"Scanning {plat_label}..."

            def _bg_pipeline_run():
                cmd = [sys.executable, "-m", "jobhunt", "run"]
                if selected_platforms:
                    cmd.extend(["--platforms", ",".join(selected_platforms)])
                try:
                    res = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
                    new_jobs_list: list[dict[str, Any]] = []
                    if res.returncode == 0:
                        with SEEN_LOCK:
                            post_seen = load_json_safe(ROOT / "seen.json")
                        if isinstance(post_seen, dict):
                            for jid, meta in post_seen.items():
                                if jid not in pre_ids and isinstance(meta, dict):
                                    new_jobs_list.append({
                                        "job_id": jid,
                                        "title": meta.get("title", "Untitled Role"),
                                        "company": meta.get("company", "Unknown Company"),
                                        "location": meta.get("location", ""),
                                        "url": meta.get("url", ""),
                                        "score": meta.get("score", 0.0),
                                        "platform": meta.get("platform", jid.split(":", 1)[0] if ":" in jid else ""),
                                    })
                            new_jobs_list.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
                    with PIPELINE_STATUS_LOCK:
                        PIPELINE_STATUS["is_running"] = False
                        PIPELINE_STATUS["status"] = "completed" if res.returncode == 0 else "error"
                        PIPELINE_STATUS["finished_at"] = datetime.now(timezone.utc).isoformat()
                        PIPELINE_STATUS["exit_code"] = res.returncode
                        PIPELINE_STATUS["new_jobs"] = new_jobs_list
                        PIPELINE_STATUS["new_count"] = len(new_jobs_list)
                        if res.returncode == 0:
                            PIPELINE_STATUS["message"] = f"Scan complete: {len(new_jobs_list)} new job(s) added."
                        else:
                            PIPELINE_STATUS["message"] = "Scan finished with errors."
                            PIPELINE_STATUS["error"] = res.stderr[-400:] if res.stderr else "Unknown error"
                except Exception as ex:
                    with PIPELINE_STATUS_LOCK:
                        PIPELINE_STATUS["is_running"] = False
                        PIPELINE_STATUS["status"] = "error"
                        PIPELINE_STATUS["finished_at"] = datetime.now(timezone.utc).isoformat()
                        PIPELINE_STATUS["error"] = str(ex)
                        PIPELINE_STATUS["message"] = f"Execution failed: {ex}"

            threading.Thread(target=_bg_pipeline_run, daemon=True).start()
            self._send_json(200, {
                "success": True,
                "status": "running",
                "platforms": selected_platforms,
                "message": f"Full fresh scan started ({plat_label})."
            })
            return

        if path == "/api/run-local":
            if json_error or not body.strip() or not isinstance(req_data, dict):
                self._send_json(400, {"success": False, "error": "Invalid JSON body"})
                return

            action = req_data.get("action")
            if not isinstance(action, str) or action not in {"test", "full", "inbox"}:
                self._send_json(400, {"success": False, "error": "Invalid action"})
                return

            cmd = []
            py_exe = sys.executable
            if action == "test":
                cmd = [py_exe, "-m", "jobhunt", "run", "--limit", "10"]
            elif action == "full":
                cmd = [py_exe, "-m", "jobhunt", "run", "--send"]
            elif action == "inbox":
                cmd = [py_exe, "mail_summarizer.py", "--force"]

            def _bg_run():
                try:
                    subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
                except Exception as e:
                    print("Background action error:", e)

            threading.Thread(target=_bg_run, daemon=True).start()
            self._send_json(200, {"success": True, "started": action})
            return

        if path == "/api/launch-browser":
            if json_error or not body.strip() or not isinstance(req_data, dict):
                self._send_json(400, {"success": False, "error": "Invalid JSON body"})
                return

            target_url = req_data.get("url")
            if not isinstance(target_url, str) or not target_url.strip():
                self._send_json(400, {"success": False, "error": "Missing or invalid url"})
                return

            raw_browser = req_data.get("browser", "edge")
            target_browser = raw_browser if isinstance(raw_browser, str) and raw_browser.strip() else "edge"
            _launch_external_browser(target_url.strip(), target_browser)
            self._send_json(200, {"success": True, "browser": target_browser})
            return

        if path == "/api/sources/linkedin/scrape":
            if json_error or (body.strip() and not isinstance(req_data, dict)):
                self._send_json(400, {"success": False, "error": "Invalid JSON body"})
                return

            with LINKEDIN_STATUS_LOCK:
                if LINKEDIN_STATUS.get("is_running"):
                    self._send_json(409, {
                        "success": False,
                        "status": "already_running",
                        "message": "A LinkedIn scrape task is currently in progress."
                    })
                    return

                now_iso = datetime.now(timezone.utc).isoformat()
                LINKEDIN_STATUS["status"] = "running"
                LINKEDIN_STATUS["is_running"] = True
                LINKEDIN_STATUS["started_at"] = now_iso
                LINKEDIN_STATUS["finished_at"] = None
                LINKEDIN_STATUS["error"] = None
                LINKEDIN_STATUS["progress_percent"] = 0
                LINKEDIN_STATUS["jobs_found"] = 0
                LINKEDIN_STATUS["jobs_added"] = 0
                LINKEDIN_STATUS["duplicates_filtered"] = 0
                LINKEDIN_STATUS["auth_valid"] = True

            def _bg_scrape():
                try:
                    from jobhunt.linkedin import run_linkedin_scrape_pipeline
                    run_linkedin_scrape_pipeline(
                        config_path=ROOT / "config.yaml",
                        params=req_data,
                        status_tracker=LINKEDIN_STATUS,
                        lock=LINKEDIN_STATUS_LOCK,
                    )
                except Exception as e:
                    with LINKEDIN_STATUS_LOCK:
                        LINKEDIN_STATUS["status"] = "error"
                        LINKEDIN_STATUS["is_running"] = False
                        LINKEDIN_STATUS["error"] = str(e)
                        LINKEDIN_STATUS["finished_at"] = datetime.now(timezone.utc).isoformat()

            threading.Thread(target=_bg_scrape, daemon=True).start()

            self._send_json(200, {
                "success": True,
                "status": "running",
                "message": "LinkedIn scrape initiated in background.",
                "started_at": now_iso
            })
            return

        self._send_json(400, {"success": False, "error": "Invalid request"})


def start_server(port: int = PORT, open_browser: bool = True):
    server = JobHuntHTTPServer((HOST, port), JobHuntHandler)
    url = f"http://localhost:{port}"
    local_ip = "127.0.0.1"
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass
    print(f"\n==================================================")
    print(f"  Shubham's JobHunt GUI Dashboard")
    print(f"  Local (Laptop):   http://localhost:{port}")
    if local_ip != "127.0.0.1":
        print(f"  Network (Mobile): http://{local_ip}:{port}")
    print(f"  Press Ctrl+C to stop.")
    print(f"==================================================\n")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard server...")
        server.server_close()


if __name__ == "__main__":
    p = PORT
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        p = int(sys.argv[1])
    start_server(port=p, open_browser=True)
