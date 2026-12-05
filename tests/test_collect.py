# -*- coding: utf-8 -*-
"""Self-check for the scheduled-tasks collector (stdlib only): python tests/test_collect.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import collect  # noqa: E402

# Linux timers and the results of the services they start (samples from the built-in's Rust tests)
T = """[{"next":1795000000000000,"left":10,"last":1794990000000000,"passed":5,"unit":"backup.timer","activates":"backup.service"},
        {"next":0,"left":0,"last":0,"passed":0,"unit":"once.timer","activates":"once.service"}]"""
lst = collect.parse_timers(T)
assert len(lst) == 2 and lst[0]["name"] == "backup" and lst[0]["unit"] == "backup.service"
assert lst[0]["lastRun"] == 1794990000000 and lst[1]["lastRun"] is None and lst[1]["nextRun"] is None
shown = collect.parse_show("Id=backup.service\nResult=exit-code\nExecMainStatus=2\nActiveState=inactive\n\n"
                           "Id=once.service\nResult=success\nExecMainStatus=0\nActiveState=inactive\n")
assert collect.result_code(shown[0]) == 2 and collect.result_code(shown[1]) == 0
assert collect.result_code({"Result": "timeout", "ExecMainStatus": "0"}) == 1

f = collect.parse_failed('[{"unit":"demo-web.service","load":"loaded","active":"failed","sub":"failed",'
                         '"description":"Demo web"}]')
assert f[0]["name"] == "demo-web" and f[0]["lastResult"] == 1 and f[0]["note"] == "Demo web"
assert collect.unix_ts("@1795000000") == 1795000000000 and collect.unix_ts("n/a") is None
assert collect.parse_failed("") == [] and collect.parse_timers("not json") == []

# macOS: com.apple.* skipped, exit codes read
L = "PID\tStatus\tLabel\n-\t0\tcom.apple.Finder\n412\t0\tcom.example.sync\n-\t78\tlocal.backup\n-\t-9\tlocal.killed\n"
v = collect.parse_launchctl(L)
assert len(v) == 3 and v[0]["state"] == "running" and v[1]["lastResult"] == 78 and v[2]["lastResult"] == -9
assert v[1]["failedNow"] and not v[0]["failedNow"]

# Windows: ConvertTo-Json gives one object for one task, a list for more, nothing for none
W = ('[{"name":"backup","state":"Ready","lastResult":2147942402,"lastRun":1795174470000,"nextRun":null},'
     '{"name":"never","state":"Ready","lastResult":267011,"lastRun":null,"nextRun":null},'
     '{"name":"running","state":"Running","lastResult":267009,"lastRun":1796462753000,"nextRun":null},'
     '{"name":"OneDrive Standalone Update Task-S-1-5-21-1","state":"Ready","lastResult":2147806724,'
     '"lastRun":1796453827000,"nextRun":1796538843000}]')
w = collect.parse_windows(W)
assert len(w) == 4 and collect.parse_windows('{"name":"one","state":"Ready","lastResult":0}')[0]["name"] == "one"
assert collect.parse_windows("") == []
assert [collect.failed(t) for t in w] == [True, False, False, True]
assert collect.is_vendor(w[3]) and not collect.is_vendor(w[0])

# failed runs in a row: same run seen again is not another failure; a new failed run is; a success resets
prev = [{"name": "backup", "lastRun": 1795174470000, "lastResult": 2147942402, "failRuns": 2}]
assert collect.with_streaks([dict(w[0])], prev)[0]["failRuns"] == 2
assert collect.with_streaks([dict(w[0], lastRun=1795999999000)], prev)[0]["failRuns"] == 3
assert collect.with_streaks([dict(w[0])], [])[0]["failRuns"] == 1
assert "failRuns" not in collect.with_streaks([dict(w[1])], prev)[0]

# report: vendor tasks never alert; 3 failures in a row alert (level 1), the rest clear (level 0)
r = collect.report(collect.with_streaks([dict(t) for t in w], [dict(prev[0], failRuns=2, lastRun=1)]))
assert r["card"]["summary"] == "3 个自己建的任务 · 1 个上次没跑成", r["card"]["summary"]
assert [(a["key"], a["level"]) for a in r["alerts"]] == [("task:backup", 1), ("task:never", 0), ("task:running", 0)]
assert r["card"]["rows"][0]["tone"] == "bad" and r["card"]["rows"][-1]["label"].endswith("（软件自带）")
assert r["material"] == ["定时任务「backup」连着 3 次没跑成（结果码 0x80070002）"], r["material"]
assert collect.report([])["card"]["summary"] == "0 个自己建的任务 · 都跑成了"

# the real thing on this machine prints one JSON object Atlas can read (state kept in a throwaway folder)
with tempfile.TemporaryDirectory() as d:
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "collect.py")], capture_output=True, timeout=90,
                         env=dict(os.environ, ATLAS_PLUGIN_DATA=d))
assert out.returncode == 0, out.stderr
v = json.loads(out.stdout.decode("utf-8"))
assert set(v) == {"card", "alerts", "material"} and isinstance(v["card"]["tasks"], list), v
print("ok", v["card"]["summary"])
