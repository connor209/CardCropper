"""
Command-line entry points for the batch workflow after cropping:

    batch       cut cropped folders into 50-card batches, assign codes, write
                manifests, run the completeness/crop checks and triage scores
    reference   build the English Pokémon reference back from ~50 LP backs
    variants    the variant review queue from a CardUploader job's data
    price       price a job from Comp Finder's sold comps, with the run report
    report      the run report again, after Terapeak checks are filled in
    changes     assemble the change file for the extension (price, condition,
                variant)
    golden      blind-check picks from a golden set, and scoring them
    audit       post-batch audit picks, recording results, NM overgrade status
    price-golden  the golden pricing tests, through Comp Finder
"""

import argparse
import csv
import json
import os
import random
import sys
import time
from dataclasses import asdict

from . import (audits, batches, carduploader_api, checks, conditioning, grading,
               imaging, pricing, report, variants, wear)

COMMANDS = ("batch", "reference", "variants", "price", "report", "changes", "golden",
            "audit", "price-golden", "labels")


def settings_dir():
    return conditioning.settings_dir()


def paths():
    d = settings_dir()
    return {"reference": os.path.join(d, "reference-back-pokemon-en.npy"),
            "calibration": os.path.join(d, "triage-calibration.json"),
            "register": os.path.join(d, "price-register.sqlite"),
            "audits": os.path.join(d, "audits.csv"),
            "errors": os.path.join(d, "error-log.csv")}


def main(cmd, argv):
    return {"batch": batch_cmd, "reference": reference_cmd, "variants": variants_cmd,
            "price": price_cmd, "report": report_cmd, "changes": changes_cmd,
            "golden": golden_cmd, "audit": audit_cmd,
            "price-golden": price_golden_cmd, "labels": labels_cmd}[cmd](argv)


def _read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _load_job(path):
    job = variants.load_job(path)
    return job, job.get("jobId") or job.get("id") or job.get("_id") or "", \
        job.get("jobName") or job.get("name") or ""


# ---------------------------------------------------------------- batch


def _progress(what, i, n):
    """One line rewritten in a terminal; every tenth card, and the last, elsewhere."""
    if sys.stdout.isatty():
        print(f"\r  {what} {i}/{n}", end="", flush=True)
    elif i == n or i % 10 == 0:
        print(f"  {what} {i}/{n}", flush=True)


