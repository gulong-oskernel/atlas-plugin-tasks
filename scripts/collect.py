# -*- coding: utf-8 -*-
"""Scheduled-tasks collector for Atlas: the user's own scheduled tasks and whether their last run worked.

    python scripts/collect.py          what Atlas runs (PLUGINS.md section 7)

Windows: tasks in the root folder of Task Scheduler (`\\`), the ones software and Windows put in sub-folders skipped.
Linux:   systemd user timers (last, next, result of the service they start) + failed units (system and user;
         system ones count as vendor, like software's own tasks on Windows).
macOS:   launchd jobs from `launchctl list`, without com.apple.* / application.*; the last exit code.

Every task is {name, state, lastRun, lastResult, nextRun} (times in ms, null = never; lastResult 0 = worked),
plus failRuns (how many runs in a row failed, counted here across runs in <data>/last.json) and vendor.

Output: {"card": {summary, rows, count, tasks}, "alerts": [...], "material": [...]}
An alert (level 1) when one of the user's own tasks failed 3 runs in a row; 1-2 failures only show on the card.
Stdlib only; the parsers are pure functions (tests/test_collect.py).
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PLUGIN_ID = "tasks"
DATA = Path(os.environ.get("ATLAS_PLUGIN_DATA") or Path.home() / ".xpanel" / "plugins" / "data" / PLUGIN_ID)
LAST = DATA / "last.json"
# Task Scheduler result codes that are not failures: worked, running, never ran, stopped by the user
TASK_OK = (0, 0x41301, 0x41303, 0x41306)
ALERT_RUNS = 3
# software's own updaters: only worth showing when they fail
VENDOR = re.compile(r"^(OneDrive|ZoomUpdate|NVIDIA|MicrosoftEdge|GoogleUpdate|Adobe|Opera|Dropbox|CCleaner|"
                    r"update-notifier|snap\.|apport|whoopsie|com\.google\.|com\.microsoft\.)", re.I)


def run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------- Windows ----------

PS = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
      "Get-ScheduledTask -TaskPath '\\' -ErrorAction SilentlyContinue | ForEach-Object { "
      "$i = $_ | Get-ScheduledTaskInfo -ErrorAction SilentlyContinue; "
      "[pscustomobject]@{ name = $_.TaskName; state = [string]$_.State; lastResult = $i.LastTaskResult; "
      "lastRun = $(if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) "
      "{ [DateTimeOffset]::new($i.LastRunTime.ToUniversalTime()).ToUnixTimeMilliseconds() } else { $null }); "
      "nextRun = $(if ($i.NextRunTime) "
      "{ [DateTimeOffset]::new($i.NextRunTime.ToUniversalTime()).ToUnixTimeMilliseconds() } else { $null }) } "
      "} | ConvertTo-Json -Compress")


def parse_windows(text):
    """ConvertTo-Json output: one object when there is one task, a list otherwise, nothing when there is none."""
    try:
        v = json.loads(text.strip() or "[]")
    except ValueError:
        return []
    v = v if isinstance(v, list) else [v]
    return [{"name": t.get("name") or "", "state": t.get("state") or "", "lastRun": t.get("lastRun"),
             "lastResult": t.get("lastResult"), "nextRun": t.get("nextRun")} for t in v if isinstance(t, dict)]


# ---------- Linux ----------

def parse_timers(text):
    """`systemctl list-timers --output=json`: [{next, last, unit, activates}], times in microseconds (0 = none)"""
    try:
        arr = json.loads(text.strip() or "[]")
    except ValueError:
        return []
    out = []
    for t in arr:
        timer = t.get("unit")
        if not isinstance(timer, str):
            continue
        ms = lambda k: round(t[k] / 1000) if isinstance(t.get(k), (int, float)) and t[k] > 0 else None  # noqa: E731
        out.append({"name": timer[:-6] if timer.endswith(".timer") else timer, "unit": t.get("activates") or timer,
                    "state": "", "lastRun": ms("last"), "lastResult": 0, "nextRun": ms("next")})
    return out


def parse_show(text):
    """`systemctl show -p ...`: properties of several units, a blank line between units"""
    out = []
    for block in text.split("\n\n"):
        o = dict(l.split("=", 1) for l in block.splitlines() if "=" in l)
        if o:
            out.append(o)
    return out


def result_code(s):
    """systemd result as a Windows-like number: 0 worked, else the exit code (1 when there is none)"""
    if s.get("Result", "success") == "success":
        return 0
    try:
        c = int(s.get("ExecMainStatus", ""))
    except ValueError:
        c = 0
    return c or 1


def unix_ts(s):
    """`--timestamp=unix` "@1795000000" -> ms"""
    s = (s or "").strip()
    try:
        return float(s[1:]) * 1000 if s.startswith("@") else None
    except ValueError:
        return None


def parse_failed(text):
    """`systemctl --failed --output=json`: [{unit, load, active, sub, description}]"""
    try:
        arr = json.loads(text.strip() or "[]")
    except ValueError:
        return []
    return [{"name": f["unit"][:-8] if f["unit"].endswith(".service") else f["unit"], "unit": f["unit"],
             "state": "failed", "lastRun": None, "lastResult": 1, "nextRun": None, "note": f.get("description")}
            for f in arr if isinstance(f.get("unit"), str)]


def linux():
    lst = parse_timers(run(["systemctl", "--user", "list-timers", "--all", "--no-pager", "--output=json"]))
    units = [t["unit"] for t in lst]
    if units:
        shown = parse_show(run(["systemctl", "--user", "show", "--no-pager", "-p",
                                "Id,Result,ExecMainStatus,ActiveState"] + units))
        for t in lst:
            s = next((s for s in shown if s.get("Id") == t["unit"]), None)
            if s:
                t["lastResult"], t["state"] = result_code(s), s.get("ActiveState", "")
    for user in (False, True):
        pre = ["--user"] if user else []
        failed = parse_failed(run(["systemctl"] + pre + ["--failed", "--no-pager", "--output=json"]))
        if not failed:
            continue
        # when it broke: the same failure reported again is not another failed run
        shown = parse_show(run(["systemctl"] + pre + ["show", "--no-pager", "--timestamp=unix", "-p",
                                                      "Id,StateChangeTimestamp"] + [f["unit"] for f in failed]))
        for f in failed:
            s = next((s for s in shown if s.get("Id") == f["unit"]), None)
            if s:
                f["lastRun"] = unix_ts(s.get("StateChangeTimestamp"))
            if not user:
                f["vendor"] = True  # system units (whoopsie, nmbd...) are the system's own
            if not any(t["unit"] == f["unit"] for t in lst):
                lst.append(f)
    return lst


# ---------- macOS ----------

def parse_launchctl(text):
    """`launchctl list`: PID<tab>Status<tab>Label; Status is the last exit code (negative = killed by a signal)"""
    out = []
    for line in text.splitlines()[1:]:
        c = line.split("\t")
        if len(c) < 3:
            continue
        label = c[2].strip()
        if not label or label.startswith(("com.apple.", "application.")):
            continue
        try:
            code = int(c[1].strip())
        except ValueError:
            code = 0
        # launchd does not keep when it last ran; a non-zero exit code is flagged
        out.append({"name": label, "state": "running" if c[0].strip() != "-" else "", "lastRun": None,
                    "lastResult": code, "nextRun": None, "failedNow": code != 0})
    return out


def tasks():
    if sys.platform == "win32":
        return parse_windows(run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS], timeout=40))
    if sys.platform == "darwin":
        return parse_launchctl(run(["launchctl", "list"]))
    return linux()


# ---------- report (pure) ----------

def failed(t):
    return bool(t.get("lastRun")) and isinstance(t.get("lastResult"), int) and t["lastResult"] not in TASK_OK


def is_vendor(t):
    return bool(t.get("vendor")) or bool(VENDOR.match(t.get("name") or ""))


def with_streaks(lst, prev):
    """failRuns: failed runs in a row, compared with the previous run's list (same rule as Atlas's status.rs)."""
    for t in lst:
        if not failed(t):
            continue
        p = next((p for p in prev if p.get("name") == t["name"]), {})
        before = (p.get("failRuns") or 1) if failed(p) else 0
        same_run = failed(p) and p.get("lastRun") == t.get("lastRun")
        t["failRuns"] = max(before, 1) if same_run else before + 1
    return lst


def when(ms):
    return time.strftime("%m-%d %H:%M", time.localtime(ms / 1000)) if ms else "没跑过"


def code(c):
    return "0x%X" % c if isinstance(c, int) and c > 0xFFFF else str(c)


def report(lst):
    """The output object (pure: the tests call it with made-up tasks)."""
    rows, alerts, material = [], [], []
    own = [t for t in lst if not is_vendor(t)]
    for t in lst:
        t["vendor"] = is_vendor(t)
    bad = [t for t in own if failed(t) or t.get("failedNow")]
    for t in own + [t for t in lst if t["vendor"] and (failed(t) or t.get("failedNow"))]:
        n = t.get("failRuns") or 1
        if failed(t):
            value = ("连着 %d 次没跑成" % n if n > 1 else "没跑成") + " · 结果码 %s · %s" % (code(t["lastResult"]),
                                                                                    when(t["lastRun"]))
        elif t.get("failedNow"):
            value = "上次退出码 %s" % t["lastResult"]
        else:
            value = "上次 %s" % when(t.get("lastRun")) + (" · 下次 %s" % when(t["nextRun"]) if t.get("nextRun") else "")
        tone = ("bad" if failed(t) and n >= ALERT_RUNS else "warn") if failed(t) or t.get("failedNow") else "ok"
        rows.append({"label": t["name"] + ("（软件自带）" if t["vendor"] else ""), "value": value, "tone": tone})
    for t in own:
        n = t.get("failRuns") or 1
        many = failed(t) and n >= ALERT_RUNS
        # level 0 clears an alert raised before
        alerts.append({"key": "task:" + t["name"], "level": 1 if many else 0,
                       "title": "定时任务「%s」连着 %d 次没跑成" % (t["name"], n),
                       "lines": ["结果码 %s，上次 %s；看看任务的日志" % (code(t.get("lastResult")), when(t.get("lastRun")))],
                       "streak": 1, "gapMin": 720})
        if failed(t):
            material.append("定时任务「%s」%s没跑成（结果码 %s）" % (t["name"], "连着 %d 次" % n if n > 1 else "上次",
                                                         code(t["lastResult"])))
    summary = "%d 个自己建的任务" % len(own) + (" · %d 个上次没跑成" % len(bad) if bad else " · 都跑成了")
    card = {"summary": summary, "rows": rows, "count": len(lst), "tasks": lst}
    return {"card": card, "alerts": alerts, "material": material}


def load_prev():
    try:
        v = json.loads(LAST.read_text(encoding="utf-8"))
        return v if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def save(lst):
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        keep = [{k: t.get(k) for k in ("name", "lastRun", "lastResult", "failRuns")} for t in lst if failed(t)]
        LAST.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print("could not save %s: %s" % (LAST, e), file=sys.stderr)


def main():
    lst = with_streaks(tasks(), load_prev())
    save(lst)
    out = report(lst)
    # UTF-8 bytes whatever the console code page is (Windows defaults to GBK here); Atlas reads UTF-8
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
