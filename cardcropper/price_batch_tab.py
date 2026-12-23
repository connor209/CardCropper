"""
The "Price batches" page: a CardUploader job — or several opened together —
priced by Comp Finder's house rules, worked through card by card, then pushed
back through the change file and the extension.

Several jobs open together are one list on screen and nothing more: each is a
`_Part` with its own job, pricebatch-<job>.json, settings, claim and change
file, and every edit goes to the part that holds the card (`_edit`).

What Comp Finder decides (house_api): which sales are the card — the sale
filter, the depth-3 search ladder, the language and lot rules, your rules for
a card — the house price, and the decision (apply / check Terapeak / keep /
lookup failed). What this page lets a person decide (house_batch): the price
that goes up. Every sale found is on the card, counted or left out and why;
tick the ones that are the card and Comp Finder works the price over them;
type a price; mark a "check first" card Checked; save a rule for the card
("these sales aren't this card") and it applies wherever the card is priced.

Nothing goes to CardUploader from here. **Write change file** writes
changes-<job>.json — the Ready and Checked prices, your grades and variant
decisions — for the extension's diff and Apply, as before.
"""

import os
import queue
import threading
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from . import change_files, claims, cu_jobs, folders, grading, house_api, house_batch as hb, market, ui, variants

#: Rule kinds if Comp Finder cannot be asked (its own list wins when it answers).
RULE_KINDS = (("stamped", "Stamped"), ("graded", "Graded / slab"), ("lot", "Lot / bundle"),
              ("language", "Other language"), ("reverse", "Reverse holo"), ("holo", "Holo"),
              ("nonHolo", "Non-holo"), ("firstEdition", "1st Edition"))
#: Why a price was wrong — Comp Finder's feedback reasons (price-feedback.js).
VOTE_REASONS = (("wrongCard", "Wrong card or printing in the sales"), ("tooHigh", "Too high"),
                ("tooLow", "Too low"), ("thin", "Too few sales to trust"),
                ("condition", "Condition not allowed for"), ("other", "Something else"))


#: Thumbnail size on the card panel: three side by side fit its width.
PIC = (118, 165)


class _Part:
    """One open job: its data, its price batch and file, and this page's claim on it."""

    def __init__(self, path, job, batch, batch_path):
        self.path, self.job, self.batch, self.batch_path = path, job, batch, batch_path
        self.claim = None

    @property
    def name(self):
        return self.batch.get("jobName") or self.job.get("jobName") or "Batch"

    def counts(self):
        t = hb.totals(self.batch["rows"])
        return t["priced"], t["cards"]


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _p(v):
    return hb.money(v) if v is not None else ""


