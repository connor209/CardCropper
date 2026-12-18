"""
Stream labels (labels.py): a label per graded card, laid out as the labels
made by hand, written as a PDF with nothing installed.

What it pins, each a way a stream could go out with the wrong label:

* the condition is the LISTING grade (vintage NM reads LP), never a HOLD;
* cards not graded are left out unless asked for, and then carry
  CardUploader's own condition;
* labels come in SKU order (KA2 before KA10), one per card;
* a correction kept in labels-<job>.json survives making the labels again;
* long text shrinks, then is cut with an ellipsis — never off the label;
* the PDF is one page per label, at 51 x 25 mm, and readable.
"""

import os
import re
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import grading, labels  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def job():
    return {"jobId": "j1", "jobName": "KA", "settings": {"tcg": "pokemon japanese"},
            "results": {"cards": [
                {"sku": "KA10", "cardName": "Acerola's Premonition", "setName": "VMAX Climax",
                 "setCode": "s8b", "cardnumber": "269/184", "rarity": "SR", "variant": "Holofoil",
                 "condition": "NM", "year": 2022, "language": "Korean"},
                {"sku": "KA2", "cardName": "Mew", "setName": "25th Anniversary Collection",
                 "setCode": "s8aF", "cardnumber": "002/028", "variant": "Holo",
                 "condition": "NM", "year": 2021},
                {"sku": "KA3", "cardName": "Charizard", "setName": "Base Set",
                 "cardnumber": "4/102", "variant": "Normal", "condition": "NM", "year": 1999},
                {"sku": "KA4", "cardName": "Pikachu", "setName": "Jungle", "cardnumber": "60/64",
                 "variant": "Normal", "condition": "LP", "year": 1999},
                {"sku": "KA5", "title": "Gardevoir 124/122 Primordial Martial Arts B",
                 "setName": "Primordial Martial Arts B (CS3bC)", "setCode": "CS3bC",
                 "cardnumber": "124/122", "rarity": "CHR", "condition": "NM", "year": 2023},
            ]}}


def grade(path, sku, g):
    """A grade as Grade by eye writes it (eye_grade.save_grade needs a display)."""
    grading.record(path, sku, grading.Assessment(grade=g), g, [], pass_no=1, source="eye")


