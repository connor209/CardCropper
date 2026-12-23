"""
The grade library, the market evidence store, and — where there is a display —
the whole window built page by page.

What it pins down:

* every human grade lands in the library once, however often it is recorded,
  and a card's images survive the batch folder being deleted;
* a promoted card is written to the golden-set file the blind checks read,
  with the library's own copies of its images;
* machine "grades" (HOLD, a bare second opinion) never become library grades;
* leaving a sale out by hand reprices under the same rules, and putting it
  back restores the price exactly;
* sales imported from a Terapeak-style CSV price the same way as Comp Finder's;
* every tooltip in the guide still finds the control it was written for — a
  renamed button would otherwise lose its explanation without anyone noticing;
* Ctrl+1 switches page without grading the card on the Grade tab.
"""

import csv
import gc
import os
import shutil
import sys
import tempfile
import time

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def library_checks(work):
    from cardcropper import audits, conditioning, library

    scans = os.path.join(work, "batch")
    os.makedirs(scans)
    imgs = {}
    for role in library.ROLES:
        p = os.path.join(scans, f"{role}.jpg")
        Image.new("RGB", (2400, 3300), (30, 40, 120)).save(p)
        imgs[role] = p

    library.record("KA1", "NM", "grade-tab", images=imgs, keyed="NM", pass_no="1",
                   origin="g.csv", back_points=2, back_corners=0, line="pokemon-en",
                   batch="KA", card="Lugia 78/124")
    library.record("KA1", "NM", "grade-tab", images=imgs, keyed="NM", pass_no="1",
                   origin="g.csv", back_points=2, line="pokemon-en")
    check(len(library.grades_for("KA1")) == 1, "the same pass recorded twice was doubled")
    library.record("KA1", "LP", "grade-tab", pass_no="2", origin="g.csv", line="pokemon-en")
    check(library.record("KA2", "HOLD", "grade-tab") is None, "HOLD is not a grade")
    check(library.record("", "NM", "grade-tab") is None, "a grade with no SKU was kept")

    c = library.cards()[0]
    check(c["standing"] == "LP", f"the worse pass should stand, got {c['standing']}")
    check(any("disagreed" in r for r in c["suggest_borderline"]),
          f"disagreeing passes not suggested as borderline: {c['suggest_borderline']}")
    check(any("one short" in r for r in c["suggest_borderline"]),
          "2 wear points (one short of the NM limit) not suggested as borderline")
    with Image.open(c["front"]) as im:
        check(max(im.size) <= library.SNAPSHOT_MAX, "whole-card snapshot was not shrunk")

    shutil.rmtree(scans)                     # the batch folder goes; the record stays
    gpath = library.promote("KA1", "LP", borderline=True, notes="checked in hand")
    rows = audits.read_golden(gpath)
    check(len(rows) == 1 and rows[0]["true_grade"] == "LP" and rows[0]["borderline"] == "yes",
          f"golden row wrong: {rows}")
    check(os.path.exists(rows[0]["front"]) and rows[0]["front"].startswith(
        library.settings_dir()), "golden row should point at the library's own images")
    library.promote("KA1", "MP")             # promoting again replaces, never duplicates
    check(len(audits.read_golden(gpath)) == 1, "a re-promoted card was duplicated")
    library.demote("KA1")
    check(not audits.read_golden(gpath), "demote left the card in the golden file")
    check(library.cards()[0]["grades"], "demote must keep the card's grades")

    # A review sheet: grades on the scale only, and recording twice adds nothing.
    out = os.path.join(work, "cond")
    os.makedirs(os.path.join(out, "cards", "KB1"))
    Image.new("RGB", (700, 980), (9, 9, 9)).save(os.path.join(out, "cards", "KB1", "front.jpg"))
    review = os.path.join(out, "conditioning-review.csv")
    with open(review, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=conditioning.REVIEW_FIELDS)
        w.writeheader()
        w.writerow({"sku": "KB1", "title": "Pikachu 58/102", "grade": "MP",
                    "flaw_note": "edge wear", "looked": "yes", "confidence": "low"})
        w.writerow({"sku": "KB2", "title": "x", "grade": "HOLD"})
        w.writerow({"sku": "KB3", "title": "y", "grade": ""})
    with open(os.path.join(out, "triage.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["sku", "worst_corner_pct", "wear_total_pct"])
        w.writeheader()
        w.writerow({"sku": "KB1", "worst_corner_pct": 4.2, "wear_total_pct": 1.1})
    check(library.import_review(review) == 1, "only the one real grade should be recorded")
    library.import_review(review)
    check(len(library.grades_for("KB1")) == 1, "a review sheet recorded twice was doubled")
    kb1 = next(c for c in library.cards() if c["sku"] == "KB1")
    check(kb1["grades"][0]["worst_corner_pct"] == 4.2, "triage score not carried in")
    check(any("confidence" in r for r in kb1["suggest_borderline"]),
          "a low-confidence grade should be suggested as borderline")
    counts, near = library.similar("pokemon-en", back_points=2, back_corners=0)
    check(near and near[0]["sku"] == "KA1", f"nearest card wrong: {[c['sku'] for c in near]}")

    blind_checks()

    # Front score: recorded, and judged against hand grades before any use.
    check("No graded card has a front score" in "\n".join(
        library.front_calibration(line="nowhere")), "empty front calibration")
    for i in range(12):
        g = ("NM", "LP", "MP")[i % 3]
        library.record(f"FS{i}", g, "review-sheet", origin="f", line="front-test",
                       front_worst_corner_pct={"NM": 0.05, "LP": 1.0, "MP": 5.0}[g],
                       front_wear_total_pct={"NM": 0.01, "LP": 0.2, "MP": 1.0}[g])
    check("separates the grades" in library.front_calibration(line="front-test")[-1],
          "a clean front-score split was not recognised")

    library.record_later("KC1", "HP", "grade-tab", line="yugioh")
    library.flush()
    check(any(c["sku"] == "KC1" for c in library.cards(line="yugioh")),
          "a background record never landed")
    check(library.export_csv(os.path.join(work, "all.csv")) >= 4, "export lost grades")


def blind_checks():
    """A blind check started, graded and scored from the library."""
    import random
    from cardcropper import audits, library
    for i in range(12):
        sku = f"GB{i}"
        library.record(sku, "LP" if i % 2 else "NM", "grade-tab", line="pokemon-mini",
                       grader="Ann", pass_no="1", origin="o")
        library.promote(sku, "LP" if i % 2 else "NM", borderline=i < 4)
    path = library.start_blind("pokemon-mini", rng=random.Random(1))
    with open(path, encoding="utf-8") as fh:
        head = fh.readline()
    check("true_grade" not in head and "borderline" not in head,
          f"a blind pick list must not show the answers: {head}")
    picks = audits._read(path)                               # noqa: SLF001
    check(len(picks) == audits.BLIND_N, f"{len(picks)} picks")
    truth = {g["id"]: g["true_grade"] for g in audits.read_golden(
        library.golden_file("pokemon-mini"))}
    # What the Grade tab writes: one card overgraded, the rest right.
    score = os.path.splitext(path)[0] + "-grades-score.csv"
    with open(score, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "grade"])
        w.writeheader()
        for n, r in enumerate(picks):
            t = truth[r["id"]]
            w.writerow({"id": r["id"], "grade": "NM" if n == 0 else t})
            library.record(r["id"], "NM" if n == 0 else t, "golden-blind", grader="Bob",
                           origin=path, pass_no="0", take_snapshot=False)
    check(library.blind_checks()[0][2] == audits.BLIND_N, "graded count wrong")
    stop, rows = library.score_blind(path)
    over = [r for r in rows if r["result"] == "OVERGRADE"]
    check(stop == bool(over) and len(over) <= 1, f"scoring wrong: {rows}")
    bob = library.grader_stats()["Bob"]
    check(bob["blind"] == audits.BLIND_N and bob["over"] == len(over),
          f"grader figures wrong: {bob}")


def pipeline_checks(work):
    """The Batches page's status follows the files each step leaves behind."""
    import json as _json
    import tkinter as tk
    from cardcropper import batches, grading, pipeline, ui
    root = os.path.join(work, "pipeline")
    folder = os.path.join(root, "26.11.22 - 001", "cropped")
    os.makedirs(folder)
    b = batches.Batch("KA", "pokemon", "en", folder, cards=[
        batches.ManifestCard(f"KA{i}", i, i) for i in range(1, 4)])
    batches.write_manifest(b, folder)

    # The batch folder moved (another computer, Drive mounted elsewhere): the
    # manifest's stored paths name nothing, and the images are found by name.
    img = os.path.join(folder, "0001_1_front.jpg")
    Image.new("RGB", (10, 10)).save(img)
    import json as _j
    mpath = os.path.join(folder, "manifest-KA.json")
    with open(mpath, encoding="utf-8") as fh:
        m = _j.load(fh)
    m["cards"][0]["front"] = r"G:\My Drive\batches\cropped\0001_1_front.jpg"
    m["source"] = r"G:\My Drive\batches\cropped"
    with open(mpath, "w", encoding="utf-8") as fh:
        _j.dump(m, fh)
    moved = batches.read_manifest(mpath)
    check(moved.cards[0].front == img and moved.source == folder,
          f"moved paths not found again: {moved.cards[0].front}, {moved.source}")

    def status():
        got = {x.name: x for x in pipeline.scan(root)}
        return got["KA"]
    ka = status()
    check(ka.cards == 3 and ka.next_page == "grade", f"new batch: {ka}")
    for sku in ("KA1", "KA2", "KA3"):
        grading.record(os.path.join(folder, "grades-KA.csv"), sku,
                       grading.Assessment("LP"), "LP", [])
    ka = status()
    check(ka.stages["graded"][0] and ka.next_page == "jobs", f"after grading: {ka.stages}")
    with open(os.path.join(folder, "job.json"), "w", encoding="utf-8") as fh:
        _json.dump({"jobName": "KA", "jobId": "j1", "results": {"cards": []}}, fh)
    check(status().files.get("job"), "saved job data not found by its jobName")
    check(status().next_page == "variants", "special printings are checked before pricing")
    # The Batches page's Stream labels button: off without job data, on with
    # it, and it hands over the batch whose job it is.
    from cardcropper.batches_tab import BatchesTab
    opened = []
    try:
        root_w = tk.Tk()
    except Exception:                                       # noqa: BLE001
        root_w = None                                       # no display: window_checks says so
    try:
        if root_w is None:
            raise StopIteration
        ui.apply_theme(root_w)
        frame = tk.Frame(root_w)
        bt = BatchesTab(frame, actions={"labels": opened.append})
        bt._fill(pipeline.scan(root))
        iid = [i for i, x in bt.batches.items() if x.name == "KA"][0]
        bt.tv.selection_set(iid)
        bt._picked()
        check(str(bt.labels_btn.cget("state")) == "normal", "Stream labels off with job data")
        bt.go_labels()
        check(len(opened) == 1 and opened[0].files.get("job"), f"labels not opened: {opened}")
        bt.batches[iid].files.pop("job")
        bt._picked()
        check(str(bt.labels_btn.cget("state")) == "disabled", "Stream labels on without a job")
    except StopIteration:
        pass
    finally:
        if root_w is not None:
            root_w.destroy()
    with open(os.path.join(folder, "variant-queue-KA.csv"), "w", encoding="utf-8") as fh:
        fh.write("sku,decision\nKA1,correct\n")
    with open(os.path.join(folder, "priced-KA.json"), "w", encoding="utf-8") as fh:
        _json.dump([{"sku": "KA1", "suggested": 2.49}], fh)
    ka = status()
    check(ka.stages["priced"][0] and ka.next_page == "changes"
          and ka.next_step == "Write the change file", f"after pricing: {ka.stages}")
    # A batch priced on the Price batches page is read from its own file.
    from cardcropper import house_batch
    pb = house_batch.new_batch({"jobName": "KA", "jobId": "j1", "results": {"cards": [
        {"sku": "KA1", "title": "Card 1/100", "cardName": "Card", "price": "2.49"}]}})
    house_batch.save(house_batch.set_price(pb, "KA1", 499), os.path.join(folder, "pricebatch-KA.json"))
    ka = status()
    check(ka.stages["priced"] == (True, "Ready to push") and ka.files.get("job"),
          f"price batch not read: {ka.stages['priced']}")
    os.remove(os.path.join(folder, "pricebatch-KA.json"))
    with open(os.path.join(folder, "changes-KA.json"), "w", encoding="utf-8") as fh:
        _json.dump({"changes": [{}, {}]}, fh)
    ka = status()
    check(ka.next_page == "push" and "2 change" in ka.stages["changes"][1], ka.stages)


def board_checks(work):
    """The job board: a batch's life from fetched to listed, said only as far as it is known."""
    import json as _json
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import (change_files, claims, cu_jobs, cu_window, eye_grade, folders, grading,
                             house_api, house_batch as hb, pipeline, today, ui, variants)
    from cardcropper.batches_tab import BatchesTab
    root = os.path.join(work, "board")
    downloads = os.path.join(work, "dl")
    os.makedirs(root)
    os.makedirs(downloads)
    folders.save_settings(batches_root=root)

    def job(name, n=2, price="2.49", cond="NM", status=""):
        return {"jobName": name, "jobId": f"id-{name}", "settings": {"tcg": "pokemon english"},
                "results": {"cards": [
                    {"sku": f"{name}{i}", "inventoryId": f"{name}{i}", "title": f"C{i} {i}/100 NM",
                     "cardName": f"C{i}", "variant": "Normal", "condition": cond, "price": price,
                     "status": status, "imageUrls": {}} for i in range(1, n + 1)]}}

    def at(name):
        return {b.name: b for b in pipeline.scan(root)}[name]

    path = cu_jobs.save_job(job("PA"), root=root)
    gpath = os.path.join(root, "PA", "grades-PA.csv")
    check(at("PA").next_page == "grade" and at("PA").kind == "job", f"fetched only: {at('PA')}")
    for s in ("PA1", "PA2"):
        grading.record(gpath, s, grading.Assessment("LP"), "LP", [])
    check(at("PA").next_page == "pricebatch", f"graded: {at('PA').stages}")
    pbp = hb.path_for(path, "PA")

    def price(pence):
        j = variants.load_job(path)
        b = hb.load(pbp) if os.path.exists(pbp) else hb.new_batch(j)
        b, _, _ = hb.merge_job(b, j, change_files.listing_grades(path, j))
        hb.save(hb.set_price(hb.set_price(b, "PA1", pence), "PA2", pence), pbp)
    price(499)
    check(at("PA").next_page == "changes" and at("PA").value == 9.98, f"priced: {at('PA')}")
    cpath, _ = change_files.write(path)
    check(at("PA").next_page == "push" and at("PA").stages["pushed"] == (False, "4 to push"),
          f"written is not pushed: {at('PA').stages}")
    # Saved again unchanged: still the same work. Priced or graded afresh: written too soon.
    hb.save(hb.load(pbp), pbp)
    check(at("PA").next_page == "push", "saving the same work again made it stale")
    price(599)
    check(at("PA").next_page == "changes" and "edited since" in at("PA").stages["changes"][1], "price edited")
    price(499)
    grading.record(gpath, "PA2", grading.Assessment("MP"), "MP", [])
    check(at("PA").next_page == "changes", "a grade keyed since the file was not noticed")
    price(499)
    cpath, _ = change_files.write(path)
    with open(cpath, encoding="utf-8") as fh:
        made = _json.load(fh)["created"]

    def receipt(ok, sent, jobs=(), name="PA", when="2026-12-23T18:00:00Z", **more):
        with open(os.path.join(downloads, "carduploader-jobs-pushed-PA.json"), "w",
                  encoding="utf-8") as fh:
            _json.dump({"kind": "cardcropper-jobs", "jobs": list(jobs), "receipts": [dict(
                {"jobName": name, "changesCreated": made, "at": when, "sent": sent, "of": 2,
                 "ok": ok, "synced": True, "why": "" if ok else "HTTP 500"}, **more)]}, fh)
        return cu_jobs.collect_downloads(root, downloads)
    receipt(False, 1)
    b = at("PA")
    check(b.stopped and b.next_page == "push" and "1 of 2" in b.stages["pushed"][1]
          and b.trouble == "HTTP 500", f"a push that stopped: {b}")
    # Finished, and nothing refetched: the receipt is enough. An older one never wins.
    receipt(True, 2, when="2026-12-23T18:30:00Z")
    check(at("PA").stages["pushed"][0] and at("PA").next_page == "list" and not at("PA").trouble,
          f"pushed: {at('PA')}")
    # Some refused: not pushed, unless CardUploader has them already (the file picked again).
    part = job("PA", price="4.99", cond="LP")
    receipt(True, 1, [part], when="2026-12-23T18:40:00Z", refused=1)
    check(at("PA").next_page == "changes" and at("PA").stages["pushed"] == (False, "1 change(s) not sent"),
          f"a refused card passed for pushed: {at('PA')}")
    part["results"]["cards"][1]["condition"] = "MP"
    receipt(True, 1, [part], when="2026-12-23T18:45:00Z", refused=1)
    check(at("PA").next_page == "list" and not at("PA").trouble, f"already done, not refused: {at('PA')}")
    receipt(True, 2, [job("PA")], when="2026-12-23T18:50:00Z")
    receipt(False, 1, when="2026-12-23T17:00:00Z")
    check(at("PA").stages["pushed"][0], "an older receipt replaced a newer")
    # Two saves in one tick of the clock, at one size: the second is still seen.
    was, seen = os.stat(pbp), pipeline.price_summary(pbp)["print"]
    price(699)
    os.utime(pbp, ns=(was.st_atime_ns, was.st_mtime_ns))
    check(os.stat(pbp).st_size == was.st_size and pipeline.price_summary(pbp)["print"] != seen,
          "an edit in the same tick was missed")
    price(499)
    # A receipt for another change file says nothing about this one; the job's own data does.
    os.remove(cu_jobs.receipt_path("PA", root))
    made = "2020-01-01T00:00:00"
    receipt(True, 2)
    check(not at("PA").stages["pushed"][0], "a receipt for an older file counted")
    now = job("PA", price="4.99")
    now["results"]["cards"][0]["condition"] = "Lightly Played"
    now["results"]["cards"][1]["condition"] = "MP"
    cu_jobs.save_job(now, root=root)
    check(at("PA").stages["pushed"][0], f"CardUploader has it all: {at('PA').stages}")
    price(499)
    check(at("PA").stages["changes"][0], "merging the pushed job made its change file stale")
    for c in now["results"]["cards"]:
        c["status"] = "listed"
    cu_jobs.save_job(now, root=root)
    check(at("PA").next_step == "Done", f"listed: {at('PA').stages}")
    # On HOLD, a card is not waited for.
    now["results"]["cards"][1]["status"] = ""
    cu_jobs.save_job(now, root=root)
    check(at("PA").next_page == "list", "one unlisted")
    grading.record(gpath, "PA2", grading.Assessment("HOLD"), "HOLD", [])
    check(at("PA").stages["listed"][0], "a HOLD card is waited for")
    check(at("PA").next_page == "changes", "put on HOLD since the file was written")
    change_files.write(path)
    check(at("PA").next_step == "Done", f"nothing left to change: {at('PA').stages}")
    # All for sale and never touched here is not work; nor is it hidden once it is begun.
    cu_jobs.save_job(job("OLD", status="listed"), root=root)
    check(at("OLD").next_step == "Done", at("OLD"))

    # The other computer's codes: held for this one, or passed over.
    held, me = {}, claims.computer()

    def get(p):
        return {"claims": [r for r in held.values() if r["job_key"] in p.split("=")[1].split(",")]}

    def post(p, body):
        held.setdefault(body["job_key"], body)
    held["QA"] = {"job_key": "QA", "stage": "grading", "computer": "OTHER"}
    check(claims.hold_codes({"QA": 50, "QB": 50}, get, post, wait=0) == {"QA"} and "QB" not in held,
          "a code in use elsewhere, and nothing held until that is settled")
    check(claims.hold_codes({"QB": 50}, get, post, wait=0) == set() and held["QB"]["computer"] == me,
          "code not held")

    def raced(p, body):
        held[body["job_key"]] = dict(body, computer="OTHER")
    check(claims.hold_codes({"QC": 50}, get, raced, wait=0) == {"QC"}, "both at once")
    for bad in (lambda p, x: None, ):
        try:
            claims.hold_codes({"QD": 50}, get, bad, wait=0)
            check(False, "said a code was held when it was not")
        except ValueError:
            pass
    check(set(claims.fetch([f"N{i}" for i in range(95)], get=lambda p: {"claims": [
        {"job_key": p.count(",") + 1, "stage": "grading"}]})) == {40, 15}, "claims not asked in parts")

    # On screen.
    cu_jobs.save_job(job("PB"), root=root)
    cu_jobs.save_job(job("PC"), root=root)
    from cardcropper.conditioning import settings_dir
    with open(os.path.join(settings_dir(), "carduploader-history.json"), "w", encoding="utf-8") as fh:
        _json.dump({"jobs": [{"jobName": n, "id": f"id-{n}", "cardCount": 50,
                              "listed": n in ("PB", "PZ"),
                              "createdAt": "2026-12-20T10:00:00Z"} for n in ("PA", "PX", "PY", "PZ")]}, fh)
    marked = [b for b in pipeline.scan(root) if b.name == "PB"]
    pipeline.mark_listed(marked, [{"jobId": "id-PB", "jobName": "PB", "listed": True}])
    check(marked[0].next_step == "Done", "a batch marked listed on CardUploader is still to do")
    theirs = [{"job_key": k, "stage": "grading", "computer": "OTHER", "who": "Sam", "state": "working",
               "done_count": 23, "total_count": 50, "updated_at": "2099-01-01T00:00:00Z"}
              for k in ("PX", "PC")]
    opened, written, graded, asked = [], [], [], []
    saved = (today._downloads_waiting, change_files.write_and_offer, eye_grade.EyeGrader,
             messagebox.askokcancel, messagebox.askyesno, messagebox.showinfo, claims.Claim)
    today._downloads_waiting = lambda: ["one"]
    change_files.write_and_offer = lambda parent, jobs: written.append(jobs) or [p for _, p in jobs]
    eye_grade.EyeGrader = lambda *a, **k: graded.append([j["jobName"] for _, j in k["jobs"]])
    messagebox.askokcancel = lambda t, m, **k: asked.append(m) or True
    messagebox.askyesno = lambda t, m, **k: asked.append(m) or False
    messagebox.showinfo = lambda t, m, **k: asked.append(m)
    w = tk.Tk()
    try:
        ui.apply_theme(w)
        page = tk.Frame(w)
        page.pack(fill="both", expand=True)
        bt = BatchesTab(page, actions={"price_many": opened.append, "jobs": lambda: opened.append("jobs"),
                                       "pricebatch": lambda b: opened.append(b.name)},
                        claims_get=lambda p: {"claims": theirs})

        def pump(until):
            end = _time.time() + 15
            while _time.time() < end and not until():
                w.update()
                _time.sleep(0.02)
            check(until(), "the board did not get there")

        def names():
            return [bt.batches[i].name for i in bt.tv.get_children()]

        def show(which):
            bt.show_var.set(which)
            bt._draw()
            return names()
        bt.refresh()
        pump(lambda: bt.by_job and bt.all)
        check("Collect 1" in bt.collect_btn.cget("text"), "downloads not offered")
        check(show("todo") == ["PB"], f"to do: {show('todo')}")
        check(sorted(show("theirs")) == ["PC", "PX"], f"theirs: {show('theirs')}")
        check(show("remote") == ["PY"] and sorted(show("done")) == ["OLD", "PA", "PZ"], f"{show('remote')} {show('done')}")
        check(len(show("all")) == 7 and "2 someone else's" in bt.status.cget("text"), bt.status.cget("text"))
        row = {b.name: i for i, b in bt.batches.items()}
        check("grading by Sam (23 of 50)" in bt.tv.set(row["PX"], "who"), "who")
        # Ticks stay when the row is filtered away, and the buttons act on them all.
        bt._tick([row["PB"], row["PC"], row["PY"]])
        show("todo")
        check(bt.many["price"][0].cget("text") == "Price (3)", bt.many["price"][0].cget("text"))
        bt.price()
        check([os.path.basename(p) for p in opened[-1]] == ["job-PB.json", "job-PC.json"]
              and "PY" in asked[-1], f"price several: {opened} {asked}")
        bt.grade()
        check(graded[-1] == ["PB", "PC"], graded)
        bt.write()
        check([n for n, _ in written[-1]] == ["PB", "PC"], written)
        # The next step is the selected row's alone.
        bt.tv.selection_set(bt.tv.get_children()[0])
        bt.go_next()
        check(graded[-1] == ["PB"] and len(bt.ticked) == 3, f"next step took the ticks: {graded}")
        # Fetch again: with no token, the window that takes one; with one, straight away.
        bt.fetch()
        check(opened[-1] == "jobs", "no token")
        cu_window._TOKEN["value"] = "a=b"
        real = cu_jobs.fetch_job
        cu_jobs.fetch_job = lambda j, token, root=None: cu_jobs.save_job(job(j["name"], status="listed"), root=root)
        try:
            n = len(asked)
            bt.fetch()
            pump(lambda: len(asked) > n and not bt.worker.is_alive())
            check("Fetched 3 of 3" in asked[-1], asked[-1])
            w.update()
            pump(lambda: sorted(show("done")) == ["OLD", "PA", "PB", "PY", "PZ"])   # PC is still Sam's
        finally:
            cu_jobs.fetch_job = real
            cu_window._TOKEN["value"] = ""
    finally:
        (today._downloads_waiting, change_files.write_and_offer, eye_grade.EyeGrader,
         messagebox.askokcancel, messagebox.askyesno, messagebox.showinfo, claims.Claim) = saved
        w.destroy()


def daily_checks(work):
    """The Terapeak queue, CardUploader jobs from Downloads, and the Today list."""
    import json as _json
    from cardcropper import batches, cu_jobs, folders, report, terapeak, today
    root = os.path.join(work, "daily")
    folder = os.path.join(root, "26.11.22 - 001", "cropped")
    os.makedirs(folder)
    b = batches.Batch("KZ", "pokemon", "en", folder,
                      cards=[batches.ManifestCard("KZ1", 1, 1)])
    batches.write_manifest(b, folder)
    folders.save_settings(batches_root=root)

    tp = os.path.join(folder, "terapeak-KZ.csv")
    with open(tp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=report.TERAPEAK_FIELDS + ["extra"])
        w.writeheader()
        w.writerow({"sku": "KZ1", "title": "Lugia 78/124 Fates Collide NM", "current": "4.49",
                    "suggested": "9.99", "reason": "price rise on 2 sale(s)", "extra": "x"})
        w.writerow({"sku": "KZ2", "title": "Aron 44/100", "current": "2.49",
                    "suggested": "", "reason": "no sales"})
    check(terapeak.pending(root) == 2, "two checks should be waiting")
    check("Fates+Collide" in terapeak.research_url("Lugia 78/124 Fates Collide NM")
          and "tabName=SOLD" in terapeak.research_url("x"), "Terapeak link wrong")
    terapeak.save(tp, "KZ1", price=6.49, note="checked")
    rows = report.read_csv(tp)
    check(rows[0]["checked"] == "yes" and rows[0]["terapeak_price"] == "6.49"
          and rows[0]["extra"] == "x", f"check not saved cleanly: {rows[0]}")
    check(terapeak.pending(root) == 1, "one check should be left")
    items = today.items(root)
    check(any("1 Terapeak check" in t for t, _, _ in items), f"Today list: {items}")
    check(any(page == "batches" for _, page, _ in items), "batch steps missing from Today")

    hist = {"jobs": [{"jobName": "KZ", "id": "j-1", "createdAt": "2026-11-22T10:00:00"},
                     {"jobName": "KY", "id": "j-0", "createdAt": "2026-11-20T10:00:00"}]}
    jobs = cu_jobs.jobs_in(hist)
    check([j["name"] for j in jobs] == ["KZ", "KY"] and jobs[0]["id"] == "j-1",
          f"job list wrong: {jobs}")
    check(cu_jobs.destination("KZ", root) == folder, "a job should go beside its manifest")
    path = cu_jobs.fetch_job(jobs[0], "token", root, get=lambda jid, token: {
        "results": {"cards": []}})
    check(path == os.path.join(folder, "job-KZ.json"), path)
    downloads = os.path.join(work, "Downloads")
    os.makedirs(downloads)
    with open(os.path.join(downloads, "job-KY.json"), "w") as fh:
        _json.dump({"jobName": "KY", "jobId": "j-0", "results": {"cards": []}}, fh)
    with open(os.path.join(downloads, "job-application.json"), "w") as fh:
        _json.dump({"something": "else"}, fh)
    moved = cu_jobs.collect_downloads(root, downloads)
    check(len(moved) == 1 and moved[0][1].endswith(os.path.join("KY", "job-KY.json")),
          f"collect wrong: {moved}")
    check(os.path.exists(os.path.join(downloads, "job-application.json")),
          "a file that is not job data must be left alone")
    # Several batches the extension saved as one file: each filed where it belongs.
    several = os.path.join(downloads, "carduploader-jobs-2-batches.json")
    with open(several, "w") as fh:
        _json.dump({"kind": "cardcropper-jobs", "jobs": [
            {"jobName": n, "jobId": f"m-{n}", "results": {"cards": [{"sku": f"{n}1"}]}}
            for n in ("KZ", "KX")]}, fh)
    moved = [t for _, t in cu_jobs.collect_downloads(root, downloads)]
    check(moved == [path, os.path.join(root, "KX", "job-KX.json")], f"several filed wrong: {moved}")
    with open(path) as fh:
        check(_json.load(fh)["jobId"] == "m-KZ", "KZ was not refreshed")
    check(not os.path.exists(several), "the collected file is still in Downloads")


def market_checks(work):
    from cardcropper import market, pricing

    sold = [{"title": "Lugia 78/124 Fates Collide", "price": p, "postage": 0.5,
             "date": f"2026-11-{d:02d}", "url": f"https://ebay.example/{i}",
             "excluded_reason": None}
            for i, (p, d) in enumerate(((3.0, 1), (3.5, 2), (4.0, 3), (4.5, 4), (5.0, 5),
                                        (19.0, 6)))]
    sold.append({"title": "Lugia 78/124 PSA 10", "price": 80, "date": "2026-11-07",
                 "excluded_reason": "graded"})
    p = pricing.price_card("x", "Lugia 78/124 Fates Collide Pokemon NM", sold)
    f = market.figures(p)
    check(f["n"] == 6 and f["excluded"] == 1 and f["max"] == 19.5, f"figures wrong: {f}")
    expensive = market.sale_key(sold[5])
    q = market.reprice(p, {expensive})
    check(q.n_sales == 5 and q.suggested <= p.suggested,
          f"leaving the dear sale out should not raise the price: {q.suggested} vs "
          f"{p.suggested}")
    check(any(s.get("why") == market.LEFT_OUT for s in q.excluded), "not marked as left out")
    back = market.reprice(q, set())
    check(back.suggested == p.suggested and back.n_sales == p.n_sales,
          "putting the sale back should restore the price exactly")
    check(any(s.get("why") == "graded" for s in back.excluded),
          "Comp Finder's own exclusion must survive a reprice")

    # Comp Finder left them all out; a person counts two by hand.
    refused = [dict(x, excluded_reason="number_mismatch") for x in sold[:5]]
    none = pricing.price_card("x", "Raichu sv4a 056", refused)
    check(none.suggested is None and market.reasons(none) == [("number_mismatch", 5)],
          f"reasons wrong: {market.reasons(none)}")
    two = market.reprice(none, set(), counted={market.sale_key(refused[0]),
                                                market.sale_key(refused[1])})
    check(two.n_sales == 2 and two.suggested is not None,
          f"sales counted by hand were not counted: {two.n_sales}")
    again = market.reprice(two, set())
    check(again.n_sales == 0 and again.suggested is None,
          "uncounting should restore Comp Finder's exclusions")

    # All languages: Comp Finder's foreign-language exclusions count, nothing else does.
    mixed = [dict(sold[0], excluded_reason="foreign"),
             dict(sold[1], excluded_reason="not_english"),
             dict(sold[2], excluded_reason="graded"),
             dict(sold[3], excluded_reason=None),
             dict(sold[4], title="Lugia 78/124 Reverse Holo Japanese", excluded_reason="foreign")]
    eng = pricing.price_card("x", "Lugia 78/124 Fates Collide Pokemon NM", mixed)
    check(eng.n_sales == 1, f"English only should count 1, got {eng.n_sales}")
    anyl = market.reprice(eng, set(), language="all")
    check(anyl.n_sales == 3, f"All languages should count 3 (not the graded one, not the "
                             f"other printing), got {anyl.n_sales}: "
                             f"{[s.get('why') for s in anyl.excluded]}")
    back = market.reprice(anyl, set(), language="english")
    check(back.n_sales == 1, "switching back to English only should leave them out again")
    check(market.language_reasons(mixed) == {"foreign", "not_english"},
          f"language reasons wrong: {market.language_reasons(mixed)}")

    # Use this price: Batch & price picks it up for that card and condition only.
    from cardcropper import report
    market.decide("Lugia 78/124 Fates Collide Pokemon NM", "NM", 6.49, p, note="checked")
    check(market.decision_for("Lugia 78/124 Fates Collide Pokemon LP", "NM")["price"] == 6.49,
          "a chosen price should follow the card whatever grade its title ends with")
    check(market.decision_for("Lugia 78/124 Fates Collide", "LP") is None,
          "a chosen price is for one condition")
    job = {"cards": [{"sku": "KA1", "title": "Lugia 78/124 Fates Collide Pokemon NM",
                      "condition": "NM", "price": 4.49},
                     {"sku": "KA2", "title": "Aron 44/100 Crystal Guardians Pokemon NM",
                      "condition": "NM"}]}
    ev = {"KA2": {"status": "ok", "sold": [dict(sold[0], excluded_reason="foreign")] * 5}}
    got = report.price_job(job, "pokemon", evidence=ev, decisions=market.decision_for)
    check(got[0].method == "your price" and got[0].suggested == 6.49
          and got[0].decision == "apply", f"chosen price not used: {got[0]}")
    check(got[1].n_sales == 0, "English-only batch counted foreign sales")
    got = report.price_job(job, "pokemon", evidence=ev, all_languages=True)
    check(got[1].n_sales == 5, f"all-languages batch did not count them: {got[1].n_sales}")
    market.undecide("Lugia 78/124 Fates Collide", "NM")
    check(market.decision_for("Lugia 78/124 Fates Collide", "NM") is None, "undecide failed")

    # Watch list and trend.
    market.watch("Lugia 78/124 Fates Collide", condition="NM", price=4.49)
    check(market.is_watched("Lugia 78/124 Fates Collide LP"), "watch is by card, any grade")
    res = market.check_watch(fetch=lambda cards: {
        c["id"]: {"status": "ok", "sold": [dict(sold[0], price=9.0)] * 6} for c in cards})
    check(len(res) == 1 and res[0][2], f"a jump from £4.49 should count as moved: {res}")
    row = market.watched()[0]
    check(row["previous_price"] == 4.49 and row["last_price"] == res[0][1].suggested,
          f"watch prices not rolled on: {row}")
    check(not market.watch_due(), "just checked, so not due")
    check(not market.moved(2.49, 2.99) and market.moved(2.49, 4.99) and
          market.moved(40.0, 50.0) and not market.moved(40.0, 41.0), "moved() thresholds")
    market.save_search("Lugia 78/124 Fates Collide", {"sold": sold}, p)
    pts = market.trend("Lugia 78/124 Fates Collide NM", "NM")
    check(len(pts) == 2 and "over 2 searches" in market.describe_trend(pts),
          f"trend wrong: {pts}")
    market.unwatch("Lugia 78/124 Fates Collide")
    check(not market.watched(), "unwatch failed")
    market.forget()

    sid = market.save_search("Lugia 78/124", {"sold": sold, "status": "ok"}, p)
    again, ev, row = market.load_search(sid)
    check(row["language"] == "english", "a search's language was not kept")
    check(again.suggested == p.suggested, "a saved search priced differently on reopening")
    check(market.history()[0]["title"] == "Lugia 78/124", "history lost the search")
    market.forget(sid)
    check(not market.history(), "forget left the search")

    path = os.path.join(work, "terapeak.csv")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("Listing title,Sold price,Shipping,Date sold\n")
        fh.write('"Lugia 78/124 Fates Collide","£4.20","£0.85","05/11/2026"\n')
        fh.write('"Lugia 78/124 Fates Collide","£1,004.00","0","2026-11-02"\n')
        fh.write('"","£3.00","0","2026-11-02"\n')
    got, note = market.read_sales_csv(path)
    check(len(got) == 2 and got[0]["price"] == 4.2 and got[0]["postage"] == 0.85
          and got[0]["date"] == "2026-11-05" and got[1]["price"] == 1004.0,
          f"CSV sales read wrong: {got} ({note})")
    # Comp Finder's bare "Not signed in." is a login that has expired: it is
    # recognised, remembered against that cookie, and forgotten for a new one.
    check(market.is_login_error(pricing.CompFinderError("Not signed in.")),
          "'Not signed in.' not recognised as a login problem")
    check(market.is_login_error(pricing.CompFinderError("Comp Finder: HTTP 401")),
          "HTTP 401 not recognised as a login problem")
    check(not market.is_login_error(pricing.CompFinderError("rate limited, try later")),
          "an unrelated Comp Finder error taken for a login problem")
    check(market.login_state() == "none", "no cookie should read as no login")
    os.makedirs(os.path.dirname(pricing.cookie_path()), exist_ok=True)
    with open(pricing.cookie_path(), "w", encoding="utf-8") as fh:
        fh.write("session=old")
    check(market.login_state() == "saved", "a saved cookie should read as saved")
    market.mark_login(rejected=True)
    check(market.login_state() == "rejected", "a refused login was not remembered")
    with open(pricing.cookie_path(), "w", encoding="utf-8") as fh:
        fh.write("session=fresh")
    check(market.login_state() == "saved", "a fresh cookie should clear the refusal")
    os.remove(pricing.cookie_path())

    compfinder_checks()

    # Listing pictures: found under any name in the evidence, else read once
    # from the listing's eBay page and remembered.
    check(market.image_in({"url": "https://www.ebay.co.uk/itm/1", "extra": {
        "pics": ["https://i.ebayimg.com/images/g/abc/s-l140.jpg"]}}) ==
        "https://i.ebayimg.com/images/g/abc/s-l140.jpg", "picture under an odd name missed")
    check(market.image_in({"url": "https://www.ebay.co.uk/itm/1", "title": "x"}) == "",
          "a listing link is not a picture")
    check(market.sized("https://i.ebayimg.com/images/g/abc/s-l140.jpg", 500) ==
          "https://i.ebayimg.com/images/g/abc/s-l500.jpg", "eBay picture not resized")
    pages = []

    def page(url):
        pages.append(url)
        return ('<html><head><meta property="og:image" '
                'content="https://i.ebayimg.com/images/g/xyz/s-l1600.jpg"></head></html>')
    item = "https://www.ebay.co.uk/itm/123"
    check(market.listing_image(item, get=page) ==
          "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg", "og:image not read")
    market.listing_image(item, get=page)
    check(len(pages) == 1, "a listing's page was fetched twice")
    check(market.listing_image("https://www.ebay.co.uk/itm/9", get=lambda u: "<html/>") == "",
          "a page without a picture should give none")
    check(market.listing_image("https://www.ebay.co.uk/itm/9", get=page) == "",
          "a listing that gave no picture should not be asked again within a day")
    # A page that could not be read (eBay's bot check) is not remembered as "no picture".
    def blocked(u):
        raise OSError("HTTP Error 403")
    check(market.listing_image("https://www.ebay.co.uk/itm/77", get=blocked) == "", "blocked page")
    check(market.listing_image("https://www.ebay.co.uk/itm/77", get=page) ==
          "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg", "a blocked read was remembered")
    # A sale's picture: eBay's own answer through Comp Finder first, the page only after.
    check(market.item_id_of("", "https://www.ebay.co.uk/itm/Riolu-BW33/226512345678?hash=x")
          == "226512345678" and market.item_id_of("226512345679") == "226512345679"
          and market.item_id_of("Card 2", "") == "", "item numbers")
    asked = []
    sale = "https://www.ebay.co.uk/itm/226512345678"
    got = market.sale_picture(sale, api=lambda i: asked.append(i) or "https://i.ebayimg.com/api.jpg",
                              get=blocked)
    check(got == "https://i.ebayimg.com/api.jpg" and asked == ["226512345678"], f"api first: {got}")
    market.sale_picture(sale, api=lambda i: asked.append(i) or "", get=blocked)
    check(len(asked) == 1, "a sale's picture was asked for twice")
    got = market.sale_picture("https://www.ebay.co.uk/itm/226512345670", api=lambda i: "",
                              get=page)
    check(got == "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg", "page after the api")
    def down(i):
        raise RuntimeError("Comp Finder: HTTP 404")
    check(market.sale_picture("https://www.ebay.co.uk/itm/226512345671", api=down, get=page)
          == "https://i.ebayimg.com/images/g/xyz/s-l1600.jpg", "an older Comp Finder still falls back")

    url = market.ebay_sold_url("Lugia 78/124 Fates Collide Pokemon NM")
    check("LH_Sold=1" in url and "Pokemon" not in url and "NM" not in url,
          f"sold search URL wrong: {url}")


def cu_jobs_list_checks(work):
    """Jobs opened from outside the Batches folder still appear in the CardUploader page's list."""
    import json as _json
    from cardcropper import cu_jobs
    root_dir = os.path.join(work, "cu-list", "batches")
    inside = os.path.join(root_dir, "001")
    outside = os.path.join(work, "cu-list", "Downloads")
    os.makedirs(inside)
    os.makedirs(outside)
    a = os.path.join(inside, "job-IN.json")
    b = os.path.join(outside, "job-OUT.json")          # opened by hand, outside the folder
    c = os.path.join(outside, "job-NONAME.json")       # saved without a jobName
    d = os.path.join(outside, "job-notajob.json")
    for path, data in ((a, {"jobName": "IN", "jobId": "1"}), (b, {"jobName": "OUT", "jobId": "2"}),
                       (c, {"jobId": "3", "results": {"cards": []}}), (d, {"hello": 1})):
        with open(path, "w", encoding="utf-8") as fh:
            _json.dump(data, fh)
    got = sorted(n for n, _, _ in cu_jobs.local_jobs(root_dir, recent=[b, c, d, a]))
    check(got == ["IN", "NONAME", "OUT"], f"job list wrong: {got}")


def cu_tab_checks(work):
    """The CardUploader page lists saved jobs and shows grades and house prices beside each card."""
    import json as _json
    import time as _time
    import tkinter as tk
    from cardcropper import cu_jobs, folders, grading, ui
    from cardcropper.cu_tab import CardUploaderTab

    root_dir = os.path.join(work, "cu")
    folder = os.path.join(root_dir, "26.11.22 - 001", "cropped")
    os.makedirs(folder)
    cards = [{"sku": f"KU{i}", "title": f"Card {i}", "variant": "Normal", "condition": "NM",
              "price": p, "status": s, "imageUrls": {"front": ""}}
             for i, (p, s) in enumerate((("4.49", "listed"), ("9.99", "listed"),
                                         ("1.99", "processed")), 1)]
    with open(os.path.join(folder, "job-KU.json"), "w", encoding="utf-8") as fh:
        _json.dump({"jobName": "KU", "jobId": "j1", "results": {"cards": cards}}, fh)
    grading.record(os.path.join(folder, "grades-KU.csv"), "KU1", grading.Assessment("NM"),
                   "NM", [])
    with open(os.path.join(folder, "priced-KU.json"), "w", encoding="utf-8") as fh:
        _json.dump([{"sku": "KU1", "suggested": 5.99}, {"sku": "KU2", "suggested": 9.99}], fh)
    folders.save_settings(batches_root=root_dir, recent={})   # earlier checks' jobs off the list
    check([n for n, _, _ in cu_jobs.local_jobs()] == ["KU"], "saved job not found")

    went = []
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack(fill="both", expand=True)
        opened = []
        tab = CardUploaderTab(page, actions={"market": went.append, "labels": opened.append})
        deadline = _time.time() + 10
        while _time.time() < deadline and len(tab.tv.get_children()) < 3:
            root.update()
            _time.sleep(0.05)
        rows = [tab.tv.item(i, "values") for i in tab.tv.get_children()]
        check(len(rows) == 3, f"job cards not shown: {rows}")
        check(rows[0][6] == "NM" and rows[0][7] == "£5.99" and rows[0][8] == "+1.50",
              f"grade / house price / difference wrong: {rows[0]}")
        tab.show_var.set("move")
        tab._fill()
        check(len(tab.tv.get_children()) == 1, "'Price to move' filter wrong")
        tab.show_var.set("all")
        tab.find_var.set("card 3")
        tab._fill()
        check(len(tab.tv.get_children()) == 1, "find did not narrow the list")
        tab.tv.selection_set(tab.tv.get_children()[0])
        tab._to_market()
        check(went == ["Card 3"], f"Sold prices did not send the title: {went}")
        tab._to_labels()
        check(opened == [tab.job_path] and tab.job_path.endswith("job-KU.json"),
              f"Stream labels… did not hand over the job: {opened}")

        # The Stream labels page, opened on that job, lists its graded card.
        from cardcropper.labels_tab import LabelsTab
        lpage = tk.Frame(root)
        lt = LabelsTab(lpage)
        lt.load(tab.job_path)
        deadline = _time.time() + 10
        while _time.time() < deadline and not lt.tv.get_children():
            root.update()
            _time.sleep(0.05)
        lrows = [lt.tv.item(i, "values") for i in lt.tv.get_children()]
        check([r[0] for r in lrows] == ["KU1"] and lrows[0][5] == "NM",
              f"Stream labels did not list the graded card: {lrows}")
        check(lt.make_btn.cget("text") == "Make 1 label", lt.make_btn.cget("text"))
        # Layout…: a change shows on the preview at once and is kept.
        lt.tv.selection_set(lt.tv.get_children()[0])
        lt.layout_dialog()
        root.update()
        lt.adjust = dict(lt.adjust, left=4.0)
        lt._preview()
        check(lt._layout_win is not None and lt._layout_win.winfo_exists(), "layout dialog")
        lt._layout_win.destroy()
        # Multi-select and multi-edit: every card picked, one field set on all.
        lt.ungraded.set(True)
        lt._fill()
        lt.select_all()
        root.update()
        n = len(lt.tv.get_children())
        check(n == 3 and len(lt.tv.selection()) == 3, f"select all: {lt.tv.selection()}")
        check(lt.edit_btn.cget("text") == "Edit 3 labels…", lt.edit_btn.cget("text"))
        lt.set_field("qty", "2")
        deadline = _time.time() + 10
        while _time.time() < deadline and not all(
                lt.tv.item(i, "values")[7] == "2" for i in lt.tv.get_children()):
            root.update()
            _time.sleep(0.05)
        check(all(lt.tv.item(i, "values")[7] == "2" for i in lt.tv.get_children())
              and len(lt.tv.selection()) == 3,
              f"quantity not set on all, or selection lost: "
              f"{[lt.tv.item(i, 'values') for i in lt.tv.get_children()]}")
        # Flaws: the right-click menu's tick adds one to every selected card, and
        # the list's Flaws column shows it.
        lt.set_flaw("creased", True)
        deadline = _time.time() + 10
        while _time.time() < deadline and not all(
                lt.tv.item(i, "values")[6] == "creased" for i in lt.tv.get_children()):
            root.update()
            _time.sleep(0.05)
        check(all(lt.tv.item(i, "values")[6] == "creased" for i in lt.tv.get_children()),
              f"flaw not set on all: {[lt.tv.item(i, 'values') for i in lt.tv.get_children()]}")
        lpage.destroy()

        # Grade by eye: keys save and move on; a regrade replaces; undo; crease rule.
        from cardcropper import eye_grade, library
        folders.save_settings(grader="Tester")
        tab.find_var.set("")
        tab._fill()
        win = eye_grade.EyeGrader(root, tab.job_path, tab.job, start_sku="KU2",
                                  on_change=tab._regraded)
        root.update()
        check(win._card()["sku"] == "KU2", "did not start at the chosen card")
        win.note_var.set("light crease top left")
        win.grade("NM")
        check("KU2" not in win.done and "crease" in str(win.status.cget("text")),
              "an NM with a crease in its note was saved")
        win.note_var.set("")
        win.grade("LP")
        check(win.done["KU2"][0] == "LP" and win._card()["sku"] == "KU3",
              "grade not saved, or did not move to the next ungraded card")
        win.go(1)
        win.grade("MP")                                   # a regrade of KU2
        gpath = eye_grade.grades_file(tab.job_path, tab.job)
        rows = [r for r in grading.read_grades(gpath) if r["sku"] == "KU2"]
        check(len(rows) == 1 and rows[0]["grade"] == "MP" and rows[0]["grader"] == "Tester",
              f"a regrade did not replace the earlier one: {rows}")
        root.update()
        vals = {tab.tv.set(i, "sku"): tab.tv.set(i, "grade") for i in tab.tv.get_children()}
        check(vals.get("KU2") == "MP", f"the CardUploader page did not pick the grade up: {vals}")
        win.focus_set()
        win.undo()
        rows = [r for r in grading.read_grades(gpath) if r["sku"] == "KU2"]
        check(len(rows) == 1 and rows[0]["grade"] == "LP", f"undo did not put LP back: {rows}")
        library.flush()
        check(any(c["sku"] == "KU2" and c["standing"] == "LP" for c in library.cards()),
              "an eye grade did not reach the grade library")
        # An MTG job's grades are filed as MTG — and ones filed as Pokémon are corrected.
        tab.job.setdefault("settings", {})["tcg"] = "mtg"
        check(eye_grade.game_line(tab.job) == ("mtg", "mtg"), "MTG job not read as MTG")
        n = library.relabel(os.path.abspath(gpath), eye_grade.SOURCE, "mtg", "mtg")
        check(n >= 1 and all(c["game"] == "mtg" for c in library.cards() if c["sku"] == "KU2"),
              f"MTG grades not relabelled ({n})")
        win.destroy()

        # Write change file: the eye grades become condition changes.
        from tkinter import messagebox
        said = []
        real = messagebox.askyesno, messagebox.showinfo, messagebox.showerror
        messagebox.askyesno = lambda t, m, **k: said.append(m) or False
        messagebox.showinfo = messagebox.showerror = lambda t, m, **k: said.append(m)
        os.remove(os.path.join(os.path.dirname(tab.job_path), "priced-KU.json"))
        try:
            tab.write_changes()
        finally:
            messagebox.askyesno, messagebox.showinfo, messagebox.showerror = real
        cpath = os.path.join(os.path.dirname(tab.job_path), "changes-KU.json")
        check(os.path.exists(cpath), f"no change file: {said}")
        with open(cpath, encoding="utf-8") as fh:
            ch = _json.load(fh)
        conds = {c["sku"]: c["value"] for c in ch["changes"] if c["field"] == "condition"}
        check(conds.get("KU2") == "LP", f"the eye grade is not in the change file: {ch}")

        # A job opened from outside the Batches folder joins the list and is
        # selected, so it can be picked again later.
        elsewhere = os.path.join(work, "cu-elsewhere")
        os.makedirs(elsewhere)
        other = os.path.join(elsewhere, "job-KX.json")
        with open(other, "w", encoding="utf-8") as fh:
            _json.dump({"jobName": "KX", "jobId": "j9", "results": {"cards": cards}}, fh)
        tab.load(other)
        deadline = _time.time() + 10
        while _time.time() < deadline and "KX" not in [n for n, _, _ in tab.jobs]:
            root.update()
            _time.sleep(0.05)
        root.update()
        check("KX" in [n for n, _, _ in tab.jobs] and "KU" in [n for n, _, _ in tab.jobs],
              f"a job opened from elsewhere is not in the list: {tab.jobs}")
        check(tab.job_var.get().startswith("KX"),
              f"the opened job is not the one selected: {tab.job_var.get()!r}")
    finally:
        root.destroy()


def price_batch_checks(work):
    """The Price batches page prices a job through (a stand-in for) Comp Finder and writes the change file."""
    import json as _json
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import folders, house_api, house_batch, ui
    from cardcropper.price_batch_tab import PriceBatchTab

    root_dir = os.path.join(work, "pb")
    folder = os.path.join(root_dir, "26.12.01 - 001", "cropped")
    os.makedirs(folder)
    cards = [{"sku": f"KP{i}", "title": f"Card{i} {i}/100 Set", "cardName": f"Card{i}",
              "cardnumber": f"{i}/100", "setName": "Set", "variant": "Normal", "condition": "NM",
              "price": "2.49", "status": "listed" if i == 1 else "processed",
              "inventoryId": f"i{i}", "imageUrls": {"front": f"https://scan/{i}.jpg"},
              "databaseImageUrl": f"https://catalog/{i}.jpg", "catalogSku": f"CS-{i}"}
             for i in (1, 2, 3)]
    # KP4 joins a listing already live; KP5 is a second copy of KP1.
    cards.append(dict(cards[0], sku="KP4", catalogSku="CS-LIVE", inventoryId="i4",
                      reuse={"values": {"price": 3.49}}))
    cards.append(dict(cards[0], sku="KP5", inventoryId="i5"))
    job_path = os.path.join(folder, "job-KP.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        _json.dump({"jobName": "KP", "jobId": "jp", "settings": {"tcg": "pokemon english"},
                    "results": {"cards": cards}}, fh)
    folders.save_settings(batches_root=root_dir, recent={})

    def sale(t, p, counted=True):
        s = {"title": t, "price": p, "postage": 0.0, "total": p, "date": "2026-11-20",
             "item_id": t, "url": "https://www.ebay.co.uk/itm/" + t.replace(" ", "-")}
        if not counted:
            s["reason"] = "variantMismatch"
        return s
    answers = {
        "KP1": {"suggested_pence": 499, "n_comps": 6, "decision": "apply", "rule_key": "v1|card1",
                "sales": [sale("Card1 1/100", 4.5)], "excluded": [sale("Card1 1/100 Reverse", 9.0, False)]},
        "KP2": {"suggested_pence": 1299, "n_comps": 2, "decision": "terapeak", "rule_key": "v1|card2",
                "decision_reason": "a rise on 2 sales", "sales": [sale("Card2 2/100", 12.0), sale("Card2 2/100 NM", 14.0)]},
        "KP3": {"error": "timeout", "decision": "hold", "rule_key": "v1|card3"},
    }
    sent = []
    real = house_api.price_cards, house_api.reprice, house_api.list_rules

    def fake_price(cards_, **kw):
        sent.extend(cards_)
        return {c["sku"]: dict(answers[c["sku"]], sku=c["sku"]) for c in cards_}
    house_api.price_cards = fake_price
    house_api.reprice = lambda items: {it["id"]: {"suggested_pence": 1249, "n": len(it["sales"]),
                                                  "method": "lowest"} for it in items}
    house_api.list_rules = lambda: ([], {}, "")
    said = []
    real_mb = messagebox.askyesno, messagebox.showinfo, messagebox.showerror
    messagebox.askyesno = lambda t, m, **k: said.append(m) or False
    messagebox.showinfo = messagebox.showerror = lambda t, m, **k: said.append(m)
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack(fill="both", expand=True)
        tab = PriceBatchTab(page)

        def wait(cond, secs=10):
            deadline = _time.time() + secs
            while _time.time() < deadline and not cond():
                root.update()
                _time.sleep(0.03)
            root.update()
        tab.load(job_path)
        wait(lambda: len(tab.tv.get_children()) == 5)
        check(len(tab.tv.get_children()) == 5, "the job's cards are not listed")
        check(os.path.exists(os.path.join(folder, "pricebatch-KP.json")), "batch not saved beside the job")
        tab.price("unpriced")
        wait(lambda: not tab._busy() and tab.rows[0].get("comps"))
        wait(lambda: "Priced" in str(tab.state_lbl.cget("text")))
        check(len(sent) == 3 and sent[0]["name"] == "Card1" and sent[0]["number"] == "1/100",
              f"fields form not sent: {sent[:1]}")
        st = {tab.tv.set(i, "sku"): tab.tv.set(i, "status") for i in tab.tv.get_children()}
        check(st == {"KP1": "Ready", "KP2": "Check first", "KP3": "Lookup failed",
                     "KP4": "Joins a listing", "KP5": "Another copy"}, f"statuses {st}")
        check(tab.tv.set("KP4", "price") == "joins £3.49" and tab.tv.set("KP5", "price") == "£4.99",
              f"join and copy prices: {tab.tv.set('KP4', 'price')} {tab.tv.set('KP5', 'price')}")

        # The sales behind a check-first price: untick one, the figure is Comp Finder's.
        tab.tv.selection_set("KP2")
        tab.tv.focus("KP2")
        tab._picked_row()
        check(len(tab.sales.get_children()) == 2, "the sales are not listed")
        # The card's pictures, and the selected sale's off its listing page.
        from PIL import Image as _Image
        from cardcropper import market, variant_tab
        asked = []
        real_pics = variant_tab.fetch_image, market.listing_image, market._api_picture
        variant_tab.fetch_image = lambda url: asked.append(url) or _Image.new("RGB", (400, 560))
        market.listing_image = lambda url, **k: "https://i.ebayimg.com/images/g/x/s-l140.jpg"
        market._api_picture = lambda item: ""
        try:
            tab._pics_for = None
            tab._show_card()
            wait(lambda: {"scan", "catalogue"} <= set(tab.photos))
            check(tab.pic_urls["scan"] == "https://scan/2.jpg"
                  and tab.pic_urls["catalogue"] == "https://catalog/2.jpg", f"card pictures {tab.pic_urls}")
            tab.sales.selection_set("s0")
            root.update()
            wait(lambda: "sale" in tab.photos)
            check(tab.pic_urls["sale"] == "https://i.ebayimg.com/images/g/x/s-l500.jpg",
                  f"sale picture {tab.pic_urls.get('sale')} {sorted(tab.photos)} {tab.sales.selection()}")
            for k in ("scan", "catalogue", "sale"):
                check(tab.pics[k].find_all(), f"{k} picture not drawn")
        finally:
            variant_tab.fetch_image, market.listing_image, market._api_picture = real_pics
        tab.sales.selection_set("s1")
        tab.toggle_pick()
        wait(lambda: (tab._row("KP2").get("picks_price") or {}).get("pence") == 1249)
        check(house_batch.comps_shown(tab._row("KP2"))[:3] == (1249, 1, True), "picks not repriced")
        tab.use_picks()
        check(tab._row("KP2")["price"] == 1249 and house_batch.status(tab._row("KP2")) == "checked",
              "use this price")
        # "Then next to check": KP2 is dealt with, so the failed lookup is next,
        # its price box ready to type in.
        root.update()
        check(tab.focus_sku == "KP3" and tab.tv.selection() == ("KP3",),
              f"did not move on to the next card to check: {tab.focus_sku}")
        # focus_lastfor: the widget that has, or will have, the window's focus — the
        # build machine's window is never in front, so focus_get would be None.
        check(root.focus_lastfor() is tab.price_entry, "price box not ready to type in")
        # With nothing else to check it stays put, and says so.
        tab.price_var.set("3.00")
        tab.set_price()
        check(tab.focus_sku == "KP3" and "Nothing left" in tab.state_lbl.cget("text"),
              f"moved with nothing to check: {tab.focus_sku}")
        tab.price_var.set("")
        tab.set_price()

        # A bulk edit only on the selected rows on screen.
        tab.find_var.set("card1")
        root.update()
        tab.tv.selection_set(tab.tv.get_children())
        tab.bulk("ladder")
        check(tab._row("KP1")["price"] == 499 and tab._row("KP2")["price"] == 1249, "bulk overreached")
        tab.find_var.set("")
        root.update()

        # Write change file: Ready and checked go, the failed lookup is held.
        tab.write_changes()
        cpath = os.path.join(folder, "changes-KP.json")
        check(os.path.exists(cpath), f"no change file: {said}")
        with open(cpath, encoding="utf-8") as fh:
            ch = _json.load(fh)
        prices = {c["sku"]: c["value"] for c in ch["changes"] if c["field"] == "price"}
        check(prices == {"KP1": "4.99", "KP2": "12.49", "KP5": "4.99"}, f"change file prices {prices}")
        check(any("held KP3" in m for m in said), f"the held card is not named: {said}")

        # Reopening keeps the work.
        tab.parts = []
        tab.load(job_path)
        wait(lambda: tab.parts)
        check(tab._row("KP2")["price"] == 1249, "work lost on reopening")
    finally:
        house_api.price_cards, house_api.reprice, house_api.list_rules = real
        messagebox.askyesno, messagebox.showinfo, messagebox.showerror = real_mb
        root.destroy()


