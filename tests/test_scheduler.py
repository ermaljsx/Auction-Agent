"""Simulate separate Task Scheduler starts. Network, provider and Blob are offline."""
import json
from datetime import date, datetime, time, timedelta, timezone

import pytest

from auction_agent import cli, scheduler
from auction_agent.blobstore import SNAPSHOT_PATH, StoreError
from auction_agent.config import parse_utc_iso
from auction_agent.http_client import BlockedError, FetchError, RateLimitedError, RobotsDisallowedError
from tests.test_mvp import MAKE_CLIENT, ROOM, ROOM_PAGE, fake_make_client
from tests.weekly_support import NEXT, TUESDAY, pilot


def tick(settings, when=TUESDAY, **opts):
    return scheduler.run(settings, clock=lambda: when, **opts)


def stage(settings):
    return settings.data_dir / "scheduler" / "beauvais" / NEXT.isoformat()


def state(settings):
    return json.loads((stage(settings) / "status.json").read_bytes())


def test_idle_before_due_on_sale_day_and_while_running(pilot, capsys):
    settings, http, store = pilot
    for when in (TUESDAY - timedelta(seconds=1), TUESDAY - timedelta(days=1), TUESDAY + timedelta(days=6)):
        assert tick(settings, when, publish=True) == 0
    with scheduler._exclusive(settings.data_dir / "scheduler") as owned:
        assert owned
        assert tick(settings, publish=True) == 0
    assert not http.calls and not store.folder.exists() and not stage(settings).exists()
    assert not capsys.readouterr().out


def test_reboot_on_thursday_skips_old_weeks_publishes_once_without_ai(pilot, monkeypatch):
    settings, http, store = pilot
    put = store.put
    uploads = []

    def upload(*args):
        uploads.append(args[0])
        put(*args)

    monkeypatch.setattr(store, "put", upload)
    late = TUESDAY + timedelta(days=2)
    assert tick(settings, late, publish=True) == 0
    calls = http.calls.copy()
    for offset in (15, 60, 120, 1440):
        assert tick(settings, late + timedelta(minutes=offset), publish=True) == 0
    assert http.calls == calls and uploads == [SNAPSHOT_PATH]
    assert state(settings)["status"] == "published" and state(settings)["ai_calls"] == 0
    assert json.loads((store.folder / SNAPSHOT_PATH).read_bytes())["sale"]["date"] == NEXT.isoformat()
    due, target = scheduler.window(late + timedelta(weeks=4), 0, time(9, 15))
    assert target == NEXT + timedelta(weeks=4) and due.date() == date(2026, 11, 10)
    assert due.astimezone(timezone.utc).time() == time(8, 15)  # winter time in France


def test_failed_upload_reuses_exact_bytes_after_reboot_and_no_repeat_ai(pilot, monkeypatch):
    settings, http, store = pilot
    settings = settings.replace(llm_limit=1)

    def fail_put(*args):
        raise StoreError("private token")

    with monkeypatch.context() as patch:
        patch.setattr(MAKE_CLIENT, fake_make_client)
        patch.setattr(store, "put", fail_put)
        assert tick(settings, publish=True, claude=True) == 2
    data = (stage(settings) / SNAPSHOT_PATH).read_bytes()
    assert json.loads(data)["llm"]["calls"] == 1
    assert state(settings)["reason"] == "StoreError" and "private token" not in str(state(settings))
    calls = http.calls.copy()
    assert tick(settings, TUESDAY + timedelta(minutes=14), publish=True, claude=True) == 0
    assert not store.folder.exists()
    assert tick(settings, TUESDAY + timedelta(days=1), publish=True, claude=True) == 0
    assert calls == http.calls and data == (store.folder / SNAPSHOT_PATH).read_bytes()


def test_offline_backoff_survives_restarts_and_recovers(pilot):
    settings, http, store = pilot
    http.routes[ROOM] = http.routes["/calendrier-des-ventes"] = FetchError("offline")
    now = TUESDAY
    for minutes in (15, 60, 240, 360, 360):
        assert tick(settings, now, publish=True) == 2
        now += timedelta(minutes=minutes)
        assert parse_utc_iso(state(settings)["retry_at"]) == now
        calls = http.calls.copy()
        assert tick(settings, now - timedelta(seconds=1), publish=True) == 0
        assert http.calls == calls and not store.folder.exists()
    http.routes[ROOM] = ROOM_PAGE
    assert tick(settings, now, publish=True) == 0
    assert state(settings)["status"] == "published"


