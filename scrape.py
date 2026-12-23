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

from parse_course import parse_course_html
from parse_gened import GENED_URL, parse_gened_html
from parse_program import PARSER_VERSION, parse_program_html

BASE = "https://catalog.bowiestate.edu/"
ROOT = Path(__file__).parent
DOCS = ROOT / "docs"
CACHE = ROOT / "cache"
YEAR_RE = re.compile(r"^(\d{4})-(\d{4})\s+Undergraduate", re.I)
NOT_PROGRAMS = {"index.json", "courses.json"}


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

    def get(self, url: str, cache_name: str = None, refresh: bool = False) -> str:
        if cache_name and not refresh:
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


def program_course_ids(ydir: Path) -> dict:
    """{coid: code} for every course linked from that year's program pages."""
    out = {}
    for f in ydir.glob("*.json"):
        if f.name in NOT_PROGRAMS:
            continue
        for s in json.loads(f.read_text(encoding="utf-8")).get("sections", []):
            for it in s.get("items", []):
                for c in ([it] if it.get("type") == "course" else it.get("options", [])):
                    if c.get("coid"):
                        out[str(c["coid"])] = c.get("code")
    return out


COMPARED = ("title", "credits", "offered", "prerequisites", "corequisites", "description")
PROGRAM_COMPARED = ("title", "total_credits", "courses", "sections")