def eye_variant_checks(work):
    """Grade by eye offers CardUploader's printings and records the one chosen."""
    import json as _json
    import tkinter as tk
    from cardcropper import eye_grade, folders, ui, variants

    folder = os.path.join(work, "ev")
    os.makedirs(folder)
    skus = [{"variant": v, "condition": "Near Mint"} for v in ("Normal", "Reverse Holofoil")]
    cards = [{"sku": "KV1", "title": "Card 1/100", "variant": "Normal", "condition": "NM",
              "status": "listed", "inventoryId": "i1", "skus": skus, "imageUrls": {}},
             {"sku": "KV2", "title": "Card 2/100", "variant": "Holofoil", "condition": "NM",
              "skus": [{"variant": "Holofoil"}], "imageUrls": {}}]
    job = {"jobName": "KV", "jobId": "jv", "results": {"cards": cards}}
    job_path = os.path.join(folder, "job-KV.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        _json.dump(job, fh)
    folders.save_settings(grader="Tester")
    changed = []
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        win = eye_grade.EyeGrader(root, job_path, job, start_sku="KV1",
                                  on_change=lambda: changed.append(1))
        root.update()
        btns = win.variant_btns.winfo_children()
        check([b.cget("text") for b in btns] == ["7  Normal", "8  Reverse Holo"]
              and str(btns[0].cget("style")) == "Accent.TButton", "printings not offered as keys")
        win._key(type("E", (), {"char": "8"})())          # the key, not a click
        check(variants.chosen_variants(job_path, job) == {"KV1": "Reverse Holofoil"} and changed,
              "the choice was not recorded")
        check(str(win.variant_btns.winfo_children()[1].cget("style")) == "Accent.TButton",
              "the chosen printing is not lit")
        check("Switching" in str(win.variant_note.cget("text")), "the switch is not said")
        win._key(type("E", (), {"char": "9"})())          # no third printing: nothing happens
        check(variants.chosen_variants(job_path, job) == {"KV1": "Reverse Holofoil"}, "key 9")
        win.grade("LP")                                    # grading still works after
        check(win.done["KV1"][0] == "LP" and win._card()["sku"] == "KV2", "grade after a variant")
        check([str(b.cget("state")) for b in win.variant_btns.winfo_children()] == ["disabled"],
              "one printing should not be offered")
        win._key(type("E", (), {"char": "7"})())
        check("KV2" not in variants.chosen_variants(job_path, job), "a lone printing was chosen")
        win.go(0)
        check(win.variant_var.get() == "Reverse Holofoil", "the choice is not shown on return")
        win.destroy()
        # The Variants page keeps it, though the card has no special printing to check.
        rows = variants.read_queue(variants.queue_path(job_path, job))
        check([r["sku"] for r in rows] == ["KV1"] and rows[0]["decision"] == "switch", rows)
    finally:
        root.destroy()


def claim_checks(work):
    """Somebody else's live claim warns and asks; saying no opens nothing and claims nothing."""
    import datetime as _dt
    import json as _json
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import claims, eye_grade, folders, ui
    from cardcropper.price_batch_tab import PriceBatchTab

    folder = os.path.join(work, "cl")
    os.makedirs(folder)
    cards = [{"sku": f"KC{i}", "title": f"Card{i} {i}/100", "cardName": f"Card{i}",
              "cardnumber": f"{i}/100", "condition": "NM", "price": "2.49", "imageUrls": {}}
             for i in (1, 2)]
    job = {"jobName": "KC", "jobId": "jc", "results": {"cards": cards}}
    job_path = os.path.join(folder, "job-KC.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        _json.dump(job, fh)
    folders.save_settings(grader="Tester", batches_root=os.path.join(work, "cl"), recent={})
    now = _dt.datetime.now(_dt.timezone.utc).isoformat()
    theirs = {stage: {"job_key": "KC", "stage": stage, "state": "working", "who": "Brother",
                      "computer": "BRO-PC", "done_count": 1, "total_count": 2, "updated_at": now}
              for stage in claims.STAGES}
    sent = []
    api = {"get": lambda p: {"ok": True, "claims": list(theirs.values())},
           "post": lambda p, b: sent.append(b)}
    asked, answer = [], [False]
    real = messagebox.askyesno
    messagebox.askyesno = lambda t, m, **k: asked.append(m) or answer[0]
    root = tk.Tk()
    try:
        ui.apply_theme(root)

        def pump(secs=0.5):
            end = _time.time() + secs
            while _time.time() < end:
                root.update()
                _time.sleep(0.02)

        # Grade by eye: No closes the window and claims nothing.
        win = eye_grade.EyeGrader(root, job_path, job, claims_api=api)
        pump()
        check(asked and "Brother is already grading KC" in asked[0], f"no warning: {asked}")
        check(not win.winfo_exists() and not sent, "said no, yet it opened or claimed")
        # Yes: claimed, grading moves it on, every card graded finishes it.
        answer[0] = True
        win = eye_grade.EyeGrader(root, job_path, job, claims_api=api)
        pump()
        check(win.winfo_exists() and sent and sent[-1]["state"] == "working"
              and sent[-1]["stage"] == "grading" and sent[-1]["total"] == 2, f"not claimed: {sent}")
        win.grade("NM")
        win.claim.sent_at = 0
        win.grade("LP")
        check(sent[-1]["state"] == "done" and sent[-1]["done"] == 2, f"not finished: {sent[-1]}")
        win.close()
        check(sent[-1]["state"] == "done", "closing a finished job released it")
        # A job left part-graded is released with its progress.
        win = eye_grade.EyeGrader(root, job_path, dict(job, results={"cards": cards + [
            dict(cards[0], sku="KC3")]}), claims_api=api)
        pump()
        win.close()
        check(sent[-1]["state"] == "released" and sent[-1]["done"] == 2 and sent[-1]["total"] == 3,
              f"not released: {sent[-1]}")

        # Price batches: No leaves the job unopened; Yes claims it for pricing.
        sent.clear()
        asked.clear()
        answer[0] = False
        page = tk.Frame(root)
        page.pack()
        tab = PriceBatchTab(page)
        tab.claims_api = api
        tab.load(job_path)
        pump(1.5)
        check(asked and "already pricing KC" in asked[-1] and not tab.parts and not sent,
              f"price batch opened over a claim: {asked} {sent}")
        answer[0] = True
        tab.load(job_path)
        pump(1.5)
        check(tab.parts and sent and sent[-1]["stage"] == "pricing"
              and sent[-1]["state"] == "working" and sent[-1]["total"] == 2, f"pricing claim {sent}")
        tab.on_exit()
        check(sent[-1]["state"] == "released", "closing the app did not let go of the job")
        labels = list(tab.job_box.cget("values"))
        check(labels and "grading by Brother (1 of 2)" in labels[0]
              and "pricing by Brother (1 of 2)" in labels[0], f"job list: {labels}")
    finally:
        messagebox.askyesno = real
        root.destroy()


def one_push_checks(work):
    """Grade and set printings from Price batches, priced as you go, and ONE change file carries all three."""
    import json as _json
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import folders, house_api, ui
    from cardcropper.price_batch_tab import PriceBatchTab

    folder = os.path.join(work, "op")
    os.makedirs(folder)
    skus = [{"variant": v, "condition": c, "sku": 100 + i * 10 + j}
            for i, v in enumerate(("Normal", "Reverse Holofoil"))
            for j, c in enumerate(("Near Mint", "Lightly Played"))]
    cards = [{"sku": f"KO{i}", "title": f"Card{i} {i}/100 Set Pokemon LP", "cardName": f"Card{i}",
              "cardnumber": f"{i}/100", "setName": "Set", "variant": "Normal", "condition": "LP",
              "price": "2.49", "inventoryId": f"i{i}", "skus": skus, "imageUrls": {}}
             for i in (1, 2)]
    job = {"jobName": "KO", "jobId": "jo", "settings": {"tcg": "pokemon english"},
           "results": {"cards": cards}}
    job_path = os.path.join(folder, "job-KO.json")
    with open(job_path, "w", encoding="utf-8") as fh:
        _json.dump(job, fh)
    folders.save_settings(grader="Tester", batches_root=folder, recent={})
    priced, titles = [], []
    real = house_api.price_cards, house_api.list_rules

    def fake_price(cs, **kw):
        priced.append([(c["sku"], c["condition"], c["variant"]) for c in cs])
        titles.append([c["title"] for c in cs])
        return {c["sku"]: {"sku": c["sku"], "suggested_pence": 599 if c["condition"] == "NM" else 499,
                           "n_comps": 6, "decision": "apply", "sales": [], "rule_key": "v1|x"}
                for c in cs}
    house_api.price_cards = fake_price
    house_api.list_rules = lambda: ([], {}, "")
    said = []
    real_mb = messagebox.askyesno, messagebox.showinfo, messagebox.showerror
    messagebox.askyesno = lambda t, m, **k: said.append(m) or False
    messagebox.showinfo = messagebox.showerror = lambda t, m, **k: said.append(m)
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack()
        tab = PriceBatchTab(page)
        tab.claims_api = {"get": lambda p: {"ok": True, "claims": []}, "post": lambda p, b: None}

        def wait(cond, secs=10):
            end = _time.time() + secs
            while _time.time() < end and not cond():
                root.update()
                _time.sleep(0.02)
            root.update()
        tab.load(job_path)
        wait(lambda: tab.parts)
        tab.price("unpriced")
        wait(lambda: not tab._busy() and all(r.get("comps") for r in tab.rows))
        check(priced[0] == [("KO1", "LP", "Normal"), ("KO2", "LP", "Normal")], priced)

        # Grade KO1 as NM and switch KO2 to reverse holo, in Grade by eye opened here.
        tab.focus_sku = "KO1"
        tab.grade_by_eye()
        root.update()
        from cardcropper.eye_grade import EyeGrader
        win = next(w for w in root.winfo_children() if isinstance(w, EyeGrader))
        win.grade("NM")                                   # KO1 → NM, moves to KO2
        win.set_variant("Reverse Holofoil")
        win.grade("LP")
        win.close()
        wait(lambda: len(priced) >= 2 and not tab._busy()
             and all(r.get("comps") for r in tab.rows), 15)
        check(sorted(priced[-1]) == [("KO1", "NM", "Normal"), ("KO2", "LP", "Reverse Holofoil")],
              f"not priced again as graded / re-printed: {priced}")
        st = {tab.tv.set(i, "sku"): (tab.tv.set(i, "cond"), tab.tv.set(i, "title")) for i in tab.tv.get_children()}
        check(st["KO1"][0] == "LP→NM" and st["KO1"][1] == "Card1 1/100 Set Pokemon NM  ✎"
              and st["KO2"][1] == "Card2 2/100 Set Pokemon Reverse Holofoil LP  ✎", f"marks {st}")
        check(sorted(titles[-1]) == ["Card1 1/100 Set Pokemon NM",
                                     "Card2 2/100 Set Pokemon Reverse Holofoil LP"],
              f"not searched by the title it will have: {titles}")
        check("1 condition change(s) and 1 printing change(s)" in tab.summary.cget("text"),
              tab.summary.cget("text"))

        # One change file: the condition, the printing and both prices.
        tab.write_changes()
        with open(os.path.join(folder, "changes-KO.json"), encoding="utf-8") as fh:
            ch = _json.load(fh)["changes"]
        got = sorted((c["sku"], c["field"], c["value"]) for c in ch)
        check(got == [("KO1", "condition", "NM"), ("KO1", "price", "5.99"),
                      ("KO2", "price", "4.99"), ("KO2", "variant", "Reverse Holofoil")], got)
    finally:
        house_api.price_cards, house_api.list_rules = real
        messagebox.askyesno, messagebox.showinfo, messagebox.showerror = real_mb
        root.destroy()


def several_batches_checks(work):
    """Several jobs as one list, one grading run and one file to push — each keeping its own files."""
    import json as _json
    import threading
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import claims, cu_jobs, eye_grade, folders, house_api, house_batch, pipeline, price_batch_tab, ui
    from cardcropper.price_batch_tab import PriceBatchTab

    def make(code, sub=None):
        folder = os.path.join(work, "sev", sub or code)
        os.makedirs(folder, exist_ok=True)
        cards = [{"sku": f"{code}{i}", "title": f"Card{i} {i}/100 {code} Pokemon NM", "cardName": f"Card{i}",
                  "cardnumber": f"{i}/100", "setName": code, "variant": "Normal", "condition": "NM",
                  "price": "2.49", "inventoryId": f"{code}-i{i}", "imageUrls": {},
                  "skus": [{"variant": "Normal", "condition": "Near Mint"}]} for i in (1, 2)]
        path = os.path.join(folder, f"job-{code}.json")
        with open(path, "w", encoding="utf-8") as fh:
            _json.dump({"jobName": code, "jobId": f"id-{code}", "settings": {"tcg": "pokemon english"},
                        "results": {"cards": cards}}, fh)
        return path
    a, b, c = make("SA"), make("SB"), make("SC")
    twin = make("SA", "twin")
    root_dir = os.path.join(work, "sev")
    folders.save_settings(grader="Tester", batches_root=root_dir, recent={})
    for path, code in ((a, "SA"), (b, "SB"), (c, "SC"), (twin, "SA")):
        check(os.path.exists(path), code)

    gate, asked = threading.Event(), []
    gate.set()
    real = house_api.price_cards, house_api.list_rules

    def fake_price(cs, **kw):
        asked.append({x["sku"]: x["condition"] for x in cs})
        gate.wait(10)
        return {x["sku"]: {"sku": x["sku"], "suggested_pence": 999 if x["condition"] == "NM" else 499,
                           "n_comps": 6, "decision": "apply", "sales": [], "rule_key": "v1|x"} for x in cs}
    house_api.price_cards = fake_price
    house_api.list_rules = lambda: ([], {}, "")
    said, answers = [], {}
    real_mb = messagebox.askyesno, messagebox.showinfo, messagebox.showerror
    messagebox.askyesno = lambda t, m, **k: said.append(m) or answers.get(t, False)
    messagebox.showinfo = messagebox.showerror = lambda t, m, **k: said.append(m)
    sent = []
    held = []          # claims somebody else has
    api = {"get": lambda p: {"ok": True, "claims": held}, "post": lambda p, x: sent.append(x)}

    def states(stage):
        out = {}
        for x in sent:
            if x["stage"] == stage:
                out[x["job_key"]] = x["state"]
        return out
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack()
        tab = PriceBatchTab(page)
        tab.claims_api = api

        def wait(cond, what, secs=10):
            end = _time.time() + secs
            while _time.time() < end and not cond():
                root.update()
                _time.sleep(0.02)
            root.update()
            check(cond(), f"never happened: {what}; {tab.state_lbl.cget('text')} {said}")

        tab.load_many([a, b, c, a])
        wait(lambda: len(tab.parts) == 3, "three batches open")
        check(len(tab.tv.get_children()) == 6 and "batch" in tab.tv["displaycolumns"]
              and tab.tv.set("SB1", "batch") == "SB", "not one list with a Batch column")
        check("SA + SB + SC" in tab.summary.cget("text") and "3 batches" in tab.job_box.get(),
              tab.job_box.get())
        check(states("pricing") == {"SA": "working", "SB": "working", "SC": "working"}, f"claims {sent}")

        # An edit lands only in the batch that holds the card.
        before = open(tab.parts[0].batch_path, encoding="utf-8").read()
        tab.focus_sku = "SB2"
        tab._show_card()
        tab.price_var.set("7.49")
        tab.set_price()
        saved = {r["sku"]: r["price"] for r in house_batch.load(tab.parts[1].batch_path)["rows"]}
        check(saved == {"SB1": None, "SB2": 749}, f"SB saved {saved}")
        check(open(tab.parts[0].batch_path, encoding="utf-8").read() == before, "SA's file was touched")

        # A card graded while its price is on the way is never given the other
        # condition's price: it is asked again. And typing is not wiped by answers.
        gate.clear()
        tab.price("unpriced")
        wait(lambda: asked, "pricing began")
        check(asked[0] == {s: "NM" for s in ("SA1", "SA2", "SB1", "SB2", "SC1", "SC2")}, asked)
        run = [(p.path, p.job) for p in tab.parts]
        win = eye_grade.EyeGrader(root, a, tab.parts[0].job, on_change=tab._graded_elsewhere,
                                  claims_api=api, jobs=run)
        for _ in range(20):
            root.update()
            _time.sleep(0.02)
        check("SA (1 of 3)" in win.progress.cget("text"), win.progress.cget("text"))
        win.grade("MP")                                      # SA1
        win.grade("NM")                                      # SA2 — the last of SA
        check(win.run.name == "SB" and win._card()["sku"] == "SB1", "did not run on into SB")
        check("SA: all graded" in win.status.cget("text"), win.status.cget("text"))
        win.undo()                                          # back over the join
        check(win.run.name == "SA" and win._card()["sku"] == "SA2" and "SA2" not in win.done,
              "undo did not go back into SA")
        win.grade("NM")
        for _ in range(10):
            root.update()
            _time.sleep(0.02)
        win.grade("LP")                                      # SB1
        win._nav(1)                                         # SB2 skipped: over the edge to SC
        check(win.run.name == "SC" and win.index == 0, "→ at the end did not go to SC")
        check(states("grading")["SA"] == "done" and states("grading")["SB"] == "released",
              f"grading claims {states('grading')}")
        win._nav(-1)
        check(win._card()["sku"] == "SB2", "← did not go back to SB")
        for code, want in (("SA", {"SA1": "MP", "SA2": "NM"}), ("SB", {"SB1": "LP"})):
            got = {s: g for s, (g, _) in eye_grade.eye_grades(
                os.path.join(root_dir, code, f"grades-{code}.csv")).items()}
            check(got == want, f"{code}'s grades file {got}")
        win.close()
        tab.pick_up_changes()
        check(tab.again == {"SA1", "SB1"}, f"to ask again: {tab.again}")
        tab.focus_sku = "SC1"
        tab.tv.selection_set("SC1")
        root.update()
        gate.set()
        wait(lambda: len(asked) >= 2 and not tab._busy() and all(r.get("comps") for r in tab.rows),
             "graded cards priced again")
        check(asked[1] == {"SA1": "MP", "SB1": "LP"} and len(asked) == 2, f"asked {asked}")
        got = {r["sku"]: r["price"] for r in tab.rows}
        check(got == {"SA1": 499, "SA2": 999, "SB1": 499, "SB2": 749, "SC1": 999, "SC2": 999}, f"prices {got}")

        tab.price_entry.focus_set()
        tab.price_var.set("12.")
        answer = {"SA1": {"sku": "SA1", "suggested_pence": 549, "n_comps": 6, "decision": "apply"}}
        tab._event("answers", (answer, {}, 1, 1))
        root.update()
        check(tab.price_var.get() == "12.", f"an answer wiped what was being typed: {tab.price_var.get()}")
        check(tab._row("SA1")["price"] == 549, "the answer did not land")

        # Settings: a box changes every batch, and asks once.
        answers["Which sales count"] = True
        tab.parts[0].batch = house_batch.set_settings(tab.parts[0].batch, any_language=True)
        check(tab._show_settings() and not tab.any_lang.get(), "a mixed setting read as on")
        tab.overseas.set(True)
        tab._settings_changed()
        check([(p.batch["settings"]["any_language"], p.batch["settings"]["overseas"]) for p in tab.parts]
              == [(True, True), (False, True), (False, True)], "one box moved the other")
        tab.price("unpriced")
        wait(lambda: not tab._busy() and all(r.get("comps") for r in tab.rows), "priced again")
        check(tab._row("SB2")["price"] == 749, "a typed price was lost")

        # One press: a change file beside each job, and one file holding them all.
        said.clear()
        tab.write_changes()
        for code in ("SA", "SB", "SC"):
            check(os.path.exists(os.path.join(root_dir, code, f"changes-{code}.json")), f"no {code} file: {said}")
        with open(os.path.join(root_dir, house_batch.TOGETHER_FILE), encoding="utf-8") as fh:
            together = _json.load(fh)
        check([f["jobId"] for f in together["files"]] == ["id-SA", "id-SB", "id-SC"], "not all in one file")
        got = {(x["sku"], x["field"]): x["value"] for x in together["files"][0]["changes"]}
        check(got == {("SA1", "condition"): "MP", ("SA1", "price"): "4.99", ("SA2", "price"): "9.99"}, got)
        check(house_batch.TOGETHER_FILE in said[-1], f"the file to pick is not named: {said}")
        check(set(states("pricing").values()) == {"done"}, f"not all finished: {states('pricing')}")
        check({n for n, _, _ in cu_jobs.local_jobs(root_dir)} == {"SA", "SB", "SC"},
              "the pushed file was read as a job")
        pipeline.scan(root_dir)

        # Fewer batches: the ones left are let go. Two jobs with one SKU are not mixed.
        tab.load_many([b, c])
        wait(lambda: [p.name for p in tab.parts] == ["SB", "SC"], "two left open")
        tab.load_many([a, twin])
        wait(lambda: len(tab.parts) == 1 and "has SKUs that SA has too" in tab.state_lbl.cget("text"),
             "the clash refused")
        check("batch" not in tab.tv["displaycolumns"], "Batch column shown for one batch")

        # A run skips a job somebody else is grading, on a No.
        os.remove(os.path.join(root_dir, "SA", "grades-SA.csv"))
        import datetime as _dt
        held.append({"job_key": "SB", "stage": "grading", "state": "working", "who": "Brother",
                     "computer": "BRO-PC", "done_count": 0, "total_count": 2,
                     "updated_at": _dt.datetime.now(_dt.timezone.utc).isoformat()})
        win = eye_grade.EyeGrader(root, a, run[0][1], claims_api=api, jobs=run)
        win.grade("NM")
        win.grade("NM")
        check(win.run.name == "SB", "SB not reached")
        wait(lambda: win.run.name == "SC", "SB left to its grader")
        win.grade("NM")
        win.grade("NM")
        check("Every batch is graded" in win.status.cget("text") or win.run.name == "SC",
              win.status.cget("text"))
        win._nav(-1)
        win._nav(-1)
        check(win.run.name == "SA", "← went into the refused job")
        win.close()
        # The picker: click to tick, opened by name order.
        real_wait = price_batch_tab.JobsDialog.wait_window
        price_batch_tab.JobsDialog.wait_window = lambda self: (
            self.toggle("0"), self.toggle("1"), self.toggle("1"), self.toggle("2"), self._ok())
        try:
            jobs = [("S10", "p10", 0), ("S3", "p3", 0), ("S2", "p2", 0)]
            got = price_batch_tab.JobsDialog(tab, jobs, []).result
        finally:
            price_batch_tab.JobsDialog.wait_window = real_wait
        check(got == ["p2", "p10"], f"picked {got}")
        check(claims.job_key("SA") == "SA", "")
    finally:
        gate.set()
        house_api.price_cards, house_api.list_rules = real
        messagebox.askyesno, messagebox.showinfo, messagebox.showerror = real_mb
        root.destroy()


def repeat_card_checks(work):
    """The same card in two open batches is asked about once, shown once, and priced in both files."""
    import json as _json
    import time as _time
    import tkinter as tk
    from cardcropper import change_files, folders, house_api, house_batch as hb, ui
    from cardcropper.price_batch_tab import PriceBatchTab

    def make(code, names):
        folder = os.path.join(work, code)
        os.makedirs(folder)
        cards = [{"sku": f"{code}{i}", "title": f"{n} 1/100 Set Pokemon LP", "cardName": n,
                  "cardnumber": "1/100", "setName": "Set", "variant": "Normal", "condition": "LP",
                  "price": "2.49", "inventoryId": f"{code}-{i}", "imageUrls": {}}
                 for i, n in enumerate(names, 1)]
        path = os.path.join(folder, f"job-{code}.json")
        with open(path, "w", encoding="utf-8") as fh:
            _json.dump({"jobName": code, "jobId": f"id-{code}", "settings": {"tcg": "pokemon english"},
                        "results": {"cards": cards}}, fh)
        return path
    a, b = make("TA", ["Klinklang", "Zacian"]), make("TB", ["Klinklang", "Scizor"])
    folders.save_settings(grader="Tester", batches_root=work, recent={})
    asked = []
    real = house_api.price_cards, house_api.list_rules

    def fake_price(cs, **kw):
        asked.append(sorted(c["sku"] for c in cs))
        return {c["sku"]: {"sku": c["sku"], "suggested_pence": 399, "n_comps": 2, "rule_key": "v1|x",
                           "decision": "manual", "sales": []} for c in cs}
    house_api.price_cards, house_api.list_rules = fake_price, lambda: ([], {}, "")
    grades = {}
    real_grades = change_files.listing_grades
    change_files.listing_grades = lambda p, j: dict(grades)
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        tab = PriceBatchTab(root)
        tab.claims_api = {"get": lambda p: {"ok": True, "claims": []}, "post": lambda p, x: None}

        def wait(cond, what):
            end = _time.time() + 10
            while _time.time() < end and not cond():
                root.update()
                _time.sleep(0.02)
            root.update()
            check(cond(), f"never happened: {what}; {tab.state_lbl.cget('text')}")

        def opened(*paths):
            tab.parts = []
            tab.load_many(list(paths))
            wait(lambda: len(tab.parts) == len(paths), "open")

        def filed(code):
            return {r["sku"]: r["price"] for r in hb.load(os.path.join(work, code, f"pricebatch-{code}.json"))["rows"]}

        def sent(code):
            batch = hb.load(os.path.join(work, code, f"pricebatch-{code}.json"))
            return {c["sku"]: c["value"] for c in hb.price_changes(batch)[0]}
        opened(a, b)
        tab.price("unpriced")
        wait(lambda: not tab._busy() and filed("TB")["TB2"] == 399, "priced")
        check(asked == [["TA1", "TA2", "TB2"]], f"asked {asked}")
        check([r["sku"] for r in tab.rows if hb.status(r) == "thin"] == ["TA1", "TA2", "TB2"], "repeat to check")
        check(tab.tv.set("TB1", "decision") == "Same as TA1" and tab.tv.set("TB1", "status") == "Another copy",
              tab.tv.item("TB1"))
        check(filed("TA") == {"TA1": 399, "TA2": 399} and filed("TB") == {"TB1": 399, "TB2": 399}, "files")
        check(not sent("TB"), "an unchecked price was sent")

        # Checked or typed once, it is so in both files; typed on the copy, it goes on the first.
        tab.auto_next.set(False)
        tab._edit(lambda x: hb.mark_checked(x, ["TA1"]))
        check(sent("TA") == {"TA1": "3.99"} and sent("TB") == {"TB1": "3.99"}, f"{sent('TA')} {sent('TB')}")
        tab.focus_sku = "TB1"
        tab._show_card()
        check("in TA: the same card" in tab.facts.cget("text"), tab.facts.cget("text"))
        tab.price_var.set("5.49")
        tab.set_price()
        check(tab._row("TA1")["price"] == 549 and filed("TB")["TB1"] == 549, "typed on the copy")
        tab.price_var.set("")
        tab.set_price()
        check(filed("TA")["TA1"] is None and filed("TB")["TB1"] is None, "cleared in one only")
        tab.price_var.set("5.49")
        tab.set_price()

        # The same batch on its own has everything it needs.
        opened(b)
        check(tab._row("TB1")["price"] == 549 and hb.status(tab._row("TB1")) == "checked", tab._row("TB1"))
        # Priced differently by you on its own: neither is overwritten.
        tab.focus_sku = "TB1"
        tab._show_card()
        tab.price_var.set("6.49")
        tab.set_price()
        opened(a, b)
        check(not tab.twins and filed("TA")["TA1"] == 549 and filed("TB")["TB1"] == 649, "a typed price was lost")
        tab.focus_sku = "TB1"
        tab._show_card()
        tab.price_var.set("5.49")
        tab.set_price()
        opened(a, b)
        check(tab.twins == {"TB1": "TA1"}, tab.twins)

        # Graded differently they are two cards: the price set for the other does not stay.
        asked.clear()
        grades["TB1"] = "HP"
        tab.pick_up_changes()
        check(not tab.twins and tab._row("TB1")["price"] is None, tab._row("TB1"))
        wait(lambda: not tab._busy() and tab._row("TB1")["price"] == 399, "priced for its own grade")
        check(asked == [["TB1"]] and filed("TA")["TA1"] == 549, f"asked {asked}")
        # And graded alike again, one follows the other, with nothing to ask.
        grades["TA1"] = "HP"
        tab.pick_up_changes()
        wait(lambda: not tab._busy(), "settled")
        check(len(tab.twins) == 1, tab.twins)
    finally:
        change_files.listing_grades = real_grades
        house_api.price_cards, house_api.list_rules = real
        root.destroy()


def cu_several_checks(work):
    """The CardUploader page grades and writes several ticked jobs, and holds a price gone stale."""
    import json as _json
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import cu_jobs, eye_grade, folders, house_batch as hb, price_batch_tab, ui, variants
    from cardcropper.cu_tab import CardUploaderTab
    paths = {}
    for code in ("UA", "UB", "UC"):
        os.makedirs(os.path.join(work, code))
        paths[code] = os.path.join(work, code, f"job-{code}.json")
        with open(paths[code], "w", encoding="utf-8") as fh:
            _json.dump({"jobName": code, "jobId": f"id-{code}", "settings": {"tcg": "pokemon english"},
                        "results": {"cards": [
                            {"sku": f"{code}{i}", "title": f"Card{i} {i}/100 NM", "cardName": f"Card{i}",
                             "variant": "Normal", "condition": "NM", "price": "2.49", "imageUrls": {},
                             "inventoryId": f"{code}{i}", "skus": [{"variant": "Normal"}]}
                            for i in (1, 2)]}}, fh)
    folders.save_settings(grader="Tester", batches_root=work, recent={})
    # UA was priced at NM.
    job = variants.load_job(paths["UA"])
    b = hb.apply_results(hb.new_batch(job), {f"UA{i}": {"suggested_pence": 2099, "n_comps": 9,
                                                         "decision": "apply"} for i in (1, 2)})
    pb = hb.save(b, hb.path_for(paths["UA"], "UA"))
    kept = open(pb, encoding="utf-8").read()
    said = []
    real_mb = messagebox.askyesno, messagebox.showinfo, messagebox.showerror
    messagebox.askyesno = messagebox.showinfo = messagebox.showerror = \
        lambda t, m, **k: said.append(m) or False
    real_wait = price_batch_tab.JobsDialog.wait_window
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack()
        tab = CardUploaderTab(page)
        tab.jobs = cu_jobs.local_jobs(work)
        tab.job_path = ""

        def tick(*codes):
            def pick(dlg):
                for i, (n, _, _) in enumerate(dlg.jobs):
                    if (n in codes) != (str(i) in dlg.on):
                        dlg.toggle(str(i))
                dlg._ok()
            price_batch_tab.JobsDialog.wait_window = pick
        tick("UB", "UA")
        tab.grade_several()
        root.update()
        win = next(w for w in root.winfo_children() if isinstance(w, eye_grade.EyeGrader))
        check([r.name for r in win.runs] == ["UA", "UB"] and win._card()["sku"] == "UA1", "the run")
        win.claims_api = {"get": lambda p: {}, "post": lambda p, x: None}
        for g in ("MP", "NM", "LP", "NM"):
            win.grade(g)
        win.close()

        tick("UA", "UB", "UC")
        tab.write_several()
        with open(os.path.join(work, hb.TOGETHER_FILE), encoding="utf-8") as fh:
            files = _json.load(fh)["files"]
        got = {f["jobId"]: {(c["sku"], c["field"]): c["value"] for c in f["changes"]} for f in files}
        # UA1 was priced as NM and is now MP: its condition goes, its price is held.
        check(got == {"id-UA": {("UA1", "condition"): "MP", ("UA2", "price"): "20.99"},
                      "id-UB": {("UB1", "condition"): "LP"}}, f"together {got}")
        check(hb.TOGETHER_FILE in said[-1] and "left out: no grades" in said[-1], f"said {said}")
        check(open(pb, encoding="utf-8").read() == kept, "the Price batches file was rewritten")

        # Only one with anything in it: its own file is the one to pick.
        tick("UB", "UC")
        tab.write_several()
        check("changes-UB.json" in said[-1] and hb.TOGETHER_FILE not in said[-1], said[-1])
        tick("UC")
        tab.write_several()
        check("Nothing to write yet" in said[-1], said[-1])
    finally:
        price_batch_tab.JobsDialog.wait_window = real_wait
        messagebox.askyesno, messagebox.showinfo, messagebox.showerror = real_mb
        root.destroy()


def push_safety_checks(work):
    """HOLD in the change file, codes given once, the £15+ reminder, grades on the other computer."""
    import contextlib
    import io
    import json as _json
    import time as _time
    import tkinter as tk
    from tkinter import messagebox
    from cardcropper import (change_files, claims, cli_ops, cu_jobs, folders, grading,
                             house_batch as hb, today, ui, variants)
    from cardcropper.conditioning import settings_dir
    from cardcropper.price_batch_tab import PriceBatchTab
    folder = os.path.join(work, "WA")
    os.makedirs(folder)
    folders.save_settings(batches_root=work, recent={})
    path = os.path.join(folder, "job-WA.json")
    with open(path, "w", encoding="utf-8") as fh:
        _json.dump({"jobName": "WA", "jobId": "wa", "settings": {"tcg": "pokemon english"},
                    "results": {"cards": [
                        {"sku": f"WA{i}", "title": f"Card{i} {i}/100 NM", "cardName": f"Card{i}",
                         "variant": "Normal", "condition": "NM", "price": "2.49", "imageUrls": {},
                         "inventoryId": f"WA{i}", "skus": []} for i in (1, 2, 3)]}}, fh)
    gpath = os.path.join(folder, "grades-WA.csv")
    grading.record(gpath, "WA1", grading.Assessment("HOLD"), "HOLD", [])
    with open(os.path.join(folder, "variant-queue-WA.csv"), "w", encoding="utf-8") as fh:
        fh.write("sku,decision\nWA2,HOLD\n")
    b = hb.new_batch(variants.load_job(path))
    b = hb.apply_results(b, {f"WA{i}": {"suggested_pence": 2999, "n_comps": 9, "decision": "apply"}
                             for i in (1, 2, 3)})
    hb.save(b, hb.path_for(path, "WA"))
    cpath, said = change_files.write(path)
    with open(cpath, encoding="utf-8") as fh:
        got = [(c["sku"], c["field"]) for c in _json.load(fh)["changes"]]
    check(got == [("WA3", "price")] and "On HOLD, nothing sent (do not list these): WA1, WA2" in said,
          f"held cards sent: {got} {said}")
    n = [t for t, page, _ in today.items(work) if "check in hand" in t and page == "pricebatch"]
    check(n and n[0].startswith("3 NM"), f"£15+ reminder: {today.items(work)}")

    # Batch codes: the same old history, asked twice, gives different codes.
    hist = os.path.join(work, "history.json")
    with open(hist, "w", encoding="utf-8") as fh:
        _json.dump({"jobs": [{"jobName": "WB", "id": "1"}]}, fh)

    def make(name, *more):
        d = os.path.join(work, name)
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "0001_1_front.jpg"), "wb").close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                cli_ops.batch_cmd([d, "--game", "pokemon", "--no-checks", *more])
            except (SystemExit, ValueError) as exc:
                return str(exc)
        return sorted(f for f in os.listdir(d) if f.startswith("manifest-") and f.endswith(".json"))
    check(make("s1", "--history", hist) == ["manifest-WC.json"], "first code")
    check(make("s2", "--history", hist) == ["manifest-WD.json"], "a code was given out twice")
    check("already made into batch(es) WC" in make("s1", "--history", hist), "a folder made twice")
    check(make("s1", "--history", hist, "--codes", "WC") == ["manifest-WC.json"], "remade under its own code")
    check("already used" in make("s3", "--history", hist, "--codes", "WD"), "another folder's code taken")
    shutil.rmtree(os.path.join(work, "s2"))
    os.utime(hist, (_time.time() - 3 * 86400,) * 2)
    check("3 day(s) old" in make("s5", "--history", hist), "codes picked from an old history")
    os.utime(hist)
    # Only the latest batch, as /jobs/history answers now: refused, and never over a full list.
    from cardcropper import batches, carduploader_api
    one = [{"id": "x", "jobId": "x", "jobName": "OX - Pokemon English", "listed": True,
            "settings": {"tcg": "pokemon english", "sku_prefix": "OX"}, "results": {"totalCards": 50}}]
    partial = os.path.join(work, "carduploader-history.json")
    with open(partial, "w", encoding="utf-8") as fh:
        _json.dump(one, fh)
    check("only your latest batch" in make("s6", "--history", partial), "codes picked from one batch")
    # Every page is read; a short list is an error. A renamed batch's code still counts.
    every = [dict(one[0], id=f"i{i}", jobId=f"i{i}", jobName=f"Lot {i}",
                  settings={"tcg": "pokemon english", "sku_prefix": "PJ" if i == 70 else "OX"})
             for i in range(120)]

    def pages(of):
        def get(p):
            n = int(p.split("&page=")[1])
            return {"jobs": every[(n - 1) * 50:n * 50], "totals": {"batches": of}}
        return get
    whole = carduploader_api.history(get=pages(120))
    check(len(whole["jobs"]) == 120 and batches.next_codes(batches.job_names(whole), "pokemon") == ["PK"],
          "history pages")
    try:
        carduploader_api.history(get=pages(121))
        check(False, "a short list passed for all of them")
    except RuntimeError as exc:
        check("120 of 121" in str(exc), exc)
    check(make("s4", "--history", hist) == ["manifest-WE.json"], "a spent code came back")
    cu_jobs.fetch_history("t", get=lambda token: {"jobs": [{"jobName": "WZ", "id": "9"}]})
    with open(os.path.join(settings_dir(), "carduploader-history.json"), encoding="utf-8") as fh:
        check("WZ" in fh.read(), "listing the jobs did not keep the history")
    cu_jobs.collect_downloads(work, downloads=work)
    with open(os.path.join(settings_dir(), "carduploader-history.json"), encoding="utf-8") as fh:
        check("WZ" in fh.read(), "a one-batch history replaced the full one")

    # Graded on the other computer: says so before pricing; not when the grades are here.
    row = {"job_key": "WA", "stage": "grading", "computer": "OTHER-PC", "who": "Sam", "state": "done",
           "done_count": 3, "total_count": 3, "updated_at": "2026-12-23T10:00:00Z"}
    check(claims.graded_elsewhere({"grading": row}, "WA", 1, me="ME")
          and not claims.graded_elsewhere({"grading": row}, "WA", 3, me="ME")
          and not claims.graded_elsewhere({"grading": row}, "WA", 0, me="OTHER-PC"), "graded elsewhere")
    asked, answer = [], [False]
    real = messagebox.askyesno
    messagebox.askyesno = lambda t, m, **k: asked.append(m) or answer[0]
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack()
        tab = PriceBatchTab(page)
        tab.claims_api = {"get": lambda p: {"claims": [row]}, "post": lambda p, x: None}

        def pump(until):
            end = _time.time() + 10
            while _time.time() < end and not until():
                root.update()
                _time.sleep(0.02)
        tab.load(path)
        pump(lambda: asked)
        root.update()
        check(asked and "Sam graded WA on OTHER-PC" in asked[0] and not tab.parts, f"asked {asked}")
        answer[0] = True
        tab.load(path)
        pump(lambda: tab.parts)
        check(tab.tv.set("WA1", "status") == "On HOLD" and tab.tv.set("WA1", "price") == "", "HOLD row")
        tab.tv.selection_set(["WA2", "WA3"])
        tab.bulk("inhand")
        check(hb.in_hand_due(tab.rows) == [], "checked in hand not kept")
        check(not [t for t, _, _ in today.items(work) if "check in hand" in t], "reminder not cleared")
    finally:
        messagebox.askyesno = real
        root.destroy()


