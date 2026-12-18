"""
scrape.py - collects every undergraduate program from every catalog year on
catalog.bowiestate.edu and writes JSON files under docs/ (GitHub Pages).

    python scrape.py                     # all undergraduate catalogs
    python scrape.py --years 2024-2025   # one catalog year
    python scrape.py --limit 5           # first 5 programs per year (testing)
    python scrape.py --reparse           # rebuild JSON from cached pages, no web
    python scrape.py --headed            # show the browser window

Why a browser: the catalog site sits behind a bot filter that answers plain
scripts with an empty HTTP 202 JavaScript challenge. Chrome solves it, so the
pages are loaded through Playwright, slowly (default 2 s between pages).

Already-saved programs are skipped, so an interrupted run simply resumes.
Raw pages are cached in cache/ (not published) so the parser can be improved
and re-run with --reparse without touching the site again.
"""
import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from parse_program import PARSER_VERSION, parse_program_html

BASE = "https://catalog.bowiestate.edu/"
ROOT = Path(__file__).parent
DOCS = ROOT / "docs"
CACHE = ROOT / "cache"
YEAR_RE = re.compile(r"^(\d{4})-(\d{4})\s+Undergraduate", re.I)


def slugify(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:100]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Catalog:
    def __init__(self, headed=False, delay=2.0):
        from playwright.sync_api import sync_playwright
        self.delay = delay
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(channel="chrome", headless=not headed)
        except Exception:
            self.browser = self.pw.chromium.launch(headless=not headed)
        self.page = self.browser.new_page()
        self._last = 0.0

    def close(self):
        self.browser.close()
        self.pw.stop()

    def get(self, url: str, cache_name: str = None) -> str:
        if cache_name:
            cached = CACHE / cache_name
            if cached.exists() and cached.stat().st_size > 2000:
                return cached.read_text(encoding="utf-8")
        wait = self.delay + random.uniform(0, 0.8) - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            self._last = time.time()
            try:
                self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
                for _ in range(40):              # bot check reloads the page itself
                    if self.page.locator("td.block_content, select[name='catalog']").count():
                        break
                    self.page.wait_for_timeout(500)
                html = self.page.content()
                if len(html) > 2000 and "block_content" in html:
                    if cache_name:
                        CACHE.mkdir(exist_ok=True)
                        (CACHE / cache_name).write_text(html, encoding="utf-8")
                    return html
            except Exception as e:
                print(f"    retry {attempt + 1}: {e}", flush=True)
            time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"could not load {url}")


