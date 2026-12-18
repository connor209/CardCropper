"""
The "Stream labels" page: a sticky label per card for a live stream, made
from a CardUploader job and the grades already made on it — see labels.py.

Pick a job, check the list (each card's label as it will print, its grade
beside it), fix anything the job data has wrong or lacks by double-clicking a
card, and Make labels: one PDF, one 51 x 25 mm page per card, written beside
the job and opened for printing.
"""

import os
import queue
import sys
import threading

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from . import cu_jobs, folders, labels, ui

#: Preview scale, screen pixels per point.
PREVIEW = 2.4


class LabelsTab(ttk.Frame):
    def __init__(self, master, actions=None):
        """`actions`: jobs() — opens the CardUploader jobs window."""
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.actions = actions or {}
        self.events = queue.Queue()
        self.worker = None
        self.jobs = []
        self.job = None
        self.job_path = ""
        self.items = []                 # [(label, status)]
        self.rows = {}                  # iid -> label

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        ttk.Label(bar, text="Job").grid(row=0, column=0, padx=(0, 6))
        self.job_var = tk.StringVar()
        self.job_box = ttk.Combobox(bar, textvariable=self.job_var, state="readonly")
        self.job_box.grid(row=0, column=1, sticky="ew")
        self.job_box.bind("<<ComboboxSelected>>", lambda _e: self._picked_job())
        ui.tip(self.job_box, "Every CardUploader job saved under the Batches folder, newest "
                             "first. Its grades (grades-<job>.csv) set each label's condition.")
        b = ttk.Button(bar, text="CardUploader jobs…", command=self._fetch)
        b.grid(row=0, column=2, padx=(6, 0))
        ui.tip(b, "Fetch a job from CardUploader, or collect what the extension saved.")
        b = ttk.Button(bar, text="Open file…", style="Ghost.TButton", command=self.open_file)
        b.grid(row=0, column=3, padx=(6, 0))
        ui.tip(b, "Open a saved job-<batch>.json from anywhere.")
        b = ttk.Button(bar, text="Refresh", style="Ghost.TButton", command=self.refresh_jobs)
        b.grid(row=0, column=4, padx=(6, 0))
        ui.tip(b, "Look for saved jobs again, and read the job's grades again.")
        self.make_btn = ttk.Button(bar, text="Make labels", style="Accent.TButton",
                                   command=self.make)
        self.make_btn.grid(row=0, column=5, padx=(6, 0))
        ui.tip(self.make_btn, "Write the labels as one PDF, a page per card at the label "
                              "size, beside the job — and open it to print. With several "
                              "cards selected, only those; otherwise every card listed.")

        opts = ttk.Frame(self)
        opts.grid(row=1, column=0, sticky="ew", pady=(8, 4))
        self.ungraded = tk.BooleanVar(value=False)
        c = ttk.Checkbutton(opts, text="Include cards not graded", variable=self.ungraded,
                            command=self._fill)
        c.pack(side="left")
        ui.tip(c, "Also label cards with no grade yet, at the condition CardUploader has "
                  "for them. HOLD cards never get a label.")
        self.lp_mp = tk.BooleanVar(value=bool(folders.load_settings().get("labels_lp_mp")))
        c = ttk.Checkbutton(opts, text="Print LP and MP as LP/MP", variable=self.lp_mp,
                            command=self._lp_mp_changed)
        c.pack(side="left", padx=(14, 0))
        ui.tip(c, "For a stream sold as \"LP or MP\": every LP and MP card's badge reads "
                  "LP/MP. Only the labels change; the grades and listings stay LP or MP. "
                  "Kept for every job. To do it for just some cards, right-click → "
                  "Condition → LP/MP.")
        self.adjust = labels.saved_adjust()
        self._layout_win = None
        b = ttk.Button(opts, text="Layout…", command=self.layout_dialog)
        b.pack(side="right", padx=(10, 0))
        ui.tip(b, "Squeeze the label in from its edges, make the text smaller or larger, or "
                  "nudge everything — for a printer that cuts off the edge or does not feed "
                  "the label square. Kept for every job.")
        size = folders.load_settings().get("labels_size") or list(labels.DEFAULT_SIZE)
        self.w_var = tk.StringVar(value=f"{float(size[0]):g}")
        self.h_var = tk.StringVar(value=f"{float(size[1]):g}")
        ttk.Label(opts, text="mm").pack(side="right")
        e = ttk.Entry(opts, textvariable=self.h_var, width=5)
        e.pack(side="right")
        ttk.Label(opts, text=" × ").pack(side="right")
        e2 = ttk.Entry(opts, textvariable=self.w_var, width=5)
        e2.pack(side="right")
        ttk.Label(opts, text="Label size ").pack(side="right")
        for w in (e, e2):
            ui.tip(w, "The label's width × height in mm. 51 × 25 is the label printer's roll; "
                      "another size scales the same layout.")
            w.bind("<FocusOut>", lambda _e: self._preview())
            w.bind("<Return>", lambda _e: self._preview())

        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.grid(row=2, column=0, sticky="nsew")
        left = ttk.Frame(pane)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        wrap, self.tv = ui.tree(left, (
            ("sku", "SKU", 60), ("name", "Name", 170, {"stretch": True}),
            ("set", "Set", 190), ("number", "Number · print", 120),
            ("language", "Language · year", 120), ("condition", "Cond.", 50,
                                                    {"anchor": "center"}),
            ("flaws", "Flaws", 130),
            ("qty", "Qty", 45, {"anchor": "e"}),
            ("status", "", 90)), height=18, selectmode="extended")
        wrap.grid(row=0, column=0, sticky="nsew")
        self.tv.tag_configure("ungraded", foreground=ui.C.get("muted", "#777"))
        self.tv.tag_configure("problem", foreground=ui.C.get("bad", "#b00020"))
        self.tv.bind("<<TreeviewSelect>>", lambda _e: (self._preview(), self._label_button()))
        self._before = ()
        # The widget's own bindings run before Treeview's, so the selection is
        # read here before a click replaces it: a double-click inside a
        # selection of several edits all of them instead of collapsing to one.
        self.tv.bind("<ButtonPress-1>", lambda _e: setattr(
            self, "_before", self.tv.selection()), add="+")
        self.tv.bind("<Double-1>", self._double)
        self.tv.bind("<Return>", lambda _e: self.edit())
        self.tv.bind("<Control-a>", self.select_all)
        self.tv.bind("<Control-A>", self.select_all)
        self.tv.bind("<Escape>", lambda _e: self.tv.selection_set(()))
        self.tv.bind("<Button-3>", self._menu)
        self.tv.bind("<Button-2>", self._menu)
        ui.tip(self.tv, "Each card's label as it will print. Ctrl-click or Shift-click to "
                        "pick several (Ctrl+A for all), then double-click, Enter or Edit — "
                        "a field you change is set on all of them. Right-click for quick "
                        "edits.")
        hint = ttk.Label(left, style="Muted.TLabel",
                         text="Ctrl-click / Shift-click to pick several · Ctrl+A all · "
                              "double-click or Enter to edit them together · right-click "
                              "for quick edits")
        hint.grid(row=1, column=0, sticky="w", pady=(4, 0))
        pane.add(left, weight=3)

        right = ttk.Frame(pane, padding=(14, 0, 0, 0))
        ttk.Label(right, style="Heading.TLabel", text="Preview").pack(anchor="w")
        self.canvas = tk.Canvas(right, width=int(labels._BASE_W * PREVIEW) + 8,  # noqa: SLF001
                                height=int(labels._BASE_H * PREVIEW) + 8,        # noqa: SLF001
                                background="#e6e8ec", highlightthickness=0)
        self.canvas.pack(anchor="w", pady=(6, 6))
        self.edit_btn = b = ttk.Button(right, text="Edit label…", command=self.edit)
        b.pack(anchor="w")
        ui.tip(b, "Correct the selected labels: name, set, number, print, language, year, "
                  "condition, flaws. Kept for this job in labels-<job>.json.")
        self.qty_btn = b = ttk.Button(right, text="Set quantity…", command=self.set_qty)
        b.pack(anchor="w", pady=(6, 0))
        ui.tip(b, "How many copies of the selected labels to print — 100 copies of a card you "
                  "know is NM, say, without grading each. Give it a condition with Edit "
                  "label… if it is not graded. 0 prints none.")
        b = ttk.Button(right, text="Select all", style="Ghost.TButton", command=self.select_all)
        b.pack(anchor="w", pady=(6, 0))
        ui.tip(b, "Select every label listed (Ctrl+A), to edit them all at once.")
        b = ttk.Button(right, text="Undo my edits", style="Ghost.TButton", command=self.reset)
        b.pack(anchor="w", pady=(6, 0))
        ui.tip(b, "Forget the corrections made to the selected labels, back to the job data.")
        self.note = ttk.Label(right, style="Muted.TLabel", wraplength=340, justify="left")
        self.note.pack(anchor="w", pady=(12, 0))
        pane.add(right, weight=2)

        self.head = ttk.Label(self, style="Muted.TLabel")
        self.head.grid(row=3, column=0, sticky="w", pady=(6, 0))

        self.after(150, self._poll)
        self.refresh_jobs()

    # ------------------------------------------------------------ jobs

    def refresh_jobs(self):
        def run():
            try:
                self.events.put(("jobs", cu_jobs.local_jobs()))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", exc))
        threading.Thread(target=run, daemon=True).start()
        if self.job_path:
            self.load(self.job_path)

    def _fetch(self):
        if self.actions.get("jobs"):
            self.actions["jobs"]()

    def open_file(self):
        path = filedialog.askopenfilename(parent=self, title="Open a CardUploader job",
                                          filetypes=[("Job data", "*.json"), ("All", "*.*")])
        if path:
            self.load(path)

    def _picked_job(self):
        i = self.job_box.current()
        if 0 <= i < len(self.jobs):
            self.load(self.jobs[i][1])

    def load(self, path):
        folders.remember("variants", path)
        self.job_path = path
        here = [i for i, (_, p, _) in enumerate(self.jobs)
                if os.path.normcase(p) == os.path.normcase(os.path.abspath(path))]
        if here and self.job_box.current() != here[0]:
            self.job_box.current(here[0])

        lp_mp = self.lp_mp.get()

        def run():
            try:
                from . import variants
                job = variants.load_job(path)
                items = labels.job_labels(path, job)
                if lp_mp:
                    labels.merge_lp_mp(items)
                self.events.put(("job", (path, job, items)))
            except Exception as exc:                          # noqa: BLE001
                self.events.put(("err", exc))
        threading.Thread(target=run, daemon=True).start()

    def _lp_mp_changed(self):
        folders.save_settings(labels_lp_mp=bool(self.lp_mp.get()))
        if self.job_path:
            self.load(self.job_path)

    def _poll(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "jobs":
                    self.jobs = payload
                    self.job_box.configure(values=[
                        f"{n}   ·   {os.path.basename(os.path.dirname(p))}"
                        for n, p, _ in payload])
                    here = [i for i, (_, p, _) in enumerate(payload) if self.job_path and
                            os.path.normcase(p) == os.path.normcase(os.path.abspath(self.job_path))]
                    if here:
                        self.job_box.current(here[0])
                    elif payload and not self.job_path:
                        self.job_box.current(0)
                        self.load(payload[0][1])
                    elif not payload and not self.job_path:
                        self.head.configure(text="No saved jobs under the Batches folder yet — "
                                                 "CardUploader jobs… to fetch one.")
                elif kind == "job":
                    path, job, items = payload
                    if path == self.job_path:
                        self.job, self.items = job, items
                        self._fill()
                elif kind == "err":
                    self.head.configure(text=f"Could not read that job: {payload}")
        except queue.Empty:
            pass
        self.after(150, self._poll)

    # ------------------------------------------------------------ list

    def _shown(self):
        return [(lab, st) for lab, st in self.items
                if st in ("graded", "by hand") or (st == "not graded" and self.ungraded.get())]

    def _fill(self):
        keep = set(self.tv.selection())
        self.tv.delete(*self.tv.get_children())
        self.rows = {}
        for lab, st in self.items:
            if st == "not graded" and not self.ungraded.get():
                continue
            name, set_, num, lang = labels.lines(lab)
            problem = st == "HOLD" or not lab.get("condition") or any(
                labels.unprintable(t) for t in (name, set_, num, lang))
            status = ("HOLD — no label" if st == "HOLD" else
                      "no condition" if not lab.get("condition") else
                      "can't print all" if problem else
                      "not graded" if st == "not graded" else
                      "set by hand" if st == "by hand" else "")
            iid = f"s{lab['sku']}"
            if iid in self.rows:
                iid = f"{iid}-{len(self.rows)}"
            self.tv.insert("", "end", iid=iid, values=(
                lab["sku"], name, set_, num, lang, lab.get("condition", ""),
                labels.flaw_text(lab.get("flaws")), labels.quantity(lab), status),
                tags=("problem",) if problem else ("ungraded",) if st != "graded" else ())
            self.rows[iid] = (lab, st)
        ui.restripe(self.tv)
        keep = [i for i in keep if i in self.rows]
        if keep:
            self.tv.selection_set(keep)
        elif self.rows:
            first = next(iter(self.rows))
            self.tv.selection_set(first)
            self.tv.see(first)
        graded = sum(1 for _, st in self.items if st == "graded")
        hand = sum(1 for _, st in self.items if st == "by hand")
        held = sum(1 for _, st in self.items if st == "HOLD")
        name = (self.job or {}).get("jobName", "")
        self.head.configure(text=f"{name}: {len(self.items)} cards — {graded} graded, "
                                 + (f"{hand} set by hand, " if hand else "")
                                 + f"{len(self.items) - graded - hand - held} not graded, "
                                 f"{held} held. "
                                 f"{len(labels.expand(self._printable(self._targets())))} "
                                 "labels to print.")
        self._label_button()
        self._preview()

    def _selected(self):
        return [self.rows[i] for i in self.tv.selection() if i in self.rows]

    def _targets(self):
        sel = self._selected()
        return sel if len(sel) > 1 else [self.rows[i] for i in self.tv.get_children()]

    @staticmethod
    def _printable(items):
        return [lab for lab, st in items if st != "HOLD" and lab.get("condition")]

    def _label_button(self):
        sel = self._selected()
        many = len(sel) > 1
        self.edit_btn.configure(text=f"Edit {len(sel)} labels…" if many else "Edit label…")
        self.qty_btn.configure(text=f"Set quantity of {len(sel)}…" if many else
                               "Set quantity…")
        n = len(labels.expand(self._printable(self._targets())))
        self.make_btn.configure(text=f"Make {n} label{'s' if n != 1 else ''}"
                                     + (" (selected)" if len(sel) > 1 else ""))

    # ------------------------------------------------------------ preview

    def size(self):
        try:
            w, h = float(self.w_var.get()), float(self.h_var.get())
            if 10 <= w <= 200 and 10 <= h <= 200:
                return (w, h)
        except ValueError:
            pass
        return labels.DEFAULT_SIZE

    def layout_dialog(self):
        """Margins, text size and nudge, changed live on the preview and kept."""
        if self._layout_win is not None and self._layout_win.winfo_exists():
            self._layout_win.lift()
            return
        dlg = self._layout_win = tk.Toplevel(self)
        dlg.title("Label layout")
        dlg.transient(self.winfo_toplevel())
        body = ttk.Frame(dlg, padding=14)
        body.pack(fill="both", expand=True)
        rows = (("left", "Keep clear on the left", "mm", 0.5),
                ("right", "Keep clear on the right", "mm", 0.5),
                ("top", "Keep clear at the top", "mm", 0.5),
                ("bottom", "Keep clear at the bottom", "mm", 0.5),
                ("text", "Text size", "%", 5),
                ("shift_x", "Nudge right (− left)", "mm", 0.5),
                ("shift_y", "Nudge up (− down)", "mm", 0.5))
        vars_ = {}

        def changed(*_):
            vals = {}
            for k, v in vars_.items():
                try:
                    vals[k] = float(v.get())
                except ValueError:
                    return                      # mid-typing: wait for a number
            self.adjust = labels.clean_adjust(vals)
            labels.save_adjust(self.adjust)
            self._preview()

        def load(a):
            for k, v in vars_.items():
                v.set(f"{a[k]:g}")
        for r, (k, text, unit, step) in enumerate(rows):
            ttk.Label(body, text=text).grid(row=r, column=0, sticky="w", pady=2)
            lo, hi = labels._ADJUST_LIMITS[k]                 # noqa: SLF001
            v = tk.StringVar(value=f"{self.adjust[k]:g}")
            sb = ttk.Spinbox(body, textvariable=v, from_=lo, to=hi, increment=step, width=7,
                             command=changed)
            sb.grid(row=r, column=1, sticky="w", padx=(8, 4), pady=2)
            sb.bind("<KeyRelease>", changed)
            ttk.Label(body, text=unit, style="Muted.TLabel").grid(row=r, column=2, sticky="w")
            vars_[k] = v
        ttk.Label(body, style="Muted.TLabel", wraplength=330, justify="left",
                  text="The label's text and badge are squeezed into what is left inside "
                       "the space kept clear — the dashed box on the preview. Text cut off "
                       "on the left: raise Keep clear on the left. Everything a little off "
                       "to one side on every label: nudge it.").grid(
            row=len(rows), column=0, columnspan=3, sticky="w", pady=(8, 0))
        btns = ttk.Frame(body)
        btns.grid(row=len(rows) + 1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        b = ttk.Button(btns, text="Reset", style="Ghost.TButton",
                       command=lambda: (load(labels.DEFAULT_ADJUST), changed()))
        b.pack(side="left")
        ui.tip(b, "Back to the starting layout: 1.5 mm clear on the left, 1 mm on the right.")
        b = ttk.Button(btns, text="Edge to edge", style="Ghost.TButton",
                       command=lambda: (load(labels.NO_ADJUST), changed()))
        b.pack(side="left", padx=(6, 0))
        ui.tip(b, "Exactly the hand-made label: nothing kept clear, no nudge.")
        ttk.Button(btns, text="Done", style="Accent.TButton",
                   command=dlg.destroy).pack(side="right")
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        top = self.winfo_toplevel()
        dlg.geometry(f"+{top.winfo_rootx() + max(0, top.winfo_width() - dlg.winfo_width() - 40)}"
                     f"+{top.winfo_rooty() + 120}")

    def _preview(self):
        cv = self.canvas
        cv.delete("all")
        self._fonts = []
        sel = self._selected()
        if not sel:
            self.note.configure(text="")
            return
        lab, st = sel[0]
        lay = labels.layout(lab, self.size(), self.adjust)
        w, h = lay["page"]
        k = min(PREVIEW, (int(cv["width"]) - 8) / w, (int(cv["height"]) - 8) / h)
        ox, oy = 4, 4

        def xy(x, y):
            return ox + x * k, oy + (h - y) * k
        cv.create_rectangle(*xy(0, h), *xy(w, 0), fill="white", outline="#b8bcc4")
        bx0, by0, bx1, by1 = lay["box"]
        if (bx0, by0, bx1, by1) != (0, 0, w, h):
            # Where the content was squeezed into: the space outside it is kept clear.
            cv.create_rectangle(*xy(bx0, by1), *xy(bx1, by0), outline="#9db4e8", dash=(3, 3))
        if lay["badge"]:
            x0, y0, x1, y1, _ = lay["badge"]
            cv.create_rectangle(*xy(x0, y1), *xy(x1, y0), fill="black", outline="black")
        for x, y, font, fs, t, white in lay["text"]:
            f = tkfont.Font(family="Helvetica", size=-max(1, int(round(fs * k))),
                            weight="bold" if font.endswith("Bold") else "normal")
            px, py = xy(x, y)
            # anchor "sw" sits on the descender; the PDF sets text on its baseline.
            cv.create_text(px, py + f.metrics("descent"), text=t, anchor="sw", font=f,
                           fill="white" if white else "black")
            self._fonts.append(f)
        notes = []
        if st == "HOLD":
            notes.append("Held — this card gets no label.")
        elif st == "not graded":
            notes.append("Not graded: the condition is CardUploader's, not yours.")
        elif st == "by hand":
            notes.append("Not graded: the condition was set by hand here.")
        if labels.quantity(lab) != 1:
            notes.append(f"Prints {labels.quantity(lab)} copies.")
        if not lab.get("condition") and st != "HOLD":
            notes.append("No condition, so no label — grade it, or Edit label….")
        if any(labels.unprintable(t) for t in labels.lines(lab)):
            notes.append("Some characters cannot be printed in the label font and come "
                         "out as plain letters or '?'. Edit label… to write it in English.")
        if len(sel) > 1:
            notes.append(f"{len(sel)} selected — Make labels prints only those.")
        self.note.configure(text="\n\n".join(notes))

    # ------------------------------------------------------------ edits

    def _overrides(self):
        return labels.overrides_path(self.job_path, self.job or {})

    def select_all(self, _e=None):
        kids = self.tv.get_children()
        self.tv.selection_set(kids)
        return "break"

    def _double(self, e):
        row = self.tv.identify_row(e.y)
        if row and row in self._before and len(self._before) > 1:
            self.tv.selection_set(self._before)
        self.edit()
        return "break"

    def _menu(self, e):
        row = self.tv.identify_row(e.y)
        if row and row not in self.tv.selection():
            self.tv.selection_set(row)
        sel = self._selected()
        if not sel:
            return
        n = len(sel)
        what = f"{n} labels" if n > 1 else "label"
        m = tk.Menu(self, tearoff=False)
        m.add_command(label=f"Edit {what}…", command=self.edit)
        cond = tk.Menu(m, tearoff=False)
        for c in labels.CONDITIONS:
            cond.add_command(label=c, command=lambda c=c: self.set_field("condition", c))
        m.add_cascade(label="Condition", menu=cond)
        flaws = tk.Menu(m, tearoff=False)
        have = [labels.flaw_list(lab.get("flaws")) for lab, _ in sel]
        extra = [f for h in have for f in h if f not in labels.FLAWS]
        keep = m._flaw_vars = []
        for f in list(labels.FLAWS) + list(dict.fromkeys(extra)):
            on = all(f in h for h in have)
            # Ticked when every selected card has it: clicking takes it off them
            # all; otherwise it is added to every one.
            var = tk.BooleanVar(m, value=on)
            keep.append(var)                # a variable dropped by Python loses its tick
            flaws.add_checkbutton(label=f, variable=var,
                                  command=lambda f=f, on=on: self.set_flaw(f, not on))
        flaws.add_separator()
        flaws.add_command(label="No flaws", command=lambda: self.set_field("flaws", ""))
        m.add_cascade(label="Flaws", menu=flaws)
        m.add_command(label="Quantity…", command=self.set_qty)
        m.add_separator()
        m.add_command(label="Select all", command=self.select_all)
        m.add_command(label=f"Undo my edits to {what}", command=self.reset)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def set_field(self, field, value):
        """Set one field on every selected label, and keep it."""
        sel = self._selected()
        if not sel or not self.job:
            return
        path = self._overrides()
        try:
            labels.save_overrides(path, labels.apply_edits(
                labels.read_overrides(path), [lab for lab, _ in sel], {field: value}))
        except OSError as exc:
            messagebox.showerror("Stream labels", f"Could not save the edits: {exc}",
                                 parent=self)
            return
        self.load(self.job_path)

    def set_flaw(self, flaw, on):
        """Add a flaw to every selected label, or take it off them all, and keep it."""
        sel = self._selected()
        if not sel or not self.job:
            return
        path = self._overrides()
        try:
            labels.save_overrides(path, labels.set_flaw(
                labels.read_overrides(path), [lab for lab, _ in sel], flaw, on))
        except OSError as exc:
            messagebox.showerror("Stream labels", f"Could not save the edits: {exc}",
                                 parent=self)
            return
        self.load(self.job_path)

    def edit(self):
        sel = self._selected()
        if not sel or not self.job:
            return
        first = sel[0][0]
        dlg = tk.Toplevel(self)
        dlg.title("Edit label" if len(sel) == 1 else f"Edit {len(sel)} labels")
        dlg.transient(self.winfo_toplevel())
        body = ttk.Frame(dlg, padding=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        names = {"name": "Name", "set": "Set (code)", "number": "Number", "finish": "Print",
                 "language": "Language", "year": "Year", "condition": "Condition",
                 "flaws": "Flaws", "qty": "Copies (qty)"}
        labs = [lab for lab, _ in sel]
        if "qty" in labels.EDITABLE:
            for lab in labs:
                lab.setdefault("qty", "1")
        vars_ = {}
        for r, f in enumerate(labels.EDITABLE):
            ttk.Label(body, text=names[f]).grid(row=r, column=0, sticky="w", pady=2)
            same = labels.common(labs, f)
            v = tk.StringVar(value=same if same is not None else "")
            if f == "condition":
                e = ttk.Combobox(body, textvariable=v, values=labels.CONDITIONS, width=42)
            elif f == "flaws":
                e = ttk.Frame(body)
                ent = ttk.Entry(e, textvariable=v, width=34)
                ent.pack(side="left", fill="x", expand=True)
                mb = ttk.Menubutton(e, text="Add ▾")
                pick = tk.Menu(mb, tearoff=False)

                def add(flaw, v=v):
                    v.set(labels.flaw_text(labels.flaw_list(v.get()) + [flaw]))
                for fl in labels.FLAWS:
                    pick.add_command(label=fl, command=lambda fl=fl: add(fl))
                pick.add_separator()
                pick.add_command(label="Clear", command=lambda v=v: v.set(""))
                mb["menu"] = pick
                mb.pack(side="left", padx=(6, 0))
                ui.tip(ent, "Why the card is the condition it is, printed in brackets above "
                            "the badge — (creased). Pick from Add, or type your own, "
                            "separated by commas.")
            else:
                e = ttk.Entry(body, textvariable=v, width=44)
            e.grid(row=r, column=1, sticky="ew", pady=2, padx=(8, 0))
            if same is None:
                ttk.Label(body, style="Muted.TLabel", text="mixed").grid(
                    row=r, column=2, sticky="w", padx=(6, 0))
            vars_[f] = (v, v.get())
            if r == 0:
                e.focus_set()
        if len(sel) > 1:
            ttk.Label(body, style="Muted.TLabel", wraplength=420, justify="left",
                      text=f"Editing {len(sel)} labels. Only the fields you change are set on "
                           "all of them; the rest — and any marked mixed that you leave "
                           "blank — stay as each label has them.")\
                .grid(row=len(labels.EDITABLE), column=0, columnspan=3, sticky="w", pady=(6, 0))

        def save(_e=None):
            q, was_q = vars_["qty"]
            if q.get().strip() != was_q.strip() and labels.parse_qty(q.get()) is None:
                messagebox.showerror("Edit label", f"Copies must be a whole number from 0 to "
                                     f"{labels.MAX_QTY}.", parent=dlg)
                return
            changes = {f: v.get().strip() for f, (v, was) in vars_.items()
                       if v.get().strip() != was.strip()}
            if "qty" in changes:
                changes["qty"] = str(labels.parse_qty(changes["qty"]))
            dlg.destroy()
            if not changes:
                return
            path = self._overrides()
            try:
                labels.save_overrides(path, labels.apply_edits(
                    labels.read_overrides(path), labs, changes))
            except OSError as exc:
                messagebox.showerror("Edit label", f"Could not save the edits: {exc}",
                                     parent=self)
                return
            self.load(self.job_path)
        btns = ttk.Frame(body)
        btns.grid(row=len(labels.EDITABLE) + 1, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btns, text="Cancel", style="Ghost.TButton",
                   command=dlg.destroy).pack(side="right")
        ttk.Button(btns, text="Save", style="Accent.TButton", command=save).pack(
            side="right", padx=(0, 6))
        dlg.bind("<Return>", save)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        top = self.winfo_toplevel()
        dlg.geometry(f"+{top.winfo_rootx() + max(0, (top.winfo_width() - dlg.winfo_width()) // 2)}"
                     f"+{top.winfo_rooty() + max(0, (top.winfo_height() - dlg.winfo_height()) // 3)}")

    def set_qty(self):
        from tkinter import simpledialog
        sel = self._selected()
        if not sel or not self.job:
            return
        now = {labels.quantity(lab) for lab, _ in sel}
        which = "this label" if len(sel) == 1 else f"each of the {len(sel)} selected labels"
        text = simpledialog.askstring(
            "Set quantity", f"Copies of {which} to print (0-{labels.MAX_QTY}):", parent=self,
            initialvalue=str(now.pop()) if len(now) == 1 else "")
        if text is None:
            return
        n = labels.parse_qty(text)
        if n is None:
            messagebox.showerror("Set quantity", f"Copies must be a whole number from 0 to "
                                 f"{labels.MAX_QTY}.", parent=self)
            return
        self.set_field("qty", str(n))

    def reset(self):
        sel = self._selected()
        if not sel or not self.job:
            return
        path = self._overrides()
        ov = labels.read_overrides(path)
        for lab, _ in sel:
            ov.pop(lab["sku"], None)
        labels.save_overrides(path, ov)
        self.load(self.job_path)

    # ------------------------------------------------------------ print

    def make(self):
        if not self.job:
            return
        todo = self._printable(self._targets())
        if not labels.expand(todo):
            messagebox.showinfo("Stream labels", "No labels to make: no card here has a "
                                "condition, or every quantity is 0. Grade the job first, set "
                                "a condition with Edit label…, or tick Include cards not "
                                "graded.", parent=self)
            return
        size = self.size()
        folders.save_settings(labels_size=list(size))
        path = labels.pdf_path(self.job_path, self.job, size)
        try:
            labels.write_pdf(path, todo, size, self.adjust)
            pages = len(labels.expand(todo))
        except OSError as exc:
            messagebox.showerror("Stream labels", f"Could not write {path}: {exc}\n\nIs it "
                                 "open in a PDF viewer? Close it and try again.", parent=self)
            return
        self.head.configure(text=f"{pages} labels → {path}")
        _open(path)


def _open(path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)                              # noqa: S606
        else:
            from .gui import _reveal
            _reveal(path)
    except Exception:                                       # noqa: BLE001
        pass