def fetch_several_checks():
    """Several jobs fetched in one go; one that fails is named and the rest are saved."""
    import time as _time
    import tkinter as tk
    from cardcropper import cu_jobs, cu_window, ui
    real = cu_jobs.fetch_job

    def fake(job, token):
        if job["name"] == "FB":
            raise OSError("timed out")
        return f"/x/job-{job['name']}.json"
    cu_jobs.fetch_job = fake
    got = []
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        win = cu_window.JobsWindow(root, on_fetched=got.append)
        for n in ("FA", "FB", "FC"):
            win.jobs[win.tv.insert("", "end", values=(n, "", 1, ""))] = {"name": n, "id": n}
        win.tv.selection_set(win.tv.get_children())
        win.fetch()
        end = _time.time() + 5
        while _time.time() < end and len(got) < 2:
            root.update()
            _time.sleep(0.02)
        check(got == ["/x/job-FA.json", "/x/job-FC.json"], f"fetched {got}")
        check("Saved 2 of 3" in win.status.cget("text") and "FB: timed out" in win.status.cget("text"),
              win.status.cget("text"))
        check(str(win.fetch_btn.cget("state")) == "normal", "the button stayed off")
    finally:
        cu_jobs.fetch_job = real
        root.destroy()


def review_panel_checks(work):
    """Grading on the Condition tab writes the review sheet and the library."""
    import tkinter as tk
    from tkinter import filedialog
    from cardcropper import conditioning, library, ui
    from cardcropper.condition_tab import ConditionTab
    from cardcropper.review_panel import read_sheet

    out = os.path.join(work, "prepared")
    for sku in ("KD1", "KD2"):
        d = os.path.join(out, "cards", sku)
        os.makedirs(d)
        for n in ("corners-back.jpg", "crops-back.jpg", "front.jpg", "back.jpg"):
            Image.new("RGB", (400, 560), (20, 30, 90)).save(os.path.join(d, n))
    with open(os.path.join(out, "triage.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=conditioning.TRIAGE_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerow({"sku": "KD1", "title": "Card one", "triage": "review",
                    "worst_corner_pct": 1.5, "wear_total_pct": 0.3})
        w.writerow({"sku": "KD2", "title": "Card two", "triage": "likely-nm",
                    "worst_corner_pct": 0.1, "wear_total_pct": 0.0})
    with open(os.path.join(out, "conditioning-review.csv"), "w", encoding="utf-8",
              newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=conditioning.REVIEW_FIELDS + ["extra"])
        w.writeheader()
        for sku in ("KD1", "KD2"):
            w.writerow({"sku": sku, "title": "t", "extra": "keep me"})

    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack(fill="both", expand=True)
        tab = ConditionTab(page)
        real = filedialog.askdirectory
        filedialog.askdirectory = lambda **k: out
        try:
            tab.open_prepared()
        finally:
            filedialog.askdirectory = real
        root.update()
        check(tab.panel.rec and tab.panel.rec["sku"] == "KD1", "first ungraded card not shown")
        tab.panel.pick("LP")
        tab.panel.note_var.set("light crease top left")
        tab.panel.save()
        _, rows = read_sheet(tab._review_path())
        check(not rows[0]["grade"], "an LP with a crease in its note was saved")
        tab.panel.note_var.set("whitening on back corners")
        tab.panel.save()
        root.update()
        _, rows = read_sheet(tab._review_path())
        check(rows[0]["grade"] == "LP" and rows[0]["looked"] == "yes"
              and rows[0]["extra"] == "keep me", f"review row wrong: {rows[0]}")
        check(tab.panel.rec["sku"] == "KD2", "did not move on to the next card")
        check(tab.tree.set(tab.tree.get_children()[0], "grade") == "LP", "row not marked")
        library.flush()
        check(any(c["sku"] == "KD1" and c["standing"] == "LP" for c in library.cards()),
              "a grade saved on the Condition tab did not reach the library")

        # Ctrl+Z: the row goes back as it was, the library forgets the grade,
        # and the card is selected again.
        root.update()
        tab.panel.undo()
        root.update()
        _, rows = read_sheet(tab._review_path())
        check(rows[0]["grade"] == "" and rows[0]["looked"] == "" and rows[0]["extra"] == "keep me",
              f"undo did not restore the row: {rows[0]}")
        library.flush()
        check(not any(c["sku"] == "KD1" and c["grades"] for c in library.cards()),
              "undo left the grade in the library")
        check(tab.panel.rec["sku"] == "KD1", "undo did not go back to the card")
        from cardcropper import folders
        check(folders.recent("prepared")[0] == os.path.abspath(out),
              "an opened batch was not remembered in Recent")
    finally:
        root.destroy()


