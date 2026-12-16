"""A short, repeatable check for the Windows laptop. No daemon or remote control."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import cli, db
from .adapters._parsing import PARIS
from .blobstore import SNAPSHOT_PATH, LocalStore, StoreError, VercelBlobStore
from .config import (LLM_PROVIDERS, PROJECT_DIR, EnvFileReport, Settings, load_env_file,
                     parse_utc_iso, utc_iso, utc_now)
from .http_client import BlockedError, FetchError, RateLimitedError, RobotsDisallowedError
from .snapshot import encode
from .weekly import validate

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
RETRY_MINUTES = (15, 60, 240, 360)
PRIMARY = "beauvais"


def schedules(folder: Path) -> dict[str, tuple[int, time]]:
    # Keep optional local edits under the ignored data directory.
    path = folder / "auction_schedule.json"
    if not path.exists():
        path = PROJECT_DIR / "auction_schedule.json"
    spec = json.loads(path.read_bytes(), object_pairs_hook=_unique_keys)
    if not isinstance(spec, dict) or not spec:
        raise ValueError("Empty auction schedule")
    result = {}
    for room, row in spec.items():
        if (not re.fullmatch(r"[a-z]+(?:-[a-z]+)*", room) or not isinstance(row, dict)
                or set(row) != {"sale_day", "check_at"} or not all(isinstance(v, str) for v in row.values())):
            raise ValueError("Invalid room or schedule fields")
        if not re.fullmatch(r"[0-2][0-9]:[0-5][0-9]", row["check_at"]):
            raise ValueError("Use HH:MM Paris time")
        result[room] = DAYS.index(row["sale_day"].lower()), time.fromisoformat(row["check_at"])
    return result


def _unique_keys(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate schedule entry")
    return result


def window(now: datetime, weekday: int, check_at: time) -> tuple[datetime, date]:
    """The most recent regular close determines the next sale. Never replay expired weeks."""
    today = now.astimezone(PARIS).date()
    close = today - timedelta(days=(today.weekday() - weekday) % 7)
    return datetime.combine(close + timedelta(days=1), check_at, PARIS), close + timedelta(days=7)


@contextmanager
def _exclusive(folder):
    # A separate SQLite write lock spans discovery, scoring and upload. The OS releases
    # it on power loss. Never hold a transaction on the actual vehicle database here.
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / "worker.sqlite", timeout=0)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc):
                raise
            yield False
        else:
            yield True
    finally:
        conn.close()


@contextmanager
def _stay_awake():
    # Keep Windows from idling to sleep during a crawl. Respect lid close and manual sleep.
    if sys.platform == "win32":
        import ctypes
        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        set_state(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    try:
        yield
    finally:
        if sys.platform == "win32":
            set_state(0x80000000)


class Incomplete(RuntimeError):
    """The catalogue is absent or not ready. Retry later without touching the live copy."""


def _collect(settings, room, target, claude, clock) -> bytes:
    started = clock()
    today = started.astimezone(PARIS).date()
    with cli.PoliteClient(settings) as http:
        adapter = cli.get_adapter_class("alcopa")(http)
        sale, diag = adapter.resolve_next_sale(room, today=today, weekday=target.weekday())
        if not sale or diag["chosen"]["date"] != target.isoformat():
            raise Incomplete("calendar")
        report = cli.run_crawl(settings, adapter, cli.CrawlOptions(sale_url=sale.url, stop_on_disconnect=True),
                               now_fn=clock)
    if report.status == "blocked":
        raise BlockedError("Access refused")
    counts = report.counts
    if (report.status != "ok" or report.failures or not report.sale_id or not counts["expected_lots"]
            or counts["lots_seen"] != counts["expected_lots"] or counts["failed"]):
        raise Incomplete("catalogue")
    finished = clock()
    if finished.astimezone(PARIS).date() >= target:
        raise Incomplete("expired")
    crawl = dict(status="ok", counts=counts, failed=0, reasons=cli._redact_urls(report.reasons),
                 started_at=utc_iso(started), finished_at=utc_iso(finished))
    with db.open_db(settings.db_path) as conn:
        # A previous failed lot may still be in the ingest backoff window.
        row = conn.execute("""SELECT external_id, starts_at, audience FROM sales WHERE id=?""",
                           (report.sale_id,)).fetchone()
        starts = parse_utc_iso(row["starts_at"])
        # Lots can be withdrawn between an interrupted run and its retry. Scope reads in
        # this connection to the newest listing pass, without deleting local history.
        conn.execute("CREATE TEMP TABLE current_pass (sale_id INTEGER, started_at TEXT)")
        conn.execute("INSERT INTO current_pass VALUES (?, ?)", (report.sale_id, utc_iso(started)))
        conn.execute("""CREATE TEMP VIEW listings AS SELECT l.* FROM main.listings l, current_pass p
                        WHERE l.sale_id <> p.sale_id OR l.last_seen_at >= p.started_at""")
        complete = conn.execute("""SELECT COUNT(*) FROM listings l JOIN vehicles v ON v.id=l.vehicle_id
            WHERE l.sale_id=? AND v.ingest_state='complete' AND v.ingest_attempts=0""",
            (report.sale_id,)).fetchone()[0]
        if (row["external_id"] != sale.external_id or row["audience"] != "public" or not starts
                or starts.astimezone(PARIS).date() != target or complete != counts["expected_lots"]):
            raise Incomplete("details")
        snap = cli.score_snapshot(conn, settings, report.sale_id, crawl, use_llm=claude,
                                  llm_limit=settings.llm_limit, now=finished,
                                  today=finished.astimezone(PARIS).date(), say=lambda _: None)
    if not snap["top"]:
        raise Incomplete("no shortlist")
    return encode(snap)


def _for_room(settings: Settings, room: str) -> Settings:
    if room == PRIMARY:
        return settings  # Continue using the laptop's existing SQLite history and identity key.
    folder = settings.data_dir / "rooms" / room
    folder.mkdir(parents=True, exist_ok=True)
    return settings.replace(data_dir=folder, db_path=folder / "auction.db",
                            identity_key_path=folder / "identity.key", quarantine_dir=folder / "quarantine")


def _attempt(settings, room, due, target, stage, store, claude, clock):
    path = stage / SNAPSHOT_PATH
    cached = path.is_file()
    body = path.read_bytes() if cached else _collect(_for_room(settings, room), room, target, claude, clock)
    now = clock()
    if now.astimezone(PARIS).date() >= target:
        raise Incomplete("expired")
    try:
        sale_id = validate(body, target, now.astimezone(PARIS).date(), room=room,
                           earliest=due.date(), allow_ai=cached or claude)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        if cached:
            path.replace(stage / "invalid-snapshot.json")
        raise Incomplete("validation") from exc
    if not cached:
        LocalStore(stage).put(SNAPSHOT_PATH, body, "application/json")
    info = json.loads(body)
    if store is not None:
        # Additional rooms never replace the one catalogue the current site displays.
        key = SNAPSHOT_PATH if room == PRIMARY else f"snapshot/{room}/latest.json"
        store.put(key, body, "application/json; charset=utf-8")
    return dict(status="published" if store else "staged", sale_id=sale_id, at=utc_iso(clock()),
                lots=info["crawl"]["counts"]["lots_seen"], ai_calls=info["llm"]["calls"],
                ai_error=info["llm"].get("error"))


def _write(folder, state):
    LocalStore(folder).put("status.json", encode(state), "application/json")


def _check(settings, room, spec, *, publish, claude, status_only, clock):
    now = clock()
    due, target = window(now, *spec)
    stage = settings.data_dir / "scheduler" / room / target.isoformat()
    path = stage / "status.json"
    state = json.loads(path.read_bytes()) if path.exists() else {}
    label = f"{room} {target}"
    status = state.get("status", "waiting")
    next_attempt = parse_utc_iso(state.get("retry_at"))
    if status_only:
        print(f"{label} due {due.isoformat()} Paris | {json.dumps(state) if state else status}")
        return 0
    if status == "published" or (status == "staged" and not publish) or now < due:
        return 0
    if next_attempt and now < next_attempt:
        return 0
    try:
        store = VercelBlobStore() if publish else None
        with _stay_awake():
            result = _attempt(settings, room, due, target, stage, store, claude, clock)
    except (BlockedError, RateLimitedError, RobotsDisallowedError):
        raise  # Pause the entire source, including future weeks.
    except (Incomplete, FetchError, db.RunLockedError, StoreError, OSError, ValueError, sqlite3.Error) as exc:
        # No raw exception text in logs. It can contain signed URLs or other private fields.
        attempt = state.get("attempts", 0) + 1
        delay = RETRY_MINUTES[min(attempt - 1, len(RETRY_MINUTES) - 1)]
        why = str(exc) if isinstance(exc, Incomplete) else type(exc).__name__
        if isinstance(exc, Incomplete):
            delay = max(delay, 120)
        result = dict(status="retry", reason=why, attempts=attempt,
                      retry_at=utc_iso(clock() + timedelta(minutes=delay)))
    _write(stage, result)
    print(label, json.dumps(result))
    return 2 if result["status"] == "retry" else 0


class ConfigurationError(ValueError):
    """Only fixed, non-sensitive messages are shown to the installer."""


def _show_config_sources(report: EnvFileReport, *, publish: bool, claude: bool):
    """Explain precedence without printing arbitrary values, paths or mistyped key names."""
    if report.path != PROJECT_DIR / ".env":
        print("AUCTION_AGENT_ENV_FILE selects a different settings file.")
    if not report.path.is_file():
        print("Settings file missing. Save .env in the project folder.")
    if report.path.with_name(report.path.name + ".txt").is_file():
        print("Found a file with an extra .txt extension. Check .env versus .env.txt in Explorer.")
    if any("Could not read" in w for w in report.warnings):
        print("Cannot read the settings file. Check permissions and save as UTF-8.")
    if any("line " in w for w in report.warnings):
        print("Check for repeated or malformed lines. Use one NAME=value line per setting.")
    names = ["ANTHROPIC_API_KEY", "LLM_PROVIDER", "LLM_LIMIT"] if claude else []
    if publish:
        names.append("BLOB_READ_WRITE_TOKEN")
    for name in names:
        if name in report.loaded:
            source = "settings file"
        elif os.environ.get(name):
            source = "system or shell environment (takes precedence over the file)"
        else:
            source = "default" if name in ("LLM_PROVIDER", "LLM_LIMIT") else "missing or empty"
        print(f"{name} - {source}")
    if claude:
        # Invalid provider names and non-integers otherwise fail before run() can explain them.
        provider = os.environ.get("LLM_PROVIDER", "").strip().lower()
        if provider and provider not in LLM_PROVIDERS:
            raise ConfigurationError("Set LLM_PROVIDER=anthropic for Claude.")
        try:
            if os.environ.get("LLM_LIMIT"):
                int(os.environ["LLM_LIMIT"])
        except ValueError as exc:
            raise ConfigurationError("LLM_LIMIT must be a positive whole number. Try LLM_LIMIT=20.") from exc


def run(settings, *, publish=False, claude=False, status_only=False, check_config=False, clock=utc_now):
    specs = schedules(settings.data_dir)
    root = settings.data_dir / "scheduler"
    paused = root / "access-paused"
    if status_only:
        if paused.exists():
            print("Alcopa paused after an access restriction")
        for room, spec in specs.items():
            _check(settings, room, spec, publish=publish, claude=claude, status_only=True, clock=clock)
        return 0
    if not settings.respect_robots or not settings.min_request_interval >= 2:
        raise ConfigurationError("Scheduled checks require robots rules and at least two seconds between requests")
    issues = []
    if claude:
        if settings.llm_provider != "anthropic":
            issues.append("Set LLM_PROVIDER=anthropic for Claude.")
        if not settings.anthropic_api_key:
            issues.append("ANTHROPIC_API_KEY is missing or empty. Put the key after = on an uncommented line.")
        if not settings.llm_model:
            issues.append("Remove the empty LLM_MODEL override to use the default model.")
        if settings.llm_limit <= 0:
            issues.append("LLM_LIMIT must be positive. Try LLM_LIMIT=20.")
    if check_config and publish:
        try:
            VercelBlobStore()
        except StoreError:
            issues.append("BLOB_READ_WRITE_TOKEN is missing or has an invalid format.")
    if issues:
        raise ConfigurationError("\n".join(issues))
    if check_config:
        if claude:
            print(f"Claude review limit per scoring pass - {settings.llm_limit} vehicles")
        print("Local configuration OK. No connection or credentials tested.")
        return run(settings, status_only=True, clock=clock)
    with _exclusive(root) as owned:
        if not owned:
            return 0
        if paused.exists():
            return 2
        code = 0
        for room, spec in specs.items():
            try:
                code = max(code, _check(settings, room, spec, publish=publish, claude=claude,
                                        status_only=False, clock=clock))
            except (BlockedError, RateLimitedError, RobotsDisallowedError):
                paused.write_text(utc_iso(clock()), encoding="ascii")
                print("Access restricted. Scheduled source requests paused pending review.")
                return 2
        return code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Upload validated catalogues to private Blob")
    parser.add_argument("--claude", action="store_true", help="Use the configured Anthropic review budget")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Show the local schedule and state only")
    mode.add_argument("--check-config", action="store_true", help="Check settings without making network calls")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        report = load_env_file()
        if args.check_config:
            _show_config_sources(report, publish=args.publish, claude=args.claude)
        settings = Settings.from_env()
        return run(settings, publish=args.publish, claude=args.claude, status_only=args.status,
                   check_config=args.check_config)
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Scheduler stopped ({type(exc).__name__}). Check configuration and local state.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
