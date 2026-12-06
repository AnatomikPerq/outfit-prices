#!/usr/bin/env python3
"""Build data/prices.json, the live price feed the app overlays on the bundled catalog.

Source: the public daily export https://standoff-cheat.ru/so2-data/skins.json, the same file
scripts/import-catalog.py builds the catalog from. It keys items by the numeric market id that our
catalog stores as itemId, so the mapping is exact (no name matching). Prices are in gold (G).
The export itself is rebuilt once a day from the public standoff2-market-tracker, which reads the
fan site standoff-2.com; none of it is official Axlebolt data. One request per run.

Output (deterministic, LF, sorted ids, trailing newline):
  {"v":1,"updated":"<ISO time of the source build>","source":"standoff-cheat","prices":{"<id>":<G>,...}}

--app FILE (optional) adds the newest published app version, read from a small JSON file
({"version":"1.0.0","url":"https://www.rustore.ru/catalog/app/..."}), as an "app" block before "prices":
  {"v":1,...,"source":"standoff-cheat","app":{"version":"1.0.0","url":"..."},"prices":{...}}
The app shows «Вышла версия X» when X is newer than itself (0.11.0 and later; 0.10.0 ignores the block,
so "v" stays 1). version is digits and dots; url is empty or https on one of APP_URL_HOSTS. A missing or
broken file is reported as a warning and the feed is published without the block: it never stops prices.
Optional "stores": {"play": "1.0.0", "rustore": "1.0.1"} gives a store its own version (a release can be live
in RuStore before Google Play); an app installed from that store compares against it. Only play and rustore
with digits-and-dots values are passed through; other entries are dropped with a warning, the rest stays.

Sanity rules: a price must be a finite number in (0, 10 000 000]. A price that moved more than
--max-jump times against the bundled catalog price is left out (the app keeps the bundled price) and
listed in the report, unless --accept-jumps is given. Rows the source marks stale are kept (it is the
last traded price) and counted.

Exit codes: 0 ok, 2 coverage below --min-coverage, 3 source older than --max-age-days,
4 source unreadable or malformed. Nothing is written unless the exit code is 0 (and not --dry-run).

--bake writes a feed into the bundled catalog instead (before a release, so a build without the remote
feed still ships fresh prices). It reads --feed (default data/prices.json; add --refresh to download and
write a new feed first), checks it with the same rules as the app, and rewrites dist/full-catalog.js
through the importer's own load_catalog()/write_catalog(), so the compact format stays exactly as the
importer makes it. Per skin it changes only price and priceDate (the feed's date), and importStats.snapshot
becomes the feed date. Skins missing from the feed, flagged as a jump (--max-jump), or with a bundled
date newer than the feed keep their price and date. Exit 2 when fewer than --min-coverage of the skins
end up dated with the feed, 4 when the feed is unreadable; nothing is written then.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import runpy
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://standoff-cheat.ru/so2-data/skins.json"
SOURCE_NAME = "standoff-cheat"
OUTPUT = ROOT / "data/prices.json"
# Names the tool, not a person or an address.
USER_AGENT = "OUTFIT-price-feed/1.0 (open-source skin-set builder; one request per run)"
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_PRICE = 10_000_000
FORMAT = 1
RETRIES = 3
RETRY_DELAY = 15  # seconds between attempts
# Keep in step with STORE_HOSTS in dist/price-feed.js (the app checks the url again itself).
APP_URL_HOSTS = ("www.rustore.ru", "apps.rustore.ru", "play.google.com", "anatomikperq.github.io")
APP_STORES = ("play", "rustore")  # keep in step with FEED_STORES in dist/price-feed.js
APP_VERSION_PATTERN = re.compile(r"^\d{1,4}(\.\d{1,4}){0,3}$")


class SourceError(Exception):
    pass


def fetch(url, delay=RETRY_DELAY):
    last = None
    for attempt in range(RETRIES):
        if attempt:
            time.sleep(delay * attempt)
        request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
        try:
            with urlopen(request, timeout=60) as response:
                data = response.read(MAX_SOURCE_BYTES + 1)
        except HTTPError as error:
            last = f"HTTP {error.code}"
            if error.code < 500 and error.code != 429:
                break
            continue
        except (URLError, TimeoutError, OSError) as error:
            last = str(error)
            continue
        if len(data) > MAX_SOURCE_BYTES:
            raise SourceError(f"source larger than {MAX_SOURCE_BYTES} bytes")
        return data
    raise SourceError(f"cannot fetch {url}: {last}")


def parse_source(data):
    try:
        source = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise SourceError(f"source is not JSON: {error}") from None
    if not isinstance(source, dict) or not isinstance(source.get("items"), list):
        raise SourceError("source has no items list")
    built = source.get("built") or source.get("date")
    try:
        # "2026-12-06 07:30" is the build time in UTC (matches the file's Last-Modified header).
        stamp = datetime.strptime(built, "%Y-%m-%d %H:%M") if len(str(built)) > 10 else datetime.strptime(built, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise SourceError(f"source has no usable build date: {built!r}") from None
    rows = {}
    for row in source["items"]:
        if isinstance(row, dict) and isinstance(row.get("i"), int) and not isinstance(row.get("i"), bool):
            rows.setdefault(row["i"], row)
    if not rows:
        raise SourceError("source has no items")
    return stamp.replace(tzinfo=timezone.utc), rows


def valid_price(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0 < value <= MAX_PRICE)


def tidy(value):
    value = round(float(value), 2)
    return int(value) if value.is_integer() else value


def build(skins, rows, max_jump, accept_jumps):
    prices, jumps, missing, invalid, stale = {}, [], [], [], 0
    for skin in skins:
        row = rows.get(skin["itemId"])
        if row is None or row.get("p") is None:
            missing.append(skin)
            continue
        if not valid_price(row["p"]):
            invalid.append((skin, row["p"]))
            continue
        price, base = tidy(row["p"]), skin.get("price")
        if valid_price(base):
            ratio = max(price / base, base / price)
            if ratio > max_jump:
                jumps.append((ratio, skin, base, price))
                if not accept_jumps:
                    continue
        stale += bool(row.get("s"))
        prices[skin["id"]] = price
    return prices, jumps, missing, invalid, stale


def differences(skins, prices, count):
    rows = []
    for skin in skins:
        base, live = skin.get("price"), prices.get(skin["id"])
        if valid_price(base) and live is not None:
            rows.append((max(live / base, base / live), skin, base, live))
    return sorted(rows, key=lambda row: (-row[0], row[1]["id"]))[:count]


def read_app(path):
    """The "app" block from an app.json file: (block, warning). block is {"version", "url"[, "stores"]} or None
    when the file is unusable; warning is None, or a note about the whole file (block None) or dropped stores."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{path} not found"
    except (OSError, ValueError) as error:
        return None, f"{path} is not readable JSON: {error}"
    if not isinstance(data, dict):
        return None, f"{path}: expected an object with version and url"
    version, url = data.get("version"), data.get("url", "")
    if not isinstance(version, str) or not APP_VERSION_PATTERN.fullmatch(version):
        return None, f"{path}: version must be digits and dots like 1.0.0, got {version!r}"
    if url is None:
        url = ""
    if not isinstance(url, str):
        return None, f"{path}: url must be a string, got {url!r}"
    url = url.strip()
    if url:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None, f"{path}: url is not a valid address: {url!r}"
        if (parts.scheme != "https" or parts.hostname not in APP_URL_HOSTS or port is not None
                or parts.username or parts.password or len(url) > 500):
            return None, f"{path}: url must be empty or https on {', '.join(APP_URL_HOSTS)}, got {url!r}"
    block, dropped = {"version": version, "url": url}, []
    stores = data.get("stores")
    if stores is not None and not isinstance(stores, dict):
        dropped.append(f"stores must be an object, got {stores!r}")
    elif stores:
        kept = {}
        for name, value in stores.items():
            if name in APP_STORES and isinstance(value, str) and APP_VERSION_PATTERN.fullmatch(value):
                kept[name] = value
            else:
                dropped.append(f"stores.{name}={value!r}")
        if kept:
            block["stores"] = {name: kept[name] for name in APP_STORES if name in kept}
    return block, (f"{path}: ignored " + ", ".join(dropped)) if dropped else None


