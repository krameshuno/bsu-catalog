"""
parse_course.py - one catalog.bowiestate.edu course page
(preview_course_nopop.php) -> dict.

Page layout (Acalog):
  td.block_content
    h1#course_preview_title   "BUIS 475 - Information Systems Project Management"
    <strong>3</strong> <strong>Credits</strong> <strong>(Spring)</strong>
    <em>Prerequisite(s):</em> <em>BUIS 361.</em>
    description text ...

prereq_groups: every group must be met; inside a group any one course is
enough; "alt" marks a non-course alternative (placement, consent of
instructor ...), so the requirement can be met without those courses.
"""
import re

from bs4 import BeautifulSoup

CODE_RE = re.compile(r"\b([A-Z]{2,5})\s?(\d{3}[A-Z]?)\b")
ALT_RE = re.compile(r"placement|consent|permission|standing|approval|equivalent|"
                    r"transfer credit|instructor|department|chair|advisor", re.I)


def _clean(t):
    return re.sub(r"\s+", " ", (t or "").replace("\xa0", " ")).strip()


def parse_groups(text: str) -> list:
    groups = []
    for part in re.split(r",|;|\band\b", text or ""):
        codes = [f"{m.group(1)} {m.group(2)}" for m in CODE_RE.finditer(part)]
        alt = bool(ALT_RE.search(part))
        if codes:
            groups.append({"courses": codes, "alt": alt})
        elif alt and groups:
            groups[-1]["alt"] = True
    return groups


def _req(text: str, label: str):
    m = re.search(label + r"\s*:\s*(.+?)(?=\s*(?:Co-?requisites?(?:\(s\))?\s*:|Pre-?requisites?(?:\(s\))?\s*:)"
                          r"|\.\s+(?:[A-Z][a-z]|This|The|An?\s)|$)", text, re.I)
    return m.group(1).strip(" .") if m else ""


def parse_course_html(html: str, catoid=None, coid=None, url=None) -> dict:
    soup = BeautifulSoup(html, "lxml")
    h1 = soup.select_one("#course_preview_title") or soup.find("h1")
    heading = _clean(h1.get_text(" ")) if h1 else ""
    m = re.match(r"([A-Z]{2,5})\s?(\d{3}[A-Z]?)\s*-\s*(.*)$", heading)
    code = f"{m.group(1)} {m.group(2)}" if m else heading
    title = m.group(3).strip() if m else ""

    # text after the title, up to the Print/Help toolbar
    parts = []
    node = h1.next_sibling if h1 else None
    while node is not None:
        name = getattr(node, "name", None)
        if name == "div" and "Print (opens" in node.get_text(" "):
            break
        if name in ("script", "style"):
            node = node.next_sibling
            continue
        t = _clean(node.get_text(" ") if name else str(node))
        if t:
            parts.append(t)
        node = node.next_sibling
    body = _clean(" ".join(parts))

    credits = None
    mc = re.match(r"(\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?)\s*Credits?", body, re.I)
    if mc:
        credits = mc.group(1).replace(" ", "")
    offered = None
    mw = re.search(r"When Offered\s*\(([^)]{3,60})\)", body, re.I)
    mo = mw or re.match(r"(?:[\d.\s-]+Credits?\s*)?\(([^)]{3,60})\)", body, re.I)
    if mo and re.search(r"fall|spring|summer|winter|annual|odd|even|demand|minisemester", mo.group(1), re.I):
        offered = mo.group(1)

    prereq = _req(body, r"Pre-?requisites?(?:\(s\))?")
    coreq = _req(body, r"Co-?requisites?(?:\(s\))?")

    desc = body
    desc = re.sub(r"^[\d.\s-]+Credits?\s*", "", desc, flags=re.I)
    if offered:
        desc = re.sub(r"(When Offered\s*)?\(" + re.escape(offered) + r"\)", "", desc, count=1, flags=re.I)
    for label, val in (("Pre-?requisites?(?:\\(s\\))?", prereq), ("Co-?requisites?(?:\\(s\\))?", coreq)):
        if val:
            desc = re.sub(label + r"\s*:\s*" + re.escape(val) + r"\.?", "", desc, count=1, flags=re.I)
    desc = _clean(desc)

    return {
        "code": code,
        "title": title,
        "credits": credits,
        "offered": offered,
        "prerequisites": prereq,
        "prereq_groups": parse_groups(prereq),
        "corequisites": coreq,
        "coreq_groups": parse_groups(coreq),
        "description": desc[:2000],
        "catoid": catoid,
        "coid": coid,
        "url": url,
    }
