"""
parse_gened.py - BSU "General Education Course List" page -> dict.

Page layout: one <h2> per category ("English Composition", "Arts &
Humanities", ...), then text such as "6 credit hours required" and course
lines "ENGL 101 - Expository Writing (3 credits)" until the next <h2>.
"""
import re

from bs4 import BeautifulSoup

GENED_URL = ("https://www.bowiestate.edu/about/administration-and-governance/"
             "division-of-academic-affairs/academic-advisement-center/"
             "general-education-course-list.php")
CODE_RE = re.compile(r"\b([A-Z]{2,5})\s?(\d{3})((?:\s*/\s*\d{3})*)\b")


def parse_gened_html(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    categories = {}
    for h in soup.find_all("h2"):
        name = re.sub(r"\s+", " ", h.get_text(" ")).strip()
        parts, n = [], h.find_next_sibling()
        while n is not None and n.name != "h2":
            parts.append(n.get_text(" "))
            n = n.find_next_sibling()
        text = re.sub(r"\s+", " ", " ".join(parts)).strip()
        hours = re.search(r"([\d\s-]+)\s*credit hours? required", text, re.I)
        codes = []
        for m in CODE_RE.finditer(text):
            codes.append(f"{m.group(1)} {m.group(2)}")
            for extra in re.findall(r"\d{3}", m.group(3) or ""):   # "FREN 101/102"
                codes.append(f"{m.group(1)} {extra}")
        if not hours and not codes:
            continue                                  # page footer etc.
        categories[name] = {
            "credit_hours": hours.group(1).replace(" ", "") if hours else None,
            "courses": list(dict.fromkeys(codes)),
        }
    return categories
