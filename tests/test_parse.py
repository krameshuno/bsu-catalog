"""python -m pytest tests  (offline: uses saved catalog pages)"""
from pathlib import Path
from parse_program import parse_program_html

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return parse_program_html((FIX / name).read_text(encoding="utf-8"), "2024-2025", 28, 3197)


def section(d, heading):
    return next(s for s in d["sections"] if s["heading"].startswith(heading) and not s["sample_plan"])


def test_title_and_degree():
    d = load("bins_2024_2025.html")
    assert d["title"] == "Business Administration - Business Information Systems Concentration, BS"
    assert d["degree"] == "BS"


def test_or_choices_and_recommended_note():
    d = load("bins_2024_2025.html")
    fe = section(d, "Free General Education Electives")
    choices = [[o["code"] for o in it["options"]] for it in fe["items"] if it["type"] == "choice"]
    assert ["ECON 211", "ECON 212"] in choices
    assert ["DANL 280", "FINA 222"] in choices
    danl = fe["items"][1]["options"][0]
    assert danl["note"] == "Recommended"


def test_credits_and_core():
    d = load("bins_2024_2025.html")
    core = section(d, "Core School Requirements")
    assert core["credits"] == "48"
    codes = [it["code"] for it in core["items"] if it["type"] == "course"]
    assert "MGMT 356" in codes and "MKTG 231" in codes
    bins = section(d, "Core Requirements")
    assert "BUIS 463" not in [it.get("code") for it in bins["items"]]   # dropped in 2024-25


def test_sample_plan_excluded_from_courses():
    d = load("bins_2024_2025.html")
    assert any(s["sample_plan"] for s in d["sections"])
    assert "BUIS 305" in d["courses"]


def test_other_program():
    d = load("datasci_2022_2023.html")
    assert d["title"] == "Data Science, BS"
    assert "COSC 474" in d["courses"]


def course(n):
    from parse_course import parse_course_html
    return parse_course_html((FIX / f"course_{n}.html").read_text(encoding="utf-8"))


def test_course_prerequisites():
    c = course(3)
    assert c["code"] == "BUAD 350" and c["credits"] == "3"
    assert c["prereq_groups"] == [{"courses": ["PHIL 103", "PHIL 305"], "alt": False},
                                  {"courses": ["MGMT 241"], "alt": False}]
    assert c["offered"] == "Fall, Spring"
    assert not c["description"].startswith("When Offered")


def test_course_alternative_and_none():
    assert course(4)["prereq_groups"] == [{"courses": ["BUIS 260"], "alt": True}]
    assert course(1)["prereq_groups"] == [] and course(1)["offered"]


def test_gened_list():
    from parse_gened import parse_gened_html
    g = parse_gened_html((FIX / "gened.html").read_text(encoding="utf-8"))
    assert "Get to know us" not in g
    assert g["Arts & Humanities"]["courses"] == ["COMM 101", "FREN 101", "FREN 102", "THEA 110"]
    assert g["Mathematics"]["credit_hours"] == "3-4"
    assert g["Mathematics"]["courses"] == ["MATH 118", "MATH 150"]
    assert g["Free General Education Electives"]["courses"] == []
