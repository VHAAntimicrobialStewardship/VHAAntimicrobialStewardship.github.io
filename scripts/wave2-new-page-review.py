"""Wave 2: review workbook for the legacy station records no test page uses (read-only).

    python scripts/wave2-new-page-review.py            # writes reports/wave2-new-page-review-v2.xlsx

Workbook:
  - "Decide": one row per topic (the same title at several stations is one row), with links that open the
    record on each station's legacy site, the three closest existing pages, a suggestion and an SME decision column;
  - "Left out": records not proposed, with the reason (order prompts, menus, placeholders, records equal to or
    already retired in the original data, and the groups the SMEs decided against).
Closest pages are ranked by wording overlap in which words common to many pages count less (so shared
vocabulary such as "dysuria" or "culture" does not decide the match), plus title similarity.
v1 (reports/wave2-new-page-review.xlsx) is kept as it was sent to the SMEs.
Run scripts/wave2-crosswalk.py first.
"""

import argparse
import importlib.util
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://vhaantimicrobialstewardship.github.io"
STATIONS = {"636-Omaha": ("Omaha", "Omaha"), "636A6-DesMoines": ("Des Moines", "DesMoines"),
            "656-StCloud": ("St. Cloud", "StCloud")}
DECIDE = {"new-page-candidate", "similar-to-page", "title-matches-page"}
LEFT_OUT = {
    "same-as-original": "Same text as the original Minneapolis record (not used by any current page)",
    "obsolete-accepted": "Original record already accepted as obsolete in the 2026-11 legacy cleanup",
    "order-prompt": "VistA order-dialog prompt",
    "navigation": "Menu page (menu structure comes from the test station)",
    "placeholder": "Placeholder, test or under-construction page",
    "dated": "Dated page (old season or year in the name)",
    "duplicate-of-original": "Same text as another original record",
    "changed-unused-original": "Changed copy of an original record no current page uses",
}
# Groups the SMEs decided not to carry over (2026-12).
SME_DROPPED = {
    "Drug information page": "Drug information page (SMEs decided not to carry these over)",
    "COVID-19 treatment (emergency-authorization era)": "COVID-19 emergency-authorization era page (SMEs decided not to carry these over)",
}
COVID = re.compile(r"COVID|\bEUA\b|BAMLANIVIMAB|CASIRIVIMAB|BEBTELOVIMAB|SOTROVIMAB|MOLNUPIRAVIR|PAXLOVID|"
                   r"NIRMATRELVIR|REMDESIVIR|TOCILIZUMAB|BARICITINIB", re.I)
CHOICES = ["New page", "Add to existing page", "Obsolete - leave out", "Not sure"]
# Pages that list many topics; their wording overlaps everything.
AGGREGATE = {"index", "main-menu", "inpt-main", "journal-references", "general-information-inpatient",
             "general-information-outpatient", "help-page"}
# Title words that say nothing about the topic.
TITLE_STOP = {"a", "an", "the", "of", "in", "on", "for", "with", "and", "or", "to", "by", "approach", "about",
              "more", "info", "information", "page", "treatment", "therapy", "management", "setting", "treated",
              "patient", "patients", "adult", "adults", "inpatient", "outpatient", "er", "uc", "ed", "aka", "new",
              "navigation", "select", "here"}
NAV_LINK_LINE = re.compile(r"^\[((?:[^\[\]]|\[[^\]]*\])*)\]\(([^)\s]+)\)$")
TITLE_WEIGHT = 0.3  # share of the ranking score taken by title similarity


def is_nav(text: str) -> bool:
    lines = [l.strip() for l in text.split("\n")]
    lines = [l for l in lines if l and not l.startswith("<!--") and not re.match(r"^#{1,6}\s+", l)]
    links = sum(1 for l in lines if NAV_LINK_LINE.match(l))
    return links >= 2 and links / len(lines) >= 0.5