def compfinder_checks():
    """Signing in to Comp Finder from the app, and staying signed in."""
    import base64
    import json as _json
    from cardcropper import compfinder_auth as cfa, market, pricing

    calls = []

    def post(path, body):
        calls.append((path, dict(body)))
        if "password" in path:
            if body["password"] != "right":
                raise cfa.SignInError("Invalid login credentials")
            n = 1
        else:
            n = int(body["refresh_token"][1:]) + 1
        return {"access_token": f"a{n}", "refresh_token": f"r{n}", "expires_in": 3600,
                "token_type": "bearer", "user": {"email": "me@example.com", "id": "u1"}}

    try:
        cfa.sign_in("me@example.com", "wrong", post=post)
        raise AssertionError("a wrong password signed in")
    except cfa.SignInError:
        pass
    check(cfa.sign_in(" me@example.com ", "right", post=post) == "me@example.com",
          "sign-in should say who it signed in as")
    check(calls[-1][1]["email"] == "me@example.com", "email not trimmed")
    cookie = pricing.comp_finder_cookie()
    name, value = cookie.split("=", 1)
    check(name == cfa.COOKIE_NAME and value.startswith("base64-"), f"cookie wrong: {cookie}")
    raw = value[len("base64-"):]
    session = _json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    check(session["access_token"] == "a1" and session["expires_at"] > 0,
          f"cookie does not hold the session: {session}")
    for path in (cfa.session_path(), pricing.cookie_path()):
        with open(path, encoding="utf-8") as fh:
            check("right" not in fh.read(), f"the password was written to {path}")
    check(market.login_state() == "saved" and cfa.signed_in_as() == "me@example.com",
          "not shown as signed in")

    # A long session is split into chunks the way @supabase/ssr splits it.
    long_session = {"access_token": "x" * 5000}
    whole = "base64-" + base64.urlsafe_b64encode(_json.dumps(
        long_session, separators=(",", ":")).encode()).decode().rstrip("=")
    parts = cfa.cookie_for(long_session).split("; ")
    names = [p.split("=", 1)[0] for p in parts]
    values = [p.split("=", 1)[1] for p in parts]
    check(names == [f"{cfa.COOKIE_NAME}.{i}" for i in range(len(parts))] and len(parts) > 1
          and all(len(v) <= cfa.CHUNK for v in values) and "".join(values) == whole,
          f"chunking wrong: {names}, {[len(v) for v in values]}")

    n = len(calls)
    check(not cfa.ensure_fresh(post=post) and len(calls) == n,
          "a fresh session should not be refreshed")
    check(cfa.ensure_fresh(now=time.time() + 3500, post=post), "an expiring session was kept")
    check(calls[-1][1] == {"refresh_token": "r1"}, "refreshed with the wrong token")
    check("a2" in base64.urlsafe_b64decode(
        pricing.comp_finder_cookie().split("base64-")[1] + "==").decode(),
        "the cookie was not rewritten after a refresh")

    def refused(path, body):
        raise cfa.SignInError("refresh token revoked")
    check(not cfa.ensure_fresh(now=time.time() + 9999, post=refused),
          "a failed refresh must not raise — the call goes ahead and says what is wrong")

    cfa.sign_out()
    check(not pricing.comp_finder_cookie() and not cfa.signed_in_as(),
          "sign-out left the session behind")