def batch_cmd(argv):
    p = paths()
    ap = argparse.ArgumentParser(prog="cardcropper --cli batch",
                                 description="Cut cropped folders into batches of 50, give each "
                                             "its CardUploader code, write manifests and checks.")
    ap.add_argument("folders", nargs="+", help="cropped folders, in run order")
    ap.add_argument("--game", choices=batches.GAMES, required=True)
    ap.add_argument("--language", choices=batches.LANGUAGES, default="en")
    ap.add_argument("--history", help="saved /jobs/history JSON (or a list of job names) — "
                                      "the codes already used in CardUploader")
    ap.add_argument("--fetch-history", action="store_true",
                    help="read the batch history live with $CARDUPLOADER_TOKEN")
    ap.add_argument("--codes", help="comma-separated codes to use instead of the next ones")
    ap.add_argument("--per", type=int, default=batches.PER_BATCH)
    ap.add_argument("--order", choices=sorted(batches.batch.ORDERS), default="crops-last")
    ap.add_argument("--reference", default=p["reference"],
                    help="reference back (.npy) for English Pokémon back marks")
    ap.add_argument("--background", choices=imaging.BACKGROUNDS, default="dark")
    ap.add_argument("--no-checks", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    a = ap.parse_args(argv)

    if a.fetch_history:
        names = batches.fetch_history(os.environ.get("CARDUPLOADER_TOKEN", ""))
    elif a.history:
        try:
            names = batches.load_history(a.history)
        except ValueError as exc:
            sys.exit(f"refusing to pick codes: {exc}")
    elif a.codes:
        names = []
    else:
        sys.exit("refusing to pick codes blind: pass --history (the extension saves it), "
                 "--fetch-history, or --codes. A reused code puts two cards under one SKU.")
    if (a.history or a.fetch_history) and not names:
        sys.exit("the history holds no job names — refusing to start codes from scratch. "
                 "Check the file, or pass --codes.")
    codes = [c.strip().upper() for c in a.codes.split(",")] if a.codes else None
    # The history only knows batches that were UPLOADED before it was saved.
    # A code is spent when its manifest is written, so those count as well.
    from . import folders as folders_
    made = batches.manifests_under([folders_.load_settings().get("batches_root", ""), *a.folders])
    here = {os.path.normcase(os.path.abspath(f)) for f in a.folders}
    again = sorted({c for c, dirs in made.items() if dirs & here})
    if codes:
        # Making a folder's own batch again under its own code is fine.
        names = names + [c for c, dirs in made.items() if dirs - here]
    elif again:
        sys.exit(f"already made into batch(es) {', '.join(again)}: these folders have manifests. "
                 f"To make them again under the same codes, put {','.join(again)} in Codes.")
    else:
        cu_latest = batches.latest_code(names, a.game)
        names = names + list(made) + batches.codes_spent()
        if batches.latest_code(names, a.game) != cu_latest:
            print(f"batches made here go up to {batches.latest_code(names, a.game)}, past "
                  "CardUploader's history: carrying on from there")
    if a.history:
        days = (time.time() - os.path.getmtime(a.history)) / 86400
        if days >= 1:
            old = (f"the CardUploader history is {int(days)} day(s) old, so codes used on another "
                   "computer since may not be in it. Get it again (CardUploader jobs… → List my "
                   "jobs)")
            if not codes and not a.dry_run:
                sys.exit(f"refusing to pick codes: {old}, or put the codes to use in Codes.")
            print(f"NOTE: {old}.")
    plan = batches.plan_batches(a.folders, a.game, a.language, names, a.per, a.order, codes)
    if not codes and not a.dry_run:
        # The other computer's codes too, through Comp Finder's claims.
        from . import claims
        try:
            for _ in range(20):
                taken = claims.hold_codes({b.code: len(b.cards) for b in plan})
                if not taken:
                    print("codes held in Comp Finder, so the other computer will not use them")
                    break
                print(f"in use on another computer: {', '.join(sorted(taken))}")
                names = names + sorted(taken)
                plan = batches.plan_batches(a.folders, a.game, a.language, names, a.per, a.order, codes)
            else:
                sys.exit("could not find codes the other computer is not using: put them in Codes.")
        except Exception as exc:                            # noqa: BLE001 — offline, not signed in
            print(f"NOTE: could not hold these codes in Comp Finder ({exc}). Check that nobody is "
                  "making batches on the other computer.")
    print(f"latest code used: {batches.latest_code(names, a.game) or '(none)'}")
    for b in plan:
        missing = sum(1 for c in b.cards if c.missing)
        print(f"{b.code}: {len(b.cards)} card(s) from {b.source}"
              + (f", {missing} missing images" if missing else ""))
    if a.dry_run:
        return 0
    reference = wear.load_reference(a.reference)
    calibration = wear.load_calibration(p["calibration"])
    worst = 0
    for b in plan:
        j, c = batches.write_manifest(b)
        batches.spend_code(b.code)
        print(f"  wrote {j}")
        if a.no_checks:
            continue
        rows = checks.check_batch(
            b, reference, calibration, a.background,
            progress=lambda i, n, r: _progress("checking", i, n))
        if sys.stdout.isatty():
            print()
        path = checks.write_checks(rows, checks.checks_path(b))
        print(f"  {checks.summary(rows)} -> {path}")
        for r in rows:
            if r["status"] != "OK":
                worst = 1
                print(f"    {r['sku']}: {r['status']} {r['hold_reasons'] or r['notes']}")
    if reference is None and a.game == "pokemon" and a.language == "en" and not a.no_checks:
        print("no reference back yet — back marks not scored (cardcropper --cli reference)")
    return worst


def reference_cmd(argv):
    ap = argparse.ArgumentParser(prog="cardcropper --cli reference",
                                 description="Build the reference back from ~50 LP English "
                                             "Pokémon back scans.")
    ap.add_argument("backs", nargs="+", help="back scans, or folders of them")
    ap.add_argument("--out", default=paths()["reference"])
    ap.add_argument("--background", choices=imaging.BACKGROUNDS, default="dark")
    a = ap.parse_args(argv)
    files = []
    for item in a.backs:
        files += batches.batch.list_images(item) if os.path.isdir(item) else [item]
    ref = checks.reference_from_manifest_backs(files, a.background)
    wear.save_reference(ref, a.out)
    print(f"reference back from {len(files)} scans -> {a.out}")
    return 0


# ---------------------------------------------------------------- variants


def variants_cmd(argv):
    ap = argparse.ArgumentParser(prog="cardcropper --cli variants",
                                 description="List every card whose catalog entry also has a "
                                             "Reverse / Cosmos / stamped / 1st Edition printing.")
    ap.add_argument("job", help="saved GET /jobs/{id}/data JSON")
    ap.add_argument("--out", help="queue CSV (default: variant-queue-<job>.csv beside it)")
    a = ap.parse_args(argv)
    job, job_id, name = _load_job(a.job)
    rows = variants.build_queue(job)
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.job)),
                                f"variant-queue-{name or job_id or 'job'}.csv")
    variants.write_queue(rows, out)
    print(f"{len(rows)} card(s) to review -> {out}")
    for r in rows:
        if r["hint"]:
            print(f"  {r['sku']}: {r['hint']}")
    return 0


