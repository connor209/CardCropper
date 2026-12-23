"""
Grading a CardUploader job by eye: a card at a time, front and back large,
one key per grade.

Opened from the CardUploader page. The pictures are the batch's own scans
when its manifest is beside the job (a batch made with Make batches), and
otherwise the images CardUploader holds. Click a picture to zoom in where you
clicked; click again to see it whole.

A grade is written to grades-<job>.csv beside the job — the same file the
Grade tab writes, so Batch & price prices at that condition and the change
file carries it — and recorded in the grade library. Source "eye": a grade
keyed here replaces this window's earlier grade for the card (so a slip can
be corrected), while a Grade-tab pass is kept and the worse of the two still
wins. No measurements and no panel rules: the one house rule checked is the
crease — a note that mentions one cannot go with a grade better than HP.

Given several jobs it is one run: after the last card of one comes the first
ungraded card of the next. Each job is still its own (`_Run`): its grades
file, printings and claim, which is taken when the run reaches the job and
let go when it moves on.
"""

import csv
import os
import queue
import threading

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from . import claims, conditioning, folders, grading, ui, variants

SOURCE = "eye"
KEYS = {"1": "NM", "2": "LP", "3": "MP", "4": "HP", "5": "DMG", "6": "HOLD"}
#: The printings, in CardUploader's order, after the grade keys on the number row.
VARIANT_KEYS = "7890"
ZOOM = 2.5
PHRASES = ("whitening on back corners", "back edge whitening", "front edge wear",
           "corner wear", "surface scratches", "print line", "dent", "crease",
           "off-centre")


def grader_name(parent=None, ask=True):
    """This computer's grader name: remembered in its own settings, asked once."""
    name = folders.load_settings().get("grader", "")
    if not name and ask and parent is not None:
        name = (simpledialog.askstring(
            "Who is grading?", "Your name, for the grades file and the grade library.\n"
            "Asked once on this computer.", parent=parent) or "").strip()
        if name:
            folders.save_settings(grader=name)
    return name


def grades_file(job_path, job):
    name = job.get("jobName") or os.path.splitext(os.path.basename(job_path))[0]
    return os.path.join(os.path.dirname(job_path), f"grades-{name}.csv")


def eye_grades(path):
    """{sku: (grade, note)} keyed in this window."""
    return {r["sku"]: (r.get("grade", ""), r.get("notes", ""))
            for r in grading.read_grades(path) if r.get("source") == SOURCE}


def save_grade(path, sku, grade, note="", grader=""):
    """
    Write this window's grade for `sku`, replacing its earlier one. Returns
    the row it replaced (for undo), or None.
    """
    rows = grading.read_grades(path)
    old = None
    for i in range(len(rows) - 1, -1, -1):
        if rows[i]["sku"] == sku and rows[i].get("source") == SOURCE:
            old = rows.pop(i)
    _write(path, rows)
    grading.record(path, sku, grading.Assessment(grade=grade), grade, [], pass_no=1,
                   grader=grader, notes=note, source=SOURCE)
    return old


def take_back(path, sku, old=None):
    """Undo: drop this window's grade for `sku`, putting `old` back if there was one."""
    rows = [r for r in grading.read_grades(path)
            if not (r["sku"] == sku and r.get("source") == SOURCE)]
    if old:
        rows.append(old)
    _write(path, rows)