def backup_checks():
    """The weekly backup: every database copied consistently, caches left out."""
    import sqlite3 as _sq
    import zipfile as _zf
    from cardcropper import backup, library
    library.record("BK1", "NM", "grade-tab", origin="b")
    cache = os.path.join(backup.settings_dir(), "catalog-cache")
    os.makedirs(cache, exist_ok=True)
    with open(os.path.join(cache, "x.json"), "w") as fh:
        fh.write("{}")
    check(backup.due(), "no backup yet, so one is due")
    path = backup.make()
    with _zf.ZipFile(path) as z:
        names = z.namelist()
        check(library.DB_NAME in names, f"grade library missing from the backup: {names}")
        check(not any(n.startswith("catalog-cache") or n.startswith("backups")
                      or n.endswith(("-wal", "-shm")) for n in names),
              f"caches or side files backed up: {names}")
        out = os.path.join(tempfile.mkdtemp(), "lib.sqlite")
        with open(out, "wb") as fh:
            fh.write(z.read(library.DB_NAME))
    db = _sq.connect(out)
    check(db.execute("SELECT COUNT(*) FROM grades WHERE sku='BK1'").fetchone()[0] == 1,
          "the backed-up library lost a grade still in its write-ahead log")
    db.close()
    check(not backup.due(), "just backed up, so not due")
    for _ in range(backup.KEEP + 2):
        backup.make(os.path.join(backup.backup_dir(),
                                 f"cardcropper-settings-0{_:02d}.zip"))
    backup.prune()
    check(len(backup.backups()) == backup.KEEP, "old backups not pruned")