# ---------------------------------------------------------------- price


def _grades_for(job, game, grades_path, capped):
    if not grades_path:
        return {}
    final = {s: g for s, (g, _, _) in grading.final_grades(grading.read_grades(grades_path)).items()}
    out = {}
    for c in variants.job_cards(job):
        g = final.get(c.get("sku"))
        if g and g != grading.HOLD:
            vintage = grading.is_vintage(game, c.get("year"), c.get("setName", ""))
            out[c["sku"]] = audits.apply_cap(grading.listing_grade(g, game, vintage), capped)
    return out


def _dump_priced(priced, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([asdict(p) for p in priced], fh, indent=1, default=str)


def _load_priced(path):
    with open(path, encoding="utf-8") as fh:
        return [pricing.Priced(**d) for d in json.load(fh)]


def price_cmd(argv):
    p = paths()
    ap = argparse.ArgumentParser(prog="cardcropper --cli price",
                                 description="Price a CardUploader job from Comp Finder's sold "
                                             "comps under the house rules.")
    ap.add_argument("job", help="saved GET /jobs/{id}/data JSON")
    ap.add_argument("--out", help="folder for pricing-*.csv, terapeak-*.csv (default: beside job)")
    ap.add_argument("--grades", help="grades-<code>.csv from the grading screen")
    ap.add_argument("--evidence", help="saved Comp Finder response(s) instead of calling it")
    ap.add_argument("--register", default=p["register"])
    ap.add_argument("--no-register", action="store_true", help="do not reuse register rows")
    ap.add_argument("--fresh", action="store_true", help="Comp Finder skips its 24h cache")
    ap.add_argument("--all-languages", action="store_true",
                    help="count sales Comp Finder leaves out as another language (foreign)")
    ap.add_argument("--no-decisions", action="store_true",
                    help="ignore prices chosen on the Market page (Use this price)")
    ap.add_argument("--base", default=pricing.COMP_FINDER)
    a = ap.parse_args(argv)

    job, job_id, name = _load_job(a.job)
    game = carduploader_api.game_of_tcg(variants.job_tcg(job))
    _, capped, why = audits.nm_status(audits.read_audits(p["audits"]), game)
    if capped:
        print(why)
    grades = _grades_for(job, game, a.grades, capped)
    out = a.out or os.path.dirname(os.path.abspath(a.job))
    os.makedirs(out, exist_ok=True)
    reg = pricing.Register(a.register)
    evidence = None
    if a.evidence:
        with open(a.evidence, encoding="utf-8") as fh:
            data = json.load(fh)
        evidence = {r.get("id"): r for r in (data.get("results", data) if isinstance(data, dict)
                                             else data)}

    def fetch(cards):
        return pricing.batch_comps(cards, a.base, fresh=a.fresh,
                                   progress=lambda d, n: print(f"  comps {d}/{n}", flush=True))

    from . import market
    if a.all_languages:
        print("counting sales in every language")
    priced = report.price_job(job, game, evidence, reg, grades, batch=name, fetch=fetch,
                              reuse_register=not a.no_register,
                              all_languages=a.all_languages,
                              decisions=None if a.no_decisions else market.decision_for)
    chosen = sum(1 for x in priced if x.method == "your price")
    if chosen:
        print(f"{chosen} card(s) priced from your Market page choices")
    reg.close()
    tag = name or job_id or "job"
    report.write_pricing(priced, os.path.join(out, f"pricing-{tag}.csv"))
    report.write_terapeak(priced, os.path.join(out, f"terapeak-{tag}.csv"))
    _dump_priced(priced, os.path.join(out, f"priced-{tag}.json"))
    print(f"wrote pricing-{tag}.csv, terapeak-{tag}.csv in {out}")
    return _report(job, priced, out, tag, a.grades, game)


def _report(job, priced, out, tag, grades_path, game):
    tp = report.read_csv(os.path.join(out, f"terapeak-{tag}.csv"))
    changes, not_applied = report.price_changes(priced, tp, job)
    extra, in_hand = [], []
    if grades_path:
        rows = grading.read_grades(grades_path)
        done = {r["sku"] for r in rows if r.get("source") == "in-hand"}
        final = {s: g for s, (g, _, _) in grading.final_grades(rows).items()}
        in_hand = [s for s in report.in_hand_list(priced, final) if s not in done]
        extra += [(s, "graded HOLD") for s, g in final.items() if g == grading.HOLD]
    lines, ready = report.run_report(priced, tp, not_applied, extra,
                                     total=len(variants.job_cards(job)), in_hand=in_hand)
    text = "\n".join(lines)
    print(text)
    with open(os.path.join(out, f"run-report-{tag}.txt"), "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    return 0 if ready else 2


def report_cmd(argv):
    ap = argparse.ArgumentParser(prog="cardcropper --cli report")
    ap.add_argument("job")
    ap.add_argument("--out")
    ap.add_argument("--grades")
    a = ap.parse_args(argv)
    job, job_id, name = _load_job(a.job)
    tag = name or job_id or "job"
    out = a.out or os.path.dirname(os.path.abspath(a.job))
    priced = _load_priced(os.path.join(out, f"priced-{tag}.json"))
    return _report(job, priced, out, tag, a.grades,
                   carduploader_api.game_of_tcg(variants.job_tcg(job)))


# ---------------------------------------------------------------- changes


def changes_cmd(argv):
    p = paths()
    ap = argparse.ArgumentParser(prog="cardcropper --cli changes",
                                 description="Assemble the change file the extension applies.")
    ap.add_argument("job", help="saved GET /jobs/{id}/data JSON")
    ap.add_argument("--out", help="default: changes-<job>.json beside the job")
    ap.add_argument("--grades", help="grades-<code>.csv: condition changes")
    ap.add_argument("--pricing", help="folder holding priced-<job>.json / terapeak-<job>.csv")
    ap.add_argument("--variants", help="decided variant-queue CSV: variant switches")
    ap.add_argument("--price-batch", dest="price_batch",
                    help="pricebatch-<job>.json from the Price batches page: its Ready and "
                         "Checked prices (used instead of --pricing)")
    a = ap.parse_args(argv)
    job, job_id, name = _load_job(a.job)
    tag = name or job_id or "job"
    game = carduploader_api.game_of_tcg(variants.job_tcg(job))
    changes, on_hold, kept_back, due = [], set(), {}, []
    if a.grades:
        _, capped, _ = audits.nm_status(audits.read_audits(p["audits"]), game)
        final = {s: g for s, (g, _, _) in grading.final_grades(grading.read_grades(a.grades)).items()}
        cc, holds = report.condition_changes(job, final, game, capped)
        on_hold |= {s for s, g in final.items() if g == grading.HOLD}
        kept_back.update(holds)
        changes += cc
        print(f"{len(cc)} condition change(s); {len(holds)} card(s) not graded or held")
    if a.price_batch:
        from . import house_batch
        pb = house_batch.load(a.price_batch)
        pc, held = house_batch.price_changes(pb)
        changes += pc
        kept_back.update({s: why for s, why in held if s not in kept_back})
        print(f"{len(pc)} price change(s) from Price batches; {len(held)} card(s) held")
        for sku, why in held[:12]:
            print(f"  held {sku}: {why}")
        if len(held) > 12:
            print(f"  … and {len(held) - 12} more")
        due = house_batch.in_hand_due(pb["rows"])
        if due:
            print(f"{len(due)} NM card(s) at £15+ not marked checked in hand: "
                  + ", ".join(due[:12]) + (" …" if len(due) > 12 else ""))
    elif a.pricing and not os.path.exists(os.path.join(a.pricing, f"priced-{tag}.json")):
        print(f"no priced-{tag}.json in {a.pricing} — price the job first; no price changes")
    elif a.pricing:
        priced = _load_priced(os.path.join(a.pricing, f"priced-{tag}.json"))
        tp = report.read_csv(os.path.join(a.pricing, f"terapeak-{tag}.csv"))
        pc, not_applied = report.price_changes(priced, tp, job)
        changes += pc
        kept_back.update({s: why for s, why in not_applied if s not in kept_back})
        print(f"{len(pc)} price change(s); {len(not_applied)} recommendation(s) not applied")
    if a.variants:
        vc, holds, undecided = variants.queue_changes(variants.read_queue(a.variants))
        changes += vc
        print(f"{len(vc)} variant switch(es); {len(holds)} held; {len(undecided)} undecided")
        on_hold |= {s for s, _ in holds}
        kept_back.update({s: "printing not decided" for s in undecided if s not in kept_back})
        if undecided:
            print("  undecided: " + ", ".join(undecided))
    # HOLD, by grade or on the Variants page, holds the whole card: not its
    # price, its condition or its printing.
    changes = [c for c in changes if c["sku"] not in on_hold]
    if on_hold:
        print("On HOLD, nothing sent (do not list these): "
              + ", ".join(sorted(on_hold, key=batches.batch.natural_key)))
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.job)), f"changes-{tag}.json")
    if not a.price_batch and not (a.pricing and os.path.exists(
            os.path.join(a.pricing, f"priced-{tag}.json"))):
        kept_back = {**{c.get("sku", ""): "not priced in CardCropper"
                        for c in variants.job_cards(job)}, **kept_back}
    kept_back.update(dict.fromkeys(on_hold, "HOLD"))
    variants.write_change_file(out, job_id, name, game, changes, variants.job_tcg(job),
                               left_out=sorted(kept_back.items(),
                                               key=lambda x: batches.batch.natural_key(x[0])),
                               in_hand=[s for s in due if s not in on_hold])
    listed = sum(1 for c in changes if c["listed"])
    print(f"{len(changes)} change(s) -> {out}" + (f" ({listed} on LISTED cards — these "
                                                   "push to eBay)" if listed else ""))
    return 0


