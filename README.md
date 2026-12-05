# atlas-plugin-tasks

Scheduled-tasks collector plugin for Atlas (xpanel): the user's own scheduled tasks and whether their last run worked,
on Windows (Task Scheduler root folder), Linux (systemd user timers + failed units) and macOS (launchd).
An alert when one of the user's own tasks failed 3 runs in a row.

Follows `PLUGINS.md` in the xpanel repository; replaces the built-in `tasks` plugin.

- `scripts/collect.py` - prints one JSON object `{card, alerts, material}` (UTF-8); stdlib only.
  Keeps the failed tasks of the previous run in `<ATLAS_PLUGIN_DATA>/last.json` to count failed runs in a row.
- `tests/test_collect.py` - parsers with made-up output, plus one real run: `python tests/test_collect.py`.

Install: clone into `~/.xpanel/plugins/installed/tasks`. Atlas runs the collector with each machine status report.