def watchdog_checks():
    """A freeze leaves a file saying where every thread was."""
    from cardcropper import watchdog
    path = watchdog.write(9.0)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    check("stopped answering for 9s" in text and "watchdog_checks" in text,
          f"freeze report lacks the stuck thread's stack: {text[:300]}")


def grade_undo_checks(work):
    """Undo on the Grade tab takes the grade out of the file and the library."""
    import tkinter as tk
    from cardcropper import grading, library, ui
    from cardcropper.grade_tab import GradeTab
    os.makedirs(work, exist_ok=True)
    img = os.path.join(work, "f.jpg")
    Image.new("RGB", (700, 980), (30, 40, 120)).save(img)
    picks = os.path.join(work, "picks.csv")
    with open(picks, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "front", "back", "front_crops", "back_crops"])
        w.writeheader()
        for i in (1, 2):
            w.writerow({"id": f"GU{i}", "front": img, "back": img})
    root = tk.Tk()
    try:
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack(fill="both", expand=True)
        tab = GradeTab(page)
        tab.load(picks)
        root.update()
        tab.grade("LP")
        library.flush()
        check(len(grading.read_grades(tab.grades_path)) == 1 and tab.index == 1,
              "grading did not record and move on")
        tab.undo()
        library.flush()
        check(not grading.read_grades(tab.grades_path), "undo left the grade in the file")
        check(tab.index == 0, "undo did not go back to the card")
        check(not any(c["sku"] == "GU1" and c["grades"] for c in library.cards()),
              "undo left the blind grade in the library")
    finally:
        root.destroy()


