# BSU catalog data

Every undergraduate program from every catalog year on
[catalog.bowiestate.edu](https://catalog.bowiestate.edu/), saved as JSON and
published with GitHub Pages. Unofficial: the catalog itself is the authority.

## Files (under `docs/`, served by GitHub Pages)

| Path | Contents |
|---|---|
| `catalogs.json` | every catalog year with its catalog id and program count |
| `<year>/index.json` | programs in that year: title, degree, file, source URL |
| `<year>/<program>.json` | one program's requirements |

Each program file has `sections` in page order. A section has its `heading`,
`level`, `path` (headings above it), `credits`, `notes` and `items`:

- `{"type": "course", "code": "BUIS 305", "title": "...", "credits": "3", "coid": "..."}`
- `{"type": "choice", "options": [course, course]}` — "A or B"
- `{"type": "placeholder", "text": "___ Arts and Humanities Elective", "credits": "3"}`
- `{"type": "note", "text": "..."}`

Sections from the sample four-year plan have `"sample_plan": true`.
`courses` lists every course code in the requirement sections. Rules written
as prose ("choose the ECON course not used above") stay in `notes`.

## Running the scraper

```bash
pip install -r requirements.txt
python -m playwright install chromium     # only if Google Chrome is not installed
python scrape.py                          # all undergraduate catalogs (~1 hour the first time)
python scrape.py --years 2026-2027        # one year
python scrape.py --limit 3 --headed       # quick test, browser visible
python scrape.py --reparse                # rebuild JSON from cache/ after a parser change
python -m pytest tests                    # parser tests (offline)
```

The catalog site's bot filter blocks plain scripts, so pages load through a
real browser, about 2 seconds apart. Saved programs are skipped, so an
interrupted run resumes where it stopped, and new catalog years only add new
files. Raw pages are cached in `cache/` (not committed).

Then commit and push `docs/`.

## Daily update

`.github/workflows/update-catalog.yml` runs every day. It runs
`python scrape.py --new-only`, which reads the catalog's year list and downloads
only catalog years that are not saved yet, plus programs newly added to the
newest catalog year. If anything was added it commits `docs/` (listing the new
programs in the commit and the run summary); most days nothing changes. Use
*Actions → Check for new catalog → Run workflow* to run it by hand (tick *full*
to re-check every year). If the catalog's bot filter blocks GitHub's runner,
run `python scrape.py --new-only` locally and push.

## GitHub Pages

Settings → Pages → Source: *Deploy from a branch* → branch `main`, folder `/docs`.
