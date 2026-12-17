"""Offline next-day scheduling, scoring and upload checks."""
import json
from datetime import timedelta

import pytest

from auction_agent import weekly
from auction_agent.blobstore import SNAPSHOT_PATH, StoreError
from tests.weekly_support import CLOSE, NEXT, TUESDAY, pilot

pytest.importorskip("fcntl")


def test_tuesday_stages_then_promotes_exactly_once(pilot):
    settings, http, store = pilot
    assert weekly.run(settings, CLOSE, False, lambda: TUESDAY) == 0
    assert not (store.folder / SNAPSHOT_PATH).exists()
    assert http.count("/voiture-occasion") == 3
    calls = http.calls.copy()
    for _ in range(2):
        assert weekly.run(settings, CLOSE, True, lambda: TUESDAY) == 0
    assert calls == http.calls
    data = json.loads((store.folder / SNAPSHOT_PATH).read_bytes())
    assert data["sale"]["date"] == NEXT.isoformat()
    assert any(c["lot"] is None for c in data["top"])
    assert data["llm"]["calls"] == 0 and not data["llm"]["enabled"]
    assert (settings.data_dir / "weekly/next-close").read_text(encoding="ascii") == NEXT.isoformat()


def test_failed_upload_reuses_the_staged_file(pilot, monkeypatch):
    settings, http, store = pilot

    def unavailable(*args):
        raise StoreError("Unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(store, "put", unavailable)
        with pytest.raises(StoreError):
            weekly.run(settings, CLOSE, True, lambda: TUESDAY)
    assert not (settings.data_dir / "weekly/next-close").exists()
    assert weekly.run(settings, CLOSE, True, lambda: TUESDAY) == 0
    assert http.count("/voiture-occasion") == 3


def test_no_crawl_before_close_after_missed_window_or_during_other_run(pilot):
    import fcntl

    settings, http, store = pilot
    assert weekly.run(settings, CLOSE, True, lambda: TUESDAY - timedelta(days=1)) == 0
    with pytest.raises(ValueError, match="Missed"):
        weekly.run(settings, CLOSE, True, lambda: TUESDAY + timedelta(days=1))
    with (settings.data_dir / "weekly/worker.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert weekly.run(settings, CLOSE, True, lambda: TUESDAY) == 0
    assert not http.calls and not store.folder.exists()


def test_missing_sale_never_replaces_previous_catalogue(pilot):
    settings, http, store = pilot
    http.routes[weekly.ROOM] = http.routes["/calendrier-des-ventes"] = "<html></html>"
    store.put(SNAPSHOT_PATH, b"prior", "application/json")
    assert weekly.run(settings, CLOSE, True, lambda: TUESDAY) == 3
    assert (store.folder / SNAPSHOT_PATH).read_bytes() == b"prior"


def test_reject_incomplete_duplicate_offsite_or_wrong_sale_even_after_exit_zero(pilot):
    settings, _, store = pilot
    assert weekly.run(settings, CLOSE, False, lambda: TUESDAY) == 0
    path = settings.data_dir / "weekly" / NEXT.isoformat() / SNAPSHOT_PATH
    source = path.read_bytes()
    for mutate in [
        lambda s: s["crawl"].update(status="incomplete"),
        lambda s: s["crawl"]["counts"].update(expected_lots=4),
        lambda s: s["sale"].update(date="2026-10-26"),
        lambda s: s["sale"].update(room="Lyon"),
        lambda s: s.update(demo=True),
        lambda s: s["top"][0].update(url="https://other.invalid/voiture-occasion/x"),
        lambda s: s["top"][0].update(score=None),
        lambda s: s["top"][0].update(url=s["top"][1]["url"]),
        lambda s: s["top"][0].update(url=s["top"][1]["url"].replace("/voiture-occasion/", "/voiture-occasion/alt-")),
        lambda s: s["top"][0].update(lot=s["top"][1]["lot"]),
    ]:
        snap = json.loads(source)
        mutate(snap)
        path.write_text(json.dumps(snap), encoding="utf-8")
        with pytest.raises(ValueError):
            weekly.run(settings, CLOSE, True, lambda: TUESDAY)
        assert not store.folder.exists()
