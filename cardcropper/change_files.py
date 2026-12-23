"""
Change files from a job's own folder — one job's, or several with one file
holding them all — for the Price batches and CardUploader pages.

`write` gathers what the job has beside it: grades, variant decisions, and
prices from Price batches (or, without that, an older Price & report). The
grades and printings are put on the price batch first, so a card regraded
since it was priced is held as not priced, never sent at its old
condition's price.
"""

import contextlib
import io
import json
import os
import tempfile

from . import grading, house_batch as hb, pipeline, variants


class NothingToWrite(ValueError):
    pass


def listing_grades(job_path, job):
    """{sku: listing condition, or HOLD} from grades-<job>.csv, after the listing rules."""
    from . import audits, cli_ops
    g = os.path.join(os.path.dirname(os.path.abspath(job_path)), f"grades-{job.get('jobName') or ''}.csv")
    if not os.path.exists(g):
        return {}
    final = {s: gr for s, (gr, _, _) in grading.final_grades(grading.read_grades(g)).items()}
    game = hb.game_of(job)
    try:
        _, capped, _ = audits.nm_status(audits.read_audits(cli_ops.paths()["audits"]), game)
    except Exception:                                       # noqa: BLE001
        capped = False
    return hb.listing_conditions(job, final, game, capped, holds=True)


def write(job_path):
    """Write changes-<job>.json beside the job. Returns (path, what it said)."""
    from . import cli_ops
    job = variants.load_job(job_path)
    folder = os.path.dirname(os.path.abspath(job_path))
    name = job.get("jobName") or ""
    argv = [job_path]
    for flag, fname in (("--grades", f"grades-{name}.csv"),
                        ("--variants", f"variant-queue-{name}.csv")):
        if os.path.exists(os.path.join(folder, fname)):
            argv += [flag, os.path.join(folder, fname)]
    out = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="cc-changes-") as tmp:
        # A batch priced on the Price batches page wins over an older Price & report.
        pb = hb.path_for(job_path, name)
        if os.path.exists(pb):
            # Merged into a copy: the file itself is the Price batches page's.
            batch, _, _ = hb.merge_job(hb.load(pb), job, listing_grades(job_path, job),
                                       variants.chosen_variants(job_path, job))
            argv += ["--price-batch", hb.save(batch, os.path.join(tmp, os.path.basename(pb)))]
        elif os.path.exists(os.path.join(folder, f"priced-{name}.json")):
            argv += ["--pricing", folder]
        if len(argv) == 1:
            raise NothingToWrite("no grades, prices or variant decisions yet")
        try:
            with contextlib.redirect_stdout(out):
                cli_ops.changes_cmd(argv)
        except SystemExit as exc:
            raise ValueError(f"{exc}\n{out.getvalue()}".strip()) from None
    tag = name or job.get("jobId") or job.get("id") or job.get("_id") or "job"
    path = os.path.join(folder, f"changes-{tag}.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    # What it was made from, so the Batches page can tell when that has changed since.
    data["from"] = pipeline.fingerprint(folder, name)
    hb.save(data, path)
    return path, out.getvalue()


def write_and_offer(parent, jobs):
    """
    Write the change file of each [(name, job path)], and for several
    push-together.json holding every one with something in it; then say what
    was written and which file to pick. Returns the job paths written.
    """
    from tkinter import messagebox
    from . import cu_jobs
    title = "Write change file"
    done, files, said, failed = [], [], [], []
    something = len(jobs) == 1
    for name, job_path in jobs:
        try:
            path, text = write(job_path)
        except NothingToWrite as exc:
            if len(jobs) == 1:
                messagebox.showinfo(title, f"Nothing to write yet: {exc}. Grade by eye first.",
                                    parent=parent)
                return []
            said.append(f"{name}\n  left out: {exc}")
            continue
        except Exception as exc:                            # noqa: BLE001
            failed.append(f"{name}: {exc}")
            continue
        done.append(job_path)
        if len(jobs) == 1:
            files.append(path)
            said.append(text)
            continue
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        # One with nothing to change goes too: the extension learns from it
        # which cards to keep off eBay.
        files.append(path)
        something = something or bool(data.get("changes") or data.get("leftOut"))
        said.append(f"{name}\n" + "\n".join("  " + ln.split(" -> ")[0] for ln in text.splitlines()
                                             if not ln.startswith("  ")))
    if not something:
        files = []
    pick, page = files[0] if files else "", "open this job on CardUploader"
    if len(files) > 1:
        folder = cu_jobs.batches_root()
        if not folder or not os.path.isdir(folder):
            folder = os.path.dirname(files[0])
        try:
            pick, page = hb.write_together(files, folder), "open any CardUploader batch"
        except (OSError, ValueError) as exc:
            failed.append(f"The one file for all of them ({hb.TOGETHER_FILE}): {exc}\n"
                          "Each batch's own change file is beside its job.")
    if failed:
        messagebox.showerror(title, "Could not write:\n\n" + "\n\n".join(failed), parent=parent)
    if not files:
        if said:
            messagebox.showinfo(title, "Nothing to push.\n\n" + "\n".join(said), parent=parent)
        return done
    if messagebox.askyesno(
            "Change file written",
            "\n".join(said).strip() + f"\n\nNext, in Chrome: {page} → "
            "CardCropper extension → Apply a change file → pick\n" + pick
            + "\n→ check the diff → Apply.\n\nOpen the folder now?", parent=parent):
        from .gui import _reveal
        _reveal(os.path.dirname(pick))
    return done