class PriceBatchTab(ttk.Frame):
    def __init__(self, master, actions=None):
        """`actions`: jobs(), market(title) — set by the window."""
        super().__init__(master, padding=10)
        #: The Comp Finder calls the claims use (claims.py) — {get, post} in
        #: tests, Comp Finder otherwise.
        self.claims_api = {}
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)
        self.actions = actions or {}
        self.events = queue.Queue()
        self.worker = None
        self.stopping = False
        self.jobs = []
        #: The jobs open on this page, each with its own files.
        self.parts = []
        self.twins = {}         # {sku: the same card, in another batch, it is priced as}
        #: Cards to price again once the run in progress ends: `again` had
        #: their grade or printing changed during it, `rule_again` a new rule.
        self.again, self.rule_again = set(), set()
        self.shown = []
        self.focus_sku = None
        self.rule_kinds = list(RULE_KINDS)
        self.rules = {}

        # -- the job ------------------------------------------------------
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Batch").grid(row=0, column=0, padx=(0, 6))
        self.job_var = tk.StringVar()
        self.job_box = ttk.Combobox(bar, textvariable=self.job_var, state="readonly")
        self.job_box.grid(row=0, column=1, sticky="ew")
        self.job_box.bind("<<ComboboxSelected>>", lambda _e: self._picked_job())
        ui.tip(self.job_box, "Every CardUploader job saved under the Batches folder, with how "
                             "far its pricing has got. Fetch more with CardUploader jobs….")
        b = ttk.Button(bar, text="Open several…", command=self.open_several)
        b.grid(row=0, column=2, padx=(6, 0))
        ui.tip(b, "Open several batches together: one list to price and check, and one Grade "
                  "by eye run from batch to batch. Each keeps its own files.")
        b = ttk.Button(bar, text="CardUploader jobs…",
                       command=lambda: self.actions.get("jobs", lambda: None)())
        b.grid(row=0, column=3, padx=(6, 0))
        ui.tip(b, "Fetch a job from CardUploader with a token from the extension.")
        b = ttk.Button(bar, text="Refresh", style="Ghost.TButton", command=self.refresh)
        b.grid(row=0, column=4, padx=(6, 0))
        ui.tip(b, "Look for saved jobs again, and re-read this job's file (new cards are "
                  "added; your prices stay).")
        self.price_btn = ttk.Button(bar, text="£ Price batch", style="Accent.TButton",
                                    command=lambda: self.price("unpriced"))
        self.grade_btn = ttk.Button(bar, text="Grade by eye…", command=self.grade_by_eye)
        self.grade_btn.grid(row=0, column=5, padx=(12, 0))
        ui.tip(self.grade_btn, "Grade this batch and set each card's printing (keys 1-6 and "
                               "7-0), from the selected card. Every grade and printing lands "
                               "here as you go: a card whose condition or printing changed is "
                               "priced again for it, from cache. Then one change file carries "
                               "conditions, printings and prices together.")
        self.price_btn.grid(row=0, column=6, padx=(6, 0))
        ui.tip(self.price_btn, "Price every card not priced yet through Comp Finder: its "
                               "sale filter, the full search ladder and your rules. About a "
                               "minute per six cards when nothing is cached; the page stays "
                               "usable and saves as each answer lands.")
        more = ui.more_menu(bar, [
            ("Price the selected cards", lambda: self.price("selected")),
            ("Price every card again", lambda: self.price("all")),
            ("Price every card again, skipping the cache", lambda: self.price("all", fresh=True)),
            None,
            ("Stop pricing", self.stop),
            None,
            ("Open a job file…", self.open_file),
        ], text="More ▾", tip_text="Price again — answers from the last 24 hours come from "
                                   "Comp Finder's cache and cost nothing. Or open "
                                   "a saved job-<batch>.json from anywhere.")
        more.grid(row=0, column=7, padx=(6, 0))
        self.changes_btn = ttk.Button(bar, text="Write change file", command=self.write_changes)
        self.changes_btn.grid(row=0, column=8, padx=(6, 0))
        ui.tip(self.changes_btn, "changes-<job>.json beside the job: every Ready or Checked "
                                 "price that differs from CardUploader's, plus your grades and "
                                 "variant decisions. Check first cards are held and named. Then "
                                 "the extension's Apply a change file.")

        # -- which sales count, progress ----------------------------------
        opts = ttk.Frame(self)
        opts.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        opts.columnconfigure(4, weight=1)
        self.any_lang = tk.BooleanVar()
        self.overseas = tk.BooleanVar()
        c = ttk.Checkbutton(opts, text="Count every language", variable=self.any_lang,
                            command=self._settings_changed)
        c.grid(row=0, column=0, sticky="w")
        ui.tip(c, "Count sales of the card in any language (for Japanese and other non-English "
                  "cards that sell alike). Changing it drops this batch's sold comps — they "
                  "were for the other choice — and keeps every price you typed.")
        c = ttk.Checkbutton(opts, text="Count overseas sellers", variable=self.overseas,
                            command=self._settings_changed)
        c.grid(row=0, column=1, sticky="w", padx=(12, 0))
        ui.tip(c, "Put back sales left out only for the seller's country. Postage is capped in "
                  "the total either way.")
        self.auto_next = tk.BooleanVar(
            value=folders.load_settings().get("price_batch_auto_next", True))
        c = ttk.Checkbutton(opts, text="Then next to check", variable=self.auto_next,
                            command=lambda: folders.save_settings(
                                price_batch_auto_next=bool(self.auto_next.get())))
        c.grid(row=0, column=2, sticky="w", padx=(12, 0))
        ui.tip(c, "Once you set a price, use sold comps, tick ✓ Checked or use your picks, "
                  "move straight on to the next card that still needs you (Not priced, Check "
                  "first, Needs a price, Under £0.99, Lookup failed), with its price box ready "
                  "to type in.")
        self.progress = ttk.Progressbar(opts, mode="determinate", length=160)
        self.progress.grid(row=0, column=3, padx=(16, 8))
        self.state_lbl = ttk.Label(opts, style="Muted.TLabel", text="")
        self.state_lbl.grid(row=0, column=4, sticky="w")

        self.summary = ttk.Label(self, style="Heading.TLabel", text="Pick a batch")
        self.summary.grid(row=2, column=0, sticky="w", pady=(8, 2))

        # -- filters and bulk ---------------------------------------------
        filt = ttk.Frame(self)
        filt.grid(row=3, column=0, sticky="ew", pady=(4, 4))
        filt.columnconfigure(1, weight=1)
        ttk.Label(filt, text="Find").grid(row=0, column=0, padx=(0, 6))
        self.find_var = tk.StringVar()
        e = ttk.Entry(filt, textvariable=self.find_var)
        e.grid(row=0, column=1, sticky="ew")
        self.find_var.trace_add("write", lambda *_: self._fill())
        ui.tip(e, "SKU, name, number, set — every word, any order.")
        self.filter_var = tk.StringVar(value="All")
        fb = ttk.Combobox(filt, textvariable=self.filter_var, state="readonly", width=16,
                          values=[lab for _, lab in hb.FILTERS])
        fb.grid(row=0, column=2, padx=(8, 0))
        fb.bind("<<ComboboxSelected>>", lambda _e: self._fill())
        ui.tip(fb, "Check first: a rise on few sales, a big move, a wide spread, nothing found. "
                   "Price changes: what Write change file would send.")
        self.sort_var = tk.StringVar(value=hb.SORTS[0][1])
        sb = ttk.Combobox(filt, textvariable=self.sort_var, state="readonly", width=20,
                          values=[lab for _, lab in hb.SORTS])
        sb.grid(row=0, column=3, padx=(6, 0))
        sb.bind("<<ComboboxSelected>>", lambda _e: self._fill())
        self.bulk_btn = ui.more_menu(filt, [(lab, (lambda op=op: self.bulk(op)))
                                            for op, lab in hb.BULK],
                                     text="Selected ▾",
                                     tip_text="Acts on the selected rows that are on screen — "
                                              "never a row the search has hidden. Ctrl+A "
                                              "selects everything shown.")
        self.bulk_btn.grid(row=0, column=4, padx=(8, 0))

        # -- table and the card -------------------------------------------
        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.grid(row=4, column=0, sticky="nsew")
        left = ttk.Frame(pane)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        wrap, self.tv = ui.tree(left, (
            ("batch", "Batch", 50), ("sku", "SKU", 56), ("title", "Card", 200, {"stretch": True}),
            ("cond", "Cond.", 44), ("current", "CardUploader", 82, {"anchor": "e"}),
            ("comps", "Sold comps", 104, {"anchor": "e"}),
            ("price", "Your price", 74, {"anchor": "e"}), ("diff", "Δ", 56, {"anchor": "e"}),
            ("decision", "Decision", 96), ("status", "Status", 92)),
            height=18, selectmode="extended")
        wrap.grid(row=0, column=0, sticky="nsew")
        self._show_batch_column()
        for tag, colour in (("thin", ui.C["warn"]), ("failed", ui.C["bad"]),
                            ("ready", ui.C["ok"]), ("checked", ui.C["ok"]),
                            ("hold", ui.C["bad"])):
            self.tv.tag_configure(tag, foreground=colour)
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self._picked_row())
        self.tv.bind("<Control-a>", lambda _e: (self.tv.selection_set(self.tv.get_children()), "break")[1])
        ui.tip(self.tv, "Every card in the batch. Select one to see the sales behind its price; "
                        "select several (Shift/Ctrl, Ctrl+A) for the Selected ▾ edits.")
        pane.add(left, weight=3)

        # The card panel scrolls: on a laptop screen the pictures, buttons and
        # sales list are taller than the window, and the sales would be cut off.
        right_outer, right = ui.scroll_panel(pane, padding=(12, 0, 8, 0))
        right.columnconfigure(0, weight=1)
        right.rowconfigure(6, weight=1)
        self.head = ttk.Label(right, style="Heading.TLabel", wraplength=380, justify="left",
                              text="Select a card")
        self.head.grid(row=0, column=0, sticky="w")
        self.facts = ttk.Label(right, style="Muted.TLabel", wraplength=380, justify="left",
                               text="")
        self.facts.grid(row=1, column=0, sticky="w", pady=(2, 6))

        # Three pictures side by side: our copy, the catalogue's, and the sale
        # selected below — so a sale can be checked against the card in hand.
        pics = ttk.Frame(right)
        pics.grid(row=2, column=0, sticky="w", pady=(0, 6))
        self.pics, self.pic_urls, self.photos = {}, {}, {}
        for i, (key, cap, tiptext) in enumerate((
                ("scan", "Your scan", "This copy, as CardUploader has it. Click to open it large."),
                ("catalogue", "Catalogue", "CardUploader's catalogue picture of the card it "
                                           "matched: check it is the right card and printing."),
                ("sale", "Selected sale", "The sold listing selected below, read off its eBay "
                                          "page once and remembered. Click to open it large."))):
            col = ttk.Frame(pics)
            col.grid(row=0, column=i, padx=(0, 8), sticky="n")
            ttk.Label(col, text=cap, style="Small.TLabel").pack(anchor="w")
            c = tk.Canvas(col, width=PIC[0], height=PIC[1], background="#121212",
                          highlightthickness=0, cursor="hand2")
            c.pack()
            c.bind("<Button-1>", lambda _e, k=key: self._open_pic(k))
            ui.tip(c, tiptext)
            self.pics[key] = c

        prow = ttk.Frame(right)
        prow.grid(row=3, column=0, sticky="ew")
        pbox = ttk.Frame(prow)
        pbox.grid(row=0, column=0)
        ttk.Label(pbox, text="Your price £").grid(row=0, column=0)
        self.price_var = tk.StringVar()
        pe = ttk.Entry(pbox, textvariable=self.price_var, width=8)
        pe.grid(row=0, column=1, padx=(4, 2))
        self.price_entry = pe
        pe.bind("<Return>", lambda _e: self.set_price())
        ui.tip(pe, "Type a price and press Enter. A price you typed is never overwritten by a "
                   "new pricing run.")
        for i, (text, cmd, tiptext) in enumerate((
                ("Set", self.set_price, "Use the typed price."),
                ("Use sold comps", self.use_comps,
                 "The sold-comps figure — your picks' when you have ticked sales."),
                ("✓ Checked", self.toggle_checked,
                 "You have looked at this check-first price and it stands. Cleared by new sales."))):
            b = ttk.Button(prow, text=text, command=cmd)
            b.grid(row=0, column=1 + i, padx=(0, 4))
            ui.tip(b, tiptext)
        ui.flow_row(prow)
        vrow = ttk.Frame(right)
        vrow.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        for i, (text, cmd, tiptext) in enumerate((
                ("👍", lambda: self.vote("up"), "This price is right — told to Comp Finder as "
                                               "evidence for future rule changes. It moves no price."),
                ("👎", lambda: self.vote("down"), "This price is wrong, and why. Evidence only; "
                                                 "it moves no price."),
                ("＋ Rule for this card…", self.rule_dialog,
                 "These sales aren't this card: leave out stamped, graded, lots, another "
                 "language or printing, or words you choose — kept in Comp Finder and applied "
                 "wherever this card is priced. The card is priced again at once (from cache)."),
                ("Sold search ↗", self._ebay, "eBay's own UK sold search for the card."))):
            b = ttk.Button(vrow, text=text, command=cmd,
                           style="Ghost.TButton" if i < 2 else "TButton")
            b.grid(row=0, column=i, padx=(0, 4))
            ui.tip(b, tiptext)
        ui.flow_row(vrow)

        self.sales_head = ttk.Label(right, style="Muted.TLabel", text="", wraplength=380,
                                    justify="left")
        self.sales_head.grid(row=5, column=0, sticky="w", pady=(10, 2))
        swrap, self.sales = ui.tree(right, (
            ("pick", "✓", 28, {"anchor": "center"}), ("total", "Total", 62, {"anchor": "e"}),
            ("date", "Sold", 76), ("why", "Why not", 110), ("title", "Title", 240, {"stretch": True})),
            height=12)
        swrap.grid(row=6, column=0, sticky="nsew")
        self.sales.tag_configure("out", foreground=ui.C["muted"])
        self.sales.bind("<Double-1>", lambda _e: self.toggle_pick())
        self.sales.bind("<space>", lambda _e: (self.toggle_pick(), "break")[1])
        self.sales.bind("<<TreeviewSelect>>", lambda _e: self._sale_picture(), add="+")
        ui.tip(self.sales, "Every sale the searches found: counted first, then left out and why. "
                           "Double-click (or Space) to tick or untick a sale as this card — the "
                           "figure is worked again by Comp Finder's house rules.")
        srow = ttk.Frame(right)
        srow.grid(row=7, column=0, sticky="ew", pady=(6, 0))
        for i, (text, cmd, tiptext) in enumerate((
                ("Tick / untick", self.toggle_pick, "Count this sale as the card, or not."),
                ("Use this price", self.use_picks,
                 "Your picks' figure becomes the card's price."),
                ("Reset picks", self.reset_picks, "Back to what the filter counted."),
                ("Open sale ↗", self._open_sale, "The sale's listing on eBay."))):
            b = ttk.Button(srow, text=text, command=cmd,
                           style="Accent.TButton" if i == 1 else "TButton")
            b.grid(row=0, column=i, padx=(0, 4))
            ui.tip(b, tiptext)
        ui.flow_row(srow)
        self.search_lbl = ttk.Label(right, style="Small.TLabel", wraplength=380, justify="left",
                                    text="")
        self.search_lbl.grid(row=8, column=0, sticky="w", pady=(8, 0))
        right_outer.refit()
        pane.add(right_outer, weight=2)

        def place(_e=None):
            if pane.winfo_width() > 900 and not getattr(pane, "_placed", False):
                pane._placed = True
                pane.sashpos(0, pane.winfo_width() - 470)
        pane.bind("<Configure>", place, add="+")

        self.bind("<Map>", lambda e: (self.refresh_jobs(), self.pick_up_changes())
                  if e.widget is self else None, add="+")
        self._pickup_after = None
        self.after(150, self._poll)

    # ------------------------------------------------------------ jobs

    def refresh_jobs(self):
        def run():
            jobs = cu_jobs.local_jobs()
            stages = {}
            for name, path, _ in jobs:
                pb = hb.path_for(path, name)
                if os.path.exists(pb):
                    try:
                        stages[path] = hb.stage(hb.load(pb))
                    except Exception:                       # noqa: BLE001
                        stages[path] = "?"
                else:
                    stages[path] = "Not priced"
            self.events.put(("jobs", (jobs, stages, {})))
            by_job = claims.fetch([n for n, _, _ in jobs], get=self.claims_api.get("get"))
            if by_job:
                self.events.put(("jobs", (jobs, stages, by_job)))
        threading.Thread(target=run, daemon=True).start()

    def refresh(self):
        """The list of jobs, and this job's file read again — on a click only, so a
        background read can never land on top of an edit made since."""
        self.refresh_jobs()
        if self.parts and not self._busy():
            self._save()
            self.load_many([p.path for p in self.parts])

    def open_file(self):
        path = filedialog.askopenfilename(title="A saved CardUploader job",
                                          filetypes=[("Job data", "*.json")])
        if path:
            folders.remember("variants", path)
            self.load(path)

    def _picked_job(self):
        i = self.job_box.current()
        if 0 <= i < len(self.jobs):
            self.load(self.jobs[i][1])

    def _busy(self):
        return self.worker is not None and self.worker.is_alive()

    def open_several(self):
        if self._busy():
            self._still_pricing()
            return
        if not self.jobs:
            messagebox.showinfo("Open several", "No saved jobs yet — CardUploader jobs… to "
                                "fetch some.", parent=self)
            return
        paths = JobsDialog(self, self.jobs, self.job_box.cget("values"),
                            [p.path for p in self.parts]).result
        if paths:
            self.load_many(paths)

    def _still_pricing(self):
        messagebox.showinfo("Price batches", "Stop pricing (More ▾) before opening "
                            "another batch.", parent=self)

    def load(self, path):
        self.load_many([path])

    def load_many(self, paths):
        """Open these jobs together, in this order, in place of what is open."""
        if self._busy():
            self._still_pricing()
            return
        todo = []
        for p in paths:
            if not any(_same_path(p, q) for q in todo):
                todo.append(p)

        def one(path):
            job = variants.load_job(path)
            grades = change_files.listing_grades(path, job)
            printings = variants.chosen_variants(path, job)
            bpath = hb.path_for(path, job.get("jobName") or "")
            note = ""
            if os.path.exists(bpath):
                batch = hb.load(bpath)
                batch, added, gone = hb.merge_job(batch, job, grades, printings)
                if added or gone:
                    note = (f"{len(added)} new card(s) added" if added else "") + \
                           (("; " if added else "") + f"{len(gone)} card(s) no longer in "
                            f"the job: {', '.join(gone[:6])}" if gone else "")
            else:
                batch = hb.new_batch(job, path, grades, printings=printings)
            batch["job_path"] = path
            hb.save(batch, bpath)
            return _Part(path, job, batch, bpath), note

        def run():
            parts, notes = [], []
            for path in todo:
                try:
                    part, note = one(path)
                except Exception as exc:                      # noqa: BLE001
                    notes.append(f"Could not open {os.path.basename(path)}: {exc}")
                    continue
                parts.append(part)
                if note:
                    notes.append(f"{part.name}: {note}" if len(todo) > 1 else note)
            if not parts:
                self.events.put(("err", "; ".join(notes)))
                return
            by_job = claims.fetch([p.job.get("jobName") or "" for p in parts],
                                  get=self.claims_api.get("get"))
            self.events.put(("opened", (parts, notes, by_job)))
        threading.Thread(target=run, daemon=True).start()
        threading.Thread(target=self._load_rules, daemon=True).start()

    def _opened(self, parts, notes, by_job):
        """The jobs asked for are read: ask about claims, then put them on screen."""
        taken, seen = [], {}
        for part in parts:
            name = part.job.get("jobName") or ""
            old = next((p for p in self.parts if p.claim is not None
                        and p.claim.key == claims.job_key(name)), None)
            msg = claims.warning(by_job.get(claims.job_key(name)), "pricing", name)
            if msg and old is None and not messagebox.askyesno("Already being priced", msg,
                                                               parent=self):
                notes.append(f"Not opened: {name} is being priced elsewhere.")
                continue
            here = len({r["sku"] for r in grading.read_grades(grading.grades_path(
                os.path.dirname(os.path.abspath(part.path)), name))})
            msg = claims.graded_elsewhere(by_job.get(claims.job_key(name)), name, here)
            if msg and old is None:
                if not messagebox.askyesno(
                        "Graded on another computer", msg + "\n\nWithout them, cards are priced at "
                        "CardUploader's condition, so an LP card could go up as NM. It is safe if "
                        "those grades have been pushed to CardUploader and you have fetched this "
                        "batch since. Otherwise price it on the computer that graded it, or copy "
                        f"grades-{name}.csv into this batch's folder.\n\nOpen it anyway?",
                        icon="warning", default="no", parent=self):
                    notes.append(f"Not opened: {name}'s grades are on another computer.")
                    continue
                notes.append(f"{name}: graded on another computer, grades not here.")
            # A card is found by its SKU, so two open jobs cannot share one.
            clash = [r["sku"] for r in part.batch["rows"] if r["sku"] in seen]
            if clash:
                notes.append(f"Not opened: {part.name} has SKUs that {seen[clash[0]]} has too "
                             f"({', '.join(clash[:3])}) — open it on its own.")
                continue
            seen.update((r["sku"], part.name) for r in part.batch["rows"])
            part.claim = old.claim if old is not None else claims.Claim(
                name, "pricing", post=self.claims_api.get("post"))
            taken.append(part)
        if not taken:
            self.state_lbl.configure(text="; ".join(notes), foreground=ui.C["warn"])
            return
        kept = {p.claim for p in taken}
        for p in self.parts:
            if p.claim not in kept:
                self._release(p)
        self.parts = taken
        self.twins = {}
        self._save(self._link())
        self.again.clear()
        self.rule_again.clear()
        self._show_batch_column()
        if self._show_settings():
            notes.append("These batches differ on which sales count: each keeps its own until "
                         "you change a tick box, which sets them all.")
        self.focus_sku = None
        self.state_lbl.configure(text="; ".join(notes), foreground=ui.C["muted"])
        self._name_box()
        self._fill()
        for p in self.parts:
            self._touch(p, force=True)

    def _name_box(self):
        """The Batch box names what is open."""
        if len(self.parts) > 1:
            self.job_box.set(f"{self._open_names()}   ·   {len(self.parts)} batches together")
            return
        i = next((i for i, (_, p, _) in enumerate(self.jobs)
                  if self.parts and _same_path(p, self.parts[0].path)), None)
        if i is not None:
            self.job_box.current(i)

    def _open_names(self):
        names = [p.name for p in self.parts]
        return " + ".join(names) if len(names) <= 5 else \
            " + ".join(names[:4]) + f" + {len(names) - 4} more"

    def _show_batch_column(self):
        cols = list(self.tv["columns"])
        self.tv.configure(displaycolumns=cols if len(self.parts) > 1 else
                          [c for c in cols if c != "batch"])

    def _show_settings(self):
        """The tick boxes: on when every open batch has it on. True if the batches differ."""
        mixed = False
        for var, key in ((self.any_lang, "any_language"), (self.overseas, "overseas")):
            on = [bool(p.batch["settings"].get(key)) for p in self.parts]
            var.set(bool(on) and all(on))
            mixed = mixed or (any(on) and not all(on))
        return mixed

    def _load_rules(self):
        try:
            kinds, rules, _ = house_api.list_rules()
            self.events.put(("rules", (kinds, rules)))
        except Exception:                                   # noqa: BLE001 — offline is fine
            pass

    # ------------------------------------------------------------ saving

    @property
    def rows(self):
        """Every open card, batch after batch, the same card twice as a copy of the first."""
        return hb.as_copies([r for p in self.parts for r in p.batch["rows"]], self.twins)

    def _link(self):
        """Work out again which cards are the same one. The batches that changed."""
        self.twins = hb.link_across([p.batch for p in self.parts], self.twins)
        return self._follow()

    def _follow(self):
        """Give every copy in another batch what the card it follows has. The batches that changed."""
        if not self.twins:
            return []
        by_sku = {r["sku"]: r for p in self.parts for r in p.batch["rows"]}
        changed = []
        for p in self.parts:
            new = hb.follow(p.batch, self.twins, by_sku)
            if new is not p.batch:
                p.batch = new
                changed.append(p)
        return changed

    def _part_of(self, sku):
        return next((p for p in self.parts if any(r["sku"] == sku for r in p.batch["rows"])), None)

    def _save(self, parts=None):
        for p in self.parts if parts is None else parts:
            try:
                hb.save(p.batch, p.batch_path)
            except OSError as exc:
                self.state_lbl.configure(text=f"Could not save {p.name}: {exc}",
                                         foreground=ui.C["bad"])

    def _edit(self, fn, note=None, fill=True):
        """
        `fn(batch)` on every open batch, keeping (and saving, and logging
        `note` in) only those it changed. house_batch's edits leave a card
        that is not theirs alone, so each lands in the batch holding the card.
        """
        changed = []
        for p in self.parts:
            new = fn(p.batch)
            if new is p.batch or (new.get("settings") == p.batch.get("settings")
                                  and len(new["rows"]) == len(p.batch["rows"])
                                  and all(a is b for a, b in zip(new["rows"], p.batch["rows"]))):
                continue
            p.batch = hb.log(new, note) if note else new
            changed.append(p)
        changed += [p for p in self._follow() if p not in changed]
        self._save(changed)
        if fill:
            self._fill()
        for p in changed:
            self._touch(p)
        return changed

    # ------------------------------------------------------------ who else

    def _touch(self, part, force=False):
        """Tell the job's claim how far pricing has got."""
        if part.claim is not None:
            part.claim.update("working", *part.counts(), force=force)

    def on_exit(self):
        """The app is closing: let the other computer know these jobs are free."""
        for p in self.parts:
            if p.claim is not None:
                p.claim.release(*p.counts(), wait=True)

    # ------------------------------------------------------------ grading here

    def grade_by_eye(self):
        if not self.parts:
            messagebox.showinfo("Grade by eye", "Pick a batch first.", parent=self)
            return
        from .eye_grade import EyeGrader
        start = (self._part_of(self.focus_sku) if self.focus_sku else None) or self.parts[0]
        EyeGrader(self.winfo_toplevel(), start.path, start.job, start_sku=self.focus_sku,
                  on_change=self._graded_elsewhere, jobs=[(p.path, p.job) for p in self.parts])

    def _graded_elsewhere(self):
        """A grade or printing was keyed: gather a few, then pick them up at once."""
        if self._pickup_after is not None:
            self.after_cancel(self._pickup_after)
        self._pickup_after = self.after(1500, self.pick_up_changes)

    def pick_up_changes(self):
        """
        Grades and printings from their files (Grade by eye, the Variants
        page), into the batch on screen — the same merge opening the job
        does, done here so it never lands on top of an edit. A card whose
        condition or printing changed lost its comps for the old one, and is
        priced again for the new one (from cache: the search is the same).
        """
        if self._pickup_after is not None:
            self.after_cancel(self._pickup_after)
        self._pickup_after = None
        moved, changed = [], []
        follow = {r["sku"] for r in self.rows if not hb.needs_price(r)}
        for p in self.parts:
            try:
                grades = change_files.listing_grades(p.path, p.job)
                printings = variants.chosen_variants(p.path, p.job)
            except Exception:                               # noqa: BLE001 — a file mid-write
                continue
            before = {r["sku"]: (r["condition"], r["variant"], r.get("graded"), bool(r.get("held")))
                      for r in p.batch["rows"]}
            merged, _, _ = hb.merge_job(p.batch, p.job, grades, printings)
            here = [r["sku"] for r in merged["rows"]
                    if before.get(r["sku"]) != (r["condition"], r["variant"], r.get("graded"),
                                                bool(r.get("held")))]
            if here:
                p.batch = hb.log(merged, f"picked up {len(here)} grade/printing change(s)")
                moved += here
                changed.append(p)
        if not moved:
            return
        changed += [p for p in self._link() if p not in changed]
        # A copy whose first copy was regraded now needs a price of its own.
        freed = [r["sku"] for r in self.rows
                 if r["sku"] in follow and r["sku"] not in moved and hb.needs_price(r)]
        self._save(changed)
        self._fill()
        for p in changed:
            self._touch(p)
        reprice = self._unpriced(moved + freed)
        busy = self._busy()
        self.state_lbl.configure(text=f"{len(moved)} card(s) graded or re-printed — "
                                      + (("priced again after this run." if busy else
                                          "pricing them again…") if reprice else "up to date."),
                                 foreground=ui.C["muted"])
        if reprice and busy:
            self.again |= set(reprice)
        elif reprice:
            self.price(skus=reprice)

    def _unpriced(self, skus):
        """Which of these cards need a price and have no sold comps."""
        skus = set(skus)
        return [r["sku"] for r in self.rows
                if r["sku"] in skus and hb.needs_price(r) and r.get("comps") is None]

    def _release(self, part):
        """Leaving a job before its change file is written: it shows how far it got, warns nobody."""
        if part.claim is not None:
            part.claim.flush()
            part.claim.release(*part.counts())

    # ------------------------------------------------------------ pricing

    def price(self, which="unpriced", fresh=False, skus=None):
        if not self.parts:
            return
        if self._busy():
            messagebox.showinfo("Price batches", "Already pricing — Stop first.", parent=self)
            return
        rows = self.rows
        if skus is not None:
            todo = [r for r in rows if r["sku"] in set(skus) and hb.needs_price(r)]
        elif which == "selected":
            sel = set(self.tv.selection())
            # A copy is priced through its first copy; a card joining a live
            # listing is not priced at all.
            leads = {(hb.lead_of({"rows": rows}, s_) or {}).get("sku") for s_ in sel}
            todo = [r for r in rows if r["sku"] in leads]
        elif which == "all":
            todo = [r for r in rows if hb.needs_price(r)]
        else:
            todo = [r for r in rows if hb.needs_price(r)
                    and (r.get("comps") is None or (r["comps"] or {}).get("error"))]
        todo = [r["sku"] for r in todo if r.get("name")]
        if not todo:
            self.state_lbl.configure(text="Nothing to price.", foreground=ui.C["muted"])
            return
        self.stopping = False
        self.progress.configure(maximum=len(todo), value=0)
        self.state_lbl.configure(text=f"Pricing {len(todo)} card(s) through Comp Finder…",
                                 foreground=ui.C["text"])
        self.price_btn.configure(state="disabled")

        def run():
            done = 0
            try:
                for i in range(0, len(todo), house_api.PER_CALL):
                    if self.stopping:
                        break
                    # Each card as it is NOW: it may have been graded since
                    # the run began.
                    asked = self._cards_for(todo[i:i + house_api.PER_CALL])
                    out = house_api.price_cards(list(asked.values()), fresh=fresh)
                    done += len(asked)
                    self.events.put(("answers", (out, asked, done, len(todo))))
                self.events.put(("priced", (done, len(todo), "")))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("priced", (done, len(todo), str(exc))))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _cards_for(self, skus):
        """{sku: the card as Comp Finder is asked it}, each by its own batch's settings."""
        want = {}
        for p in self.parts:
            batch = p.batch
            for r in batch["rows"]:
                if r["sku"] in skus:
                    want[r["sku"]] = hb.card_for_row(r, batch["settings"])
        return {s: want[s] for s in skus if s in want}

    def _price_again(self):
        """After a run: the cards whose grade, printing or rule changed during it."""
        todo = set(self._unpriced(self.again)) | self.rule_again
        if not todo:
            self.again.clear()
            return
        if self._busy():                                    # the run's thread is just ending
            self.after(50, self._price_again)
            return
        self.again.clear()
        self.rule_again.clear()
        self.price(skus=todo)

    def stop(self):
        if self._busy():
            self.stopping = True
            self.state_lbl.configure(text="Stopping after the cards in flight…")

    def _settings_changed(self):
        if not self.parts:
            return
        want = {"any_language": bool(self.any_lang.get()), "overseas": bool(self.overseas.get())}
        self._show_settings()                               # back as they were, until agreed
        if self._busy():
            return
        # Only the box just clicked: the other may stand differently in each batch.
        change = {k: v for k, v in want.items()
                  if v != (self.any_lang if k == "any_language" else self.overseas).get()}
        priced = any(r.get("comps") for r in self.rows)
        if priced and not messagebox.askyesno(
                "Which sales count", "The sold comps already found were for the other choice, "
                "so they are dropped and the batch needs pricing again (from cache where it "
                "can). Prices you typed stay."
                + (f" This is for all {len(self.parts)} open batches." if len(self.parts) > 1
                   else "") + " Go ahead?", parent=self):
            return
        self._edit(lambda b: hb.set_settings(b, **change),
                   f"which sales count: {', '.join(f'{k} {v}' for k, v in change.items())}")
        self._save(self._link())
        self._fill()
        self._show_settings()

    # ------------------------------------------------------------ the table

    def _row(self, sku):
        return next((r for r in self.rows if r["sku"] == sku), None)

    def _fill(self, keep_focus=True):
        if not self.parts:
            return
        rows = self.rows
        batch_of = {r["sku"]: p.name for p in self.parts for r in p.batch["rows"]}
        flt = dict((lab, k) for k, lab in hb.FILTERS).get(self.filter_var.get(), "all")
        srt = dict((lab, k) for k, lab in hb.SORTS).get(self.sort_var.get(), "attention")
        sel = set(self.tv.selection())
        self.shown = hb.sort_rows(hb.filter_rows(rows, flt, self.find_var.get()), srt)
        self.tv.delete(*self.tv.get_children())
        for n, r in enumerate(self.shown):
            st = hb.status(r)
            comp_p, comp_n, picked, _ = hb.comps_shown(r)
            c = r.get("comps") or {}
            comps_txt = ""
            if c:
                comps_txt = (_p(comp_p) or "—") + (f" ({comp_n})" if comp_n is not None else "") \
                    + (" ✎" if picked else "")
            price, where = hb.shown_price(rows, r)
            d = None if price is None or r.get("current") is None or where == "joins" \
                else price - r["current"]
            if st == "hold":
                price_txt, d, decision = "", None, "Nothing is sent"
            elif where == "joins":
                price_txt = f"joins {_p(price)}" if price is not None else "joins"
                decision = "Listing keeps its price"
            elif where == "copy":
                price_txt = _p(price)
                decision = f"Same as {r['copy_of']}"
            else:
                price_txt = _p(price) + (" ✎" if r.get("price_source") in ("typed", "picks") else "")
                decision = hb.DECISION_TEXT.get(c.get("decision"), "") if c else ""
            tags = [st] + (["odd"] if n % 2 else [])
            self.tv.insert("", "end", iid=r["sku"], tags=tags, values=(
                batch_of[r["sku"]], r["sku"], hb.listing_title(r) + ("  ✎" if hb.listing_title(r) != r["title"] else ""),
                (f"{r['cu_condition']}→{hb.condition_change(r)}" if hb.condition_change(r)
                 else r["condition"]), _p(r.get("current")), comps_txt,
                price_txt, "" if not d else f"{d / 100:+.2f}", decision,
                hb.STATUS_TEXT.get(st, st)))
        keep = [s for s in sel if self.tv.exists(s)]
        if keep:
            self.tv.selection_set(keep)
        if keep_focus and self.focus_sku and self.tv.exists(self.focus_sku):
            self.tv.focus(self.focus_sku)
        self.summary.configure(text=f"{self._open_names()} — "
                               + hb.summary_line(rows)
                               + (f"   ·   showing {len(self.shown)}"
                                  if len(self.shown) != len(rows) else ""))
        self._show_card()

    def _picked_row(self):
        sel = self.tv.selection()
        if sel:
            self.focus_sku = self.tv.focus() if self.tv.focus() in sel else sel[0]
        self._show_card()

    def _show_card(self):
        r = self._row(self.focus_sku) if self.focus_sku else None
        self.sales.delete(*self.sales.get_children())
        if not r:
            self.head.configure(text="Select a card")
            self.facts.configure(text="")
            self.sales_head.configure(text="")
            self.search_lbl.configure(text="")
            self._pics_for = None
            for k in self.pics:
                self._picture(k, "", empty="")
            return
        new_title = hb.listing_title(r)
        self.head.configure(text=f"{r['sku']}  ·  {new_title}")
        if getattr(self, "_pics_for", None) != r["sku"]:
            self._pics_for = r["sku"]
            self._picture("scan", r.get("image") or "")
            self._picture("catalogue", r.get("image_db") or "")
            self._picture("sale", "", empty="select a sale")
        c = r.get("comps") or {}
        comp_p, comp_n, picked, counted = hb.comps_shown(r)
        lines = [f"{r['name'] or '?'} · {r['number'] or 'no number'} · {r['set'] or 'no set'}"
                 + (f" · {r['variant']}" if r['variant'] else "")
                 + (" (your choice)" if r.get("variant_chosen") else "")
                 + f" · {r['condition']}" + (" (your grade)" if r.get("graded") else ""),
                 f"CardUploader: {_p(r.get('current')) or '—'}"
                 + (" · LISTED — a change pushes to eBay" if r.get("listed") else "")]
        if r.get("held"):
            lines.append("ON HOLD: nothing about this card goes in the change file. Do not list it "
                         "on CardUploader until you have graded it.")
        elif r.get("joins"):
            lines.append(f"JOINS YOUR LIVE LISTING ({r.get('catalog_sku') or 'same SKU'}) at "
                         f"{_p(r.get('join_price')) or 'its price'}: no price needed — the "
                         "listing keeps its own, and the change file leaves this card alone.")
        elif r.get("copy_of"):
            lead = hb.lead_of({"rows": self.rows}, r["sku"]) or {}
            other = self._part_of(r["copy_of"])
            what = (f"in {other.name}: the same card, priced once"
                    if other is not self._part_of(r["sku"]) else
                    "priced once" if r["sku"] in self.twins else
                    f"({r.get('catalog_sku')}): one listing, one price")
            lines.append(f"Another copy of {r['copy_of']} {what} — "
                         f"{_p(lead.get('price')) or 'not priced yet'}. Price "
                         f"{r['copy_of']}; a price typed here goes on {r['copy_of']}.")
        if new_title != r["title"]:
            lines.append(f"Title after your changes (what it is priced by): was \"{r['title']}\" "
                         "in CardUploader.")
        if r.get("name_guessed"):
            lines.append("The job has no card name; it was read off the title — check it "
                         "searched the right card.")
        if c:
            dec = hb.DECISION_TEXT.get(c.get("decision"), c.get("decision") or "")
            lines.append(f"Comp Finder: {_p(c.get('pence')) or 'no price'}"
                         + (f" from {c.get('n')} sale(s)" if c.get("n") is not None else "")
                         + (f" · {dec}" if dec else "")
                         + (f" — {c.get('reason')}" if c.get("reason") else ""))
            if picked:
                lines.append(f"Your picks: {_p(comp_p) or '…'} from {comp_n} sale(s) "
                             f"(the filter counted {_p(counted) or 'nothing'})")
            if c.get("rule"):
                lines.append("Your rule for this card applies: "
                             + ", ".join((c["rule"].get("kinds") or []) +
                                         [f'"{w}"' for w in c["rule"].get("words") or []]))
            if c.get("flags"):
                lines.append("Flags: " + ", ".join(f.replace("_", " ") for f in c["flags"]))
        else:
            if hb.needs_price(r):
                lines.append("Not priced yet — £ Price batch.")
        lines.append(f"Status: {hb.STATUS_TEXT.get(hb.status(r), '')}"
                     + (f" · price {'typed' if r.get('price_source') == 'typed' else 'from your picks'}"
                        if r.get("price_source") in ("typed", "picks") else ""))
        self.facts.configure(text="\n".join(lines))
        shown, where = hb.shown_price(self.rows, r)
        self.price_var.set("" if where == "joins" or shown is None else f"{shown / 100:.2f}")
        ev = c.get("evidence") or []
        on = {e["id"] for e in hb.chosen(r)}
        for n, e in enumerate(ev):
            mark = "✓" if e["id"] in on else ""
            tags = ([] if e["counted"] else ["out"]) + (["odd"] if n % 2 else [])
            total = e.get("total")
            self.sales.insert("", "end", iid=f"s{n}", tags=tags, values=(
                mark, ui.money(total) if total is not None else "", (e.get("date") or "")[:10],
                e.get("reason") or ("counted" if e["counted"] else ""), e["title"]))
        found = c.get("fetched")
        self.sales_head.configure(text=(
            f"Sales found: {found if found is not None else len(ev)} · counted "
            f"{sum(1 for e in ev if e['counted'])} · shown {len(ev)}" if c else ""))
        if c.get("search"):
            self.search_lbl.configure(text="Searches: " + " · ".join(
                f"{s.get('rung')} {s.get('added') or 0} new" + (" (failed)" if s.get("error") else "")
                for s in c["search"]))
        else:
            self.search_lbl.configure(text=c.get("query") and f"Searched: {c['query']}" or "")

    # ------------------------------------------------------------ one card

    def _half_typed(self, landing):
        """(sku, text) being typed in the price box, unless that card's own answer is landing."""
        sku = self.focus_sku
        if not sku or sku in landing or self.winfo_toplevel().focus_lastfor() is not self.price_entry:
            return None
        r = self._row(sku)
        text = self.price_var.get()
        shown = _p(hb.shown_price(self.rows, r)[0]).lstrip("£") if r else ""
        return (sku, text) if text != shown else None

    def _keep_typed(self, sku, text):
        if self.focus_sku == sku:
            self.price_var.set(text)
            self.price_entry.icursor("end")

    def set_price(self):
        r = self._row(self.focus_sku)
        if not r:
            return
        if r.get("joins"):
            messagebox.showinfo("Your price", "This card joins a listing you already have, which "
                                "keeps its own price — nothing to set here.", parent=self)
            return
        text = self.price_var.get().strip()
        lead = hb.lead_of({"rows": self.rows}, r["sku"])["sku"]     # it may be in another batch
        if not text:
            self._edit(lambda b: hb.set_price(b, lead, None))
            return
        p = hb.parse_price(text)
        if p is None:
            messagebox.showinfo("Your price", f"{text!r} is not a price.", parent=self)
            return
        self._edit(lambda b: hb.set_price(b, lead, p))
        self._next_to_check(r["sku"])

    def use_comps(self):
        if self.focus_sku:
            sku = self.focus_sku
            self._edit(lambda b: hb.bulk(b, [sku], "comps"))
            self._next_to_check(sku)

    def toggle_checked(self):
        r = self._row(self.focus_sku)
        if r:
            checking = not r.get("checked_at")
            self._edit(lambda b: hb.mark_checked(b, [r["sku"]], checking))
            if checking:
                self._next_to_check(r["sku"])

    #: Statuses that still need you — what "Then next to check" moves on to.
    TO_CHECK = {"unpriced", "thin", "needsprice", "toolow", "failed"}

    def _next_to_check(self, sku):
        """
        `sku` has just been dealt with: if it no longer needs you, select the
        next card shown below it that does (wrapping round to the top), with
        its price box ready to type in. A card that still needs you stays.
        """
        if not self.auto_next.get() or not self.parts:
            return
        r = self._row(sku)
        if r is None or hb.status(r) in self.TO_CHECK:
            return
        order = [x["sku"] for x in self.shown]
        start = order.index(sku) + 1 if sku in order else 0
        for nxt in order[start:] + order[:start]:
            if nxt != sku and hb.status(self._row(nxt)) in self.TO_CHECK:
                break
        else:
            self.state_lbl.configure(text="Nothing left to check in this view.")
            return
        self.focus_sku = nxt
        self.tv.selection_set(nxt)
        self.tv.focus(nxt)
        self.tv.see(nxt)
        self._show_card()

        def ready():    # after the table's own select event has filled the card in
            self.price_entry.focus_set()
            self.price_entry.select_range(0, "end")
            self.price_entry.icursor("end")
        self.after_idle(ready)

    # ------------------------------------------------------------ pictures

    def _picture(self, key, url, empty="no picture", resolve=None):
        """Draw `url` (or what `resolve()` finds, off the window's thread) in one slot."""
        c = self.pics[key]
        c.delete("all")
        self.pic_urls[key] = url
        if not url and resolve is None:
            c.create_text(PIC[0] / 2, PIC[1] / 2, fill="#888", text=empty)
            return
        c.create_text(PIC[0] / 2, PIC[1] / 2, fill="#888", text="loading…")
        ticket = object()
        self._pic_ticket = getattr(self, "_pic_ticket", {})
        self._pic_ticket[key] = ticket

        def run():
            img, found = None, url
            try:
                if resolve is not None:
                    found = resolve()
                if found:
                    from .variant_tab import fetch_image
                    img = fetch_image(found)
                    img.thumbnail(PIC, Image.LANCZOS)
            except Exception:                               # noqa: BLE001
                img = None
            self.events.put(("pic", (key, ticket, found, img)))
        threading.Thread(target=run, daemon=True).start()

    def _show_pic(self, key, ticket, url, img):
        if getattr(self, "_pic_ticket", {}).get(key) is not ticket:
            return                                          # a newer picture was asked for
        c = self.pics[key]
        c.delete("all")
        self.pic_urls[key] = url
        if img is None:
            c.create_text(PIC[0] / 2, PIC[1] / 2, fill="#888",
                          text="no picture" if not url else "unavailable")
            return
        self.photos[key] = ImageTk.PhotoImage(img)
        c.create_image(PIC[0] / 2, PIC[1] / 2, image=self.photos[key])

    def _sale_picture(self):
        r = self._row(self.focus_sku)
        i = self._sale_index()
        ev = ((r or {}).get("comps") or {}).get("evidence") or []
        if r is None or i is None or i >= len(ev):
            return
        url = ev[i].get("url") or ""
        item = market.item_id_of(ev[i].get("item_id") or ev[i].get("id"), url)
        if not url and not item:
            self._picture("sale", "", empty="no listing link")
            return
        # eBay's own answer through Comp Finder first, then the listing's
        # page; found once and remembered (market.sqlite). A bigger size of it.
        self._picture("sale", "", resolve=lambda: market.sized(
            market.sale_picture(url, item), 500))

    def _open_pic(self, key):
        url = self.pic_urls.get(key) or ""
        if url:
            webbrowser.open(market.sized(url, 1600) if "ebayimg.com" in url else url)

    def _sale_index(self):
        sel = self.sales.selection() or ((self.sales.focus(),) if self.sales.focus() else ())
        if not sel:
            return None
        try:
            return int(sel[0][1:])
        except ValueError:
            return None

    def toggle_pick(self):
        r = self._row(self.focus_sku)
        i = self._sale_index()
        if not r or i is None:
            return
        ev = (r.get("comps") or {}).get("evidence") or []
        if i >= len(ev):
            return
        on = [e["id"] for e in hb.chosen(r)]
        sid = ev[i]["id"]
        picks = [x for x in on if x != sid] if sid in on else on + [sid]
        self._apply_picks(r["sku"], picks, keep=f"s{i}")

    def reset_picks(self):
        if self.focus_sku:
            self._edit(lambda b: hb.set_picks(b, self.focus_sku, None))

    def _apply_picks(self, sku, picks, keep=None):
        self._edit(lambda b: hb.set_picks(b, sku, picks))
        if keep and self.sales.exists(keep):
            self.sales.selection_set(keep)
            self.sales.focus(keep)
        r = self._row(sku)
        if not r or r.get("picks") is None:
            return
        item = hb.reprice_item(r)

        def run():
            try:
                ans = house_api.reprice([item]).get(sku)
                self.events.put(("picked", (sku, picks, ans, keep)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", f"Could not work out your picks' price: {exc}"))
        threading.Thread(target=run, daemon=True).start()

    def use_picks(self):
        if self.focus_sku:
            sku = self.focus_sku
            self._edit(lambda b: hb.use_picks_price(b, sku))
            self._next_to_check(sku)

    def _ebay(self):
        r = self._row(self.focus_sku)
        if r:
            webbrowser.open(market.ebay_sold_url(r["title"]))

    def _open_sale(self):
        r = self._row(self.focus_sku)
        i = self._sale_index()
        if r and i is not None:
            ev = (r.get("comps") or {}).get("evidence") or []
            if i < len(ev) and ev[i].get("url"):
                webbrowser.open(ev[i]["url"])

    # ------------------------------------------------------------ feedback and rules

    def vote(self, verdict):
        r = self._row(self.focus_sku)
        if not r or not r.get("comps"):
            return
        reason = comment = None
        if verdict == "down":
            labels = [lab for _, lab in VOTE_REASONS]
            pick = _Choice(self, "What was wrong with it?", labels).result
            if pick is None:
                return
            reason = VOTE_REASONS[labels.index(pick)][0]
            comment = simpledialog.askstring("👎", "A few words (optional):", parent=self)
        row = hb.row_for_server(r)

        def run():
            try:
                res = house_api.vote(verdict, row, reason=reason, comment=comment)
                ok = res.get("ok") or res.get("missing")
                self.events.put(("said", ("Told Comp Finder, thank you." if res.get("ok") else
                                          "Comp Finder can't keep votes yet (migration 046)."
                                          if res.get("missing") else
                                          f"Vote not kept: {res.get('error')}", ok)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("said", (f"Vote not kept: {exc}", False)))
        threading.Thread(target=run, daemon=True).start()
        self._edit(lambda b: hb._map(b, {r["sku"]}, lambda x: dict(x, vote=verdict)))  # noqa: SLF001

    def rule_dialog(self):
        r = self._row(self.focus_sku)
        if not r:
            return
        key = (r.get("comps") or {}).get("rule_key")
        if not key:
            messagebox.showinfo("Rule for this card", "Price the card first — Comp Finder says "
                                "which card a rule belongs to when it answers.", parent=self)
            return
        current = self.rules.get(key) or (r.get("comps") or {}).get("rule") or {}
        dlg = _RuleDialog(self, r, self.rule_kinds, current)
        if dlg.result is None:
            return
        rule = dlg.result
        row = hb.row_for_server(r)
        label = f"{r['name']} {r['number']} {r['set']}".strip()
        same = [x["sku"] for x in self.rows
                if (x.get("comps") or {}).get("rule_key") == key]

        def run():
            try:
                res = house_api.save_rule(key, label, rule, row=row)
                self.events.put(("ruled", (key, rule, res, same)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", f"Rule not saved: {exc}"))
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------ bulk

    def bulk(self, op):
        if not self.parts:
            return
        skus = hb.ticked_on_screen(set(self.tv.selection()), self.shown)
        if not skus:
            messagebox.showinfo("Selected", "Select the cards first (Ctrl+A selects every card "
                                "shown).", parent=self)
            return
        value = None
        if op == "price":
            text = simpledialog.askstring("One price", f"Price for {len(skus)} card(s), £:",
                                          parent=self)
            value = hb.parse_price(text) if text else None
            if value is None:
                return
        elif op == "compsPct":
            text = simpledialog.askstring("Sold comps ± %", "Percent (e.g. 10 or -15):",
                                          parent=self)
            try:
                value = float(str(text).replace("%", "").strip())
            except (TypeError, ValueError):
                return
        self._edit(lambda b: hb.bulk(b, skus, op, value),
                   f"{dict(hb.BULK).get(op, op)} on {len(skus)} selected card(s)")

    # ------------------------------------------------------------ change file

    def write_changes(self):
        if not self.parts:
            messagebox.showinfo("Write change file", "Pick a batch first.", parent=self)
            return
        if self._pickup_after is not None:
            self.pick_up_changes()          # a grade keyed a moment ago: its old price must not go
        if self._busy() and not messagebox.askyesno(
                "Still pricing", "Cards are still being priced. Those without a price yet will "
                "be held out of the change file.\n\nWrite it anyway?", parent=self):
            return
        self._save()
        done = change_files.write_and_offer(self, [(p.name, p.path) for p in self.parts])
        for p in self.parts:
            if p.path in done:
                p.batch = hb.log(p.batch, "change file written")
                self._save([p])
                if p.claim is not None:
                    p.claim.finish(*p.counts())

    # ------------------------------------------------------------ events

    def _poll(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                self._event(kind, payload)
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _event(self, kind, payload):
        if kind == "jobs":
            jobs, stages, by_job = payload
            self.jobs = jobs
            labels = []
            for n, p, _ in jobs:
                who = claims.label(by_job.get(claims.job_key(n)))
                labels.append(f"{n}   ·   {stages.get(p, '')}"
                              + (f"   ·   {who}" if who else "")
                              + f"   ·   {os.path.basename(os.path.dirname(p))}")
            self.job_box.configure(values=labels)
            self._name_box()
            if jobs and not self.parts:
                self.summary.configure(text="Pick a batch to price.")
            elif not jobs:
                self.summary.configure(text="No saved jobs under the Batches folder yet — "
                                            "CardUploader jobs… to fetch one.")
        elif kind == "opened":
            self._opened(*payload)
        elif kind == "rules":
            kinds, rules = payload
            if kinds:
                self.rule_kinds = [(k["key"], k.get("label") or k["key"]) for k in kinds]
            self.rules = rules
        elif kind == "answers":
            out, asked, done, total = payload
            # An answer to a card graded or re-printed since it was asked is
            # another condition's price: left off, and asked again after.
            for p in self.parts:
                self.again |= {r["sku"] for r in p.batch["rows"] if r["sku"] in asked
                               and not hb.still_asked(r, p.batch["settings"], asked[r["sku"]])}
            typing = self._half_typed(out)
            self._edit(lambda b: hb.apply_results(b, out, asked))
            if typing is not None:
                self.after_idle(lambda: self._keep_typed(*typing))
            self.progress.configure(value=done)
            self.state_lbl.configure(text=f"Priced {done} of {total}…",
                                     foreground=ui.C["text"])
        elif kind == "priced":
            done, total, err = payload
            self.price_btn.configure(state="normal")
            for p in self.parts:
                p.batch = hb.log(p.batch, f"priced {done} of {total} card(s)"
                                 + (f" across {len(self.parts)} batches" if len(self.parts) > 1
                                    else "") + (f" — stopped: {err}" if err else ""))
            self._save()
            if err:
                msg = err
                if isinstance(err, str) and "sign" in err.lower():
                    msg += " (Tools → Comp Finder sign-in…)"
                self.state_lbl.configure(text=f"Stopped after {done} of {total}: {msg}",
                                         foreground=ui.C["bad"])
            else:
                self.state_lbl.configure(text=f"Priced {done} of {total}."
                                         + (" Stopped." if self.stopping else ""),
                                         foreground=ui.C["ok"])
            typing = self._half_typed(())
            self._fill()
            if typing is not None:
                self.after_idle(lambda: self._keep_typed(*typing))
            self.refresh_jobs()
            if not err and not self.stopping:
                self._price_again()
        elif kind == "picked":
            sku, picks, ans, keep = payload
            r = self._row(sku)
            if r and r.get("picks") == picks:
                self._edit(lambda b: hb.set_picks(b, sku, picks, ans))
                if keep and self.sales.exists(keep):
                    self.sales.selection_set(keep)
                    self.sales.focus(keep)
        elif kind == "ruled":
            key, rule, res, same = payload
            if res.get("ok"):
                self.rules[key] = rule
                self.state_lbl.configure(text=("Rule removed" if res.get("removed") else
                                               "Rule kept in Comp Finder")
                                         + f" — pricing {len(same)} card(s) again…",
                                         foreground=ui.C["ok"])
                for p in self.parts:
                    if any(r["sku"] in same for r in p.batch["rows"]):
                        p.batch = hb.log(p.batch, f"rule for {key}: "
                                         + (res.get("described") or "removed"))
                self._save()
                if same and self._busy():
                    self.rule_again |= set(same)
                elif same:
                    self.price(skus=same)
            else:
                self.state_lbl.configure(
                    text="Comp Finder can't keep rules yet (migration 050)." if res.get("missing")
                    else f"Rule not saved: {res.get('error')}", foreground=ui.C["bad"])
        elif kind == "pic":
            self._show_pic(*payload)
        elif kind == "said":
            text, ok = payload
            self.state_lbl.configure(text=text, foreground=ui.C["ok"] if ok else ui.C["bad"])
        elif kind == "err":
            self.state_lbl.configure(text=str(payload), foreground=ui.C["bad"])


class JobsDialog(tk.Toplevel):
    """Tick the jobs to open together. `.result` is their paths, by name order, or None."""

    def __init__(self, parent, jobs, labels, open_paths=(), title="Open several batches",
                 text="Click each batch to open, and click again to leave it out. They are priced, "
                      "checked and graded as one list; each keeps its own files.",
                 ok="Open together"):
        super().__init__(parent)
        self.title(title)
        self.geometry("620x460")
        self.transient(parent)
        self.configure(background=ui.C["bg"])
        self.result = None
        self.jobs = jobs
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        ttk.Label(f, style="Muted.TLabel", wraplength=580, justify="left",
                  text=text).grid(
            row=0, column=0, sticky="w", pady=(0, 8))
        wrap, self.tv = ui.tree(f, (("on", "✓", 30, {"anchor": "center"}),
                                    ("name", "Batch", 540, {"stretch": True})),
                                height=12, selectmode="none")
        wrap.grid(row=1, column=0, sticky="nsew")
        self.on = set()
        for i, (_, path, _) in enumerate(jobs):
            self.tv.insert("", "end", iid=str(i), values=("", labels[i] if i < len(labels) else jobs[i][0]))
            if any(_same_path(path, p) for p in open_paths):
                self.toggle(str(i))
        ui.restripe(self.tv)
        self.tv.bind("<Button-1>", lambda e: self.toggle(self.tv.identify_row(e.y)))
        row = ttk.Frame(f)
        row.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self.ok = ttk.Button(row, text=ok, style="Accent.TButton", command=self._ok)
        self.ok.pack(side="right")
        ttk.Button(row, text="Cancel", command=self.destroy).pack(side="right", padx=6)
        self.count = ttk.Label(row, style="Muted.TLabel")
        self.count.pack(side="left")
        self._say()
        self.grab_set()
        self.wait_window()

    def toggle(self, iid):
        if not iid:
            return
        self.on ^= {iid}
        self.tv.set(iid, "on", "✓" if iid in self.on else "")
        self._say()

    def _say(self):
        if hasattr(self, "count"):
            self.count.configure(text=f"{len(self.on)} chosen")
            self.ok.configure(state="normal" if self.on else "disabled")

    def _ok(self):
        chosen = [self.jobs[int(i)] for i in self.on]
        self.result = [p for _, p, _ in sorted(chosen, key=lambda j: hb._sku_key(j[0]))]   # noqa: SLF001
        self.destroy()


class _Choice(tk.Toplevel):
    """Pick one from a short list. `.result` is the label, or None."""

    def __init__(self, parent, prompt, labels):
        super().__init__(parent)
        self.title("👎")
        self.transient(parent)
        self.result = None
        ttk.Label(self, text=prompt, padding=(12, 10, 12, 4)).pack(anchor="w")
        var = tk.StringVar(value=labels[0])
        for lab in labels:
            ttk.Radiobutton(self, text=lab, value=lab, variable=var).pack(anchor="w", padx=16)
        row = ttk.Frame(self, padding=10)
        row.pack(fill="x")
        ttk.Button(row, text="OK", style="Accent.TButton",
                   command=lambda: (setattr(self, "result", var.get()), self.destroy())
                   ).pack(side="right")
        ttk.Button(row, text="Cancel", command=self.destroy).pack(side="right", padx=6)
        self.grab_set()
        self.wait_window()


class _RuleDialog(tk.Toplevel):
    """Your rule for one card. `.result` is {kinds, words, note}, or None if cancelled."""

    def __init__(self, parent, row, kinds, current):
        super().__init__(parent)
        self.title("Rule for this card")
        self.transient(parent)
        self.result = None
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"{row['name']} {row['number']} · {row['set']}",
                  style="Heading.TLabel").pack(anchor="w")
        ttk.Label(f, style="Muted.TLabel", wraplength=380, justify="left",
                  text="Sales of these kinds aren't this card. Kept in Comp Finder, applied "
                       "wherever this card is priced — any condition. A word in the card's own "
                       "name never trips it. Untick everything to remove the rule.").pack(
            anchor="w", pady=(2, 8))
        self.vars = {}
        have = set(current.get("kinds") or [])
        for key, label in kinds:
            v = tk.BooleanVar(value=key in have)
            ttk.Checkbutton(f, text=label, variable=v).pack(anchor="w")
            self.vars[key] = v
        ttk.Label(f, text="Words (comma-separated):").pack(anchor="w", pady=(8, 0))
        self.words = tk.StringVar(value=", ".join(current.get("words") or []))
        ttk.Entry(f, textvariable=self.words, width=44).pack(anchor="w")
        ttk.Label(f, text="Note:").pack(anchor="w", pady=(6, 0))
        self.note = tk.StringVar(value=current.get("note") or "")
        ttk.Entry(f, textvariable=self.note, width=44).pack(anchor="w")
        row_ = ttk.Frame(f)
        row_.pack(fill="x", pady=(10, 0))
        ttk.Button(row_, text="Save rule", style="Accent.TButton", command=self._ok).pack(side="right")
        ttk.Button(row_, text="Cancel", command=self.destroy).pack(side="right", padx=6)
        self.grab_set()
        self.wait_window()

    def _ok(self):
        self.result = {"kinds": [k for k, v in self.vars.items() if v.get()],
                       "words": [w.strip() for w in self.words.get().split(",") if w.strip()],
                       "note": self.note.get().strip()}
        self.destroy()