def main():
    tmp = tempfile.mkdtemp(prefix="cc-labels-")
    try:
        path = os.path.join(tmp, "job-KA.json")
        import json
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(job(), fh)
        grades = os.path.join(tmp, "grades-KA.csv")
        grade(grades, "KA10", "NM")
        grade(grades, "KA2", "LP")
        grade(grades, "KA3", "NM")           # vintage: lists as LP
        grade(grades, "KA5", "HOLD")
        audits = os.path.join(tmp, "audits.csv")             # none: no cap

        items = labels.job_labels(path, audits_path=audits)
        check([lab["sku"] for lab, _ in items] == ["KA2", "KA3", "KA4", "KA5", "KA10"],
              f"SKU order: {[lab['sku'] for lab, _ in items]}")
        by = {lab["sku"]: (lab, st) for lab, st in items}
        check(by["KA2"][0]["condition"] == "LP" and by["KA2"][1] == "graded", by["KA2"])
        check(by["KA3"][0]["condition"] == "LP", f"vintage NM lists LP: {by['KA3']}")
        check(by["KA10"][0]["condition"] == "NM", by["KA10"])
        check(by["KA5"][1] == "HOLD", f"HOLD: {by['KA5']}")
        check(by["KA4"][1] == "not graded" and by["KA4"][0]["condition"] == "LP",
              f"ungraded keeps CardUploader's: {by['KA4']}")

        mew = by["KA2"][0]
        check(labels.lines(mew) == ("Mew", "25th Anniversary Collection (s8aF)",
                                    "002/028 · Holo", "Japanese · 2021"),
              f"Mew lines: {labels.lines(mew)}")
        check(labels.lines(by["KA10"][0])[3] == "Korean · 2022", "card's own language")
        check(labels.lines(by["KA10"][0])[2] == "269/184 · SR", "rarity before variant")
        check(labels.lines(by["KA3"][0])[2] == "4/102", "a Normal print says nothing")
        check(by["KA5"][0]["set"] == "Primordial Martial Arts B (CS3bC)", "code not doubled")
        check(by["KA5"][0]["name"] == "Gardevoir", f"name off the title: {by['KA5'][0]}")

        # LP/MP: the page's switch relabels LP and MP only, and the badge
        # prints the whole of "LP/MP" (smaller, never cut to an ellipsis).
        merged = {lab["sku"]: lab["condition"] for lab, _ in
                  labels.merge_lp_mp(labels.job_labels(path, audits_path=audits))}
        check(merged["KA2"] == "LP/MP" and merged["KA3"] == "LP/MP"
              and merged["KA10"] == "NM" and merged["KA5"] == "", f"LP/MP merge: {merged}")
        check("LP/MP" in labels.CONDITIONS, "LP/MP offered in the condition menu")
        badge = [t for t in labels.layout(dict(by["KA2"][0], condition="LP/MP"))["text"] if t[5]]
        check(badge and badge[0][4] == "LP/MP", f"LP/MP badge text: {badge}")

        # Flaws: why a card is its condition, "(creased)" above the badge. Kept
        # tidy (lower case, no repeats), set and cleared per card by the menu,
        # and never wider than the label however many there are.
        check("holo scratch" in labels.FLAWS and "indent" in labels.FLAWS, "flaws offered")
        check(labels.flaw_text("Creased; holo  scratch, creased") == "creased, holo scratch",
              labels.flaw_text("Creased; holo  scratch, creased"))
        two = [dict(by["KA2"][0], flaws="bent"), dict(by["KA3"][0])]
        fov = labels.set_flaw({}, two, "Creased", True)
        check([t["flaws"] for t in two] == ["bent, creased", "creased"]
              and fov["KA3"] == {"flaws": "creased"}, f"set_flaw on: {two}")
        labels.set_flaw(fov, two, "creased", False)
        check([t["flaws"] for t in two] == ["bent", ""], f"set_flaw off: {two}")
        hp = dict(by["KA2"][0], condition="HP", flaws="creased")
        flay = labels.layout(hp)
        fl = [t for t in flay["text"] if t[4] == "(creased)"]
        badge = flay["badge"]
        check(fl and not fl[0][5] and fl[0][1] > badge[3]
              and abs(fl[0][0] + labels.width("(creased)", "Helvetica", fl[0][3]) - badge[2])
              < 0.01, f"flaw line not above the badge: {fl} {badge}")
        check([t for t in flay["text"] if t[5]][0][4] == "HP", "badge still the condition")
        check(not [t for t in labels.layout(dict(hp, flaws=""))["text"] if "(" in t[4]
                   and t[4].startswith("(")], "no flaws, no flaw line")
        many_f = dict(hp, flaws=", ".join(labels.FLAWS))
        mlay = labels.layout(many_f)
        for x, _y, font, fs, t, _white in mlay["text"]:
            check(x >= labels.MARGIN - 0.01 and x + labels.width(t, font, fs)
                  <= mlay["page"][0] - labels.MARGIN + 0.01, f"off the label: {t!r}")
        check(labels.apply_edits({}, [dict(hp)], {"flaws": "Bent, bent"})
              == {"KA2": {"flaws": "bent"}}, "flaws tidied by the edit")

        # A correction is kept per job and survives a fresh read.
        ov = labels.overrides_path(path, job())
        labels.save_overrides(ov, {"KA2": {"language": "Chinese", "bogus": "x"}})
        again = {lab["sku"]: lab for lab, _ in labels.job_labels(path, audits_path=audits)}
        check(again["KA2"]["language"] == "Chinese" and "bogus" not in again["KA2"], again["KA2"])

        # Quantity: a card not graded but known NM, 100 copies, prints 100 pages;
        # 0 prints none; a typo is refused rather than printed.
        labels.save_overrides(ov, {"KA4": {"condition": "nm", "qty": "100"},
                                   "KA10": {"qty": "0"}})
        q = {lab["sku"]: (lab, st) for lab, st in labels.job_labels(path, audits_path=audits)}
        check(q["KA4"][1] == "by hand" and labels.quantity(q["KA4"][0]) == 100, q["KA4"])
        check(labels.quantity(q["KA2"][0]) == 1, "qty defaults to 1")
        pages = labels.expand([lab for lab, st in q.values() if st in ("graded", "by hand")])
        check(len(pages) == 102 and sum(p["sku"] == "KA4" for p in pages) == 100,
              f"{len(pages)} pages")
        check(labels.parse_qty("100") == 100 and labels.parse_qty("1e3") is None
              and labels.parse_qty(str(labels.MAX_QTY + 1)) is None
              and labels.parse_qty("-2") is None, "parse_qty")
        check(labels.quantity({"qty": "junk"}) == 1, "unreadable qty prints one")
        data = labels.pdf_bytes([q["KA4"][0], q["KA10"][0]])
        check(len(re.findall(rb"/Type /Page\b", data)) == 100, "qty pages in the PDF")
        labels.save_overrides(ov, {})

        # Multi-edit: a field changed on several labels is set on all of them,
        # and only that field — each keeps the rest of its own.
        many = [dict(by["KA2"][0]), dict(by["KA3"][0])]
        check(labels.common(many, "condition") == "LP" and labels.common(many, "name") is None,
              "common / mixed")
        ov2 = labels.apply_edits({"KA3": {"set": "Base Set (BS)"}}, many,
                                 {"language": "English", "condition": "nm", "bogus": "x"})
        check([m["language"] for m in many] == ["English", "English"]
              and [m["condition"] for m in many] == ["NM", "NM"]
              and [m["name"] for m in many] == ["Mew", "Charizard"], f"multi-edit: {many}")
        check(ov2 == {"KA2": {"language": "English", "condition": "NM"},
                      "KA3": {"set": "Base Set (BS)", "language": "English",
                              "condition": "NM"}}, f"overrides: {ov2}")

        # The hand-made layout, to the hundredth of a point.
        lay = labels.layout(mew)
        check(abs(lay["page"][0] - 144.567) < 0.01 and abs(lay["page"][1] - 70.866) < 0.01,
              f"page {lay['page']}")
        nm = [t for t in lay["text"] if t[5]][0]
        check(abs(nm[0] - 109.90) < 0.05 and nm[4] == "LP", f"badge text {nm}")
        name = lay["text"][0]
        check(name[2:5] == ("Helvetica-Bold", 13.0, "Mew"), name)

        # Layout adjustments: squeezed in from the edges, nothing crosses the
        # space kept clear; a nudge moves everything by exactly that; none is
        # the hand-made label; out-of-range values are held to their limits.
        check(labels.layout(mew, adjust=labels.NO_ADJUST) == dict(labels.layout(mew)),
              "no adjustment changes nothing")
        adj = labels.clean_adjust({"left": 3, "right": 2, "top": 1, "bottom": 1})
        lay2 = labels.layout(dict(mew, set="A really very long set name that will need to "
                                         "shrink"), adjust=adj)
        pw = lay2["page"][0]
        for x, _y, font, fs, t, _white in lay2["text"]:
            check(x >= 3 * labels.PT_PER_MM - 0.01, f"left clear broken: {t!r} at {x}")
            check(x + labels.width(t, font, fs) <= pw - 2 * labels.PT_PER_MM + 0.01,
                  f"right clear broken: {t!r}")
        check(lay2["badge"][2] <= pw - 2 * labels.PT_PER_MM + 0.01, "badge in the right clear")
        shifted = labels.layout(mew, adjust=dict(adj, shift_x=1, shift_y=-0.5))
        plain = labels.layout(mew, adjust=adj)
        for a_, b_ in zip(shifted["text"], plain["text"]):
            check(abs(a_[0] - b_[0] - labels.PT_PER_MM) < 1e-6
                  and abs(a_[1] - b_[1] + 0.5 * labels.PT_PER_MM) < 1e-6, "nudge")
        small = labels.layout(mew, adjust=dict(adj, text=80))
        check(abs(small["text"][0][3] - plain["text"][0][3] * 0.8) < 1e-6, "text size %")
        c = labels.clean_adjust({"left": 99, "text": "x", "shift_x": -40})
        check(c["left"] == 10 and c["text"] == 100 and c["shift_x"] == -5, f"limits: {c}")
        check(labels.pdf_bytes([mew], adjust=adj) != labels.pdf_bytes([mew]), "adjust in PDF")

        # Long text shrinks, then is cut — never wider than the label.
        long = dict(mew, name="Pokémon Center Lady Very Long Name Supporter Full Art",
                    set="Sword & Shield Brilliant Stars Trainer Gallery and Much More Besides")
        lay = labels.layout(long)
        for x, _y, font, fs, t, white in lay["text"]:
            if not white:
                check(x + labels.width(t, font, fs) <= lay["page"][0] - labels.MARGIN + 0.01,
                      f"off the label: {t!r} at {fs}")
        check(lay["text"][0][4].endswith("…") and lay["text"][0][3] == 9.0,
              f"name cut at the floor: {lay['text'][0]}")
        check(labels.unprintable("ミュウ") and not labels.unprintable("Pokémon"),
              "unprintable")

        # The PDF: a page per label, each 51 x 25 mm, text where it should be.
        todo = [lab for lab, st in labels.job_labels(path, audits_path=audits)
                if st == "graded"]
        out = labels.write_pdf(labels.pdf_path(path, job()), todo)
        check(out.endswith("labels-KA-51x25mm.pdf"), out)
        with open(out, "rb") as fh:
            data = fh.read()
        check(data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF"), "pdf frame")
        check(len(re.findall(rb"/Type /Page\b", data)) == 3, "one page per graded card")
        check(b"(Acerola's Premonition)" in data and b"(25th Anniversary Collection \\(s8aF\\))"
              in data, "text escaped")
        check(data.count(b"/MediaBox [0 0 144.5669 70.8661]") == 3, "51 x 25 mm pages")
        xref = int(data.rsplit(b"startxref", 1)[1].split()[0])
        check(data[xref:xref + 4] == b"xref", "startxref points at the xref table")
        for m in re.finditer(rb"\n(\d{10}) 00000 n ", data):
            off = int(m.group(1))
            check(re.match(rb"\d+ 0 obj", data[off:off + 12]), f"xref offset {off}")
        try:
            labels.pdf_bytes([])
            check(False, "an empty run should refuse")
        except ValueError:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("labels smoke: ok")


if __name__ == "__main__":
    main()