@pytest.mark.parametrize("error", [BlockedError, RateLimitedError, RobotsDisallowedError])
def test_access_denial_stops_all_future_checks(pilot, error):
    settings, http, store = pilot
    http.routes[ROOM] = error("stop")
    assert tick(settings, publish=True) == 2
    assert (settings.data_dir / "scheduler/access-paused").exists()
    assert tick(settings, TUESDAY + timedelta(weeks=1), publish=True) == 2
    assert http.calls[ROOM] == 1 and not store.folder.exists()


def test_missing_or_incomplete_catalogue_never_pays_or_overwrites_good_sale(pilot):
    settings, http, store = pilot
    store.put(SNAPSHOT_PATH, b"prior", "application/json")
    http.routes[ROOM] = "<html></html>"
    assert tick(settings, publish=True, claude=True) == 2
    assert state(settings)["reason"] == "calendar"
    http.routes[ROOM] = ROOM_PAGE
    assert tick(settings, TUESDAY + timedelta(minutes=119), publish=True, claude=True) == 0
    assert http.calls[ROOM] == 1
    key = next(x for x in http.routes if x.startswith("/voiture-occasion"))
    http.routes[key] = FetchError("offline")
    assert tick(settings, TUESDAY + timedelta(hours=2), publish=True, claude=True) == 2
    assert state(settings)["reason"] == "catalogue"
    assert (store.folder / SNAPSHOT_PATH).read_bytes() == b"prior"


def test_stage_promotion_rejects_bad_data_then_recovers(pilot):
    settings, http, store = pilot
    assert tick(settings) == 0
    assert state(settings)["status"] == "staged" and not store.folder.exists()
    calls = http.calls.copy()
    assert tick(settings) == 0 and calls == http.calls
    (stage(settings) / SNAPSHOT_PATH).write_bytes(b"{}")
    assert tick(settings, publish=True) == 2
    assert not store.folder.exists() and (stage(settings) / "invalid-snapshot.json").exists()
    assert tick(settings, TUESDAY + timedelta(hours=2), publish=True) == 0
    assert state(settings)["status"] == "published"


def test_do_not_upload_if_sale_day_arrives_during_job(pilot, monkeypatch):
    settings, http, store = pilot
    now = [TUESDAY]
    collect = scheduler._collect

    def late(*args):
        body = collect(*args)
        now[0] = datetime(2026, 10, 18, 22, tzinfo=timezone.utc)  # Monday midnight in Paris
        return body

    monkeypatch.setattr(scheduler, "_collect", late)
    assert scheduler.run(settings, clock=lambda: now[0], publish=True) == 2
    assert not store.folder.exists() and state(settings)["reason"] == "expired"


def test_two_rooms_different_weekdays_separate_databases_and_uploads(pilot):
    settings, http, store = pilot
    settings.data_dir.mkdir(exist_ok=True)
    (settings.data_dir / "auction_schedule.json").write_text(json.dumps({
        "beauvais": {"sale_day": "monday", "check_at": "09:15"},
        "lyon": {"sale_day": "wednesday", "check_at": "10:00"},
    }), encoding="utf-8")
    for path, content in list(http.routes.items()):
        if path.startswith(ROOM):
            http.routes[path.replace("beauvais", "lyon")] = (
                content.replace("beauvais", "lyon").replace("Beauvais", "Lyon")
                .replace("Lundi 19", "Mercredi 21").replace("19 octobre", "21 octobre"))
    thursday = TUESDAY + timedelta(days=2)
    assert tick(settings, thursday, publish=True) == 0
    assert not (settings.data_dir / "rooms/lyon").exists()
    assert tick(settings, thursday + timedelta(minutes=45), publish=True) == 0
    assert (settings.data_dir / "rooms/lyon/auction.db").exists() and settings.db_path.exists()
    for path, day in [(SNAPSHOT_PATH, "2026-10-19"), ("snapshot/lyon/latest.json", "2026-10-21")]:
        assert json.loads((store.folder / path).read_bytes())["sale"]["date"] == day