def render(updated, prices, app=None):
    feed = {"v": FORMAT, "updated": updated, "source": SOURCE_NAME}
    if app:
        feed["app"] = {"version": app["version"], "url": app["url"]}
        if app.get("stores"):
            feed["app"]["stores"] = dict(app["stores"])
    feed["prices"] = dict(sorted(prices.items()))
    return json.dumps(feed, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"


ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def read_feed(path, now=None):
    """(day, source, prices) from a feed file, with the same checks as dist/price-feed.js validateFeed()."""
    now = now or datetime.now(timezone.utc)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SourceError(f"cannot read feed {path}: {error}") from None
    if not isinstance(data, dict) or data.get("v") != FORMAT or not isinstance(data.get("prices"), dict):
        raise SourceError("feed: wrong version or no prices")
    try:
        stamp = datetime.fromisoformat(str(data.get("updated")).replace("Z", "+00:00"))
    except ValueError:
        raise SourceError(f"feed: bad updated {data.get('updated')!r}") from None
    if stamp.tzinfo is None or stamp > now + timedelta(days=1) or stamp.year < 2020:
        raise SourceError(f"feed: updated out of range {data.get('updated')!r}")
    if not isinstance(data.get("source"), str) or not data["source"]:
        raise SourceError("feed: no source")
    prices = {key: tidy(value) for key, value in data["prices"].items() if ID_PATTERN.match(key) and valid_price(value)}
    if len(prices) != len(data["prices"]):
        raise SourceError(f"feed: {len(data['prices']) - len(prices)} invalid entries")
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%d"), data["source"], prices


def bake(catalog, feed_path, args):
    try:
        day, source, prices = read_feed(feed_path)
    except SourceError as error:
        print(f"error: {error}", file=sys.stderr)
        return 4
    skins_path, extras_path = catalog["SKINS_MODULE"], catalog["EXTRAS_MODULE"]
    rows = catalog["load_catalog"]((skins_path, extras_path))
    stats = catalog["read_module"](skins_path)[1]
    skins = [row for row in rows if row["isSkin"]]
    known = {row["id"] for row in skins}
    changed, redated, kept, jumps, newer, moves = 0, 0, [], [], [], []
    for row in skins:
        price = prices.get(row["id"])
        if price is None:
            kept.append(row)
            continue
        base = row["price"]
        if isinstance(row.get("priceDate"), str) and row["priceDate"][:10] > day:
            newer.append(row)
            continue
        if valid_price(base) and max(price / base, base / price) > args.max_jump and not args.accept_jumps:
            jumps.append((row, base, price))
            continue
        if base != price:
            changed += 1
            if valid_price(base):
                moves.append((max(price / base, base / price), row, base, price))
        elif row.get("priceDate") != day:
            redated += 1
        if base is None:  # first price for this skin: same provenance fields the importer sets
            row.update({"priceType": "tracker-snapshot", "priceSource": catalog["PRIMARY_SOURCE"]})
        row["price"], row["priceDate"] = price, day
    dated = sum(row.get("priceDate") == day for row in skins)
    coverage = dated / len(skins) if skins else 0.0
    unknown = sorted(set(prices) - known)
    print(f"feed: {feed_path} ({source}, {day}), {len(prices)} prices, {len(unknown)} ids not in the catalog")
    print(f"skins: {len(skins)}; price changed: {changed}; same price, new date: {redated}; "
          f"dated {day}: {dated} ({coverage:.1%})")
    print(f"kept (not in feed): {len(kept)}; kept (jump > {args.max_jump:g}x): {len(jumps)}; kept (bundled newer): {len(newer)}")
    for row in kept:
        print(f"  not in feed  {row['id']}  {row['name']}  {row['price']} ({row.get('priceDate')})")
    for row, base, price in jumps:
        print(f"  jump         {row['id']}  {row['name']}  {base} -> {price} G")
    if args.diff:
        print(f"largest moves (top {args.diff}):")
        for ratio, row, base, price in sorted(moves, key=lambda move: (-move[0], move[1]["id"]))[:args.diff]:
            print(f"  {ratio:5.2f}x  {row['id']}  {row['name']}  {base} -> {price} G")
    if coverage < args.min_coverage:
        print(f"error: only {coverage:.1%} of the skins would carry the feed date", file=sys.stderr)
        return 2
    stats["snapshot"] = max(stats.get("snapshot") or "", day)
    if args.dry_run:
        print("dry run: catalog not written")
        return 0
    for path, size in catalog["write_catalog"](rows, stats, skins_path, extras_path):
        print(f"wrote {path.name}: {size:,} bytes")
    return 0


def read_skins(path):
    """The skin list of the standalone price-feed repository: [{id, itemId, name, price}, ...]."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected a non-empty list")
    skins = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] or row.get("itemId") is None:
            raise ValueError("every entry needs id and itemId")
        skins.append({"id": row["id"], "itemId": row["itemId"], "name": str(row.get("name") or row["id"]),
                      "price": row.get("price"), "isSkin": True})
    return skins


def read_previous(path):
    """Prices of the feed published last time, or {} when there is none yet."""
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        prices = data.get("prices") if isinstance(data, dict) else None
        return {key: value for key, value in prices.items() if valid_price(value)} if isinstance(prices, dict) else {}
    except (OSError, ValueError):
        return {}


def export_feed_repo(catalog, folder):
    """Refresh the files the public price-feed repository needs: the skin list and this script."""
    skins = sorted((item for item in catalog["load_catalog"]() if item["isSkin"]), key=lambda item: item["id"])
    rows = [{"id": item["id"], "itemId": item["itemId"], "name": item["name"],
             "price": item["price"] if valid_price(item.get("price")) else None} for item in skins]
    folder = Path(folder)
    (folder / "scripts").mkdir(parents=True, exist_ok=True)
    text = "[\n" + ",\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows) + "\n]\n"
    (folder / "skins.json").write_text(text, encoding="utf-8", newline="\n")
    script = Path(__file__).read_text(encoding="utf-8")
    (folder / "scripts/update-prices.py").write_text(script, encoding="utf-8", newline="\n")
    print(f"wrote {folder / 'skins.json'} ({len(rows)} skins) and {folder / 'scripts/update-prices.py'}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, help="Read a local copy of skins.json instead of fetching it")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="Feed file (default data/prices.json)")
    parser.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    parser.add_argument("--limit", type=int, help="Only map the first N catalog skins (testing)")
    parser.add_argument("--min-coverage", type=float, default=0.9, help="Share of catalog skins that must get a price")
    parser.add_argument("--max-jump", type=float, default=5.0, help="Flag prices that moved more than this factor")
    parser.add_argument("--accept-jumps", action="store_true", help="Keep flagged jumps in the feed")
    parser.add_argument("--max-age-days", type=float, default=4.0, help="Fail when the source build is older")
    parser.add_argument("--diff", type=int, default=0, metavar="N", help="Print the N largest differences vs the catalog")
    parser.add_argument("--skins", type=Path,
                        help="Standalone mode: read the skin list (id, itemId, name, price) from this JSON file "
                             "instead of the app catalog. Used by the public price-feed repository")
    parser.add_argument("--previous", type=Path,
                        help="The feed published last time: its prices are the base for the jump check "
                             "(a missing or unreadable file is ignored)")
    parser.add_argument("--app", type=Path, metavar="FILE",
                        help="Add the newest app version from this JSON file ({\"version\", \"url\"}) as the feed's "
                             "app block; a missing or broken file only warns")
    parser.add_argument("--export-feed-repo", type=Path, metavar="DIR",
                        help="Write the skin list and a copy of this script into DIR (the price-feed repository) and exit")
    parser.add_argument("--bake", action="store_true",
                        help="Write the feed's prices into dist/full-catalog.js (see above) instead of building a feed")
    parser.add_argument("--feed", type=Path, default=OUTPUT, help="Feed file for --bake (default data/prices.json)")
    parser.add_argument("--refresh", action="store_true",
                        help="With --bake: build a fresh feed into --output first, then bake that file")
    args = parser.parse_args()

    if args.skins:
        if args.bake or args.export_feed_repo:
            parser.error("--skins cannot be combined with --bake or --export-feed-repo")
        try:
            skins = read_skins(args.skins)
        except (OSError, ValueError) as error:
            print(f"error: {args.skins}: {error}", file=sys.stderr)
            return 4
        return update({"load_catalog": lambda: skins}, args)
    catalog = runpy.run_path(str(ROOT / "scripts/import-catalog.py"))
    if args.export_feed_repo:
        return export_feed_repo(catalog, args.export_feed_repo)
    if args.bake:
        if args.refresh:
            if args.dry_run or args.limit is not None:
                parser.error("--refresh cannot be combined with --dry-run or --limit")
            code = update(catalog, args)
            if code:
                return code
            return bake(catalog, args.output, args)
        return bake(catalog, args.feed, args)
    return update(catalog, args)


def update(catalog, args):
    skins = [item for item in catalog["load_catalog"]() if item["isSkin"]]
    skins.sort(key=lambda item: item["id"])
    if args.limit is not None:
        skins = skins[:max(args.limit, 0)]

    try:
        data = args.input.read_bytes() if args.input else fetch(SOURCE_URL)
        stamp, rows = parse_source(data)
    except (SourceError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 4

    previous = read_previous(args.previous)
    if previous:
        skins = [{**skin, "price": previous.get(skin["id"], skin.get("price"))} for skin in skins]
        print(f"jump check against the last published feed ({len(previous)} prices)")
    prices, jumps, missing, invalid, stale = build(skins, rows, args.max_jump, args.accept_jumps)
    coverage = len(prices) / len(skins) if skins else 0.0
    updated = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    age = datetime.now(timezone.utc) - stamp
    print(f"source: {SOURCE_URL} built {updated} ({age.days} d ago), {len(rows)} rows")
    print(f"catalog skins: {len(skins)}; priced: {len(prices)} ({coverage:.1%}); stale rows kept: {stale}")
    print(f"no price in source: {len(missing)}; invalid: {len(invalid)}; jumps > {args.max_jump:g}x: {len(jumps)}"
          + (" (kept)" if args.accept_jumps else " (left out)"))
    for skin in missing:
        print(f"  missing  {skin['id']}  {skin['name']}")
    for skin, value in invalid:
        print(f"  invalid  {skin['id']}  {skin['name']}  {value!r}")
    for ratio, skin, base, price in sorted(jumps, key=lambda row: -row[0]):
        print(f"  jump     {skin['id']}  {skin['name']}  {base} -> {price} G ({ratio:.1f}x)")
    if args.diff:
        print(f"largest differences vs the bundled catalog (top {args.diff}):")
        for ratio, skin, base, live in differences(skins, prices, args.diff):
            print(f"  {ratio:5.2f}x  {skin['id']}  {skin['name']}  bundled {base} G, live {live} G")

    if coverage < args.min_coverage:
        print(f"error: coverage {coverage:.1%} below {args.min_coverage:.0%}", file=sys.stderr)
        return 2
    if age > timedelta(days=args.max_age_days):
        print(f"error: source is {age.days} days old (limit {args.max_age_days:g})", file=sys.stderr)
        return 3
    app = None
    if args.app:
        app, warning = read_app(args.app)
        if app is None:
            print(f"warning: {warning}; publishing without the app block", file=sys.stderr)
        else:
            if warning:
                print(f"warning: {warning}", file=sys.stderr)
            stores = ", ".join(f"{name} {value}" for name, value in app.get("stores", {}).items())
            print(f"app: version {app['version']}" + (f", {app['url']}" if app["url"] else ", no store link")
                  + (f", stores: {stores}" if stores else ""))
    text = render(updated, prices, app)
    if args.dry_run:
        print(f"dry run: {len(text.encode('utf-8')):,} bytes not written")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(args.output)
    print(f"wrote {args.output} ({len(text.encode('utf-8')):,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