def list_catalogs(cat: Catalog) -> list:
    """[(year, catoid)] for every undergraduate catalog in the site's dropdown."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(cat.get(BASE, "home.html"), "lxml")
    seen, out = set(), []
    for opt in soup.select("select[name='catalog'] option"):
        m = YEAR_RE.match(opt.get_text(" ", strip=True))
        if m and opt.get("value") and opt["value"] not in seen:
            seen.add(opt["value"])
            out.append((f"{m.group(1)}-{m.group(2)}", int(opt["value"])))
    return sorted(out)


def list_programs(cat: Catalog, catoid: int) -> list:
    """[(title, poid, url)] from that catalog's Programs of Study page."""
    from bs4 import BeautifulSoup
    from urllib.parse import parse_qs, urljoin, urlparse
    home = BeautifulSoup(cat.get(f"{BASE}index.php?catoid={catoid}", f"index_{catoid}.html"), "lxml")
    nav = next((a["href"] for a in home.select("a[href*='content.php']")
                if a.get_text(strip=True).lower() == "programs of study"), None)
    if not nav:
        raise RuntimeError(f"'Programs of Study' not found for catoid {catoid}")
    soup = BeautifulSoup(cat.get(urljoin(BASE, nav), f"programs_{catoid}.html"), "lxml")
    out, seen = [], set()
    for a in soup.select("td.block_content a[href*='preview_program.php']"):
        url = urljoin(BASE, a["href"])
        poid = parse_qs(urlparse(url).query).get("poid", [None])[0]
        title = a.get_text(" ", strip=True)
        if poid and title and poid not in seen:
            seen.add(poid)
            out.append((title, int(poid), url))
    return out


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def build_indexes():
    """docs/catalogs.json, docs/<year>/index.json and a plain docs/index.html."""
    years = []
    for ydir in sorted(p for p in DOCS.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{4}", p.name)):
        progs = []
        for f in sorted(ydir.glob("*.json")):
            if f.name == "index.json":
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
            progs.append({"title": d["title"], "degree": d.get("degree"), "poid": d.get("poid"),
                          "file": f"{ydir.name}/{f.name}", "courses": len(d.get("courses", [])),
                          "source_url": d.get("source_url")})
        catoid = json.loads((ydir / "index.json").read_text())["catoid"] if (ydir / "index.json").exists() else None
        write_json(ydir / "index.json", {"catalog_year": ydir.name, "catoid": catoid,
                                         "updated": now(), "programs": progs})
        years.append({"catalog_year": ydir.name, "catoid": catoid, "programs": len(progs),
                      "index": f"{ydir.name}/index.json"})
    write_json(DOCS / "catalogs.json", {"source": BASE, "updated": now(),
                                        "parser_version": PARSER_VERSION, "catalogs": years})
    rows = "\n".join(f'<li><a href="{y["index"]}">{y["catalog_year"]}</a> &middot; {y["programs"]} programs</li>'
                     for y in reversed(years))
    (DOCS / "index.html").write_text(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>BSU undergraduate catalog data (JSON)</title></head><body style="font-family:sans-serif;max-width:720px;margin:40px auto">
<h1>Bowie State University undergraduate catalog data</h1>
<p>Program requirements from <a href="{BASE}">catalog.bowiestate.edu</a>, one JSON file per program and catalog year.
Unofficial: the catalog itself is the authority.</p>
<p>Start at <a href="catalogs.json">catalogs.json</a>.</p><ul>{rows}</ul></body></html>""", encoding="utf-8")
    (DOCS / ".nojekyll").write_text("")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="*", help="catalog years, e.g. 2024-2025")
    ap.add_argument("--limit", type=int, default=0, help="programs per year (testing)")
    ap.add_argument("--force", action="store_true", help="re-parse programs already saved")
    ap.add_argument("--reparse", action="store_true", help="only rebuild JSON from cache/")
    ap.add_argument("--headed", action="store_true", help="show the browser")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between page loads")
    ap.add_argument("--new-only", action="store_true",
                    help="daily check: only catalog years not saved yet, plus new programs "
                         "in the newest catalog year")
    args = ap.parse_args()

    if args.reparse:
        n = 0
        for f in DOCS.glob("*/*.json"):
            if f.name == "index.json":
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
            cached = CACHE / f"program_{d['catoid']}_{d['poid']}.html"
            if cached.exists():
                new = parse_program_html(cached.read_text(encoding="utf-8"), d["catalog_year"],
                                         d["catoid"], d["poid"], d["source_url"])
                write_json(f, new)
                n += 1
        build_indexes()
        print(f"re-parsed {n} programs from cache")
        return

    cat = Catalog(headed=args.headed, delay=args.delay)
    failures, added = [], []
    try:
        catalogs = list_catalogs(cat)
        if args.years:
            catalogs = [c for c in catalogs if c[0] in args.years]
        if args.new_only:
            saved = {p.name for p in DOCS.glob("*") if (p / "index.json").exists()
                     and any(f.name != "index.json" for f in p.glob("*.json"))}
            new_years = [c for c in catalogs if c[0] not in saved]
            newest = catalogs[-1:] if catalogs else []
            catalogs = sorted(set(new_years + newest))
            print("new catalog years:", ", ".join(y for y, _ in new_years) or "none", flush=True)
        print("catalogs:", ", ".join(f"{y} ({c})" for y, c in catalogs), flush=True)
        for year, catoid in catalogs:
            programs = list_programs(cat, catoid)
            if args.limit:
                programs = programs[:args.limit]
            ydir = DOCS / year
            write_json(ydir / "index.json", {"catalog_year": year, "catoid": catoid, "programs": []})
            used = {}
            print(f"\n{year}: {len(programs)} programs", flush=True)
            for i, (title, poid, url) in enumerate(programs, 1):
                slug = slugify(title)
                if used.get(slug, poid) != poid:     # same title twice in one year
                    slug = f"{slug}-{poid}"
                used[slug] = poid
                out = ydir / f"{slug}.json"
                if out.exists() and not args.force:
                    continue
                try:
                    html = cat.get(url, f"program_{catoid}_{poid}.html")
                    data = parse_program_html(html, year, catoid, poid, url)
                    write_json(out, data)
                    added.append(f"{year}: {title}")
                    print(f"  [{i}/{len(programs)}] {title}  ({len(data['courses'])} courses)", flush=True)
                except Exception as e:
                    failures.append(f"{year} {title}: {e}")
                    print(f"  [{i}/{len(programs)}] FAILED {title}: {e}", flush=True)
    except KeyboardInterrupt:
        print("\nstopped; run again to resume", flush=True)
    finally:
        cat.close()
        build_indexes()
        (ROOT / "added.txt").write_text("\n".join(added), encoding="utf-8")
        print(f"\nadded {len(added)} program file(s)", flush=True)
    if failures:
        print("\nfailed (run again to retry):\n  " + "\n  ".join(failures))
        sys.exit(1)


if __name__ == "__main__":
    main()
