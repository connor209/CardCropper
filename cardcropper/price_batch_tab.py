"""
The "Price batches" page: a CardUploader job priced as one batch, by Comp
Finder's house rules, worked through card by card — then pushed back through
the change file and the extension.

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

from . import claims, cu_jobs, folders, grading, house_api, house_batch as hb, market, ui, variants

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


def _p(v):
    return hb.money(v) if v is not None else ""


class PriceBatchTab(ttk.Frame):
    def __init__(self, master, actions=None):
        """`actions`: jobs(), market(title) — set by the window."""
        super().__init__(master, padding=10)
        #: This page's claim on the job it has open (claims.py), and the Comp
        #: Finder calls it uses — {get, post} in tests, Comp Finder otherwise.
        self.claim = None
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
        self.job = None
        self.job_path = ""
        self.batch = None
        self.batch_path = ""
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
        b = ttk.Button(bar, text="CardUploader jobs…",
                       command=lambda: self.actions.get("jobs", lambda: None)())
        b.grid(row=0, column=2, padx=(6, 0))
        ui.tip(b, "Fetch a job from CardUploader with a token from the extension.")
        b = ttk.Button(bar, text="Open file…", style="Ghost.TButton", command=self.open_file)
        b.grid(row=0, column=3, padx=(6, 0))
        ui.tip(b, "Open a saved job-<batch>.json from anywhere.")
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
        ], text="More ▾", tip_text="Price again — answers from the last 24 hours come from "
                                   "Comp Finder's cache and cost nothing.")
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
            ("sku", "SKU", 56), ("title", "Card", 200, {"stretch": True}),
            ("cond", "Cond.", 44), ("current", "CardUploader", 82, {"anchor": "e"}),
            ("comps", "Sold comps", 104, {"anchor": "e"}),
            ("price", "Your price", 74, {"anchor": "e"}), ("diff", "Δ", 56, {"anchor": "e"}),
            ("decision", "Decision", 96), ("status", "Status", 92)),
            height=18, selectmode="extended")
        wrap.grid(row=0, column=0, sticky="nsew")
        for tag, colour in (("thin", ui.C["warn"]), ("failed", ui.C["bad"]),
                            ("ready", ui.C["ok"]), ("checked", ui.C["ok"])):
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
        if self.job_path and self.batch and not self._busy():
            self._save()
            self.load(self.job_path)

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

    def _grades(self, path, job):
        """{sku: listing condition} from grades-<job>.csv, after the listing rules."""
        from . import audits, cli_ops
        folder = os.path.dirname(os.path.abspath(path))
        name = job.get("jobName") or ""
        g = os.path.join(folder, f"grades-{name}.csv")
        if not os.path.exists(g):
            return {}
        final = {s: gr for s, (gr, _, _) in grading.final_grades(grading.read_grades(g)).items()}
        game = hb.game_of(job)
        try:
            _, capped, _ = audits.nm_status(audits.read_audits(cli_ops.paths()["audits"]), game)
        except Exception:                                   # noqa: BLE001
            capped = False
        return hb.listing_conditions(job, final, game, capped)

    def load(self, path):
        if self._busy():
            messagebox.showinfo("Price batches", "Stop pricing (More ▾) before opening "
                                "another batch.", parent=self)
            return

        def run():
            try:
                job = variants.load_job(path)
                grades = self._grades(path, job)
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
                by_job = claims.fetch([job.get("jobName") or ""], get=self.claims_api.get("get"))
                self.events.put(("batch", (path, job, batch, bpath, note, by_job)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", f"Could not open that job: {exc}"))
        threading.Thread(target=run, daemon=True).start()
        threading.Thread(target=self._load_rules, daemon=True).start()

    def _load_rules(self):
        try:
            kinds, rules, _ = house_api.list_rules()
            self.events.put(("rules", (kinds, rules)))
        except Exception:                                   # noqa: BLE001 — offline is fine
            pass

    # ------------------------------------------------------------ saving

    def _save(self):
        if self.batch and self.batch_path:
            try:
                hb.save(self.batch, self.batch_path)
            except OSError as exc:
                self.state_lbl.configure(text=f"Could not save: {exc}", foreground=ui.C["bad"])

    def _change(self, batch, keep_focus=True):
        self.batch = batch
        self._save()
        self._fill(keep_focus=keep_focus)
        self._touch()

    # ------------------------------------------------------------ who else

    def _progress_counts(self):
        t = hb.totals((self.batch or {}).get("rows") or [])
        return t["priced"], t["cards"]

    def _touch(self, force=False):
        """Tell this job's claim how far pricing has got."""
        if self.claim is not None and self.batch:
            self.claim.update("working", *self._progress_counts(), force=force)

    def on_exit(self):
        """The app is closing: let the other computer know this job is free."""
        if self.claim is not None and self.batch:
            self.claim.release(*self._progress_counts(), wait=True)

    # ------------------------------------------------------------ grading here

    def grade_by_eye(self):
        if not self.job or not self.job_path:
            messagebox.showinfo("Grade by eye", "Pick a batch first.", parent=self)
            return
        from .eye_grade import EyeGrader
        EyeGrader(self.winfo_toplevel(), self.job_path, self.job, start_sku=self.focus_sku,
                  on_change=self._graded_elsewhere)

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
        self._pickup_after = None
        if not self.batch or not self.job or not self.job_path:
            return
        try:
            grades = self._grades(self.job_path, self.job)
            printings = variants.chosen_variants(self.job_path, self.job)
        except Exception:                                   # noqa: BLE001 — a file mid-write
            return
        before = {r["sku"]: (r["condition"], r["variant"], r.get("graded")) for r in self.batch["rows"]}
        merged, _, _ = hb.merge_job(self.batch, self.job, grades, printings)
        moved = [r["sku"] for r in merged["rows"]
                 if before.get(r["sku"]) != (r["condition"], r["variant"], r.get("graded"))]
        if not moved:
            return
        self._change(hb.log(merged, f"picked up {len(moved)} grade/printing change(s)"))
        reprice = [s_ for s_ in moved if hb.needs_price(self._row(s_) or {})
                   and (self._row(s_) or {}).get("comps") is None]
        self.state_lbl.configure(text=f"{len(moved)} card(s) graded or re-printed — "
                                      + ("pricing them again…" if reprice else "up to date."),
                                 foreground=ui.C["muted"])
        if reprice and not self._busy():
            self.price(skus=reprice)

    def _release(self):
        """Leaving a job before its change file is written: it shows how far it got, warns nobody."""
        if self.claim is not None and self.batch:
            self.claim.flush()
            self.claim.release(*self._progress_counts())

    # ------------------------------------------------------------ pricing

    def price(self, which="unpriced", fresh=False, skus=None):
        if not self.batch:
            return
        if self._busy():
            messagebox.showinfo("Price batches", "Already pricing — Stop first.", parent=self)
            return
        rows = self.batch["rows"]
        if skus is not None:
            todo = [r for r in rows if r["sku"] in set(skus)]
        elif which == "selected":
            sel = set(self.tv.selection())
            # A copy is priced through its first copy; a card joining a live
            # listing is not priced at all.
            leads = {(hb.lead_of(self.batch, s_) or {}).get("sku") for s_ in sel}
            todo = [r for r in rows if r["sku"] in leads]
        elif which == "all":
            todo = [r for r in rows if hb.needs_price(r)]
        else:
            todo = [r for r in rows if hb.needs_price(r)
                    and (r.get("comps") is None or (r["comps"] or {}).get("error"))]
        todo = [r for r in todo if r.get("name")]
        if not todo:
            self.state_lbl.configure(text="Nothing to price.", foreground=ui.C["muted"])
            return
        cards = [hb.card_for_row(r, self.batch["settings"]) for r in todo]
        self.stopping = False
        self.progress.configure(maximum=len(cards), value=0)
        self.state_lbl.configure(text=f"Pricing {len(cards)} card(s) through Comp Finder…",
                                 foreground=ui.C["text"])
        self.price_btn.configure(state="disabled")

        def run():
            done = 0
            try:
                for i in range(0, len(cards), house_api.PER_CALL):
                    if self.stopping:
                        break
                    chunk = cards[i:i + house_api.PER_CALL]
                    out = house_api.price_cards(chunk, fresh=fresh)
                    done += len(chunk)
                    self.events.put(("answers", (out, done, len(cards))))
                self.events.put(("priced", (done, len(cards), "")))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("priced", (done, len(cards), str(exc))))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def stop(self):
        if self._busy():
            self.stopping = True
            self.state_lbl.configure(text="Stopping after the cards in flight…")

    def _settings_changed(self):
        if not self.batch:
            return
        if self._busy():
            self.any_lang.set(self.batch["settings"].get("any_language", False))
            self.overseas.set(self.batch["settings"].get("overseas", False))
            return
        priced = any(r.get("comps") for r in self.batch["rows"])
        if priced and not messagebox.askyesno(
                "Which sales count", "The sold comps already found were for the other choice, "
                "so they are dropped and the batch needs pricing again (from cache where it "
                "can). Prices you typed stay. Go ahead?", parent=self):
            self.any_lang.set(self.batch["settings"].get("any_language", False))
            self.overseas.set(self.batch["settings"].get("overseas", False))
            return
        b = hb.set_settings(self.batch, any_language=self.any_lang.get(),
                            overseas=self.overseas.get())
        self._change(hb.log(b, f"which sales count: every language {self.any_lang.get()}, "
                               f"overseas {self.overseas.get()}"))

    # ------------------------------------------------------------ the table

    def _row(self, sku):
        for r in (self.batch or {}).get("rows", []):
            if r["sku"] == sku:
                return r
        return None

    def _fill(self, keep_focus=True):
        if not self.batch:
            return
        flt = dict((lab, k) for k, lab in hb.FILTERS).get(self.filter_var.get(), "all")
        srt = dict((lab, k) for k, lab in hb.SORTS).get(self.sort_var.get(), "attention")
        sel = set(self.tv.selection())
        self.shown = hb.sort_rows(hb.filter_rows(self.batch["rows"], flt, self.find_var.get()), srt)
        self.tv.delete(*self.tv.get_children())
        for n, r in enumerate(self.shown):
            st = hb.status(r)
            comp_p, comp_n, picked, _ = hb.comps_shown(r)
            c = r.get("comps") or {}
            comps_txt = ""
            if c:
                comps_txt = (_p(comp_p) or "—") + (f" ({comp_n})" if comp_n is not None else "") \
                    + (" ✎" if picked else "")
            price, where = hb.shown_price(self.batch["rows"], r)
            d = None if price is None or r.get("current") is None or where == "joins" \
                else price - r["current"]
            if where == "joins":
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
                r["sku"], hb.listing_title(r) + ("  ✎" if hb.listing_title(r) != r["title"] else ""),
                (f"{r['cu_condition']}→{hb.condition_change(r)}" if hb.condition_change(r)
                 else r["condition"]), _p(r.get("current")), comps_txt,
                price_txt, "" if not d else f"{d / 100:+.2f}", decision,
                hb.STATUS_TEXT.get(st, st)))
        keep = [s for s in sel if self.tv.exists(s)]
        if keep:
            self.tv.selection_set(keep)
        if keep_focus and self.focus_sku and self.tv.exists(self.focus_sku):
            self.tv.focus(self.focus_sku)
        self.summary.configure(text=f"{self.batch.get('jobName') or 'Batch'} — "
                               + hb.summary_line(self.batch["rows"])
                               + (f"   ·   showing {len(self.shown)}"
                                  if len(self.shown) != len(self.batch["rows"]) else ""))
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
        if r.get("joins"):
            lines.append(f"JOINS YOUR LIVE LISTING ({r.get('catalog_sku') or 'same SKU'}) at "
                         f"{_p(r.get('join_price')) or 'its price'}: no price needed — the "
                         "listing keeps its own, and the change file leaves this card alone.")
        elif r.get("copy_of"):
            lead = hb.lead_of(self.batch, r["sku"]) or {}
            lines.append(f"Another copy of {r['copy_of']} ({r.get('catalog_sku')}): one listing, "
                         f"one price — {_p(lead.get('price')) or 'not priced yet'}. Price "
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
        shown, where = hb.shown_price(self.batch["rows"], r)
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

    def set_price(self):
        r = self._row(self.focus_sku)
        if not r:
            return
        if r.get("joins"):
            messagebox.showinfo("Your price", "This card joins a listing you already have, which "
                                "keeps its own price — nothing to set here.", parent=self)
            return
        text = self.price_var.get().strip()
        if not text:
            self._change(hb.set_price(self.batch, r["sku"], None))
            return
        p = hb.parse_price(text)
        if p is None:
            messagebox.showinfo("Your price", f"{text!r} is not a price.", parent=self)
            return
        self._change(hb.set_price(self.batch, r["sku"], p))
        self._next_to_check(r["sku"])

    def use_comps(self):
        if self.focus_sku:
            sku = self.focus_sku
            self._change(hb.bulk(self.batch, [sku], "comps"))
            self._next_to_check(sku)

    def toggle_checked(self):
        r = self._row(self.focus_sku)
        if r:
            checking = not r.get("checked_at")
            self._change(hb.mark_checked(self.batch, [r["sku"]], checking))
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
        if not self.auto_next.get() or not self.batch:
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
            self._change(hb.set_picks(self.batch, self.focus_sku, None))

    def _apply_picks(self, sku, picks, keep=None):
        self._change(hb.set_picks(self.batch, sku, picks))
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
            self._change(hb.use_picks_price(self.batch, sku))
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
        self._change(hb._map(self.batch, {r["sku"]}, lambda x: dict(x, vote=verdict)))  # noqa: SLF001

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
        same = [x["sku"] for x in self.batch["rows"]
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
        if not self.batch:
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
        self._change(hb.log(hb.bulk(self.batch, skus, op, value),
                            f"{dict(hb.BULK).get(op, op)} on {len(skus)} card(s)"))

    # ------------------------------------------------------------ change file

    def write_changes(self):
        if not self.batch or not self.job_path:
            messagebox.showinfo("Write change file", "Pick a batch first.", parent=self)
            return
        import contextlib
        import io
        from . import cli_ops
        self._save()
        folder = os.path.dirname(os.path.abspath(self.job_path))
        name = self.batch.get("jobName") or ""
        argv = [self.job_path, "--price-batch", self.batch_path]
        for flag, fname in (("--grades", f"grades-{name}.csv"),
                            ("--variants", f"variant-queue-{name}.csv")):
            if os.path.exists(os.path.join(folder, fname)):
                argv += [flag, os.path.join(folder, fname)]
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                cli_ops.changes_cmd(argv)
        except (Exception, SystemExit) as exc:              # noqa: BLE001
            messagebox.showerror("Write change file", f"Could not write it: {exc}\n\n"
                                 + out.getvalue(), parent=self)
            return
        path = os.path.join(folder, f"changes-{name or 'job'}.json")
        self.batch = hb.log(self.batch, "change file written")
        self._save()
        if self.claim is not None:
            self.claim.finish(*self._progress_counts())
        if messagebox.askyesno(
                "Change file written",
                out.getvalue().strip() + "\n\nNext, in Chrome: open this job on CardUploader → "
                "CardCropper extension → Apply a change file → pick\n" + path
                + "\n→ check the diff → Apply.\n\nOpen the folder now?", parent=self):
            from .gui import _reveal
            _reveal(folder)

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
            here = [i for i, (_, p, _) in enumerate(jobs) if self.job_path and
                    os.path.normcase(p) == os.path.normcase(os.path.abspath(self.job_path))]
            if here:
                self.job_box.current(here[0])
            elif jobs and not self.job_path:
                self.summary.configure(text="Pick a batch to price.")
            elif not jobs:
                self.summary.configure(text="No saved jobs under the Batches folder yet — "
                                            "CardUploader jobs… to fetch one.")
        elif kind == "batch":
            path, job, batch, bpath, note, by_job = payload
            name = job.get("jobName") or ""
            same_job = self.claim is not None and self.claim.key == claims.job_key(name)
            msg = claims.warning(by_job.get(claims.job_key(name)), "pricing", name)
            if msg and not same_job and not messagebox.askyesno("Already being priced", msg,
                                                                parent=self):
                self.state_lbl.configure(text=f"Not opened: {name} is being priced elsewhere.",
                                         foreground=ui.C["warn"])
                return
            if self.claim is not None and not same_job:
                self._release()
            if not same_job:
                self.claim = claims.Claim(name, "pricing", post=self.claims_api.get("post"))
            self.job_path, self.job, self.batch, self.batch_path = path, job, batch, bpath
            self.any_lang.set(batch["settings"].get("any_language", False))
            self.overseas.set(batch["settings"].get("overseas", False))
            self.focus_sku = None
            self.state_lbl.configure(text=note, foreground=ui.C["muted"])
            self._fill()
            self._touch(force=True)
        elif kind == "rules":
            kinds, rules = payload
            if kinds:
                self.rule_kinds = [(k["key"], k.get("label") or k["key"]) for k in kinds]
            self.rules = rules
        elif kind == "answers":
            out, done, total = payload
            if self.batch:
                self.batch = hb.apply_results(self.batch, out)
                self._save()
                self._fill()
                self._touch()
            self.progress.configure(value=done)
            self.state_lbl.configure(text=f"Priced {done} of {total}…")
        elif kind == "priced":
            done, total, err = payload
            self.price_btn.configure(state="normal")
            if self.batch:
                self.batch = hb.log(self.batch, f"priced {done} of {total} card(s)"
                                    + (f" — stopped: {err}" if err else ""))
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
            self._fill()
            self.refresh_jobs()
        elif kind == "picked":
            sku, picks, ans, keep = payload
            r = self._row(sku)
            if r and r.get("picks") == picks:
                self._change(hb.set_picks(self.batch, sku, picks, ans))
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
                self.batch = hb.log(self.batch, f"rule for {key}: "
                                    + (res.get("described") or "removed"))
                self._save()
                if same:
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