def test_check_config_and_status_are_local_even_when_due(settings, monkeypatch, capsys):
    settings = settings.replace(min_request_interval=2)
    monkeypatch.setattr(cli, "PoliteClient", lambda _: pytest.fail("network"))
    assert tick(settings, status_only=True) == 0
    with pytest.raises(scheduler.ConfigurationError, match="BLOB_READ_WRITE_TOKEN"):
        tick(settings, publish=True, check_config=True)
    with pytest.raises(scheduler.ConfigurationError, match="ANTHROPIC_API_KEY"):
        tick(settings, claude=True, check_config=True)
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "vercel_blob_rw_fake")
    assert tick(settings, publish=True, check_config=True) == 0
    output = capsys.readouterr().out
    assert "beauvais 2026-10-19" in output and "vercel_blob" not in output
    assert not stage(settings).exists()


@pytest.mark.parametrize("entry", ["{}", '{"../x":{}}', '{"a":null}',
    '{"x":{"sale_day":"monday","check_at":"24:00"}}',
    '{"x":{"sale_day":"monday","check_at":"10:00","check_at":"11:00"}}'])
def test_invalid_or_duplicate_schedule_rejected(tmp_path, entry):
    (tmp_path / "auction_schedule.json").write_text(entry, encoding="utf-8")
    with pytest.raises(ValueError):
        scheduler.schedules(tmp_path)


