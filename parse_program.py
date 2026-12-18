"""
parse_program.py - turns one catalog.bowiestate.edu program page (Acalog
"preview_program.php") into structured JSON.

Acalog page structure this relies on:
  td.block_content
    div.acalog-core            (nested; one per heading)
      h2 / h3 / h4 / h5        section heading
      p / div                  notes, descriptions
      ul > li.acalog-course    a course: "ABCD 123 - Title  3 Credits"
                               link has showCourse('<catoid>', '<coid>')
      ul > li.acalog-adhoc*    free text: placeholders ("___ Elective 3 Credits")
                               or a lone "or" between two courses
A course line can also end in "or", which joins it to the next course.

Output (one dict per program):
  sections: flat list in page order, each with heading, level, path
            (headings above it), credits, notes and items
  items:    {"type": "course", code, title, credits, coid}
            {"type": "choice", "options": [course, ...]}     (A or B or C)
            {"type": "placeholder", text, credits}
  courses:  every course code on the page (requirement sections only)
Rules written as prose ("choose the ECON course not used above") are kept as
notes; they are not turned into logic.
"""
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup, NavigableString

PARSER_VERSION = 1

CODE_RE = re.compile(r"\b([A-Z]{2,5})\s?(\d{3}[A-Z]?)\b")
CREDITS_RE = re.compile(r"(\d+(?:\.\d+)?(?:\s*[-/]\s*\d+(?:\.\d+)?)?)\s*(?:semester\s+hours?|credits?|credit\s+hours?|hrs?)\b",
                        re.I)
SAMPLE_RE = re.compile(r"\b(sample program|suggested (course )?sequence|four[- ]year plan|"
                       r"freshman year|sophomore year|junior year|senior year)\b", re.I)
DEGREE_RE = re.compile(r",\s*(B\.?S\.?|B\.?A\.?|BSN|B\.?F\.?A\.?|BAS|BPS|BM|BA/BS)\s*$", re.I)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _credits(text: str):
    m = CREDITS_RE.search(text or "")
    return m.group(1).replace(" ", "") if m else None


def _course_from_li(li) -> dict:
    a = li.find("a")
    label = _clean(a.get_text(" ")) if a else _clean(li.get_text(" "))
    m = re.match(r"([A-Z]{2,5})\s?(\d{3}[A-Z]?)\s*-\s*(.*)$", label)
    code = f"{m.group(1)} {m.group(2)}" if m else label
    title = m.group(3).strip() if m else ""
    coid = None
    if a is not None:
        mc = re.search(r"showCourse\('\d+',\s*'(\d+)'", a.get("onclick") or "")
        if mc:
            coid = mc.group(1)
    full = _clean(li.get_text(" "))
    rest = full[len(label):] if full.startswith(label) else full
    credits = None
    mcr = re.search(r"(\d+(?:\.\d+)?(?:\s*-\s*\d+)?)\s*Credits?", rest, re.I)
    if mcr:
        credits = mcr.group(1).replace(" ", "")
    return {"type": "course", "code": code, "title": title, "credits": credits, "coid": coid,
            "_or_after": bool(re.search(r"\bor\s*$", full, re.I))}


def _items_from_ul(ul) -> list:
    """Courses / placeholders of one <ul>, with 'or' joined into choices."""
    raw = []
    for li in ul.find_all("li", recursive=False):
        cls = " ".join(li.get("class") or [])
        text = _clean(li.get_text(" "))
        if not text:
            continue
        if "acalog-course" in cls:
            raw.append(_course_from_li(li))
        elif re.fullmatch(r"or", text, re.I):
            raw.append({"type": "or"})
        elif re.fullmatch(r"and", text, re.I):
            continue
        elif re.search(r"\bor$", text, re.I) and len(text) < 40 and raw and raw[-1]["type"] == "course":
            # e.g. "(Recommended) or" between two courses
            raw[-1]["note"] = re.sub(r"\s*\bor$", "", text, flags=re.I).strip("() ")
            raw.append({"type": "or"})
        elif "___" in text or re.search(r"\belective\b", text, re.I) or _credits(text):
            raw.append({"type": "placeholder", "text": text, "credits": _credits(text)})
        else:
            raw.append({"type": "note", "text": text})

    items, pending_or = [], False
    for it in raw:
        if it["type"] == "or":
            pending_or = True
            continue
        if pending_or and items and it["type"] == "course":
            prev = items[-1]
            if prev["type"] == "course":
                items[-1] = {"type": "choice", "options": [prev, it]}
            elif prev["type"] == "choice":
                prev["options"].append(it)
            else:
                items.append(it)
        else:
            items.append(it)
        pending_or = bool(it.get("_or_after"))
    for it in items:
        for c in ([it] if it["type"] == "course" else it.get("options", [])):
            c.pop("_or_after", None)
    return items