# ---------------------------------------------------------------- labels


def labels_cmd(argv):
    from . import labels
    ap = argparse.ArgumentParser(prog="cardcropper --cli labels",
                                 description="Stream labels: a PDF, one label per graded card.")
    ap.add_argument("job", help="saved GET /jobs/{id}/data JSON")
    ap.add_argument("--grades", help="default: grades-<job>.csv beside the job")
    ap.add_argument("--out", help="default: labels-<job>-<size>.pdf beside the job")
    ap.add_argument("--size", default="51x25", help="label width x height in mm (51x25)")
    ap.add_argument("--clear", help="mm kept clear on each side, one number or "
                                    "LEFT,RIGHT,TOP,BOTTOM (default: the Stream labels "
                                    "page's Layout)")
    ap.add_argument("--text-scale", dest="text_scale", type=float,
                    help="text size in %% of the standard label's (default: Layout's)")
    ap.add_argument("--shift", help="nudge everything X,Y mm (+ right / up)")
    ap.add_argument("--all", action="store_true",
                    help="also label cards not graded, at CardUploader's condition")
    a = ap.parse_args(argv)
    try:
        w, h = (float(v) for v in a.size.lower().split("x"))
    except ValueError:
        ap.error("--size is WIDTHxHEIGHT in mm, e.g. 51x25")
    adjust = labels.saved_adjust()
    try:
        if a.clear:
            v = [float(x) for x in a.clear.split(",")]
            v = v * 4 if len(v) == 1 else v
            if len(v) != 4:
                raise ValueError
            adjust.update(left=v[0], right=v[1], top=v[2], bottom=v[3])
        if a.shift:
            x, y = (float(t) for t in a.shift.split(","))
            adjust.update(shift_x=x, shift_y=y)
    except ValueError:
        ap.error("--clear is one number or LEFT,RIGHT,TOP,BOTTOM; --shift is X,Y (mm)")
    if a.text_scale is not None:
        adjust["text"] = a.text_scale
    adjust = labels.clean_adjust(adjust)
    job = variants.load_job(a.job)
    items = labels.job_labels(a.job, job, grades_path=a.grades, audits_path=paths()["audits"])
    todo = [lab for lab, st in items
            if (st in ("graded", "by hand") or (a.all and st == "not graded"))
            and lab.get("condition")]
    held = [lab["sku"] for lab, st in items if st == "HOLD"]
    left = [lab["sku"] for lab, st in items if st == "not graded" and not a.all]
    if not labels.expand(todo):
        print("no labels: no card is graded (grade the job, or pass --all), or every "
              "quantity is 0")
        return 1
    out = a.out or labels.pdf_path(a.job, job, (w, h))
    labels.write_pdf(out, todo, (w, h), adjust)
    pages = len(labels.expand(todo))
    print(f"{pages} label(s) for {len(todo)} card(s) -> {out}")
    if held:
        print(f"  held, no label: {', '.join(held)}")
    if left:
        print(f"  not graded, left out ({len(left)}): {', '.join(left[:20])}"
              + (" …" if len(left) > 20 else ""))
    bad = [lab["sku"] for lab in todo if any(labels.unprintable(t) for t in labels.lines(lab))]
    if bad:
        print(f"  characters the label font cannot print, replaced: {', '.join(bad)}")
    return 0