def chart_hover_checks():
    """
    The Market chart's hover bubble never covers its dot and takes no pointer
    events — it used to overlap, and pointer-over-bubble = leave-dot looped
    for ever (freeze report, 22 Nov 2026).
    """
    import datetime as _dt
    import tkinter as tk
    from cardcropper import pricing, ui
    from cardcropper.prices_tab import PricesTab
    root = tk.Tk()
    try:
        root.geometry("1200x800")
        ui.apply_theme(root)
        page = tk.Frame(root)
        page.pack(fill="both", expand=True)
        tab = PricesTab(page)
        # No reference-price lookup: it goes out to the network on a pool
        # thread, and one finishing after the window has closed lets Python
        # free Tk objects from that thread — which kills Tk on Windows.
        tab._want_ref = lambda title: None
        sold = [{"title": f"Lugia 78/124 Fates Collide #{i}", "price": 3 + i * 0.4,
                 "postage": 0.5, "excluded_reason": None if i % 4 else "graded",
                 "date": (_dt.date(2026, 11, 1) - _dt.timedelta(days=i * 3)).isoformat()}
                for i in range(20)]
        tab._fill([pricing.price_card("x", "Lugia 78/124 Fates Collide", sold)], {}, {})
        root.update()
        c = tab.chart
        for i in range(len(tab.rows)):
            dots = c.find_withtag(f"s{i}")
            if not dots:
                continue
            dx0, dy0, dx1, dy1 = c.bbox(dots[0])
            cx, cy = (dx0 + dx1) / 2, (dy0 + dy1) / 2
            tab._hover(i, cx, cy)
            items = c.find_withtag("hover")
            check(items, "no hover bubble drawn")
            check(all(c.itemcget(it, "state") == "disabled" for it in items),
                  "the hover bubble must not take pointer events")
            hx0, hy0, hx1, hy1 = c.bbox("hover")
            overlap = not (hx1 < dx0 or hx0 > dx1 or hy1 < dy0 or hy0 > dy1)
            check(not overlap, f"bubble {c.bbox('hover')} covers dot {(dx0, dy0, dx1, dy1)}")
            before = c.find_withtag("hover")
            tab._hover(i, cx, cy)
            check(c.find_withtag("hover") == before, "a showing bubble was redrawn")
            tab._unhover()
        tab._pool.shutdown(wait=True)
    finally:
        root.destroy()