def _own_text(core) -> list:
    """Paragraph text directly inside this acalog-core (not in nested cores/lists)."""
    notes = []
    for child in core.children:
        if isinstance(child, NavigableString):
            t = _clean(str(child))
            if t:
                notes.append(t)
            continue
        if child.name in ("h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol"):
            continue
        if "acalog-core" in (child.get("class") or []):
            continue
        t = _clean(child.get_text(" "))
        if t:
            notes.append(t)
    return notes


def parse_program_html(html: str, catalog_year: str = None, catoid=None, poid=None,
                       source_url: str = None) -> dict:
    soup = BeautifulSoup(html, "lxml")
    content = soup.select_one("td.block_content") or soup.body
    title_el = content.select_one("#acalog-content") or soup.find("h1")
    title = _clean(title_el.get_text(" ")) if title_el else ""
    title = re.sub(r"^\[ARCHIVED CATALOG\]\s*", "", title)

    # description = paragraphs before the first acalog-core
    description = []
    first_core = content.select_one("div.acalog-core")
    if first_core is not None:
        for el in first_core.find_all_previous(["p"]):
            t = _clean(el.get_text(" "))
            if t and "Return to" not in t and "ARCHIVED" not in t and "Print (opens" not in t:
                description.insert(0, t)
            if len(description) >= 6:
                break

    sections, stack = [], []
    for core in content.select("div.acalog-core"):
        head = core.find(["h1", "h2", "h3", "h4", "h5", "h6"], recursive=False)
        heading = _clean(head.get_text(" ")) if head else ""
        level = int(head.name[1]) if head else 6
        while stack and stack[-1][0] >= level:
            stack.pop()
        path = [h for _, h in stack]
        if heading:
            stack.append((level, heading))
        items = []
        for ul in core.find_all(["ul", "ol"], recursive=False):
            items.extend(_items_from_ul(ul))
        notes = _own_text(core)
        if not (heading or items or notes):
            continue
        sample = bool(SAMPLE_RE.search(" ".join(path + [heading])))
        sections.append({
            "heading": heading,
            "level": level,
            "path": path,
            "credits": _credits(heading),
            "sample_plan": sample,
            "notes": notes,
            "items": items,
        })

    codes = set()
    for s in sections:
        if s["sample_plan"]:
            continue
        for it in s["items"]:
            for c in ([it] if it["type"] == "course" else it.get("options", [])):
                if CODE_RE.fullmatch(c["code"] or ""):
                    codes.add(c["code"])

    md = DEGREE_RE.search(title)
    total = None
    mt = re.search(r"\b(1[0-4]\d)\s*(?:semester hours|credits|credit hours)\b(?:[^.]{0,40}\b(?:degree|graduat))?",
                   content.get_text(" "), re.I)
    if mt and 100 <= int(mt.group(1)) <= 150:
        total = int(mt.group(1))

    return {
        "title": title,
        "degree": md.group(1).replace(".", "").upper() if md else None,
        "catalog_year": catalog_year,
        "catoid": catoid,
        "poid": poid,
        "source_url": source_url,
        "scraped_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "parser_version": PARSER_VERSION,
        "total_credits": total,
        "description": description,
        "courses": sorted(codes),
        "sections": sections,
    }


if __name__ == "__main__":                       # quick manual check
    import json
    import sys
    data = parse_program_html(open(sys.argv[1], encoding="utf-8").read())
    print(json.dumps(data, indent=2)[:6000])
