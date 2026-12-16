"""Reusable offline Alcopa calendar, fake Blob and scoring fixtures."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from auction_agent import cli, db, scheduler, weekly
from auction_agent.blobstore import LocalStore
from tests.fakes import FakeHttp
from tests.test_mvp import site_routes
from tests.test_scoring import FAV

CLOSE = date(2026, 10, 12)
TUESDAY = datetime(2026, 10, 13, 7, 15, tzinfo=timezone.utc)
NEXT = CLOSE + timedelta(days=7)


@pytest.fixture
def pilot(monkeypatch, settings, tmp_path):
    settings = settings.replace(min_request_interval=2, anthropic_api_key="test-key")
    http = FakeHttp(site_routes())
    monkeypatch.setattr(cli, "PoliteClient", lambda _: http)
    monkeypatch.setattr(cli, "utc_now", lambda: TUESDAY)
    monkeypatch.setattr("auction_agent.scoring.service.make_client", lambda _: pytest.fail("AI call"))
    store = LocalStore(tmp_path / "fake-blob")
    monkeypatch.setattr(weekly, "VercelBlobStore", lambda: store)
    monkeypatch.setattr(scheduler, "VercelBlobStore", lambda: store)
    real_crawl = cli.run_crawl

    def crawl(*args, **kwargs):
        report = real_crawl(*args, **kwargs)
        # Give the three fixture vehicles a favourable inspection to make a shortlist possible.
        with db.open_db(args[0].db_path) as conn:
            conn.execute("UPDATE documents SET parsed_json=? WHERE doc_type='ct'", (json.dumps(FAV),))
        return report

    monkeypatch.setattr(cli, "run_crawl", crawl)
    return settings, http, store