# ---------------------------------------------------------------- golden + audit


def golden_cmd(argv):
    ap = argparse.ArgumentParser(prog="cardcropper --cli golden",
                                 description="Before a batch: pick 10 golden cards (3+ borderline) "
                                             "to blind-grade, or score a blind check.")
    ap.add_argument("line", choices=wear.GAME_LINES)
    ap.add_argument("--pick", metavar="OUT", help="write the blind picks (ids only) to OUT")
    ap.add_argument("--score", metavar="GRADES",
                    help="CSV with id,grade from the blind check, compared with the set")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args(argv)
    path = audits.golden_path(settings_dir(), a.line)
    audits.ensure_golden(path)
    golden = audits.read_golden(path)
    if a.pick:
        picks = audits.pick_blind(golden, rng=random.Random(a.seed))
        _write_csv(a.pick, ["id", "front", "back", "front_crops", "back_crops", "grade"],
                   [{k: g.get(k, "") for k in ("id", "front", "back", "front_crops",
                                              "back_crops")} for g in picks])
        print(f"{len(picks)} golden cards to grade blind -> {a.pick}")
        return 0
    if a.score:
        ours = {r["id"]: r.get("grade", "") for r in _read_csv(a.score)}
        picks = [g for g in golden if g["id"] in ours]
        stop, rows = audits.score_blind(picks, ours)
        for r in rows:
            print(f"  {r['id']} {r['card']}: ours {r['our_grade'] or '-'} true "
                  f"{r['true_grade']} {r['result']}")
        print("STOP — overgrade (or ungraded pick) in the blind check; do not grade the batch"
              if stop else "blind check passed")
        return 2 if stop else 0
    print(f"golden set {a.line}: {len(golden)} card(s) in {path}")
    return 0