def _write(path, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=grading.GRADE_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def refused(grade, note):
    """Why this grade cannot be saved with this note, or ''."""
    if grade in grading.GRADES and grading.GRADES.index(grade) < grading.GRADES.index(
            conditioning.CREASE_FLOOR) and conditioning.mentions_crease(note):
        return (f"Not saved: the note mentions a crease, and any crease is "
                f"{conditioning.CREASE_FLOOR} or worse. Regrade, or reword if there is "
                "no crease.")
    return ""


def local_scans(job_path, job):
    """{sku: (front, back)} from the batch's manifest beside the job, if there is one."""
    from . import batches
    name = job.get("jobName") or ""
    path = os.path.join(os.path.dirname(job_path), f"manifest-{name}.json")
    if not name or not os.path.exists(path):
        return {}
    try:
        m = batches.read_manifest(path)
    except Exception:                                       # noqa: BLE001
        return {}
    return {c.sku: (c.front, c.back) for c in m.cards}


def game_line(job):
    """(game, grade-library line) for a CardUploader job, from the job's own settings."""
    from . import carduploader_api
    tcg = variants.job_tcg(job)
    game = carduploader_api.game_of_tcg(tcg)
    if not tcg:
        # No game in the job's settings: the SKUs say it (MTG-…, YGO-…).
        skus = [(c.get("sku") or "").upper() for c in variants.job_cards(job)]
        for g, prefix in (("mtg", "MTG-"), ("yugioh", "YGO-")):
            if skus and sum(s.startswith(prefix) for s in skus) * 2 > len(skus):
                game = g
    return game, {"yugioh": "yugioh", "mtg": "mtg"}.get(game, "pokemon-en")


def _open_image(src):
    if not src:
        return None
    if src.startswith(("http://", "https://")):
        from .variant_tab import fetch_image
        return fetch_image(src)
    im = Image.open(src)
    im.load()
    return im.convert("RGB")


def _cached_path(src):
    """A local file for `src` (a fetched URL's cache file), for the grade library."""
    if not src or not src.startswith(("http://", "https://")):
        return src
    import hashlib
    from .variant_tab import CACHE
    p = os.path.join(CACHE, hashlib.sha1(src.encode()).hexdigest() + ".img")
    return p if os.path.exists(p) else ""


class _Run:
    """One job in the grading window: its cards and what has been decided about them."""

    def __init__(self, job_path, job):
        self.job_path, self.job = job_path, job
        self.name = job.get("jobName") or job.get("jobId") or ""
        self.cards = variants.job_cards(job)
        self.loaded = False
        self.claim = None
        self.ready = False          # the claim question is answered: say how far it has got
        self.refused = False        # somebody else is grading it, and it was left to them

    def load(self):
        if self.loaded:
            return
        self.loaded = True
        self.path = grades_file(self.job_path, self.job)
        self.local = local_scans(self.job_path, self.job)
        self.game, self.line = game_line(self.job)
        # Grades keyed here before the game was read from the job were filed
        # as Pokémon: put them under the job's own game.
        from . import library
        library.flush(5)
        library.relabel(os.path.abspath(self.path), SOURCE, self.game, self.line)
        self.done = eye_grades(self.path)
        self.others = {s: g for s, (g, _, _) in grading.final_grades(
            [r for r in grading.read_grades(self.path) if r.get("source") != SOURCE]).items()}
        self.chosen = variants.chosen_variants(self.job_path, self.job)   # sku -> printing decided

    def first_ungraded(self):
        """The index of the first card not graded here, or None."""
        self.load()
        return next((n for n, c in enumerate(self.cards) if c.get("sku") not in self.done), None)


class EyeGrader(tk.Toplevel):
    def __init__(self, master, job_path, job, start_sku=None, on_change=None, claims_api=None,
                 jobs=None):
        """`jobs`: [(job_path, job)] to grade as one run, starting in `job_path`'s."""
        super().__init__(master)
        self.runs = [_Run(p, j) for p, j in jobs or [(job_path, job)]]
        self.run_index = next((i for i, r in enumerate(self.runs) if r.job_path == job_path), 0)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1280, sw - 80)}x{min(860, sh - 100)}")
        self.minsize(900, 560)
        self.configure(background=ui.C["bg"])
        self.on_change = on_change
        self.grader = grader_name(self)
        self.undo_stack = []
        self.images = {}            # src -> PIL image (or None when it failed)
        self.events = queue.Queue()
        self.photos = {}
        self.zoom = {}              # face -> (fx, fy) zoomed on that point, or absent
        self.index = 0
        # Who else is grading a job (claims.py): asked as the run reaches it,
        # warned about, never refused. `claims_api` is {get, post} in tests.
        self.claims_api = claims_api or {}
        self.claim_events = queue.Queue()
        self._build()
        first = self.runs[self.run_index]
        i = next((n for n, c in enumerate(first.cards) if c.get("sku") == start_sku), None)
        if i is None:
            i = first.first_ungraded()
        if i is None:                                       # all graded: on to one that is not
            nxt = self._next_ungraded_run()
            if nxt is not None:
                self.run_index = nxt
            i = self.runs[self.run_index].first_ungraded() or 0
        self._enter(self.run_index, i)
        self.after(100, self._poll)
        self.bind("<Key>", self._key)
        self.bind("<Left>", lambda _e: self._nav(-1))
        self.bind("<Right>", lambda _e: self._nav(1))
        self.bind("<Control-z>", self.undo)
        self.focus_set()
        self.protocol("WM_DELETE_WINDOW", self.close)

    # ------------------------------------------------------------ from job to job

    def _enter(self, i, index):
        """Put job `i` of the run in the window, at card `index`."""
        run = self.runs[i]
        run.load()
        left = getattr(self, "run", None)
        if left is not None and left is not run:
            self._let_go(left)
        self.run, self.run_index = run, i
        self.job_path, self.job, self.cards = run.job_path, run.job, run.cards
        self.path, self.local, self.game, self.line = run.path, run.local, run.game, run.line
        self.done, self.others, self.chosen = run.done, run.others, run.chosen
        if run.claim is None:
            run.claim = claims.Claim(run.name, "grading", post=self.claims_api.get("post"))
            if self.claims_api:
                self.claim_events.put((run, claims.fetch([run.name], get=self.claims_api.get("get"))))
            else:
                threading.Thread(target=lambda: self.claim_events.put((run, claims.fetch([run.name]))),
                                 daemon=True).start()
        self.claim = run.claim
        where = f" (batch {i + 1} of {len(self.runs)})" if len(self.runs) > 1 else ""
        self.title(f"Grade by eye — {run.name}{where}")
        self.go(index)
        self._touch(force=left is not run)

    def _let_go(self, run):
        """Moving on from a job: a part-graded one is free, with its progress."""
        if run.ready:
            run.claim.flush()
            run.claim.release(*self._graded_count(run))

    def _next_ungraded_run(self):
        """The next job round the run with a card not graded here, or None."""
        n = len(self.runs)
        for step in range(1, n):
            i = (self.run_index + step) % n
            if not self.runs[i].refused and self.runs[i].first_ungraded() is not None:
                return i
        return None

    def _step_run(self, step):
        """The next job that way with cards in it, or None at the end of the run."""
        i = self.run_index + step
        while 0 <= i < len(self.runs):
            if not self.runs[i].refused and self.runs[i].cards:
                return i
            i += step
        return None

    def next_batch(self):
        i = self._step_run(1)
        if i is None:
            self.status.configure(text="This is the last batch.", foreground=ui.C["muted"])
            return
        self._enter(i, self.runs[i].first_ungraded() or 0)
        self.focus_set()

    # ------------------------------------------------------------ layout

    def _build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        pics = ttk.Frame(self, padding=(10, 10, 4, 10))
        pics.grid(row=0, column=0, sticky="nsew")
        pics.rowconfigure(1, weight=1)
        self.canvas = {}
        for col, face in enumerate(("front", "back")):
            pics.columnconfigure(col, weight=1, uniform="pic")
            ttk.Label(pics, text=face.title(), style="Small.TLabel").grid(
                row=0, column=col, sticky="w", padx=4)
            c = tk.Canvas(pics, background="#121212", highlightthickness=0, cursor="hand2")
            c.grid(row=1, column=col, sticky="nsew", padx=4)
            c.bind("<Configure>", lambda _e, f=face: self._draw(f))
            c.bind("<Button-1>", lambda e, f=face: self._click_zoom(f, e))
            ui.tip(c, "Click to zoom in where you click; click again to see it whole.")
            self.canvas[face] = c

        side = ttk.Frame(self, padding=(8, 10, 12, 10), width=330)
        side.grid(row=0, column=1, sticky="ns")
        side.grid_propagate(False)
        side.columnconfigure(0, weight=1)
        self.progress = ttk.Label(side, style="Muted.TLabel")
        self.progress.grid(row=0, column=0, sticky="w")
        self.head = ttk.Label(side, style="Heading.TLabel", wraplength=300, justify="left")
        self.head.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.sub = ttk.Label(side, style="Muted.TLabel", wraplength=300, justify="left")
        self.sub.grid(row=2, column=0, sticky="w", pady=(2, 8))

        grid = ttk.Frame(side)
        grid.grid(row=3, column=0, sticky="ew")
        for i, (k, g) in enumerate(KEYS.items()):
            b = ttk.Button(grid, text=f"{k}  {g}", style=f"{g}.Grade.TButton",
                           command=lambda g=g: self.grade(g))
            b.grid(row=i // 3, column=i % 3, sticky="ew", padx=(0, 4), pady=(0, 4))
            grid.columnconfigure(i % 3, weight=1)
            ui.tip(b, {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played",
                       "HP": "Heavily Played — any crease is HP at best", "DMG": "Damaged",
                       "HOLD": "Do not list yet: a rescan, a wrong card, a doubt"}[g]
                   + f". Key {k}: saves and moves on.")
        self.now = ttk.Label(side, style="Muted.TLabel")
        self.now.grid(row=4, column=0, sticky="w", pady=(2, 4))

        # The printings CardUploader's catalogue has for this card (its skus[]):
        # choosing another records a switch in the job's variant queue, the
        # file the Variants page writes, so the change file carries it.
        # One button per printing, keyed 7 8 9 0 after the grade keys, so the
        # keyboard never leaves the card (a dropdown kept it, and took the
        # arrow keys with it).
        vrow = ttk.Frame(side)
        vrow.grid(row=5, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(vrow, text="Variant", style="Small.TLabel").grid(row=0, column=0, sticky="w")
        self.variant_btns = ttk.Frame(vrow)
        self.variant_btns.grid(row=1, column=0, sticky="ew")
        vrow.columnconfigure(0, weight=1)
        self.variant_var = tk.StringVar()
        self.variant_note = ttk.Label(side, style="Muted.TLabel", wraplength=300, justify="left")
        self.variant_note.grid(row=6, column=0, sticky="w", pady=(0, 6))

        ttk.Label(side, text="Flaw note (optional)", style="Small.TLabel").grid(
            row=7, column=0, sticky="w")
        note = ttk.Frame(side)
        note.grid(row=8, column=0, sticky="ew")
        note.columnconfigure(0, weight=1)
        self.note_var = tk.StringVar()
        self.note = ttk.Entry(note, textvariable=self.note_var)
        self.note.grid(row=0, column=0, sticky="ew")
        self.note.bind("<Escape>", lambda _e: self.focus_set())
        self.note.bind("<Return>", lambda _e: self.focus_set())
        ui.tip(self.note, "Type before keying the grade; Enter or Esc to go back to the "
                          "grade keys. Saved with the grade.")
        ui.more_menu(note, [(p, lambda p=p: self._phrase(p)) for p in PHRASES],
                     text="Phrases", tip_text="Add a common flaw phrase to the note.")\
            .grid(row=0, column=1, padx=(4, 0))

        self.only_var = tk.BooleanVar(value=True)
        cb = ttk.Checkbutton(side, text="Move on to the next ungraded card",
                             variable=self.only_var)
        cb.grid(row=9, column=0, sticky="w", pady=(10, 0))
        ui.tip(cb, "After a grade, skip the cards already graded. Off: just the next card.")

        nav = ttk.Frame(side)
        nav.grid(row=10, column=0, sticky="ew", pady=(10, 0))
        if len(self.runs) > 1:
            b = ttk.Button(nav, text="Next batch ▶", style="Ghost.TButton", command=self.next_batch)
            b.pack(side="bottom", anchor="w", pady=(4, 0))
            ui.tip(b, "Leave this batch here and go to the next one's first ungraded card.")
        for text, cmd, tiptext in (("◀ Back", lambda: self._nav(-1), "Previous card (←)."),
                                   ("Skip ▶", lambda: self._nav(1), "Next card, no grade (→)."),
                                   ("Undo", self.undo, "Take back the last grade (Ctrl+Z).")):
            b = ttk.Button(nav, text=text, style="Ghost.TButton", command=cmd)
            b.pack(side="left", padx=(0, 4))
            ui.tip(b, tiptext)
        self.status = ttk.Label(side, wraplength=300, justify="left")
        self.status.grid(row=11, column=0, sticky="w", pady=(10, 0))

        ttk.Label(side, text="Catalogue", style="Small.TLabel").grid(
            row=12, column=0, sticky="w", pady=(12, 0))
        self.cat = tk.Canvas(side, width=150, height=210, background="#121212",
                             highlightthickness=0)
        self.cat.grid(row=13, column=0, sticky="w")
        ui.tip(self.cat, "CardUploader's catalogue picture, to check it is the right card.")
        ttk.Label(side, style="Muted.TLabel", wraplength=300, justify="left",
                  text="Keys 1-6 grade · 7-0 variant · ← → move · Ctrl+Z undo · click a "
                       "picture to zoom").grid(row=14, column=0, sticky="w", pady=(12, 0))

    # ------------------------------------------------------------ moving

    def _card(self):
        return self.cards[self.index] if self.cards else {}

    def _sources(self, c):
        sku = c.get("sku")
        imgs = c.get("imageUrls") or {}
        front, back = self.local.get(sku, ("", ""))
        if not (front and os.path.exists(front)):
            front = imgs.get("front") or ""
        if not (back and os.path.exists(back)):
            back = imgs.get("back") or ""
        return {"front": front, "back": back, "catalogue": c.get("databaseImageUrl") or ""}

    def go(self, i):
        if not self.cards:
            self.head.configure(text="This job has no cards.")
            return
        self.index = max(0, min(i, len(self.cards) - 1))
        c = self._card()
        sku = c.get("sku", "")
        self.zoom = {}
        self.head.configure(text=f"{sku}  ·  {c.get('title', '')}")
        bits = [c.get("setName", ""), c.get("variant", ""),
                f"listed as {c.get('condition')}" if c.get("condition") else ""]
        if self.others.get(sku):
            bits.append(f"Grade tab: {self.others[sku]}")
        self.sub.configure(text="  ·  ".join(b for b in bits if b))
        g, note = self.done.get(sku, ("", ""))
        self.note_var.set(note)
        self.now.configure(text=f"Graded here: {g}" if g else "Not graded here yet",
                           foreground=ui.GRADE_COLOURS.get(g, ui.C["muted"]))
        self._show_variant(c)
        self._progress()
        src = self._sources(c)
        for face in ("front", "back", "catalogue"):
            self._want(src[face])
        for face in ("front", "back"):
            self._draw(face)
        self._draw_cat()
        # The next card's pictures, ready before it is reached.
        if self.index + 1 < len(self.cards):
            for s in self._sources(self.cards[self.index + 1]).values():
                self._want(s)

    # ------------------------------------------------------------ printing

    def _show_variant(self, c):
        names = variants.variants_of(c)
        current = (c.get("variant") or "").strip()
        chosen = self.chosen.get(c.get("sku", ""))
        self.variant_var.set(chosen or current)
        self.variant_names = names
        for w in self.variant_btns.winfo_children():
            w.destroy()
        # "Holofoil" reads as "Holo" on a button (the name itself is unchanged);
        # two to a row while every name fits, one to a row when one doesn't.
        shown = [n.replace("Holofoil", "Holo") for n in names]
        per_row = 2 if all(len(t) <= 14 for t in shown) else 1
        for i, name in enumerate(names):
            key = VARIANT_KEYS[i] if i < len(VARIANT_KEYS) else ""
            on = name == (chosen or current)
            b = ttk.Button(self.variant_btns, text=f"{key}  {shown[i]}" if key else shown[i],
                           style="Accent.TButton" if on else "TButton", takefocus=False,
                           state="normal" if len(names) > 1 else "disabled",
                           command=lambda n=name: self.set_variant(n))
            b.grid(row=i // per_row, column=i % per_row, sticky="ew", padx=(0, 4), pady=(0, 4))
            self.variant_btns.columnconfigure(i % per_row, weight=1, uniform="v")
            ui.tip(b, (f"Key {key}: " if key else "") + f"list it as {name}"
                   + (" — CardUploader's printing now." if name == current else
                      ". A switch goes in the change file (the extension shows it before "
                      "Apply), and Price batches prices it as this printing."))
        if len(names) < 2:
            text = "The only printing CardUploader has for this card." if names else \
                "CardUploader gave no printings for this card."
        elif chosen and chosen != current:
            text = f"Switching from {current or 'none'} to {chosen} — goes in the change file."
        elif chosen:
            text = f"{current} confirmed."
        else:
            text = f"CardUploader has it as {current or 'no printing'}; {len(names)} to choose from."
        self.variant_note.configure(text=text, foreground=ui.C["warn"] if chosen and chosen != current
                                    else ui.C["muted"])

    def set_variant(self, target=None):
        """The printing in your hand, recorded in the job's variant queue."""
        if not self.cards:
            return
        c = self._card()
        if target is not None:
            self.variant_var.set(target)
        target = self.variant_var.get().strip()
        try:
            variants.choose_variant(self.job_path, self.job, c, target)
        except PermissionError:
            self.status.configure(foreground=ui.C["bad"],
                                  text="Could not save the variant: its file is open in another "
                                       "program (Excel?). Close it there and choose again.")
            self._show_variant(c)
            return
        self.chosen[c.get("sku", "")] = target or (c.get("variant") or "")
        self._show_variant(c)
        self.status.configure(text=f"{c.get('sku')}: variant {target}", foreground=ui.C["ok"])
        if self.on_change:
            self.on_change()
        self.focus_set()                    # the grade keys work again straight away

    def _nav(self, step):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        i = self.index + step
        if not 0 <= i < len(self.cards):                    # over the edge: the job beside it
            beside = self._step_run(step)
            if beside is not None:
                self._enter(beside, 0 if step > 0 else len(self.runs[beside].cards) - 1)
                return
        self.go(i)

    def _progress(self):
        n = sum(1 for c in self.cards if c.get("sku") in self.done)
        where = f"{self.run.name} ({self.run_index + 1} of {len(self.runs)})  ·  " \
            if len(self.runs) > 1 else ""
        self.progress.configure(text=f"{where}Card {self.index + 1} of {len(self.cards)}  ·  "
                                     f"{n} graded here")

    # ------------------------------------------------------------ pictures

    def _want(self, src):
        if not src or src in self.images:
            return
        self.images[src] = "loading"

        def run():
            try:
                im = _open_image(src)
            except Exception:                               # noqa: BLE001
                im = None
            self.events.put((src, im))
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------ who else

    def _claim_checked(self, run, by_job):
        msg = claims.warning(by_job.get(run.claim.key), "grading", run.claim.name)
        if msg and not messagebox.askyesno("Already being graded", msg, parent=self):
            run.refused = True
            if run is not self.run:
                return
            i = self._next_ungraded_run()
            if i is None:
                self.close()
            else:
                self._enter(i, self.runs[i].first_ungraded())
            return
        run.ready = True
        if run is self.run:
            self._touch(force=True)

    def _graded_count(self, run=None):
        run = run or self.run
        skus = {c.get("sku") for c in run.cards}
        return len((set(run.done) | set(run.others)) & skus), len(skus)

    def _touch(self, force=False):
        """Tell the claim how far grading has got; every card graded finishes it."""
        if not self.run.ready:
            return
        done, total = self._graded_count()
        if total and done >= total:
            self.claim.finish(done, total)
        else:
            self.claim.update("working", done, total, force=force)

    def close(self):
        """Closing before every card is graded leaves the job for the other person, with its progress."""
        self._let_go(self.run)
        self.destroy()

    def _poll(self):
        try:
            while True:
                self._claim_checked(*self.claim_events.get_nowait())
        except queue.Empty:
            pass
        except tk.TclError:
            return                                          # closed while asking
        if not self.winfo_exists():
            return
        try:
            while True:
                src, im = self.events.get_nowait()
                self.images[src] = im
                if len(self.images) > 24:
                    keep = set(self._sources(self._card()).values())
                    for k in list(self.images)[:8]:
                        if k not in keep:
                            self.images.pop(k, None)
                cur = self._sources(self._card())
                for face in ("front", "back"):
                    if cur[face] == src:
                        self._draw(face)
                if cur["catalogue"] == src:
                    self._draw_cat()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._poll)

    def _draw(self, face):
        c = self.canvas[face]
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10 or not self.cards:
            return
        src = self._sources(self._card())[face]
        im = self.images.get(src)
        if not src or im is None:
            c.create_text(w / 2, h / 2, fill="#888",
                          text="no picture" if not src else "picture unavailable")
            return
        if im == "loading":
            c.create_text(w / 2, h / 2, fill="#888", text="loading…")
            return
        fit = min(w / im.width, h / im.height)
        if face in self.zoom:
            fx, fy = self.zoom[face]
            scale = fit * ZOOM
            vw, vh = w / scale, h / scale
            x0 = min(max(fx * im.width - vw / 2, 0), max(im.width - vw, 0))
            y0 = min(max(fy * im.height - vh / 2, 0), max(im.height - vh, 0))
            part = im.crop((int(x0), int(y0), int(x0 + vw), int(y0 + vh)))
            shown = part.resize((max(1, int(part.width * scale)), max(1, int(part.height * scale))),
                                Image.LANCZOS)
        else:
            shown = im.copy()
            shown.thumbnail((int(im.width * fit), int(im.height * fit)), Image.LANCZOS)
        photo = ImageTk.PhotoImage(shown)
        self.photos[face] = photo
        c.create_image(w / 2, h / 2, image=photo)
        self._shown = getattr(self, "_shown", {})
        self._shown[face] = (fit, im.width, im.height)

    def _click_zoom(self, face, e):
        if face in self.zoom:
            del self.zoom[face]
        else:
            info = getattr(self, "_shown", {}).get(face)
            if not info:
                return
            fit, iw, ih = info
            c = self.canvas[face]
            w, h = c.winfo_width(), c.winfo_height()
            ox, oy = (w - iw * fit) / 2, (h - ih * fit) / 2
            fx = min(max((e.x - ox) / (iw * fit), 0), 1)
            fy = min(max((e.y - oy) / (ih * fit), 0), 1)
            self.zoom[face] = (fx, fy)
        self._draw(face)

    def _draw_cat(self):
        self.cat.delete("all")
        src = self._sources(self._card())["catalogue"] if self.cards else ""
        im = self.images.get(src)
        if not isinstance(im, Image.Image):
            self.cat.create_text(75, 105, fill="#888",
                                 text="loading…" if im == "loading" else "no picture")
            return
        small = im.copy()
        small.thumbnail((150, 210), Image.LANCZOS)
        self.photos["catalogue"] = ImageTk.PhotoImage(small)
        self.cat.create_image(75, 105, image=self.photos["catalogue"])

    # ------------------------------------------------------------ grading

    def _key(self, e):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        if e.char in KEYS:
            self.grade(KEYS[e.char])
        elif e.char and e.char in VARIANT_KEYS:
            i = VARIANT_KEYS.index(e.char)
            names = getattr(self, "variant_names", [])
            if len(names) > 1 and i < len(names):
                self.set_variant(names[i])

    def _phrase(self, p):
        cur = self.note_var.get().strip()
        if p not in cur:
            self.note_var.set(f"{cur}, {p}" if cur else p[0].upper() + p[1:])

    def grade(self, g):
        if not self.cards:
            return
        c = self._card()
        sku = c.get("sku", "")
        note = self.note_var.get().strip()
        why = refused(g, note)
        if why:
            self.status.configure(text=why, foreground=ui.C["bad"])
            return
        try:
            old = save_grade(self.path, sku, g, note, self.grader)
        except PermissionError:
            self.status.configure(foreground=ui.C["bad"],
                                  text="Could not save: the grades file is open in another "
                                       "program (Excel?). Close it there and key it again.")
            return
        self.undo_stack.append((self.run_index, sku, self.index, old, self.done.get(sku)))
        self.done[sku] = (g, note)
        self._to_library(c, g, note)
        self._touch()
        self.status.configure(text=f"Saved {sku}: {g}   (Ctrl+Z undoes)",
                              foreground=ui.GRADE_COLOURS.get(g, ui.C["ok"]))
        if self.on_change:
            self.on_change()
        self._advance()
        self.focus_set()

    def _advance(self):
        """On to the next card, and from the end of one job into the next."""
        if self.only_var.get():
            if self.run.first_ungraded() is None:
                i = self._next_ungraded_run()
                if i is not None:
                    was = self.run.name
                    self._enter(i, self.runs[i].first_ungraded())
                    self.status.configure(text=f"{was}: all graded ✓  Now {self.run.name}.",
                                          foreground=ui.C["ok"])
                    return
        elif self.index + 1 >= len(self.cards):
            i = self._step_run(1)
            if i is not None:
                was = self.run.name
                self._enter(i, 0)
                self.status.configure(text=f"End of {was}. Now {self.run.name}.",
                                      foreground=ui.C["ok"])
                return
        self.go(self._next_index())

    def _next_index(self):
        n = len(self.cards)
        if not self.only_var.get():
            return min(self.index + 1, n - 1)
        for step in range(1, n + 1):
            j = (self.index + step) % n
            if self.cards[j].get("sku") not in self.done:
                return j
        self.status.configure(text=f"All {n} cards are graded. ✓" if len(self.runs) == 1 else
                              "Every batch is graded. ✓", foreground=ui.C["ok"])
        return self.index

    def _to_library(self, c, g, note):
        if g not in grading.GRADES:
            return
        from . import library
        src = self._sources(c)
        sku = c.get("sku", "")
        library.record_later(
            sku, g, SOURCE, origin=os.path.abspath(self.path), pass_no=1,
            images={"front": _cached_path(src["front"]), "back": _cached_path(src["back"])},
            card=c.get("title", ""), batch=self.job.get("jobName", ""),
            game=self.game, line=self.line,
            keyed=g, grader=self.grader, looked="eye", notes=note)

    def undo(self, _e=None):
        if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)):
            return
        if not self.undo_stack:
            self.status.configure(text="Nothing to undo.", foreground=ui.C["muted"])
            return "break"
        run_index, sku, index, old, before = self.undo_stack.pop()
        if run_index != self.run_index:
            self._enter(run_index, index)
        take_back(self.path, sku, old)
        if before:
            self.done[sku] = before
        else:
            self.done.pop(sku, None)
        from . import library
        library.flush(5)
        library.delete_grade(sku, SOURCE, os.path.abspath(self.path), 1)
        if before and before[0] in grading.GRADES:
            self._to_library(next(c for c in self.cards if c.get("sku") == sku), *before)
        if self.on_change:
            self.on_change()
        self.go(index)
        self._touch(force=True)
        self.status.configure(text=f"Undone: {sku}. Key it again.", foreground=ui.C["warn"])
        return "break"
