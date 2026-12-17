"""One Linux worker for the weekly Beauvais passenger sale. Stages locally by default."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from . import cli
from .adapters._parsing import PARIS
from .adapters.alcopa import is_alcopa_url, product_id_from_url
from .blobstore import SNAPSHOT_PATH, VercelBlobStore
from .config import Settings, load_env_file, parse_utc_iso, utc_now
from .snapshot import MAX_SNAPSHOT_BYTES, SCHEMA_VERSION

ROOM = "/salle-de-vente-encheres/beauvais"


class CatalogueError(ValueError):
    """Fixed validation messages safe to display without exposing source data or URLs."""


def validate(data: bytes, next_sale: date, today: date, *, room: str = "beauvais",
             earliest: date | None = None, allow_ai: bool = False, allow_one_missing: bool = False) -> str:
    """Fail closed even when the ordinary publish command reports exit code zero."""
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise CatalogueError("Oversized catalogue")
    snap = json.loads(data)
    sale = snap.get("sale") or {}
    sale_id = str(sale.get("external_id") or "")
    generated = parse_utc_iso(snap.get("generated_at"))
    if (snap.get("schema") != SCHEMA_VERSION or snap.get("demo") or not generated
            or not (earliest or today) <= generated.astimezone(PARIS).date() <= today < next_sale
            or sale.get("date") != next_sale.isoformat() or sale.get("state") != "upcoming"):
        raise CatalogueError("Invalid catalogue schema, timestamp or sale date")
    if sale.get("house") != "alcopa" or sale.get("room") != room.replace("-", " ").title():
        raise CatalogueError("Unexpected auction house or room")
    if sale.get("category") != "VP":
        raise CatalogueError("Unexpected sale category")
    if (not sale_id.isdecimal() or not is_alcopa_url(sale.get("url") or "")
            or urlsplit(sale["url"]).path.rstrip("/") != f"/salle-de-vente-encheres/{room}/{sale_id}"):
        raise CatalogueError("Invalid sale ID or URL")
    crawl = snap["crawl"]
    counts = crawl.get("counts") or {}
    expected = counts.get("expected_lots")
    cars = snap["top"] + snap["cards"] + snap["compact"]
    if allow_one_missing and crawl.get("status") == "incomplete" and crawl.get("recovered") is True:
        if not isinstance(expected, int) or expected < 2:
            raise CatalogueError("Missing advertised lot count")
        expected -= 1
    elif crawl.get("status") != "ok":
        raise CatalogueError("Incomplete crawl")
    if (crawl.get("failed") != 0 or counts.get("failed") != 0
            or not snap["top"] or len(cars) != expected or counts.get("lots_seen") != expected
            or snap["counts"].get("compact_dropped") or (not allow_ai and snap["llm"].get("calls") != 0)):
        raise CatalogueError("Incomplete catalogue or unexpected AI usage")
    links = set()
    lots = set()
    for car in cars:
        url = car.get("url") or ""
        parts = urlsplit(url)
        score = car.get("score")
        if (not is_alcopa_url(url) or parts.username or parts.password or parts.port
                or not parts.path.startswith("/voiture-occasion/")):
            raise CatalogueError("Invalid vehicle link")
        if isinstance(score, bool) or not isinstance(score, (float, int)) or not 0 <= score <= 100:
            raise CatalogueError("Invalid vehicle score")
        product = product_id_from_url(url)
        if not product:
            raise CatalogueError("Missing vehicle identifier")
        links.add(product[1])
        # On Tuesday some vehicles still have no assigned lot number.
        if car.get("lot") is not None:
            number = str(car["lot"])
            if number in lots:
                raise CatalogueError("Duplicate assigned lot number")
            lots.add(number)
    if len(links) != expected:
        raise CatalogueError("Duplicate listing links")
    return sale_id


def run(settings: Settings, first_close: date, publish: bool, clock=utc_now) -> int:
    # Keep the optional Linux dependency out of the Windows CLI.
    import fcntl

    folder = settings.data_dir / "weekly"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "worker.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Weekly job already running")
            return 0
        marker = folder / "next-close"
        close = date.fromisoformat(marker.read_text(encoding="ascii").strip()) if marker.exists() else first_close
        if close.weekday() != 0:
            raise ValueError("Beauvais weekly series requires a Monday close")
        today = clock().astimezone(PARIS).date()
        if today <= close:
            print("No sale due")
            return 0
        if today != close + timedelta(days=1):
            raise ValueError("Missed the next-day window. Check the calendar before resuming")
        if not settings.respect_robots or settings.min_request_interval < 2:
            raise ValueError("Use source rules and a request interval of at least two seconds")
        target = close + timedelta(days=7)
        store = VercelBlobStore() if publish else None
        stage = folder / target.isoformat()
        path = stage / SNAPSHOT_PATH
        # A staged success can be promoted or retried without another crawl.
        # A staged failure stays quarantined until the operator investigates.
        if not path.exists():
            args = argparse.Namespace(house="alcopa", url=ROOM, no_crawl=False, no_llm=True,
                                      llm_limit=0, out=str(stage))
            # The interactive command normally logs vehicle-level details.
            with cli.console.capture():
                code = cli.cmd_publish(args, settings)
            if code:
                print(f"Local crawl stopped with exit {code}. Nothing uploaded.", file=sys.stderr)
                return code
        data = path.read_bytes()
        if clock().astimezone(PARIS).date() != today:
            raise ValueError("Run crossed the publication window")
        sale_id = validate(data, target, today)
        if store is None:
            print(f"Validated {sale_id} for {target}. Staged only")
            return 0
        store.put(SNAPSHOT_PATH, data, "application/json; charset=utf-8")
        tmp = marker.with_suffix(".tmp")
        tmp.write_text(target.isoformat(), encoding="ascii")
        os.replace(tmp, marker)
        print(f"Published {sale_id}. Next expected Monday close {target}")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-close", type=date.fromisoformat, required=True,
                        help="First confirmed Monday close, YYYY-MM-DD. Later cycles use the local checkpoint.")
    parser.add_argument("--publish", action="store_true", help="Promote a validated snapshot to private Blob")
    args = parser.parse_args()
    os.umask(0o077)
    load_env_file()
    try:
        return run(Settings.from_env(), args.first_close, args.publish)
    except (RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
        # Keep raw source data, paths, credentials and URLs out of scheduler error output.
        print(f"Weekly run stopped ({type(exc).__name__}). Check the private staging directory.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
