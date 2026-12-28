"""Cloud watchdog for Zyte Scrapy Cloud Facebook spider (stdlib only)."""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from datetime import UTC, datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TRUTHY = {"1", "true", "yes"}
STALE_ALERT_MINUTES = 120.0
CRASH_ALERT_MINUTES = 60.0


def _is_truthy(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in TRUTHY


def _append_summary(lines: list[str]) -> None:
    text = "\n".join(lines).rstrip() + "\n"
    print(text, end="")
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def _auth_header(api_key: str) -> str:
    token = base64.b64encode(f"{api_key}:".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _api_request(
    url: str,
    api_key: str,
    *,
    method: str = "GET",
    form: dict[str, str] | None = None,
    timeout: int = 25,
):
    headers = {
        "Authorization": _auth_header(api_key),
        "Accept": "application/json",
    }
    data = None
    if form is not None:
        data = urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        raise RuntimeError(f"Zyte API HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Zyte API network error: {type(exc).__name__}") from None


class ZyteClient:
    """Thin stdlib client for Scrapinghub / Zyte Scrapy Cloud APIs."""

    def __init__(self, api_key: str, project_id: str, spider: str):
        self.api_key = api_key
        self.project_id = str(project_id)
        self.spider = spider

    def list_jobs(self, count: int = 5) -> list[dict]:
        query = urlencode(
            [
                ("spider", self.spider),
                ("count", str(count)),
                ("state", "running"),
                ("state", "pending"),
                ("state", "finished"),
            ]
        )
        url = f"https://storage.scrapinghub.com/jobq/{self.project_id}/list?{query}"
        data = _api_request(url, self.api_key)
        return data if isinstance(data, list) else []

    def get_items(self, job_key: str) -> list[dict]:
        url = f"https://storage.scrapinghub.com/items/{job_key}?format=json"
        data = _api_request(url, self.api_key)
        return data if isinstance(data, list) else []

    def stop_job(self, job_key: str) -> dict:
        return _api_request(
            "https://app.scrapinghub.com/api/jobs/stop.json",
            self.api_key,
            method="POST",
            form={"project": self.project_id, "job": job_key},
        )

    def run_job(
        self,
        *,
        cookies_b64: str = "",
        proxy_url: str = "",
    ) -> dict:
        form = {"project": self.project_id, "spider": self.spider}
        settings: dict[str, str] = {}
        if cookies_b64:
            settings["FB_COOKIES_B64"] = cookies_b64
        if proxy_url:
            settings["FB_PROXY_URL"] = proxy_url
        if settings:
            form["job_settings"] = json.dumps(settings, ensure_ascii=False)
        return _api_request(
            "https://app.scrapinghub.com/api/run.json",
            self.api_key,
            method="POST",
            form=form,
        )


def _job_age_minutes(job: dict, field_names: tuple[str, ...], now_s: float) -> float:
    for name in field_names:
        val = job.get(name)
        if val is not None:
            try:
                return max(0.0, (now_s - float(val) / 1000.0) / 60.0)
            except (TypeError, ValueError):
                continue
    return 0.0


def _fmt_ts(ms_val) -> str:
    if ms_val is None:
        return "unknown"
    try:
        dt = datetime.fromtimestamp(float(ms_val) / 1000.0, tz=UTC)
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return "unknown"


def _detect_auth_issue(items: list[dict]) -> tuple[bool, list[str], dict]:
    reasons: list[str] = []
    auth_info: dict = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        auth = item.get("auth")
        if isinstance(auth, dict):
            if not auth_info:
                auth_info = {
                    k: auth.get(k)
                    for k in ("mode", "authenticated", "checkpoint", "login_inputs", "home_path")
                    if k in auth
                }
            if auth.get("checkpoint") is True:
                reasons.append("checkpoint")
            if (auth.get("login_inputs") or 0) > 0:
                reasons.append("login_inputs")
            if auth.get("mode") == "cookies" and auth.get("authenticated") is False:
                reasons.append("cookies_unauthenticated")
        for s in item.get("search") or []:
            text = str(s)
            if "login_redirect" in text or "login_form" in text:
                reasons.append(text[:60])
        for bucket in ("fresh", "seed"):
            for entry in item.get(bucket) or []:
                if isinstance(entry, dict):
                    state_text = str(entry.get("state") or "")
                    if "login_redirect" in state_text or "login_form" in state_text:
                        reasons.append(state_text[:60])
    deduped = list(dict.fromkeys(reasons))
    return bool(deduped), deduped, auth_info


def _is_abnormal_job(job: dict, items_count: int | None = None) -> bool:
    if job.get("close_reason") != "finished":
        return True
    if int(job.get("errors") or 0) > 0:
        return True
    if items_count is not None:
        return items_count == 0
    return int(job.get("items") or 0) == 0


def _pilot_summary_lines(items: list[dict]) -> list[str]:
    lines: list[str] = []
    for item in items:
        if not isinstance(item, dict) or "pilot" not in item:
            continue
        pilot = item.get("pilot")
        urls = int(item.get("urls") or 0)
        checked = int(item.get("checked") or 0)
        searches = ",".join(str(s) for s in (item.get("search") or []))
        lines.append(f"- Pilot {pilot}: urls={urls}, checked={checked}, search=[{searches}]")
    return lines


def evaluate(
    client,
    *,
    stuck_minutes: float = 25.0,
    max_age_minutes: float = 60.0,
    autorun: bool = False,
    recover_once: bool = False,
    cookies_b64: str = "",
    proxy_url: str = "",
    now_s: float | None = None,
) -> tuple[int, list[str]]:
    now = time.time() if now_s is None else now_s
    jobs = client.list_jobs(count=5)
    lines = ["### Facebook Cloud (Zyte Scrapy Cloud)"]

    if not jobs:
        lines.append("- Status: no jobs found")
        if autorun or recover_once:
            resp = client.run_job(cookies_b64=cookies_b64, proxy_url=proxy_url)
            lines.append(f"- Action: triggered initial run (jobid={resp.get('jobid', 'unknown')})")
        else:
            lines.append("- Action: monitor-only (FB_CLOUD_AUTORUN is off)")
        return 0, lines

    active_jobs = [j for j in jobs if j.get("state") in ("running", "pending")]
    healthy_active: list[dict] = []
    stopped_any = False

    for job in active_jobs:
        key = str(job.get("key") or "unknown")
        state = str(job.get("state") or "unknown")
        age_min = _job_age_minutes(job, ("running_time", "pending_time"), now)
        if age_min > stuck_minutes:
            client.stop_job(key)
            stopped_any = True
            lines.append(
                f"::warning::Stopped stuck Zyte job {key} (state={state}, age={age_min:.1f}m > {stuck_minutes:.0f}m)"
            )
            lines.append(f"- Action: stopped stuck job `{key}` (age {age_min:.1f} min)")
        else:
            healthy_active.append(job)

    if healthy_active:
        job = healthy_active[0]
        key = str(job.get("key") or "unknown")
        age_min = _job_age_minutes(job, ("running_time", "pending_time"), now)
        version = job.get("version") or "unknown"
        items_cnt = int(job.get("items") or 0)
        lines.append(
            f"- Status: active `{key}` ({job.get('state')}, version={version}, items={items_cnt}, age={age_min:.1f} min)"
        )
        return 0, lines

    finished_jobs = [j for j in jobs if j.get("state") == "finished"]
    if not finished_jobs:
        lines.append("- Status: no finished jobs available")
        if stopped_any and (autorun or recover_once):
            resp = client.run_job(cookies_b64=cookies_b64, proxy_url=proxy_url)
            lines.append(f"- Action: triggered recovery run (jobid={resp.get('jobid', 'unknown')})")
        return 0, lines

    latest = finished_jobs[0]
    latest_key = str(latest.get("key") or "unknown")
    items = client.get_items(latest_key)
    age_min = _job_age_minutes(latest, ("finished_time", "running_time"), now)
    close_reason = latest.get("close_reason")
    errors_cnt = int(latest.get("errors") or 0)
    version = latest.get("version") or "unknown"

    lines.append(
        f"- Latest finished: `{latest_key}` (version={version}, close_reason={close_reason}, "
        f"errors={errors_cnt}, items={len(items)}, finished={_fmt_ts(latest.get('finished_time'))}, "
        f"age={age_min:.1f} min)"
    )

    has_auth_issue, auth_reasons, auth_info = _detect_auth_issue(items)
    if auth_info:
        lines.append(
            f"- Auth: mode={auth_info.get('mode')}, authenticated={auth_info.get('authenticated')}, "
            f"checkpoint={auth_info.get('checkpoint')}, home_path={auth_info.get('home_path')}"
        )

    if has_auth_issue:
        reason_str = ", ".join(auth_reasons)
        lines.append(f"- Auth issue detected: {reason_str} (auto-retry disabled)")
        if autorun or age_min <= STALE_ALERT_MINUTES:
            lines.append(
                f"::error::Facebook cloud ({latest_key}) cần xác thực lại (login/checkpoint: {reason_str}). "
                "Watchdog dừng, không tự chạy lại."
            )
            return 1, lines
        lines.append(
            f"::warning::Facebook cloud ({latest_key}) có dấu hiệu xác thực cũ ({reason_str}, age={age_min:.0f}m). "
            "Không tự chạy lại."
        )
        return 0, lines

    abnormal_latest = _is_abnormal_job(latest, items_count=len(items))
    if abnormal_latest:
        consecutive = 1
        for prev in finished_jobs[1:]:
            if _is_abnormal_job(prev):
                consecutive += 1
            else:
                break
        lines.append(
            f"- Anomaly: abnormal finish (close_reason={close_reason}, errors={errors_cnt}, "
            f"items={len(items)}, consecutive={consecutive})"
        )
        if autorun or recover_once:
            if consecutive == 1:
                resp = client.run_job(cookies_b64=cookies_b64, proxy_url=proxy_url)
                lines.append(
                    f"- Action: retried once (jobid={resp.get('jobid', 'unknown')})"
                )
                return 0, lines
            lines.append(
                f"::error::Facebook cloud failed consecutively ({latest_key}, count={consecutive}). "
                "Manual check required."
            )
            return 1, lines

        # Monitor-only mode (24/7 Facebook cloud schedule not enabled yet)
        if age_min <= CRASH_ALERT_MINUTES:
            lines.append(
                f"::error::Facebook cloud job {latest_key} kết thúc bất thường "
                f"(close_reason={close_reason}, errors={errors_cnt}, items={len(items)})."
            )
            return 1, lines
        lines.append(
            f"::warning::Facebook cloud job {latest_key} kết thúc bất thường "
            f"(stale age={age_min:.0f}m; close_reason={close_reason}, errors={errors_cnt}, items={len(items)})."
        )
        return 0, lines

    # Healthy finished job
    lines.append("- Status: healthy")
    lines.extend(_pilot_summary_lines(items))
    if (autorun and age_min > max_age_minutes) or recover_once:
        resp = client.run_job(cookies_b64=cookies_b64, proxy_url=proxy_url)
        reason = "manual recovery" if recover_once else f"age {age_min:.1f}m > {max_age_minutes:.0f}m"
        lines.append(
            f"- Action: triggered catch-up run ({reason}, jobid={resp.get('jobid', 'unknown')})"
        )
    else:
        lines.append("- Action: none")
    return 0, lines


def _redact_check(text: str, secrets: tuple[str, ...]) -> None:
    for secret in secrets:
        if secret and secret in text:
            raise AssertionError("Secret leaked into watchdog output")


def _run_self_test() -> int:
    now_s = 1_800_000_000.0
    now_ms = int(now_s * 1000)

    class FakeClient:
        def __init__(self, jobs, items_by_key=None):
            self.jobs = jobs
            self.items_by_key = items_by_key or {}
            self.stopped = []
            self.runs = []

        def list_jobs(self, count=5):
            return self.jobs[:count]

        def get_items(self, job_key):
            return self.items_by_key.get(job_key, [])

        def stop_job(self, job_key):
            self.stopped.append(job_key)
            return {"status": "ok"}

        def run_job(self, *, cookies_b64="", proxy_url=""):
            self.runs.append({"has_cookies": bool(cookies_b64), "has_proxy": bool(proxy_url)})
            return {"status": "ok", "jobid": f"fake/{len(self.runs)}"}

    # 1. Healthy run
    c1 = FakeClient(
        [
            {
                "key": "890901/2/10",
                "state": "finished",
                "close_reason": "finished",
                "errors": 0,
                "items": 2,
                "version": "fb7",
                "finished_time": now_ms - 10 * 60 * 1000,
            }
        ],
        {
            "890901/2/10": [
                {
                    "pilot": 1,
                    "urls": 3,
                    "checked": 1,
                    "search": ["ok", "ok"],
                    "auth": {
                        "mode": "cookies",
                        "authenticated": True,
                        "checkpoint": False,
                        "login_inputs": 0,
                        "home_path": "/",
                    },
                },
                {"pilot": 2, "urls": 2, "checked": 0, "search": ["ok", "no_results"]},
            ]
        },
    )
    code, out = evaluate(c1, now_s=now_s)
    assert code == 0 and not c1.runs and not c1.stopped, (code, out)

    # 2. Stuck running job (>25m) gets stopped and falls through to healthy finished check
    c2 = FakeClient(
        [
            {
                "key": "890901/2/11",
                "state": "running",
                "running_time": now_ms - 30 * 60 * 1000,
                "version": "fb7",
                "items": 0,
            },
            {
                "key": "890901/2/10",
                "state": "finished",
                "close_reason": "finished",
                "errors": 0,
                "items": 1,
                "version": "fb7",
                "finished_time": now_ms - 40 * 60 * 1000,
            },
        ],
        {"890901/2/10": [{"pilot": 1, "urls": 1, "checked": 0, "search": ["ok"]}]},
    )
    code, out = evaluate(c2, stuck_minutes=25, now_s=now_s)
    assert code == 0 and c2.stopped == ["890901/2/11"], (code, c2.stopped, out)

    # 3. Checkpoint / auth failure MUST NOT auto-retry even when autorun=True
    c3 = FakeClient(
        [
            {
                "key": "890901/2/12",
                "state": "finished",
                "close_reason": "finished",
                "errors": 0,
                "items": 1,
                "finished_time": now_ms - 5 * 60 * 1000,
            }
        ],
        {
            "890901/2/12": [
                {
                    "pilot": 1,
                    "search": ["login_redirect:/checkpoint/"],
                    "auth": {
                        "mode": "cookies",
                        "authenticated": False,
                        "checkpoint": True,
                        "login_inputs": 0,
                        "home_path": "/checkpoint/",
                    },
                }
            ]
        },
    )
    code, out = evaluate(c3, autorun=True, recover_once=True, now_s=now_s)
    assert code == 1 and not c3.runs and "::error::" in "\n".join(out), (code, c3.runs, out)

    # 4. Single crash retries once when autorun=True (and never leaks secrets)
    secret_cookie = "SUPER_SECRET_COOKIE_VALUE_123"
    secret_proxy = "http://user:SUPER_SECRET_PASS@1.2.3.4:8080"
    c4 = FakeClient(
        [
            {
                "key": "890901/2/13",
                "state": "finished",
                "close_reason": "finished",
                "errors": 1,
                "items": 0,
                "finished_time": now_ms - 10 * 60 * 1000,
            },
            {
                "key": "890901/2/12",
                "state": "finished",
                "close_reason": "finished",
                "errors": 0,
                "items": 4,
                "finished_time": now_ms - 70 * 60 * 1000,
            },
        ],
        {"890901/2/13": []},
    )
    code, out = evaluate(
        c4,
        autorun=True,
        cookies_b64=secret_cookie,
        proxy_url=secret_proxy,
        now_s=now_s,
    )
    assert code == 0 and len(c4.runs) == 1, (code, c4.runs, out)
    _redact_check("\n".join(out), (secret_cookie, secret_proxy, "SUPER_SECRET_PASS"))

    # 5. Double consecutive crash fails without retrying
    c5 = FakeClient(
        [
            {
                "key": "890901/2/14",
                "state": "finished",
                "close_reason": "finished",
                "errors": 1,
                "items": 0,
                "finished_time": now_ms - 5 * 60 * 1000,
            },
            {
                "key": "890901/2/13",
                "state": "finished",
                "close_reason": "shutdown",
                "errors": 0,
                "items": 0,
                "finished_time": now_ms - 30 * 60 * 1000,
            },
        ],
        {"890901/2/14": []},
    )
    code, out = evaluate(c5, autorun=True, now_s=now_s)
    assert code == 1 and not c5.runs and "::error::" in "\n".join(out), (code, c5.runs, out)

    # 6. Monitor-only stale abnormal finish warns (exit 0), fresh abnormal finish errors (exit 1)
    c6_stale = FakeClient(
        [
            {
                "key": "890901/2/15",
                "state": "finished",
                "close_reason": "finished",
                "errors": 1,
                "items": 0,
                "finished_time": now_ms - 90 * 60 * 1000,
            }
        ],
        {"890901/2/15": []},
    )
    code_s, out_s = evaluate(c6_stale, autorun=False, now_s=now_s)
    assert code_s == 0 and "::warning::" in "\n".join(out_s), (code_s, out_s)

    c6_fresh = FakeClient(
        [
            {
                "key": "890901/2/16",
                "state": "finished",
                "close_reason": "finished",
                "errors": 1,
                "items": 0,
                "finished_time": now_ms - 10 * 60 * 1000,
            }
        ],
        {"890901/2/16": []},
    )
    code_f, out_f = evaluate(c6_fresh, autorun=False, now_s=now_s)
    assert code_f == 1 and "::error::" in "\n".join(out_f), (code_f, out_f)

    print("zyte watchdog self-test: 6/6 OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Run offline unit checks")
    args = parser.parse_args()

    if args.self_test:
        return _run_self_test()

    api_key = os.getenv("SHUB_APIKEY", "").strip()
    if not api_key:
        _append_summary(
            [
                "### Facebook Cloud (Zyte Scrapy Cloud)",
                "::error::Missing SHUB_APIKEY secret for Zyte watchdog.",
            ]
        )
        return 1

    project_id = os.getenv("ZYTE_PROJECT_ID", "890901").strip() or "890901"
    spider = os.getenv("ZYTE_SPIDER", "facebook_e2e").strip() or "facebook_e2e"
    stuck_minutes = float(os.getenv("FB_STUCK_MINUTES", "25") or "25")
    max_age_minutes = float(os.getenv("FB_MAX_AGE_MINUTES", "60") or "60")
    autorun = _is_truthy(os.getenv("FB_CLOUD_AUTORUN"))
    recover_once = _is_truthy(os.getenv("FB_RECOVER_ONCE"))
    cookies_b64 = os.getenv("FB_COOKIES_B64", "").strip()
    proxy_url = os.getenv("FB_PROXY_URL", "").strip()

    client = ZyteClient(api_key, project_id, spider)
    try:
        code, lines = evaluate(
            client,
            stuck_minutes=stuck_minutes,
            max_age_minutes=max_age_minutes,
            autorun=autorun,
            recover_once=recover_once,
            cookies_b64=cookies_b64,
            proxy_url=proxy_url,
        )
    except RuntimeError as exc:
        _append_summary(
            [
                "### Facebook Cloud (Zyte Scrapy Cloud)",
                f"::error::Zyte watchdog check failed: {exc}",
            ]
        )
        return 1

    _append_summary(lines)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