def audit_cmd(argv):
    p = paths()
    ap = argparse.ArgumentParser(prog="cardcropper --cli audit",
                                 description="After a batch: pick 8 NM + 3 LP for an in-hand "
                                             "audit, record the results, or show NM status.")
    ap.add_argument("--grades", help="grades-<code>.csv (for --pick)")
    ap.add_argument("--pick", metavar="OUT")
    ap.add_argument("--record", metavar="RESULTS",
                    help="CSV: sku,card,our_grade,true_grade[,root_cause,fix,refund]")
    ap.add_argument("--batch", default="")
    ap.add_argument("--game", choices=batches.GAMES)
    ap.add_argument("--seed", type=int)
    a = ap.parse_args(argv)
    if a.pick:
        final = {s: g for s, (g, _, _) in grading.final_grades(grading.read_grades(a.grades)).items()}
        skus = audits.pick_audit(final, rng=random.Random(a.seed))
        _write_csv(a.pick, ["sku", "card", "our_grade", "true_grade", "root_cause", "fix",
                            "refund"], [{"sku": s, "our_grade": final[s]} for s in skus])
        print(f"{len(skus)} card(s) for the in-hand audit -> {a.pick}")
        return 0
    if a.record:
        if not a.game:
            sys.exit("--record needs --game")
        rows = audits.record_audit(p["audits"], p["errors"], a.batch, a.game,
                                   _read_csv(a.record))
        bad = [r for r in rows if r["result"] != "match"]
        print(f"recorded {len(rows)} audit result(s), {len(bad)} disagreement(s) logged "
              f"to {p['errors']}")
    for g in ([a.game] if a.game else batches.GAMES):
        rate, capped, why = audits.nm_status(audits.read_audits(p["audits"]), g)
        print(f"{g}: NM overgrade rate {rate:.1%}" + (f" — {why}" if capped else ""))
    return 0