def window_checks():
    """Build the real window, every page, and check its catalogue of tips."""
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as exc:                                # noqa: BLE001
        print(f"  (no display — window not built: {exc})")
        return
    root.destroy()
    chart_hover_checks()
    gc.collect()        # the last windows, on this thread: from a worker each waits a second
    review_panel_checks(tempfile.mkdtemp(prefix="cc-panel-"))
    gc.collect()
    cu_tab_checks(tempfile.mkdtemp(prefix="cc-cutab-"))
    gc.collect()
    price_batch_checks(tempfile.mkdtemp(prefix="cc-pricebatch-"))
    gc.collect()
    eye_variant_checks(tempfile.mkdtemp(prefix="cc-eyevariant-"))
    gc.collect()
    claim_checks(tempfile.mkdtemp(prefix="cc-claims-"))
    gc.collect()
    one_push_checks(tempfile.mkdtemp(prefix="cc-onepush-"))
    gc.collect()
    several_batches_checks(tempfile.mkdtemp(prefix="cc-several-"))
    gc.collect()
    repeat_card_checks(tempfile.mkdtemp(prefix="cc-repeat-"))
    fetch_several_checks()
    gc.collect()
    cu_several_checks(tempfile.mkdtemp(prefix="cc-cusev-"))
    gc.collect()
    push_safety_checks(tempfile.mkdtemp(prefix="cc-psafe-"))
    gc.collect()
    board_checks(tempfile.mkdtemp(prefix="cc-board-"))
    gc.collect()
    grade_undo_checks(tempfile.mkdtemp(prefix="cc-gundo-"))
    from cardcropper import gui, guide, ui, updater
    import cardcropper.shell as shell_mod

    updater.offer = lambda *a, **k: None
    built = {}
    real_mainloop = tk.Tk.mainloop
    real_init = shell_mod.Shell.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        built["shell"] = self

    def loop(self):
        sh = built["shell"]
        try:
            check(set(sh.pages) == set(guide.PAGES),
                  f"pages built {sorted(sh.pages)} vs guide {sorted(guide.PAGES)}")
            for key in sh.pages:
                sh.show(key)
                self.update()
            # Every tip must still find its control.
            for key, tips in guide.TIPS.items():
                texts = set()
                for w in ui.walk(sh.bodies[key]):
                    t = ui._text_of(w)                     # noqa: SLF001
                    if t:
                        texts.add(t)
                for k in tips:
                    hit = any(t.startswith(k[1:]) for t in texts) if k.startswith("^") \
                        else k in texts
                    check(hit, f"tip on '{key}' for {k!r} matches no control — renamed?")
            # Ctrl+1 changes page and must not grade a card on the Grade tab.
            grade = sh.objects["grade"]
            graded = []
            grade.grade = lambda g: graded.append(g)
            grade.cards = [("KA1", "", "", "", "")]
            sh.show("grade")
            self.update()
            check(self.bind_all("<Control-Key-1>"), "no Ctrl+1 page shortcut bound")
            self.focus_force()
            self.update()
            self.event_generate("<Control-Key-1>")
            self.update()
            check(not graded, f"Ctrl+1 graded the card: {graded}")
            # A headless Windows runner may not deliver a synthetic key press
            # at all; then the page stays put. Anywhere else is a wrong binding.
            first = [k for _, ks in guide.GROUPS for k in ks if k != "home"][0]
            check(sh.current in (first, "grade"), f"Ctrl+1 went to {sh.current}")
            sh.toggle_guide("crop")
            sh.toggle_guide("crop")
        finally:
            self.destroy()

    shell_mod.Shell.__init__ = init
    tk.Tk.mainloop = loop
    try:
        gui.main()
    finally:
        tk.Tk.mainloop = real_mainloop
        shell_mod.Shell.__init__ = real_init


def main():
    work = tempfile.mkdtemp(prefix="cc-window-")
    old = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "APPDATA")}
    # Settings, library and market into the scratch folder — never the
    # machine's real ones.
    os.environ["XDG_CONFIG_HOME"] = os.path.join(work, "config")
    os.environ["APPDATA"] = os.path.join(work, "config")
    try:
        library_checks(work)
        pipeline_checks(work)
        daily_checks(work)
        market_checks(work)
        cu_jobs_list_checks(work)
        watchdog_checks()
        backup_checks()
        window_checks()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(work, ignore_errors=True)
    print("window smoke: ok")


if __name__ == "__main__":
    main()
