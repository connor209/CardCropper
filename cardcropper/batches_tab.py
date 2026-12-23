"""
The "Batches" page: the job board. Every batch under a folder, made here or
fetched from CardUploader, how far each has got, who has it, and what to do
to it next.

Tick several and grade them, price them, or write their change files in one
go; or take one batch's next step. Worked out from the files each step
writes (`pipeline`), so it is never out of step with them. Who is on what
comes from Comp Finder's claims (`claims`), and the batches not fetched here
from CardUploader's history as last listed; without either, the board is
simply this computer's batches.
"""

import os
import queue
import threading
import time
import webbrowser

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import change_files, claims, cu_jobs, folders, pipeline, today, ui, variants

SHOW = (("todo", "To do"), ("theirs", "Someone else's"), ("remote", "Not fetched"),
        ("done", "Done"), ("all", "All"))
COLUMNS = ("graded", "priced", "pushed", "listed")


class BatchesTab(ttk.Frame):
    def __init__(self, master, actions=None, claims_get=None):
        """
        `actions` maps a page key to `open(batch)` — set by the window, it
        shows that page with the batch's file loaded — and "price_many" to
        `open(job paths)`. `claims_get` stands in for Comp Finder in tests.
        """
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.actions = actions or {}
        self.claims_get = claims_get
        self.worker = None
        self.again = False              # asked to look again while already looking
        self.later = None
        self.events = queue.Queue()
        self.all = []                   # every batch, in the board's order
        self.batches = {}               # row id -> batch, for the rows on screen
        self.by_job = {}                # job key -> {stage: claim}
        self.ticked = set()             # keys of the ticked batches

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Batches under").grid(row=0, column=0, padx=(0, 6))
        self.root_var = tk.StringVar(value=folders.load_settings().get("batches_root", ""))
        e = ttk.Entry(bar, textvariable=self.root_var)
        e.grid(row=0, column=1, sticky="ew")
        e.bind("<Return>", lambda _e: self.refresh())
        ui.tip(e, "The folder your batches live under — the scan folders, cropped folders, "
                  "manifests, job data and condition outputs. Searched a few levels deep. "
                  "Remembered.")
        b = ttk.Button(bar, text="Browse…", style="Ghost.TButton", command=self.pick)
        b.grid(row=0, column=2, padx=(6, 0))
        ui.tip(b, "Choose the folder.")
        self.scan_btn = ttk.Button(bar, text="Refresh", command=self.refresh)
        self.scan_btn.grid(row=0, column=3, padx=(6, 0))
        ui.tip(self.scan_btn, "Look again at every batch's files, and at who has what. Also "
                              "done each time this page is opened.")

        filt = ttk.Frame(self)
        filt.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        self.show_var = tk.StringVar(value="todo")
        seg = ui.segmented(filt, self.show_var, SHOW, command=self._draw)
        seg.pack(side="left")
        ui.tip(seg, "To do: yours, with something left. Someone else's: begun on another "
                    "computer and not on this one. Not fetched: in CardUploader's history as "
                    "you last listed it, with no job data here.")
        ttk.Label(filt, text="Find").pack(side="left", padx=(14, 6))
        self.find_var = tk.StringVar()
        e = ttk.Entry(filt, textvariable=self.find_var, width=18)
        e.pack(side="left")
        self.find_var.trace_add("write", lambda *_: self._draw())
        ui.tip(e, "Filter by batch name.")
        self.collect_btn = ttk.Button(filt, text="", style="Accent.TButton", command=self.collect)
        ui.tip(self.collect_btn, "File what the extension saved to Downloads beside its batches: "
                                 "job data, and what it pushed.")

        self.status = ttk.Label(self, style="Muted.TLabel")
        self.status.grid(row=2, column=0, sticky="w", pady=(8, 4))

        wrap, self.tv = ui.tree(self, (
            ("on", "✓", 30, {"anchor": "center"}), ("name", "Batch", 186),
            ("next", "Next step", 180), ("cards", "Cards", 50, {"anchor": "e"}),
            ("value", "Value", 80, {"anchor": "e"}), ("age", "Days", 46, {"anchor": "e"}),
            ("graded", "Graded", 84), ("priced", "Priced", 128), ("pushed", "Pushed", 150),
            ("listed", "Listed", 70), ("who", "Who", 190, {"stretch": True})), height=16)
        wrap.grid(row=3, column=0, sticky="nsew")
        self.tv.tag_configure("done", foreground=ui.C["muted"])
        self.tv.tag_configure("todo", foreground=ui.C["text"])
        self.tv.tag_configure("trouble", foreground=ui.C["bad"])
        self.tv.bind("<Button-1>", self._clicked)
        self.tv.bind("<space>", lambda _e: self._tick(self.tv.selection()))
        self.tv.bind("<Double-1>", self._double)
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self._picked())
        ui.tip(self.tv, "Every batch, what is nearest to being for sale first. Click the ✓ "
                        "column (or press Space) to tick batches for the buttons below; "
                        "double-click one to go to its next step.")

        self.detail = ttk.Label(self, style="Muted.TLabel", justify="left")
        self.detail.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        ui.wrap_to_width(self.detail)

        act = ttk.Frame(self)
        act.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        self.next_btn = ttk.Button(act, text="Go to next step", style="Accent.TButton",
                                   command=self.go_next, state="disabled")
        self.next_btn.pack(side="left")
        ui.tip(self.next_btn, "Do the selected batch's next step, on the page it happens on, "
                              "with its file loaded.")
        self.many = {}
        for key, text, cmd, tiptext in (
                ("grade", "Grade", self.grade, "Grade the ticked batches by eye, one running into "
                                               "the next."),
                ("price", "Price", self.price, "Open the ticked batches together on Price "
                                               "batches."),
                ("write", "Write change file", self.write,
                 "Write each ticked batch's change file from its grades, prices and printings, "
                 "and one file holding them all to pick in the extension."),
                ("fetch", "Fetch again", self.fetch,
                 "Read the ticked batches from CardUploader again: what is listed, and the "
                 "prices it has now. Needs the token pasted in CardUploader jobs… since the "
                 "app was opened.")):
            b = ttk.Button(act, text=text, command=cmd, state="disabled")
            b.pack(side="left", padx=(6, 0))
            ui.tip(b, tiptext + " With none ticked, the selected one.")
            self.many[key] = (b, text)
        jobs = ttk.Button(act, text="CardUploader jobs…", style="Ghost.TButton",
                          command=self.open_jobs)
        jobs.pack(side="right", padx=(6, 0))
        ui.tip(jobs, "Fetch a job's data from CardUploader (with a token from the extension), "
                     "or file what the extension saved to Downloads — beside its batch here.")
        self.labels_btn = ttk.Button(act, text="Stream labels", style="Ghost.TButton",
                                     command=self.go_labels, state="disabled")
        self.labels_btn.pack(side="right", padx=(6, 0))
        ui.tip(self.labels_btn, "Open the batch on the Stream labels page: a label per graded "
                                "card, with quantities, as a PDF to print. Needs the batch's "
                                "CardUploader job data saved beside it (CardUploader jobs…).")
        self.folder_btn = ttk.Button(act, text="Open folder", style="Ghost.TButton",
                                     command=self.open_folder, state="disabled")
        self.folder_btn.pack(side="right", padx=(6, 0))
        ui.tip(self.folder_btn, "Open the batch's folder.")

        self.bind("<Map>", lambda e: self.refresh() if e.widget is self and self.root_var.get()
                  else None, add="+")
        self.after(150, self._poll)

    def on_show(self):
        pass

    # ------------------------------------------------------------ looking

    def pick(self):
        d = filedialog.askdirectory(title="The folder your batches live under",
                                    initialdir=self.root_var.get() or None)
        if d:
            self.root_var.set(os.path.normpath(d))
            self.refresh()

    def refresh(self):
        root = self.root_var.get().strip()
        if not root or not os.path.isdir(root):
            self.status.configure(text="Choose the folder your batches live under.",
                                  foreground=ui.C["warn"])
            return
        if self.worker and self.worker.is_alive():
            self.again = True
            return
        folders.save_settings(batches_root=root)
        if not self.all:
            self.status.configure(text="Looking…", foreground=ui.C["muted"])

        def run():
            try:
                here = pipeline.scan(root)
                history = cu_jobs.saved_history() or {}
                pipeline.mark_listed(here, history)
                away = pipeline.remote(history, [b.name for b in here])
                waiting = len(today._downloads_waiting())         # noqa: SLF001
                self.events.put(("ok", (here + away, waiting)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", f"Could not read the batches: {exc}"))
                return
            # The newest of CardUploader's: whoever is on one, it is a recent one.
            away.sort(key=lambda b: -(b.created or 0))
            by_job = claims.fetch([b.name for b in here if b.kind != "export"]
                                  + [b.name for b in away[:200]], get=self.claims_get)
            self.events.put(("claims", by_job))
        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _soon(self):
        """Something changed in another window: look again once it goes quiet."""
        if self.later is not None:
            self.after_cancel(self.later)
        self.later = self.after(1500, self._later)

    def _later(self):
        self.later = None
        self.refresh()

    def _poll(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "err":
                    self.status.configure(text=payload, foreground=ui.C["bad"])
                elif kind == "say":
                    self._say(payload)
                elif kind == "claims":
                    self.by_job = payload
                    self._draw()
                elif kind == "filed":
                    text, bad = payload
                    messagebox.showinfo("CardUploader", text, parent=self) if not bad else \
                        messagebox.showerror("CardUploader", text, parent=self)
                    self.refresh()
                else:
                    self._fill(*payload)
        except queue.Empty:
            pass
        if self.again and not (self.worker and self.worker.is_alive()):
            self.again = False
            self.refresh()
        self.after(200, self._poll)

    # ------------------------------------------------------------ the board

    @staticmethod
    def _key(b):
        return (b.kind == "export", b.folder if b.kind == "export" else b.name)

    def _claims(self, b):
        return {} if b.kind == "export" else self.by_job.get(claims.job_key(b.name)) or {}

    def _place(self, b):
        """Which of SHOW a batch is under."""
        if not b.worked and claims.someone_elses(self._claims(b)):
            return "theirs"
        if b.kind == "remote" and b.next_page:
            return "remote"
        return "todo" if b.next_page else "done"

    def _fill(self, batches, waiting=0):
        self.all = sorted(batches, key=pipeline.attention)
        self.ticked &= {self._key(b) for b in self.all}
        if waiting:
            self.collect_btn.configure(text=f"Collect {waiting} from Downloads")
            self.collect_btn.pack(side="right")
        else:
            self.collect_btn.pack_forget()
        self._draw()

    def _draw(self):
        keep = self._selected()
        show, find = self.show_var.get(), self.find_var.get().strip().lower()
        self.tv.delete(*self.tv.get_children())
        self.batches = {}
        places = {}
        now = time.time()
        for i, b in enumerate(self.all):
            place = self._place(b)
            places[place] = places.get(place, 0) + 1
            if show not in ("all", place) or find not in b.name.lower():
                continue
            cells = []
            for s in COLUMNS:
                done, text = b.stages.get(s, (None, ""))
                cells.append("—" if done is None and b.kind != "remote"
                             else ("✓ " if done else "") + text)
            step = b.next_step
            if place == "theirs":
                step = "With someone else"
            tag = "trouble" if b.stopped else "todo" if b.next_page else "done"
            iid = str(i)
            self.tv.insert("", "end", iid=iid, tags=(tag,), values=(
                "✓" if self._key(b) in self.ticked else "", b.name, step, b.cards or "",
                f"£{b.value:,.2f}" if b.value else "",
                int((now - b.created) // 86400) if b.created else "",
                *cells, claims.label(self._claims(b)) or ("from an export" if b.kind == "export"
                                                          else "")))
            self.batches[iid] = b
            if keep is not None and self._key(b) == self._key(keep):
                self.tv.selection_set(iid)
        ui.restripe(self.tv)
        if self.all:
            text = " · ".join(f"{places[k]} {label.lower()}" for k, label in SHOW if places.get(k))
            if not self.batches:
                text += ". None to show here."
        else:
            text = ("No batches found here (no manifest or CardUploader job data, and no folder "
                    "with triage.csv and conditioning-review.csv).")
        self.status.configure(text=text, foreground=ui.C["muted"])
        self._picked()

    def _selected(self):
        sel = self.tv.selection()
        return self.batches.get(sel[0]) if sel else None

    def _say(self, text, colour="muted"):
        self.detail.configure(text=text, foreground=ui.C[colour])

    def _picked(self):
        b = self._selected()
        self.folder_btn.configure(state="normal" if b and b.folder else "disabled")
        can = bool(b and self._can_go(b))
        self.next_btn.configure(state="normal" if can else "disabled",
                                text=f"{b.next_step}…" if can else "Go to next step")
        self.labels_btn.configure(state="normal" if b and b.files.get("job")
                                  and "labels" in self.actions else "disabled")
        on = self._chosen()
        for key, (btn, text) in self.many.items():
            fit = [x for x in on if self._fits(key, x)]
            btn.configure(state="normal" if fit else "disabled",
                          text=f"{text} ({len(on)})" if self.ticked else text)
        if b is None:
            self._say(f"{len(self.ticked)} ticked" if self.ticked else "")
            return
        notes = [b.stages.get("fetched", (0, ""))[1], b.stages.get("changes", (0, ""))[1]]
        if b.stages.get("variants", (None,))[0] is not None:
            notes.append(f"printings: {b.stages['variants'][1]}")
        self._say("  ·  ".join(x for x in ([b.trouble] + notes + [b.folder]) if x),
                  "warn" if b.trouble else "muted")

    # ------------------------------------------------------------ ticking

    def _clicked(self, e):
        row = self.tv.identify_row(e.y)
        if row and self.tv.identify_column(e.x) == "#1":
            self._tick([row])
            return "break"
        return None

    def _double(self, e):
        if self.tv.identify_row(e.y) and self.tv.identify_column(e.x) != "#1":
            self.go_next()

    def _tick(self, rows):
        for iid in rows:
            k = self._key(self.batches[iid])
            self.ticked ^= {k}
            self.tv.set(iid, "on", "✓" if k in self.ticked else "")
        self._picked()

    def _chosen(self):
        """The ticked batches, else the selected one. A tick holds when its row is filtered away."""
        if self.ticked:
            return [b for b in self.all if self._key(b) in self.ticked]
        b = self._selected()
        return [b] if b else []

    @staticmethod
    def _fits(key, b):
        return bool(b.job_id) if key == "fetch" else bool(b.files.get("job"))

    def _jobs(self, key, title):
        """[(name, job path)] of the chosen batches that have job data, saying which are left out."""
        chosen = self._chosen()
        jobs = sorted(((b.name, b.files["job"]) for b in chosen if self._fits(key, b)),
                      key=lambda j: _name_key(j[0]))
        out = [b.name for b in chosen if not self._fits(key, b)]
        if jobs and out and not messagebox.askokcancel(
                title, f"No job data here for {', '.join(out)}: fetch it first.\n\nGo on with "
                       f"the other {len(jobs)}?", parent=self):
            return []
        return jobs

    # ------------------------------------------------------------ doing

    def grade(self):
        jobs, bad = [], []
        for name, path in self._jobs("grade", "Grade by eye"):
            try:
                jobs.append((path, variants.load_job(path)))
            except Exception as exc:                        # noqa: BLE001
                bad.append(f"{name}: {exc}")
        if bad:
            messagebox.showerror("Grade by eye", "Could not open:\n\n" + "\n".join(bad), parent=self)
        if jobs:
            from .eye_grade import EyeGrader
            EyeGrader(self.winfo_toplevel(), *jobs[0], on_change=self._soon, jobs=jobs)

    def price(self):
        jobs = self._jobs("price", "Price batches")
        if jobs and "price_many" in self.actions:
            self.actions["price_many"]([p for _, p in jobs])

    def write(self):
        jobs = self._jobs("write", "Write change file")
        if jobs:
            done = change_files.write_and_offer(self, jobs)
            self._priced(done)
            self.refresh()

    def _priced(self, paths):
        """The change file is the end of pricing: say so to the other computer."""
        for b in self.all:
            if b.files.get("job") in paths and b.files.get("pricebatch"):
                pb = pipeline.price_summary(b.files["pricebatch"]) or {}
                claims.Claim(b.name, "pricing").finish(pb.get("priced"), pb.get("cards"))

    def fetch(self):
        """The chosen jobs read again, with the token pasted since the app was opened."""
        from . import carduploader_api, cu_window
        token = cu_window._TOKEN["value"]                     # noqa: SLF001
        todo = [b for b in self._chosen() if b.job_id]
        if not token or not todo:
            self.open_jobs()
            return
        root = self.root_var.get().strip()

        def run():
            saved, failed = 0, []
            for n, b in enumerate(todo, 1):
                self.events.put(("say", f"Fetching {b.name} ({n} of {len(todo)})…"))
                try:
                    cu_jobs.fetch_job({"id": b.job_id, "name": b.name}, token, root)
                    saved += 1
                except carduploader_api.NotSignedIn:
                    failed.append("CardUploader did not take the token. Copy a fresh one from the "
                                  "extension into CardUploader jobs….")
                    break
                except Exception as exc:                    # noqa: BLE001
                    failed.append(f"{b.name}: {exc}")
            self.events.put(("filed", (f"Fetched {saved} of {len(todo)}."
                                       + ("\n\n" + "\n".join(failed) if failed else ""),
                                       bool(failed))))
        threading.Thread(target=run, daemon=True).start()

    def collect(self):
        root = self.root_var.get().strip()

        def run():
            try:
                moved = cu_jobs.collect_downloads(root)
            except Exception as exc:                        # noqa: BLE001
                self.events.put(("filed", (f"Could not file everything from Downloads: {exc}", True)))
                return
            n = sum(1 for _, p in moved if os.path.basename(p).startswith("job-"))
            pushed = sum(1 for _, p in moved if os.path.basename(p).startswith("push-receipt-"))
            text = f"Filed {n} batch(es)" + (f", {pushed} with what was pushed" if pushed else "")
            self.events.put(("filed", (text + "." if moved else "Nothing in Downloads.", False)))
        threading.Thread(target=run, daemon=True).start()

    def open_jobs(self):
        self.actions.get("jobs", lambda: None)()

    def _can_go(self, b):
        return b.next_page in ("jobs", "changes", "push", "list") or b.next_page in self.actions or \
            (b.next_page == "grade" and bool(b.files.get("job")))

    def go_next(self):
        """The selected batch's own next step, whatever is ticked."""
        b = self._selected()
        if not b or not self._can_go(b):
            return
        page = b.next_page
        if page in ("grade", "changes") and b.files.get("job"):
            kept, self.ticked = self.ticked, set()
            try:
                self.grade() if page == "grade" else self.write()
            finally:
                self.ticked = kept
        elif page == "jobs":
            self.open_jobs()
        elif page == "push":
            self.push(b)
        elif page == "list":
            if messagebox.askokcancel(
                    "List it on CardUploader", f"{b.stages['listed'][1]} of {b.name} are listed, as "
                    "of when it was last fetched.\n\nList the rest on CardUploader, then Fetch "
                    "again here to tick it off.\n\nOpen CardUploader now?", parent=self):
                webbrowser.open("https://carduploader.com/")
        elif page in self.actions:
            self.actions[page](b)

    def push(self, b):
        path = b.files.get("changes", "")
        if messagebox.askyesno(
                "Push it with the extension", (f"{b.trouble}\n\n" if b.trouble else "")
                + f"In Chrome, open {b.name} on CardUploader → CardCropper extension → Apply a change "
                f"file → pick\n{path}\n→ check the diff → Apply.\n\nThen Collect from Downloads "
                "here. For several at once, tick them and Write change file: it makes one file for "
                "them all.\n\nOpen the folder now?", parent=self):
            from .gui import _reveal
            _reveal(os.path.dirname(path))

    def go_labels(self):
        b = self._selected()
        if b and b.files.get("job") and "labels" in self.actions:
            self.actions["labels"](b)

    def open_folder(self):
        b = self._selected()
        if b and b.folder:
            from .gui import _reveal
            _reveal(b.folder)


def _name_key(name):
    from .house_batch import _sku_key
    return _sku_key(name)