def price_golden_cmd(argv):
    ap = argparse.ArgumentParser(prog="cardcropper --cli price-golden",
                                 description="Run the golden pricing tests through Comp Finder.")
    ap.add_argument("--base", default=pricing.COMP_FINDER)
    ap.add_argument("--evidence", help="saved Comp Finder response instead of calling it")
    ap.add_argument("--show", action="store_true",
                    help="print the sales behind every price, not just the failures")
    a = ap.parse_args(argv)
    if a.evidence:
        with open(a.evidence, encoding="utf-8") as fh:
            data = json.load(fh)
        ev = {r.get("id"): r for r in data.get("results", [])}
    else:
        ev = pricing.batch_comps(pricing.golden_cards(), a.base)
        # Kept so a failure can be looked into again without another search.
        saved = os.path.join(settings_dir(), "price-golden-evidence.json")
        with open(saved, "w", encoding="utf-8") as fh:
            json.dump({"results": list(ev.values())}, fh, indent=1)
    fails = 0
    for i, (title, expected, p, ok) in enumerate(pricing.golden_priced(ev)):
        fails += not ok
        got = p.suggested
        print(f"{'ok  ' if ok else 'FAIL'} {title}: expected ~£{expected:.2f}, got "
              + (f"£{got:.2f}" if got is not None else
                 "no sales — floor after a Terapeak check" if ok else "no price"))
        if not ok or a.show:
            print("\n".join(pricing.explain(p, ev.get(f"golden-{i}"))))
    return 1 if fails else 0