def refresh_programs(cat, year: str, catoid: int, count: int, deadline: float, added: list) -> int:
    """Re-download a rotating slice of `count` saved programs of this year and
    keep the ones whose requirements changed (dates are not compared)."""
    files = sorted(f for f in (DOCS / year).glob("*.json") if f.name not in NOT_PROGRAMS)
    if not files or count <= 0:
        return 0
    chunks = max(1, -(-len(files) // count))
    day = int(time.time() // 3600)   # hourly runs: a new slice each hour
    part = files[(day % chunks) * count:(day % chunks + 1) * count]
    print(f"{year}: re-checking {len(part)} of {len(files)} programs (slice {day % chunks + 1}/{chunks})",
          flush=True)
    changed = 0
    for f in part:
        if time.time() > deadline:
            break
        old = json.loads(f.read_text(encoding="utf-8"))
        url = old.get("source_url")
        if not url:
            continue
        try:
            html = cat.get(url, f"program_{catoid}_{old.get('poid')}.html", refresh=True)
            new = parse_program_html(html, year, catoid, old.get("poid"), url)
        except Exception as e:
            print(f"  re-check {old.get('title')} failed: {e}", flush=True)
            continue
        diff = [k for k in PROGRAM_COMPARED if new.get(k) != old.get(k)]
        if diff and new.get("sections"):
            write_json(f, new)
            gone = sorted(set(old.get("courses", [])) - set(new.get("courses", [])))
            came = sorted(set(new.get("courses", [])) - set(old.get("courses", [])))
            detail = "; ".join(x for x in (f"added {', '.join(came)}" if came else "",
                                           f"removed {', '.join(gone)}" if gone else "") if x)
            added.append(f"{year}: updated program {new['title']}" + (f" ({detail})" if detail else ""))
            changed += 1
    return changed


def refresh_courses(cat, year: str, catoid: int, data: dict, count: int,
                    deadline: float, added: list) -> int:
    """Re-download a rotating slice of `count` courses (whole year every few
    days, no stored state) and keep any that changed. Returns changes."""
    codes = sorted(c for c in data["courses"] if data["courses"][c].get("coid"))
    if not codes or count <= 0:
        return 0
    chunks = max(1, -(-len(codes) // count))
    day = int(time.time() // 3600)   # hourly runs: a new slice each hour
    part = codes[(day % chunks) * count:(day % chunks + 1) * count]
    print(f"{year}: re-checking {len(part)} of {len(codes)} courses (slice {day % chunks + 1}/{chunks})",
          flush=True)
    changed = 0
    for code in part:
        if time.time() > deadline:
            break
        old = data["courses"][code]
        url = old.get("url") or f"{BASE}preview_course_nopop.php?catoid={catoid}&coid={old['coid']}"
        try:
            new = parse_course_html(cat.get(url, f"course_{catoid}_{old['coid']}.html", refresh=True),
                                    catoid, old["coid"], url)
        except Exception as e:
            print(f"  re-check {code} failed: {e}", flush=True)
            continue
        diff = [k for k in COMPARED if (new.get(k) or "") != (old.get(k) or "")]
        if new.get("code") == code and diff:
            data["courses"][code] = new
            data.setdefault("changes", []).append({"date": now()[:10], "course": code, "fields": diff})
            data["changes"] = data["changes"][-200:]
            added.append(f"{year}: updated {code} ({', '.join(diff)})")
            changed += 1
    return changed


def collect_courses(cat, year: str, catoid: int, deadline: float, added: list,
                    refresh: int = 0) -> bool:
    """Fetch the course page of every course the programs use. Resumes from
    the courses.json already saved; stops at the deadline. True when done."""
    ydir = DOCS / year
    cf = ydir / "courses.json"
    data = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {"courses": {}}
    data.setdefault("fetched_coids", sorted({str(c.get("coid")) for c in data["courses"].values()}))
    have = set(data["fetched_coids"])
    wanted = program_course_ids(ydir)
    todo = [coid for coid in sorted(wanted) if coid not in have]
    print(f"{year}: {len(wanted)} courses used by programs, {len(todo)} to fetch", flush=True)
    new = 0
    for i, coid in enumerate(todo, 1):
        if time.time() > deadline:
            print(f"  time budget reached; {len(todo) - i + 1} courses left for the next run", flush=True)
            break
        url = f"{BASE}preview_course_nopop.php?catoid={catoid}&coid={coid}"
        try:
            c = parse_course_html(cat.get(url, f"course_{catoid}_{coid}.html"), catoid, int(coid), url)
            if c["code"]:
                data["courses"][c["code"]] = c
                new += 1
            data["fetched_coids"].append(coid)
        except Exception as e:
            print(f"  course {coid} failed: {e}", flush=True)
        if i % 50 == 0:
            print(f"  [{i}/{len(todo)}] courses", flush=True)
            _save_courses(cf, data, year, catoid, wanted)
    if new:
        added.append(f"{year}: {new} course(s)")
    if refresh and time.time() < deadline:
        refresh_courses(cat, year, catoid, data, refresh, deadline, added)
    complete = _save_courses(cf, data, year, catoid, wanted)
    return complete


def _save_courses(cf, data, year, catoid, wanted) -> bool:
    data["fetched_coids"] = sorted(set(data.get("fetched_coids", [])))
    have = set(data["fetched_coids"])
    data.update(catalog_year=year, catoid=catoid, updated=now(),
                complete=all(c in have for c in wanted))
    data["courses"] = dict(sorted(data["courses"].items()))
    write_json(cf, data)
    return data["complete"]


def _gened_status(msg: str):
    Path("gened_status.txt").write_text(f"{now()[:16].replace('T', ' ')} UTC - {msg}\n", encoding="utf-8")


def update_gened(cat, added: list) -> bool:
    """BSU's General Education Course List -> docs/gen_ed_courses.json.
    Written only when the list changed; a page that reads as nearly empty
    never replaces a good list."""
    try:
        cat.page.goto(GENED_URL, wait_until="domcontentloaded", timeout=45000)
        cat.page.wait_for_selector("h2", timeout=30000)
        cats = parse_gened_html(cat.page.content())
    except Exception as e:
        print(f"gen-ed list: could not read the page ({e})", flush=True)
        _gened_status(f"could not read the BSU page ({type(e).__name__}); kept the saved list")
        return False
    total = sum(len(c["courses"]) for c in cats.values())
    if len(cats) < 6 or total < 30:
        print(f"gen-ed list: page read as {len(cats)} categories / {total} courses; kept the saved list",
              flush=True)
        _gened_status(f"BSU page read as {len(cats)} categories / {total} courses; kept the saved list")
        return False
    out = DOCS / "gen_ed_courses.json"
    old = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    if old.get("categories") == cats:
        print(f"gen-ed list: unchanged ({total} courses)", flush=True)
        _gened_status(f"checked, unchanged ({total} courses in {len(cats)} categories)")
        return False
    before = {c for v in old.get("categories", {}).values() for c in v["courses"]}
    after = {c for v in cats.values() for c in v["courses"]}
    came, gone = sorted(after - before), sorted(before - after)
    history = old.get("changes", [])
    if old:
        history.append({"date": now()[:10], "added": came, "removed": gone})
    write_json(out, {"source": GENED_URL, "updated": now(), "categories": cats,
                     "changes": history[-100:]})
    detail = "; ".join(x for x in (f"added {', '.join(came)}" if came else "",
                                   f"removed {', '.join(gone)}" if gone else "") if x)
    added.append(f"gen-ed list: {'updated' if old else 'saved'} ({total} courses)"
                 + (f" - {detail}" if detail and old else ""))
    print(added[-1], flush=True)
    _gened_status(added[-1].replace("gen-ed list: ", ""))
    return True


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def build_indexes():
    """docs/catalogs.json, docs/<year>/index.json and a plain docs/index.html."""
    years = []
    for ydir in sorted(p for p in DOCS.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{4}", p.name)):
        progs = []
        for f in sorted(ydir.glob("*.json")):
            if f.name in NOT_PROGRAMS:
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
            progs.append({"title": d["title"], "degree": d.get("degree"), "poid": d.get("poid"),
                          "file": f"{ydir.name}/{f.name}", "courses": len(d.get("courses", [])),
                          "source_url": d.get("source_url")})
        catoid = json.loads((ydir / "index.json").read_text())["catoid"] if (ydir / "index.json").exists() else None
        write_json(ydir / "index.json", {"catalog_year": ydir.name, "catoid": catoid,
                                         "updated": now(), "programs": progs})
        entry = {"catalog_year": ydir.name, "catoid": catoid, "programs": len(progs),
                 "index": f"{ydir.name}/index.json"}
        cf = ydir / "courses.json"
        if cf.exists():
            cd = json.loads(cf.read_text(encoding="utf-8"))
            entry.update(courses=len(cd["courses"]), courses_file=f"{ydir.name}/courses.json",
                         courses_complete=cd.get("complete", False))
        years.append(entry)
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
    ap.add_argument("--courses", action="store_true",
                    help="also collect the course page (prerequisites) of every course "
                         "the programs use, into <year>/courses.json")
    ap.add_argument("--gened", action="store_true",
                    help="also update docs/gen_ed_courses.json from BSU's General Education Course List")
    ap.add_argument("--refresh-programs", type=int, default=0, metavar="N",
                    help="re-check N saved programs of the newest catalog year for changes "
                         "(rotating; whole year every few days)")
    ap.add_argument("--refresh-courses", type=int, default=0, metavar="N",
                    help="re-check N already-saved courses of the newest catalog year "
                         "for changes (rotating; whole year every few days)")
    ap.add_argument("--max-minutes", type=float, default=0,
                    help="stop collecting after this many minutes (resume next run)")
    ap.add_argument("--new-only", action="store_true",
                    help="daily check: only catalog years not saved yet, plus new programs "
                         "in the newest catalog year")
    args = ap.parse_args()

    if args.reparse:
        n = 0
        for f in DOCS.glob("*/*.json"):
            if f.name in NOT_PROGRAMS:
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
    deadline = time.time() + (args.max_minutes * 60 if args.max_minutes else 10 ** 9)
    try:
        if args.gened:
            update_gened(cat, added)
        catalogs = list_catalogs(cat)
        all_catalogs = list(catalogs)
        if args.years:
            catalogs = [c for c in catalogs if c[0] in args.years]
        if args.new_only:
            saved = {p.name for p in DOCS.glob("*") if (p / "index.json").exists()
                     and any(f.name not in NOT_PROGRAMS for f in p.glob("*.json"))}
            new_years = [c for c in catalogs if c[0] not in saved]
            newest = catalogs[-1:] if catalogs else []
            unfinished = []
            if args.courses:
                for c in catalogs:
                    cf = DOCS / c[0] / "courses.json"
                    if not cf.exists() or not json.loads(cf.read_text(encoding="utf-8")).get("complete"):
                        unfinished.append(c)
            catalogs = sorted(set(new_years + newest + unfinished))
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
                if time.time() > deadline:
                    print("  time budget reached; resuming next run", flush=True)
                    break
                try:
                    html = cat.get(url, f"program_{catoid}_{poid}.html")
                    data = parse_program_html(html, year, catoid, poid, url)
                    write_json(out, data)
                    added.append(f"{year}: {title}")
                    print(f"  [{i}/{len(programs)}] {title}  ({len(data['courses'])} courses)", flush=True)
                except Exception as e:
                    failures.append(f"{year} {title}: {e}")
                    print(f"  [{i}/{len(programs)}] FAILED {title}: {e}", flush=True)
            newest_year = (year, catoid) == all_catalogs[-1]
            if newest_year and args.refresh_programs and time.time() < deadline:
                refresh_programs(cat, year, catoid, args.refresh_programs, deadline, added)
            if args.courses and time.time() < deadline:
                collect_courses(cat, year, catoid, deadline, added,
                                refresh=args.refresh_courses if newest_year else 0)
    except KeyboardInterrupt:
        print("\nstopped; run again to resume", flush=True)
    finally:
        cat.close()
        build_indexes()
        (ROOT / "added.txt").write_text("\n".join(added), encoding="utf-8")
        print(f"\nadded: {len(added)} line(s)", flush=True)
    if failures:
        print("\nfailed (run again to retry):\n  " + "\n  ".join(failures))
        sys.exit(1)


if __name__ == "__main__":
    main()