def test_disconnect_mid_sale_resumes_remaining_cars_and_excludes_withdrawal(pilot):
    from auction_agent import db
    from auction_agent.http_client import TransportError

    settings, http, store = pilot
    key = next(x for x in http.routes if x.startswith("/voiture-occasion/renault"))
    original = http.routes[key]
    http.routes[key] = TransportError("Wi-Fi lost")
    assert tick(settings, publish=True) == 2
    assert state(settings)["reason"] == "TransportError"
    assert http.count("/voiture-occasion/peugeot") == 1
    assert http.count("/voiture-occasion/toyota") == 0 and not store.folder.exists()
    # Third car disappeared after its stub was recorded. Keep the history, omit it from the site.
    http.routes[key] = original
    first = next(x for x in http.routes if x.endswith("&page=1"))
    http.routes[first] = http.routes[first].split("<nav>")[0].replace("<b>3</b>", "<b>2</b>")
    assert tick(settings, TUESDAY + timedelta(minutes=15), publish=True) == 0
    assert http.count("/voiture-occasion/peugeot") == 1
    assert http.count("/voiture-occasion/renault") == 2
    assert http.count("/voiture-occasion/toyota") == 0
    assert state(settings)["lots"] == 2
    with db.open_db(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 3


def _check_from_file(tmp_path, monkeypatch, capsys, content, filename=".env"):
    (tmp_path / filename).write_text(content, encoding="utf-8")
    monkeypatch.setenv("AUCTION_AGENT_ENV_FILE", str(tmp_path / ".env"))
    monkeypatch.setenv("AUCTION_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("sys.argv", ["scheduler", "--check-config", "--publish", "--claude"])
    monkeypatch.setattr(cli, "PoliteClient", lambda _: pytest.fail("unexpected crawl"))
    code = scheduler.main()
    out, err = capsys.readouterr()
    assert "private-value" not in out + err
    assert not (tmp_path / "data").exists()
    return code, out + err


def test_preflight_separates_missing_key_from_provider_and_limit(tmp_path, monkeypatch, capsys):
    code, output = _check_from_file(tmp_path, monkeypatch, capsys,
        "# ANTHROPIC_API_KEY=private-value\nBLOB_READ_WRITE_TOKEN=vercel_blob_rw_private-value\n")
    assert code == 2 and "ANTHROPIC_API_KEY is missing" in output
    assert "Set LLM_PROVIDER" not in output and "LLM_LIMIT must" not in output


def test_preflight_explains_hidden_txt_extension_and_missing_secrets(tmp_path, monkeypatch, capsys):
    code, output = _check_from_file(tmp_path, monkeypatch, capsys,
        "ANTHROPIC_API_KEY=private-value\n", filename=".env.txt")
    assert code == 2 and ".env.txt" in output
    assert "ANTHROPIC_API_KEY is missing" in output and "BLOB_READ_WRITE_TOKEN is missing" in output


def test_preflight_identifies_inherited_overrides(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_LIMIT", "0")
    code, output = _check_from_file(tmp_path, monkeypatch, capsys,
        "LLM_PROVIDER=anthropic\nLLM_LIMIT=20\nANTHROPIC_API_KEY=private-value\n"
        "BLOB_READ_WRITE_TOKEN=vercel_blob_rw_private-value\n")
    assert code == 2
    for name in ("LLM_PROVIDER", "LLM_LIMIT"):
        assert f"{name} - system or shell environment" in output
    assert "Set LLM_PROVIDER=anthropic" in output and "LLM_LIMIT must be positive" in output
    assert "ANTHROPIC_API_KEY is missing" not in output


@pytest.mark.parametrize("name", ["LLM_LIMIT", "LLM_PROVIDER"])
def test_preflight_never_echoes_a_key_pasted_against_the_wrong_name(tmp_path, monkeypatch, capsys, name):
    code, output = _check_from_file(tmp_path, monkeypatch, capsys, f"{name}=private-value\n")
    assert code == 2 and name in output and "Scheduler stopped" not in output


def test_preflight_recognises_local_config_without_accessing_services(tmp_path, monkeypatch, capsys):
    code, output = _check_from_file(tmp_path, monkeypatch, capsys,
        "ANTHROPIC_API_KEY=private-value\nLLM_PROVIDER=anthropic\nLLM_LIMIT=20\n"
        "BLOB_READ_WRITE_TOKEN=vercel_blob_rw_private-value\n")
    assert code == 0 and "Local configuration OK" in output and "20 vehicles" in output
    assert "ANTHROPIC_API_KEY - settings file" in output


def _repeat_lot(monkeypatch):
    original = cli.run_crawl

    def crawl(settings, *args, **kwargs):
        from auction_agent import db
        report = original(settings, *args, **kwargs)
        with db.open_db(settings.db_path) as conn:
            conn.execute("UPDATE listings SET lot_number=12 WHERE lot_number IS NOT NULL")
        return report

    monkeypatch.setattr(cli, "run_crawl", crawl)


def test_duplicate_lot_does_not_remove_distinct_cars(pilot, monkeypatch):
    settings, http, store = pilot
    _repeat_lot(monkeypatch)
    assert tick(settings, publish=True) == 0
    data = json.loads((store.folder / SNAPSHOT_PATH).read_bytes())
    cars = data["top"] + data["cards"] + data["compact"]
    assert len({c["url"] for c in cars}) == 3
    assert all(c["lot"] is None for c in cars)
    assert state(settings)["ambiguous_lots"] == 2


@pytest.mark.parametrize("stale", [False, True])
def test_recover_legacy_duplicate_rejection_without_recrawl_or_ai(pilot, monkeypatch, stale):
    from auction_agent import db
    settings, http, store = pilot
    _repeat_lot(monkeypatch)

    def rejected(*args, **kwargs):
        raise scheduler.CatalogueError("Duplicate assigned lot number")

    with monkeypatch.context() as patch:
        patch.setattr(scheduler, "validate", rejected)
        assert tick(settings, publish=True) == 2
    assert state(settings)["reason"] == "validation - Duplicate assigned lot number"
    folder = stage(settings)
    scheduler._write(folder, dict(state(settings), reason="validation"))
    with db.open_db(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM listings WHERE lot_number=12").fetchone()[0] == 2
        if stale:
            conn.execute("DELETE FROM assessments")
    monkeypatch.setattr(cli, "score_snapshot", lambda *a, **k: pytest.fail("rescoring"))
    calls = http.calls.copy()
    result = tick(settings, TUESDAY + timedelta(minutes=5), publish=True, recover=True)
    assert http.calls == calls
    if stale:
        assert result == 2 and not store.folder.exists()
    else:
        assert result == 0 and state(settings)["status"] == "published"
        data = json.loads((store.folder / SNAPSHOT_PATH).read_bytes())
        assert data["crawl"]["recovered"] and data["llm"]["calls"] == 0
        assert data["counts"]["ambiguous_lot_numbers"] == 2
        assert tick(settings, TUESDAY + timedelta(hours=4), publish=True, claude=True) == 0
        assert http.calls == calls


def test_recover_after_later_attempt_changed_reason(pilot, monkeypatch):
    settings, http, store = pilot
    with monkeypatch.context() as patch:
        def reject(*args, **kwargs):
            raise scheduler.CatalogueError("Duplicate assigned lot number")
        patch.setattr(scheduler, "validate", reject)
        assert tick(settings, publish=True) == 2
    scheduler._write(stage(settings), dict(state(settings), reason="catalogue", attempts=4))
    calls = http.calls.copy()
    assert tick(settings, TUESDAY + timedelta(minutes=5), publish=True, recover=True) == 0
    assert state(settings)["status"] == "published" and http.calls == calls


def test_recover_does_not_change_schedule_when_database_missing(pilot, capsys):
    settings, http, store = pilot
    assert tick(settings, publish=True, recover=True) == 2
    assert "No saved catalogue or database" in capsys.readouterr().out
    assert not settings.db_path.exists() and not stage(settings).exists()
    assert not http.calls and not store.folder.exists()


def test_partial_recovery_is_explicit_and_followed_by_full_refresh(pilot, monkeypatch):
    from auction_agent import db
    settings, http, store = pilot
    key = next(x for x in http.routes if x.endswith("&page=1"))
    original = http.routes[key]
    http.routes[key] = original.replace("<b>3</b>", "<b>4</b>")
    assert tick(settings, publish=True) == 2
    assert state(settings)["reason"] == "catalogue"
    calls = http.calls.copy()
    assert tick(settings, publish=True, recover=True) == 2
    assert not store.folder.exists()
    assert tick(settings, publish=True, recover=True, allow_one_missing=True) == 0
    assert state(settings)["status"] == "published_partial"
    snap = json.loads((store.folder / SNAPSHOT_PATH).read_bytes())
    assert snap["crawl"]["status"] == "incomplete"
    assert snap["crawl"]["counts"]["expected_lots"] == 4
    assert snap["crawl"]["counts"]["lots_seen"] == 3
    assert snap["llm"]["calls"] == 0 and not (stage(settings) / SNAPSHOT_PATH).exists()
    with db.open_db(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assessments").fetchone()[0] == 0
    assert tick(settings, TUESDAY + timedelta(minutes=119), publish=True) == 0
    assert http.calls == calls
    http.routes[key] = original
    assert tick(settings, TUESDAY + timedelta(hours=2), publish=True) == 0
    assert http.calls[ROOM] == 2 and state(settings)["status"] == "published"
    assert json.loads((store.folder / SNAPSHOT_PATH).read_bytes())["crawl"]["status"] == "ok"


def test_recovery_refuses_larger_gap(pilot):
    settings, http, store = pilot
    key = next(x for x in http.routes if x.endswith("&page=1"))
    original = http.routes[key]
    http.routes[key] = original.replace("<b>3</b>", "<b>5</b>")
    assert tick(settings, publish=True) == 2
    assert tick(settings, publish=True, recover=True, allow_one_missing=True) == 2
    assert not store.folder.exists()
    with pytest.raises(scheduler.ConfigurationError):
        tick(settings, publish=True, allow_one_missing=True)


def test_partial_recovery_refuses_failed_detail(pilot):
    settings, http, store = pilot
    key = next(x for x in http.routes if x.endswith("&page=1"))
    original = http.routes[key]
    http.routes[key] = original.replace("<b>3</b>", "<b>4</b>")
    http.routes[next(k for k in http.routes if k.startswith("/voiture-occasion"))] = FetchError("offline")
    later = TUESDAY + timedelta(hours=5)
    assert tick(settings, later, publish=True) == 2
    assert tick(settings, later, publish=True, recover=True, allow_one_missing=True) == 2
    assert not store.folder.exists()
