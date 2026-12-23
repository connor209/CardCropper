"""
The Price batches page's working list (house_batch) and its Comp Finder
client (house_api). No network and no display: Comp Finder's answers are made
up here in the shape its fields form returns (Comp Finder docs/BATCH_COMPS.md).

What it pins, each a way a batch could go out wrong:

* a row is the card as CardUploader has it, priced at its LISTING grade;
* an answer never overwrites a price you typed or set from picks, and new
  sales drop old picks and a Checked mark;
* a "check first" price never reaches the change file until it is checked,
  typed over or picked from;
* a bulk edit touches only rows ticked AND on screen;
* changing which sales count drops comps that were for the old choice;
* the client sends the fields form at depth 3, a few cards a call, and a
  failed call costs those cards rather than the batch.
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import house_api, house_batch as hb, pricing, variants  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def job():
    return {"jobId": "job-9", "jobName": "KQ", "settings": {"tcg": "pokemon english"},
            "results": {"cards": [
                {"inventoryId": "i1", "sku": "KQ1", "title": "Riolu BW33 Black Star Promo NM",
                 "cardName": "Riolu", "cardnumber": "BW33", "setName": "Black and White Promos",
                 "variant": "Holofoil", "condition": "NM", "price": "2.49", "status": "processed",
                 "year": 2012},
                {"inventoryId": "i2", "sku": "KQ2", "title": "Lugia 78/124 Fates Collide Pokemon NM",
                 "cardName": "Lugia", "cardnumber": "78/124", "setName": "Fates Collide",
                 "variant": "Normal", "condition": "NM", "price": "2.49", "status": "listed",
                 "year": 2016},
                {"inventoryId": "i3", "sku": "KQ10", "title": "Aron 44/100 Crystal Guardians NM",
                 "cardnumber": "44/100", "setName": "Crystal Guardians", "variant": "Normal",
                 "condition": "NM", "price": "2.49", "status": "processed", "year": 2006},
            ]}}


def sale(title, price, postage=0.0, counted=True, reason=None, item=None):
    s = {"title": title, "price": price, "postage": postage, "total": round(price + postage, 2),
         "date": "2026-11-20", "item_id": item or f"{title}-{price}", "url": None}
    if not counted:
        s["reason"] = reason or "variantMismatch"
    return s


def answer(sku, pence_, decision="apply", n=5, sales=None, excluded=None, rule_key=None):
    return {"sku": sku, "suggested_pence": pence_, "suggested_price": None if pence_ is None else pence_ / 100,
            "n_comps": n, "decision": decision, "decision_reason": decision, "confidence": "High",
            "flags": {"few_comps": n < 4, "wide_spread": False}, "engine_price": 3.0,
            "sales": sales or [], "excluded": excluded or [],
            "search": [{"rung": "exact", "query": "q", "fetched": 9, "added": 9}],
            "rule_key": rule_key or f"v1|{sku.lower()}"}


def model_checks(work):
    j = job()
    b = hb.new_batch(j, grades={"KQ2": "LP"})
    rows = {r["sku"]: r for r in b["rows"]}
    check(len(b["rows"]) == 3 and b["game"] == "pokemon" and b["language"] == "English", "batch")
    check(rows["KQ2"]["condition"] == "LP" and rows["KQ2"]["graded"], "priced at the listing grade")
    check(rows["KQ1"]["condition"] == "NM" and not rows["KQ1"]["graded"], "ungraded keeps the job's")
    check(rows["KQ10"]["name"] == "Aron" and rows["KQ10"]["name_guessed"], f"name off the title: {rows['KQ10']}")
    check(rows["KQ1"]["current"] == 249 and rows["KQ2"]["listed"], "current price and listed")
    check(all(hb.status(r) == "unpriced" for r in b["rows"]), "fresh rows are unpriced")
    card = hb.card_for_row(rows["KQ2"], {"any_language": True, "overseas": False})
    check(card == {"sku": "KQ2", "name": "Lugia", "number": "78/124", "set": "Fates Collide",
                   "variant": "Normal", "condition": "LP", "language": "English", "game": "pokemon",
                   "year": "2016", "title": "Lugia 78/124 Fates Collide Pokemon LP",
                   "current_price": 2.49, "any_language": True, "overseas": False}, f"card {card}")

    # Answers on rows.
    sales = [sale("Riolu BW33 promo", 48.0, 1.5), sale("Riolu BW33 Black Star", 52.0)]
    ex = [sale("Riolu BW33 Cosmos", 14.0, counted=False), sale("Riolu 33/101", 2.0, counted=False,
                                                              reason="wrongNumber")]
    b = hb.apply_results(b, {"KQ1": answer("KQ1", 4999, sales=sales, excluded=ex, n=2,
                                          decision="terapeak"),
                             "KQ2": answer("KQ2", 449),
                             "KQ10": {"sku": "KQ10", "error": "timeout", "decision": "hold"}})
    rows = {r["sku"]: r for r in b["rows"]}
    check(rows["KQ1"]["price"] == 4999 and rows["KQ1"]["price_source"] == "comps", "price follows comps")
    check(hb.status(rows["KQ1"]) == "thin", "a terapeak decision is check first")
    check(hb.status(rows["KQ2"]) == "ready", "an apply is ready")
    check(hb.status(rows["KQ10"]) == "failed", "a failed lookup says so")
    ev = rows["KQ1"]["comps"]["evidence"]
    check([e["counted"] for e in ev] == [True, True, False, False], "counted first")
    check(ev[2]["reason"] == "other printing" and ev[3]["reason"] == "different number", "why, in words")
    check(rows["KQ1"]["comps"]["rule_key"] == "v1|kq1", "the rule key Comp Finder gave")

    # Check first never reaches the change file until checked.
    changes, held = hb.price_changes(b)
    check([c["sku"] for c in changes] == ["KQ2"], f"only Ready goes: {changes}")
    check(("KQ1", "Check first") in held and ("KQ10", "Lookup failed") in held, f"held {held}")
    check(changes[0]["value"] == "4.49" and changes[0]["old"] == 2.49 and changes[0]["listed"],
          "the change carries old and listed")
    b = hb.mark_checked(b, {"KQ1"})
    check(hb.status([r for r in b["rows"] if r["sku"] == "KQ1"][0]) == "checked", "checked")
    check({c["sku"] for c in hb.price_changes(b)[0]} == {"KQ1", "KQ2"}, "checked goes")
    check(not variants.validate_changes(hb.price_changes(b)[0], "pokemon"), "valid change file")

    # A typed price stays when new sales arrive; Checked and picks go.
    b = hb.set_price(b, "KQ2", 599)
    b = hb.set_picks(b, "KQ1", [ev[0]["id"]], {"suggested_pence": 4999, "n": 1, "method": "lowest"})
    check([r for r in b["rows"] if r["sku"] == "KQ1"][0]["picks"], "picks kept")
    b = hb.apply_results(b, {"KQ1": answer("KQ1", 5249, sales=sales, n=2, decision="terapeak"),
                             "KQ2": answer("KQ2", 499)})
    rows = {r["sku"]: r for r in b["rows"]}
    check(rows["KQ2"]["price"] == 599 and rows["KQ2"]["price_source"] == "typed", "typed price stays")
    check(rows["KQ1"]["price"] == 5249 and rows["KQ1"]["picks"] is None
          and rows["KQ1"]["checked_at"] is None, "new sales: picks and checked go, comps price follows")
    check(hb.status(rows["KQ2"]) == "ready", "a typed price over an apply is ready")

    # Picks: the figure is Comp Finder's, shown beside the counted one.
    ev = rows["KQ1"]["comps"]["evidence"]
    b = hb.set_picks(b, "KQ1", [ev[1]["id"]], {"suggested_pence": 5299, "n": 1, "method": "lowest"})
    r1 = [r for r in b["rows"] if r["sku"] == "KQ1"][0]
    check(hb.comps_shown(r1) == (5299, 1, True, 5249), f"shown {hb.comps_shown(r1)}")
    check(hb.reprice_item(r1) == {"id": "KQ1", "condition": "NM", "game": "pokemon",
                                  "sales": [{"price": 52.0, "postage": 0.0}]}, "reprice item")
    b = hb.use_picks_price(b, "KQ1")
    r1 = [r for r in b["rows"] if r["sku"] == "KQ1"][0]
    check(r1["price"] == 5299 and r1["price_source"] == "picks", "use this price")
    check(hb.status(r1) == "checked", "a price from your picks counts as looked at")
    same = [e["id"] for e in ev if e["counted"]]
    b = hb.set_picks(b, "KQ1", same)
    check([r for r in b["rows"] if r["sku"] == "KQ1"][0]["picks"] is None, "picks equal to counted are none")

    # Bulk only on ticked AND on screen.
    shown = hb.filter_rows(b["rows"], "all", "lugia")
    on = hb.ticked_on_screen({"KQ1", "KQ2"}, shown)
    check(on == ["KQ2"], f"ticked on screen {on}")
    b2 = hb.bulk(b, on, "clear")
    check([r for r in b2["rows"] if r["sku"] == "KQ1"][0]["price"] == 5299, "a hidden tick untouched")
    b2 = hb.bulk(b, ["KQ1", "KQ2"], "compsPct", 10)
    check([r for r in b2["rows"] if r["sku"] == "KQ2"][0]["price"] == 549, "comps +10% laddered")
    b2 = hb.bulk(b, ["KQ2"], "current")
    check([r for r in b2["rows"] if r["sku"] == "KQ2"][0]["price"] == 249, "keep CardUploader's")
    check(hb.status([r for r in b2["rows"] if r["sku"] == "KQ2"][0]) == "same", "unchanged")
    check(hb.ladder_up(250) == 299 and hb.ladder_up(201) == 249 and hb.ladder_up(10) == 99, "ladder")
    check(hb.parse_price("£4.49") == 449 and hb.parse_price("4.4.9") is None, "parse price")

    # Which sales count changed: comps go, a typed price stays.
    b3 = hb.set_settings(b, any_language=True)
    rows3 = {r["sku"]: r for r in b3["rows"]}
    check(all(r["comps"] is None for r in b3["rows"]), "comps dropped on a settings change")
    check(rows3["KQ2"]["price"] == 599 and rows3["KQ1"]["price"] == 5299, "your prices stay")

    # Sorting and filtering.
    check([r["sku"] for r in hb.sort_rows(b["rows"], "sku")] == ["KQ1", "KQ2", "KQ10"], "natural SKU")
    check([r["sku"] for r in hb.filter_rows(b["rows"], "failed")] == ["KQ10"], "filter failed")

    # Re-fetching the job keeps the work, refreshes CardUploader's fields.
    j2 = job()
    j2["results"]["cards"][1]["price"] = "5.99"
    del j2["results"]["cards"][2]
    j2["results"]["cards"].append({"sku": "KQ11", "title": "Natu 59/75", "cardName": "Natu",
                                   "price": "2.49", "status": "processed"})
    b4, added, gone = hb.merge_job(b, j2, grades={"KQ2": "LP"})
    rows4 = {r["sku"]: r for r in b4["rows"]}
    check(added == ["KQ11"] and gone == ["KQ10"], f"merge {added} {gone}")
    check(rows4["KQ2"]["current"] == 599 and rows4["KQ2"]["price"] == 599, "current refreshed")
    check(hb.status(rows4["KQ2"]) == "same", "now matches CardUploader")
    b5, _, _ = hb.merge_job(b, job(), grades={"KQ2": "MP"})
    r5 = [r for r in b5["rows"] if r["sku"] == "KQ2"][0]
    check(r5["condition"] == "MP" and r5["comps"] is None and r5["price"] == 599,
          "a new grade drops comps, keeps a typed price")

    # The file round-trips.
    path = os.path.join(work, "pricebatch-KQ.json")
    hb.save(b, path)
    check(hb.load(path) == json.loads(json.dumps(b)), "round trip")
    check(hb.path_for(os.path.join(work, "job-KQ.json"), "KQ") == path, "path beside the job")

    # The rows Comp Finder is told about carry the evidence, nothing else.
    srv = hb.row_for_server(rows["KQ1"])
    check(set(srv) == {"sku", "title", "number", "set", "rule_key", "price", "comps"}, "server row")
    check(srv["comps"]["evidence"][0]["counted"] is True, "evidence counted")


def variant_checks(work):
    """A printing chosen for a card: kept in the variant queue, carried to the change file, priced as."""
    j = job()
    j["results"]["cards"][1]["skus"] = [{"variant": v, "condition": "Near Mint"}
                                        for v in ("Normal", "Reverse Holofoil")]
    job_path = os.path.join(work, "job-KQ.json")
    card = j["results"]["cards"][1]
    check(variants.variants_of(card) == ["Normal", "Reverse Holofoil"], "printings off skus[]")
    check(variants.chosen_variants(job_path, j) == {}, "nothing chosen yet")
    before = variants.choose_variant(job_path, j, card, "Reverse Holofoil")
    check(before is None, "a new queue row")
    check(variants.chosen_variants(job_path, j) == {"KQ2": "Reverse Holofoil"}, "switch recorded")
    rows = variants.read_queue(variants.queue_path(job_path, j))
    vc, holds, undecided = variants.queue_changes(rows)
    check(len(vc) == 1 and vc[0]["value"] == "Reverse Holofoil" and vc[0]["old"] == "Normal"
          and vc[0]["listed"], f"variant change {vc}")
    # Choosing it back confirms the card's own printing: no change.
    variants.choose_variant(job_path, j, card, "Normal")
    rows = variants.read_queue(variants.queue_path(job_path, j))
    check(len(rows) == 1 and rows[0]["decision"] == "correct", f"one row, confirmed: {rows}")
    check(variants.queue_changes(rows)[0] == [], "a confirmed printing sends nothing")
    variants.choose_variant(job_path, j, card, "Reverse Holofoil")

    # Priced as the printing chosen; a new choice drops the old comps, keeps a typed price.
    printings = variants.chosen_variants(job_path, j)
    b = hb.new_batch(j, job_path, printings=printings)
    r = [x for x in b["rows"] if x["sku"] == "KQ2"][0]
    check(r["variant"] == "Reverse Holofoil" and r["variant_chosen"], f"priced as chosen: {r}")
    check(hb.card_for_row(r, b["settings"])["variant"] == "Reverse Holofoil", "sent as chosen")
    b = hb.apply_results(b, {"KQ2": answer("KQ2", 599), "KQ1": answer("KQ1", 499)})
    b = hb.set_price(b, "KQ1", 650)
    b2, _, _ = hb.merge_job(b, j, printings={})
    r2 = {x["sku"]: x for x in b2["rows"]}
    check(r2["KQ2"]["variant"] == "Normal" and r2["KQ2"]["comps"] is None
          and r2["KQ2"]["price"] is None, "another printing drops its comps and comps price")
    b3, _, _ = hb.merge_job(b, j, printings={"KQ1": "Reverse Holofoil", "KQ2": "Reverse Holofoil"})
    r3 = {x["sku"]: x for x in b3["rows"]}
    check(r3["KQ1"]["price"] == 650 and r3["KQ1"]["comps"] is None, "a typed price stays")
    check(r3["KQ2"]["comps"] is not None, "an unchanged printing keeps its comps")


def join_checks():
    """A card joining a live listing takes no price; copies of one card take one."""
    j = job()
    cs = j["results"]["cards"]
    cs[0]["catalogSku"] = "CS-AAA"
    cs[1]["catalogSku"] = "CS-JOIN"
    cs[1]["reuse"] = {"values": {"price": 3.49, "title": "Lugia 78/124 LP"}}
    cs[2]["catalogSku"] = "CS-AAA"                        # KQ10: a second copy of KQ1
    cs.append(dict(cs[0], sku="KQ3", inventoryId="i4", price="1.99"))   # and a third
    cs.append({"sku": "KQ4", "title": "Natu 59/75", "cardName": "Natu", "catalogSku": "CS-FILL",
               "price": "2.49", "priceFill": {"source": "previous", "price": 2.99},
               "reuse": {"values": {"title": "Natu 59/75 LP"}}})
    b = hb.new_batch(j)
    rows = {r["sku"]: r for r in b["rows"]}
    check(rows["KQ2"]["joins"] and rows["KQ2"]["join_price"] == 349, f"join {rows['KQ2']}")
    check(rows["KQ4"]["joins"] and rows["KQ4"]["join_price"] == 299, "a join priced from 'previous'")
    check(rows["KQ3"]["copy_of"] == "KQ1" and rows["KQ10"]["copy_of"] == "KQ1"
          and not rows["KQ1"]["copy_of"], "copies follow the first by SKU")
    check([hb.status(rows[s]) for s in ("KQ1", "KQ2", "KQ3", "KQ10")]
          == ["unpriced", "joins", "copy", "copy"], "statuses")
    check([r["sku"] for r in b["rows"] if hb.needs_price(r)] == ["KQ1"], "only KQ1 is priced")

    b = hb.apply_results(b, {"KQ1": answer("KQ1", 599)})
    changes, held = hb.price_changes(b)
    got = {c["sku"]: (c["value"], c["old"]) for c in changes}
    check(got == {"KQ1": ("5.99", 2.49), "KQ10": ("5.99", 2.49), "KQ3": ("5.99", 1.99)},
          f"copies take the first's price; the join sends nothing: {got}")
    check(not any(s in ("KQ2", "KQ4") for s, _ in held), "a join is not 'held', it is left alone")

    # A typed price on a copy lands on its first; on a join it lands nowhere.
    b2 = hb.set_price(b, "KQ10", 799)
    check({r["sku"]: r["price"] for r in b2["rows"]}["KQ1"] == 799, "copy's price went to KQ1")
    check(hb.set_price(b, "KQ2", 999) is b, "a join took a price")
    b3 = hb.bulk(b, ["KQ2", "KQ3", "KQ1"], "price", 1099)
    check({r["sku"]: r["price"] for r in b3["rows"]}["KQ2"] is None, "bulk priced a join")

    # A check-first first copy holds its copies too.
    b4 = hb.apply_results(b, {"KQ1": answer("KQ1", 599, decision="terapeak")})
    _, held = hb.price_changes(b4)
    check(("KQ3", "copy of KQ1: Check first") in held, f"held {held}")

    t = hb.totals(b["rows"])
    check((t["rows"], t["cards"], t["joins"], t["copies"], t["changes"]) == (5, 1, 2, 2, 3),
          f"totals {t}")
    check(t["value"] == 599 * 3 + 349 + 299, f"value counts copies and joins: {t['value']}")
    check([r["sku"] for r in hb.filter_rows(b["rows"], "joins")] == ["KQ2", "KQ4"], "filter")
    check(sorted(r["sku"] for r in hb.filter_rows(b["rows"], "changes")) == ["KQ1", "KQ10", "KQ3"],
          "price changes filter")
    check(hb.stage(b) == "Ready to push", f"stage {hb.stage(b)}")


def change_mark_checks():
    """What differs from CardUploader reads as a change; a grade taken back goes back."""
    j = job()
    b = hb.new_batch(j, grades={"KQ1": "LP"}, printings={"KQ2": "Reverse Holofoil"})
    rows = {r["sku"]: r for r in b["rows"]}
    check(hb.condition_change(rows["KQ1"]) == "LP" and hb.condition_change(rows["KQ2"]) == "",
          "condition change")
    check(hb.printing_change(rows["KQ2"]) == "Reverse Holofoil" and not hb.printing_change(rows["KQ1"]),
          "printing change")
    # Priced by the title it will have once the change file is applied.
    check(hb.card_for_row(rows["KQ2"], b["settings"])["title"] ==
          "Lugia 78/124 Fates Collide Pokemon Reverse Holofoil NM", hb.listing_title(rows["KQ2"]))
    check(hb.card_for_row(rows["KQ1"], b["settings"])["title"] ==
          "Riolu BW33 Black Star Promo LP", hb.listing_title(rows["KQ1"]))
    rev = hb.new_batch(dict(j, results={"cards": [dict(j["results"]["cards"][0], sku="KR1",
                       title="Zygarde 100/147 Burning Shadows Pokemon Reverse Holo LP",
                       variant="Reverse Holofoil", condition="LP")]}), printings={"KR1": "Normal"})
    check(hb.listing_title(rev["rows"][0]) == "Zygarde 100/147 Burning Shadows Pokemon Normal LP",
          "a reverse switched to Normal must not be searched as a reverse")
    odd = hb.new_batch(dict(j, results={"cards": [dict(j["results"]["cards"][0], sku="KR2",
                       title="Pikachu 58/102 Base Set Holo", variant="Holofoil")]}),
                       printings={"KR2": "Normal"})
    check(hb.listing_title(odd["rows"][0]) == "Pikachu 58/102 Base Set Normal",
          f"swapped as the extension swaps it: {hb.listing_title(odd['rows'][0])}")
    line = hb.summary_line(b["rows"])
    check("1 condition change(s) and 1 printing change(s)" in line, line)
    same = hb.new_batch(j, grades={"KQ1": "NM"})               # graded as it already is
    check(not hb.condition_change(same["rows"][0]), "a grade equal to CardUploader's is no change")
    b = hb.apply_results(b, {"KQ1": answer("KQ1", 449)})
    back, _, _ = hb.merge_job(b, j, grades={}, printings={"KQ2": "Reverse Holofoil"})
    r1 = [r for r in back["rows"] if r["sku"] == "KQ1"][0]
    check(r1["condition"] == "NM" and not r1["graded"] and r1["comps"] is None,
          f"a grade taken back: {r1['condition']} {r1['graded']}")


def late_answer_checks():
    """An answer asked at one condition is not given to a card graded another since."""
    j = job()
    b = hb.new_batch(j)
    asked = {r["sku"]: hb.card_for_row(r, b["settings"]) for r in b["rows"]}
    b, _, _ = hb.merge_job(b, j, grades={"KQ1": "MP"})
    out = {s: answer(s, 2099) for s in asked}
    rows = {r["sku"]: r for r in hb.apply_results(b, out, asked)["rows"]}
    check(rows["KQ1"]["comps"] is None and rows["KQ1"]["price"] is None, "MP card took the NM price")
    check(rows["KQ2"]["price"] == 2099, "an unchanged card lost its answer")
    # CardUploader's own price moving is not another question.
    moved = dict(b, rows=[dict(r, current=1) for r in b["rows"]])
    check(hb.still_asked(moved["rows"][1], b["settings"], asked[moved["rows"][1]["sku"]]), "current price")


def regraded_copy_checks():
    """A grade or printing that moves a card off its listing moves it off that price; HOLD sends nothing."""
    def batch(grades, printings=None, **card):
        j = job()
        c = dict(j["results"]["cards"][0], catalogSku="CS-A", condition="NM", price="2.49", **card)
        j["results"]["cards"] = [dict(c, sku=s, inventoryId=s) for s in ("KQ1", "KQ2", "KQ3", "KQ4")]
        return hb.new_batch(j, grades=grades, printings=printings), j

    def by(b):
        return {r["sku"]: r for r in b["rows"]}
    b, j = batch({"KQ1": "NM", "KQ2": "HP", "KQ4": "HP"})
    rows = by(b)
    check([rows[s]["copy_of"] for s in ("KQ1", "KQ2", "KQ3", "KQ4")] == ["", "", "KQ1", "KQ2"],
          "copies are the ones at the same condition")
    b = hb.apply_results(b, {"KQ1": answer("KQ1", 4999)})
    changes, held = hb.price_changes(b)
    check({c["sku"]: c["value"] for c in changes} == {"KQ1": "49.99", "KQ3": "49.99"}
          and {s for s, _ in held} == {"KQ2", "KQ4"}, f"HP copies took the NM price: {changes} {held}")
    # The first copy regraded after pricing: the rest are not left on its price.
    b, _, _ = hb.merge_job(b, j, grades={"KQ1": "HP"})
    rows = by(b)
    check(rows["KQ3"]["copy_of"] == "KQ2" and not rows["KQ2"]["copy_of"] and not hb.price_changes(b)[0],
          "NM copies kept following a card now HP")
    b, _ = batch({}, {"KQ2": "Reverse Holofoil"})
    check(not by(b)["KQ2"]["copy_of"] and by(b)["KQ3"]["copy_of"] == "KQ1", "another printing is no copy")

    # Regraded, a card does not join the listing CardUploader meant.
    b, _ = batch({"KQ2": "HP"}, reuse={"values": {"price": 30}})
    check(by(b)["KQ1"]["joins"] and not by(b)["KQ2"]["joins"] and hb.needs_price(by(b)["KQ2"]),
          "an HP card joined the NM listing")

    # HOLD: first copy or not, it sends nothing and nobody follows it.
    b, j = batch({"KQ1": "HOLD"})
    rows = by(b)
    check(hb.status(rows["KQ1"]) == "hold" and rows["KQ1"]["condition"] == "NM"
          and rows["KQ3"]["copy_of"] == "KQ2" and not hb.needs_price(rows["KQ1"]), "hold")
    b = hb.apply_results(b, {"KQ1": answer("KQ1", 1999), "KQ2": answer("KQ2", 1999)})
    changes, held = hb.price_changes(b)
    check({c["sku"] for c in changes} == {"KQ2", "KQ3", "KQ4"} and ("KQ1", "On HOLD") in held, "hold sent")
    check("1 on HOLD" in hb.summary_line(b["rows"]) and hb.totals(b["rows"])["held"] == 1, "summary")

    # NM at £15+: every copy is to be checked in hand, until marked or regraded.
    check(hb.in_hand_due(b["rows"]) == ["KQ2", "KQ3", "KQ4"], "in hand due")
    b = hb.bulk(b, ["KQ2", "KQ3"], "inhand")
    check([r["sku"] for r in hb.filter_rows(b["rows"], "inhand")] == ["KQ4"], "in hand filter")
    b, _, _ = hb.merge_job(b, j)                              # off HOLD, fetched again
    check(hb.in_hand_due(b["rows"]) == ["KQ1", "KQ4"], f"marks lost: {hb.in_hand_due(b['rows'])}")


def client_checks():
    calls = []

    def post(path, body):
        calls.append((path, body))
        if path == "/api/batch-comps" and "reprice" in body:
            return {"ok": True, "results": [{"id": it["id"], "n": len(it["sales"]),
                                             "suggested_pence": 449, "method": "lowest"}
                                            for it in body["reprice"]]}
        if len(calls) == 2:
            return {"ok": False, "error": "SoldComps timed out"}
        return {"ok": True, "results": [answer(c["sku"], 249) for c in body["cards"]]}

    cards = [{"sku": f"K{i}"} for i in range(14)]
    seen = []
    out = house_api.price_cards(cards, post=post, progress=lambda a, b: seen.append((a, b)))
    check([len(b["cards"]) for _, b in calls] == [6, 6, 2], f"chunks {[len(b['cards']) for _, b in calls]}")
    check(all(b["depth"] == 3 for _, b in calls), "depth 3")
    check(len(out) == 14 and out["K6"]["error"] == "SoldComps timed out" and out["K0"]["suggested_pence"] == 249,
          "a failed call costs only its cards")
    check(seen[-1] == (14, 14), "progress")

    def refused(path, body):
        return {"ok": False, "error": "No SoldComps API key set", "isAuthError": True}
    try:
        house_api.price_cards(cards, post=refused)
        check(False, "a refused key must end the run")
    except pricing.CompFinderError:
        pass

    calls.clear()
    rp = house_api.reprice([{"id": "KQ1", "sales": [{"price": 1, "postage": 0}]}], post=post)
    check(rp["KQ1"]["suggested_pence"] == 449, "reprice")
    stopped = house_api.price_cards(cards, post=post, stop=lambda: True)
    check(stopped == {}, "stop before the first call")

    sent = []
    house_api.vote("down", {"rule_key": "v1|x"}, reason="tooHigh", comment="c",
                   post=lambda p, b: sent.append((p, b)) or {"ok": True})
    check(sent[0] == ("/api/price-feedback", {"verdict": "down", "row": {"rule_key": "v1|x"},
                                              "key": "v1|x", "reason": "tooHigh", "comment": "c"}),
          f"vote {sent}")
    sent.clear()
    house_api.save_rule("v1|x", "Riolu", {"kinds": ["stamped"]}, row={"sku": "K"},
                        post=lambda p, b: sent.append((p, b)) or {"ok": True})
    check(sent[0][0] == "/api/price-rules" and sent[0][1]["key"] == "v1|x" and sent[0][1]["row"], "rule")
    kinds, rules, problem = house_api.list_rules(
        get=lambda p: {"ok": True, "kinds": [{"key": "stamped"}],
                       "rules": [{"card_key": "v1|x", "kinds": ["stamped"]}]})
    check(rules["v1|x"]["kinds"] == ["stamped"] and not problem, "list rules")


def main():
    work = tempfile.mkdtemp(prefix="cc-housebatch-")
    try:
        model_checks(work)
        variant_checks(work)
        join_checks()
        change_mark_checks()
        late_answer_checks()
        regraded_copy_checks()
        client_checks()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("house batch smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