def load_cw():
    spec = importlib.util.spec_from_file_location("wave2_crosswalk", ROOT / "scripts" / "wave2-crosswalk.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cw = load_cw()


def group_of(name: str, title: str) -> str:
    if re.search(r"\bIDP\b", name):
        return "Drug information page"
    if COVID.search(name) or COVID.search(title):
        return "COVID-19 treatment (emergency-authorization era)"
    if cw.tier(cw.norm_name(name)) == "ORZID":
        return "ER/UC version of a topic"
    if cw.tier(cw.norm_name(name)) == "ORZID3":
        return "Outpatient version of a topic"
    return "Other topic"


def title_words(*titles: str) -> set[str]:
    return {w for t in titles for w in cw.norm_title(t or "").split() if w not in TITLE_STOP}


def first_heading(text: str) -> str:
    m = re.search(r"(?m)^#{1,2}\s+(.+)$", text or "")
    return m.group(1) if m else ""


class Matcher:
    """Ranks candidate pages for an old record: weighted wording overlap plus title similarity."""

    def __init__(self, pages: list[dict]):
        cands = [p for p in pages if p["PageID"] not in AGGREGATE and not is_nav(p.get("Text") or "")]
        self.words = {p["PageID"]: set(cw.flat((p.get("Text") or "") + " " + (p.get("Therapy") or "")).split())
                      for p in cands}
        # Title, page ID and first heading: "sepsis-urosepsis" names the topic its title spells out.
        self.titles = {p["PageID"]: title_words(p.get("Term1"), p["PageID"].replace("-", " "),
                                                first_heading(p.get("Text")))
                       for p in cands}
        self.label = {p["PageID"]: p.get("Term1") or p["PageID"] for p in pages}
        df = Counter(w for ws in self.words.values() for w in ws)
        n = len(self.words)
        self.idf = lambda w: math.log((n + 1) / (df.get(w, 0) + 1)) + 1  # unseen words weigh most

    def rank(self, lines: list[str], title: str, top: int = 3) -> list[tuple[str, float, float, float]]:
        """[(PageID, weighted wording overlap, title similarity, score)] best first."""
        words = set(cw.words(lines))
        total = sum(self.idf(w) for w in words) or 1.0
        tw = title_words(title, lines[0] if lines else "")  # the old page's first line is its heading
        out = []
        for pid, pw in self.words.items():
            cover = sum(self.idf(w) for w in words & pw) / total
            pt = self.titles[pid]
            tsim = len(tw & pt) / len(tw | pt) if tw | pt else 0.0
            out.append((pid, cover, tsim, (1 - TITLE_WEIGHT) * cover + TITLE_WEIGHT * tsim))
        out.sort(key=lambda x: x[3], reverse=True)
        return out[:top]


def suggestion(group: str, best: tuple[str, float, float, float] | None) -> str:
    if best:
        pid, cover, tsim, _ = best
        if cover >= 0.7:
            return f"Mostly covered by {pid} ({cover:.0%} of the old wording, weighted); likely leave out"
        if cover >= 0.4 or tsim >= 0.5:
            return f"Same topic as {pid}? ({cover:.0%} wording, {tsim:.0%} title); compare and add missing local content there"
    if group.startswith(("ER/UC", "Outpatient")):
        return f"Add as the {group.split(' version')[0]} section of the matching page, or leave out"
    return "No close page found: new page or leave out"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="reports/wave2-new-page-review-v2.xlsx")
    args = ap.parse_args()

    pages = cw.test_pages()
    matcher = Matcher(pages)
    topics = defaultdict(lambda: {"stations": {}, "names": set()})
    left_out = []
    for folder, (label, prefix) in STATIONS.items():
        res = json.loads((ROOT / "reports" / f"wave2-crosswalk-{folder}.json").read_text(encoding="utf-8"))
        records = {r["Name"]: r for r in cw.load_records(ROOT / res["legacy_file"])}
        for e in res["station_only"]:
            link = f"{SITE}/stations/{folder}/legacy/{prefix}CDSS.html?dropdown={quote(e['name'])}"
            title = (e["title"] or "").strip() or e["name"]
            group = group_of(e["name"], title)
            if e["category"] not in DECIDE or group in SME_DROPPED:
                reason = SME_DROPPED.get(group) if e["category"] in DECIDE else LEFT_OUT.get(e["category"], e["category"])
                left_out.append([label, title, e["name"], reason, link])
                continue
            key = (group, cw.norm_title(e["title"]) or cw.norm_name(e["name"]).lower())
            t = topics[key]
            t["title"] = t.get("title") or title
            t["stations"][label] = (link, cw.lines_of(records[e["name"]]))
            t["names"].add(e["name"])

    rows = []
    for (group, _), t in topics.items():
        lines = max((v[1] for v in t["stations"].values()), key=len)
        cands = matcher.rank(lines, t["title"])
        cells = []
        for pid, cover, tsim, _ in cands:
            cells += [f"{matcher.label[pid]} ({pid}): {cover:.0%} wording, {tsim:.0%} title",
                      f"{SITE}/stations/618-Minneapolis/MinneapolisCDSS.html#{pid}"]
        cells += [""] * (6 - len(cells))
        rows.append([group, t["title"], ", ".join(l for l in ("Omaha", "Des Moines", "St. Cloud") if l in t["stations"]),
                     *[t["stations"].get(l, ("", None))[0] for l in ("Omaha", "Des Moines", "St. Cloud")],
                     *cells, suggestion(group, cands[0] if cands else None), "", "",
                     " ".join(lines)[:400], "; ".join(sorted(t["names"]))])
    order = {"Other topic": 0, "Outpatient version of a topic": 1, "ER/UC version of a topic": 2}
    rows.sort(key=lambda r: (order[r[0]], -len(r[2].split(", ")), r[1].lower()))

    wb = Workbook()
    info = wb.active
    info.title = "How to review"
    for line in [
        "Wave 2: old station pages that are not on the new site yet (version 2)",
        "",
        "Each row on the 'Decide' sheet is one topic from the old (VistA) CDSS of Omaha, Des Moines and/or St. Cloud",
        "that no page on the new site was built from. Nothing from these pages is on the new site.",
        "",
        "1. Filter the Stations column to your station, or the Group column to one group.",
        "2. 'Open' in the station columns shows the old page on that station's old site.",
        "3. Candidates 1-3 are the closest pages on the new site (standard Minneapolis content), each with",
        "   how much of the old page's wording it contains (rare words count more than common ones) and how",
        "   similar the titles are. 'Open' next to a candidate shows that page.",
        "4. Choose an SME decision: New page / Add to existing page / Obsolete - leave out / Not sure; add notes.",
        "",
        "Not included: drug information pages and COVID-19 emergency-authorization pages (SME decision), and",
        "old records dropped automatically (order prompts, menus, placeholders, unchanged or already-retired",
        "records). They are listed on the 'Left out' sheet for reference only.",
    ]:
        info.append([line])
    info["A1"].font = Font(bold=True, size=13)
    info.column_dimensions["A"].width = 110

    ws = wb.create_sheet("Decide")
    head = ["Group", "Topic", "Stations", "Omaha (old site)", "Des Moines (old site)", "St. Cloud (old site)",
            "Candidate 1", "Link 1", "Candidate 2", "Link 2", "Candidate 3", "Link 3", "Suggestion",
            "SME decision", "Notes", "Old page text (start)", "VistA record names"]
    ws.append(head)
    for r in rows:
        ws.append(r)
    link_cols = {4, 5, 6, 8, 10, 12}
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if cell.column in link_cols and cell.value:
                cell.hyperlink, cell.value = cell.value, "Open"
                cell.font = Font(color="0563C1", underline="single")
    dv = DataValidation(type="list", formula1='"' + ",".join(CHOICES) + '"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"N2:N{len(rows) + 1}")
    for i, w in enumerate([22, 38, 18, 10, 12, 10, 38, 7, 38, 7, 38, 7, 48, 20, 30, 70, 40]):
        ws.column_dimensions[chr(65 + i)].width = w
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    lo = wb.create_sheet("Left out")
    lo.append(["Station", "Title", "VistA record name", "Why it was left out", "Old site link"])
    for r in sorted(left_out, key=lambda r: (r[3], r[0], r[1])):
        lo.append(r)
    for row in lo.iter_rows(min_row=2):
        if row[4].value:
            row[4].hyperlink, row[4].value = row[4].value, "Open"
            row[4].font = Font(color="0563C1", underline="single")
    for i, w in enumerate([12, 45, 50, 60, 10]):
        lo.column_dimensions[chr(65 + i)].width = w
    for cell in lo[1]:
        cell.font = Font(bold=True)
    lo.freeze_panes = "A2"
    lo.auto_filter.ref = lo.dimensions

    out = ROOT / args.out
    wb.save(out)
    print(f"{len(rows)} topics to decide: {dict(Counter(r[0] for r in rows))}; {len(left_out)} records left out")
    print(f"written: {out.relative_to(ROOT).as_posix()}")


if __name__ == "__main__":
    main()
