"""
The CardCropper window.

Tkinter on purpose: it ships with CPython, so the frozen .exe needs no
third-party UI toolkit and stays one file a person can double-click.

The Crop tab is one screen. Add scans, look at how they paired, fix the pairs
that are wrong, press Crop. There is no wizard because there is only one
decision on it worth pausing over — whether the front and back on each row
belong to the same card — and a wizard would hide exactly that behind a step.

A second tab makes the day's empty scan folders before a session starts —
`26.09.26 - 001`, `26.09.26 - 002`, … — which is where the scans this screen
reads come from. A third, Split (see `stacks_tab`), is the other way to get
there: one long scanning run filed afterwards into a folder per stack.

Scans that hold both faces at once fold into the same screen: a row is still
one card, its two columns still name where each face came from, and Swap still
turns a row round. The only difference is that the two names on such a row are
the same filename, marked (1 of 2) and (2 of 2).
"""

import os
import queue
import subprocess
import sys
import threading
import traceback

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import batch, folders, imaging

APP_NAME = "CardCropper"

#: First entry is the default. The labelled sheet is what the card-conditioning
#: skill produces and what these crops are actually read as — captions on every
#: tile, so a flaw can be named by where it is rather than pointed at.
STYLE_LABELS = {
    "Labelled sheet — corners & edges": "grading",
    "Clean photo, no labels": "listing",
}
NAMING_LABELS = {
    "Grouped — 0001_1_front.jpg": "grouped",
    "Continuous — 0001.jpg, 0002.jpg…": "sequence",
}
ORDER_LABELS = {
    "front, back, then both crops": "crops-last",
    "each face followed by its crops": "interleaved",
}
#: First entry is the default, and it is the detecting one on purpose. Guessing
#: this wrong is silent: a scan holding both faces, run as a single card, fails
#: none of the geometry checks — it just crops the pair's outer corners, two of
#: which are interior artwork.
SPLIT_LABELS = {
    "Detect — one file or two, per scan": "auto",
    "One face per file — front, back, front…": "single",
    "Both faces on every scan": "combined",
}
#: First entry is the default, and it is the one that works it out: every card
#: in a batch has a different front and the same back, so the side that looks
#: like itself on every card is the back. Where the batch cannot show that — a
#: couple of cards, or the same card over and over — it falls back to the first
#: of each pair and says so.
FRONT_LABELS = {
    "Front: work it out": "auto",
    "Front is the left / top one": "first",
    "Front is the right / bottom one": "second",
}
#: What the cards were laid on. Chosen rather than detected: a white backing
#: sheet and a yellow-bordered card cropped flush to its edges are the same
#: pixels — bright, flat, brighter than anything inside them — so there is
#: nothing to detect. Getting it backwards inverts every judgement the app
#: makes, which is too much to risk to save a click.
BACKGROUND_LABELS = {
    "Laid on a dark bed": "dark",
    "Laid on a white backing": "light",
}


def _reveal(path):
    """Open the output folder in the platform's file manager."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)                              # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:                                       # noqa: BLE001
        pass


class App(ttk.Frame):
    def __init__(self, master):
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=3)
        self.rowconfigure(6, weight=2)

        self.cards = []
        self.leftover = []
        # Files as they were added, one list per Add. Pairing never spans two
        # Adds — a folder of fronts-then-backs added after another folder must
        # not pair its first file with the previous folder's last — so the
        # batches are kept apart and re-planned separately when a setting that
        # changes pairing is touched.
        self.batches = []
        #: Whether each file holds both faces, once looked at. Cached so that
        #: flipping between the settings does not re-read the folder.
        self.probed = {}
        #: The last output folder the table was drawn for, so that typing a
        #: path does not re-read the folder on every keystroke.
        self._last_out = None
        #: Whether the output folder was chosen by hand. Until it is, it
        #: follows the scans: each Add points it at a `cropped` folder beside
        #: them, so a day of numbered scan folders is cropped folder by folder
        #: without re-browsing each time. A folder picked by hand stays put, so
        #: several batches can still be cropped into one on purpose; emptying
        #: the box hands it back to the scans.
        self._out_chosen = False
        self._setting_out = False
        #: Set once a crop finishes. The next Add then starts a new batch
        #: instead of adding to one that has already been written.
        self._cropped = False
        self.events = queue.Queue()
        self.worker = None
        self.planner = None
        self.stop_flag = threading.Event()

        self._build_sources()
        self._build_table()
        self._build_options()
        self._build_run()
        self._poll()
        self._refresh()

    # ------------------------------------------------------------ layout

    def _build_sources(self):
        wrap = ttk.Frame(self)
        wrap.grid(row=0, column=0, sticky="ew")

        bar = ttk.Frame(wrap)
        bar.pack(fill="x")
        self.locked = []
        for text, command, pad in (("Add scans…", self.add_files, 0),
                                   ("Add folder…", self.add_folder, 6),
                                   ("Clear", self.clear, 6)):
            b = ttk.Button(bar, text=text, command=command)
            b.pack(side="left", padx=(pad, 0))
            self.locked.append(b)
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
        for text, command, width, pad in (("Swap front/back", self.swap, None, 0),
                                          ("Remove", self.remove, None, 6),
                                          ("▲", lambda: self.move(-1), 3, 6),
                                          ("▼", lambda: self.move(1), 3, 2)):
            kw = {"width": width} if width else {}
            b = ttk.Button(bar, text=text, command=command, **kw)
            b.pack(side="left", padx=(pad, 0))
            self.locked.append(b)

        # Pairing settings sit with the source buttons rather than in Output,
        # because they decide what a ROW IS. Changing one re-reads the files
        # that have been added; changing anything in Output only changes what
        # comes out of them.
        row = ttk.Frame(wrap)
        row.pack(fill="x", pady=(8, 0))
        ttk.Label(row, text="Scans").pack(side="left", padx=(0, 4))
        self.split_var = tk.StringVar(value=list(SPLIT_LABELS)[0])
        self.split_box = ttk.Combobox(row, textvariable=self.split_var,
                                      values=list(SPLIT_LABELS), state="readonly",
                                      width=34)
        self.split_box.pack(side="left", padx=(0, 14))
        self.split_box.bind("<<ComboboxSelected>>", lambda _e: self._replan())

        self.front_var = tk.StringVar(value=list(FRONT_LABELS)[0])
        self.front_box = ttk.Combobox(row, textvariable=self.front_var,
                                      values=list(FRONT_LABELS), state="readonly",
                                      width=28)
        self.front_box.pack(side="left", padx=(0, 14))
        self.front_box.bind("<<ComboboxSelected>>", lambda _e: self._replan())

        self.bg_var = tk.StringVar(value=list(BACKGROUND_LABELS)[0])
        self.bg_box = ttk.Combobox(row, textvariable=self.bg_var,
                                   values=list(BACKGROUND_LABELS), state="readonly",
                                   width=24)
        self.bg_box.pack(side="left")
        self.bg_box.bind("<<ComboboxSelected>>", lambda _e: self._replan())

        self.hint = ttk.Label(self, foreground="#666", text="")
        self.hint.grid(row=1, column=0, sticky="w", pady=(8, 4))

    def _build_table(self):
        wrap = ttk.Frame(self)
        wrap.grid(row=2, column=0, sticky="nsew")
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)

        cols = ("card", "front", "back", "status")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for key, text, width, anchor in (("card", "Card", 60, "center"),
                                         ("front", "Front scan", 260, "w"),
                                         ("back", "Back scan", 260, "w"),
                                         ("status", "Output", 300, "w")):
            self.tree.heading(key, text=text)
            self.tree.column(key, width=width, anchor=anchor,
                             stretch=(key in ("front", "back", "status")))
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        # A row whose two faces came out of one file reads as a mistake — the
        # same filename twice — until you notice the (1 of 2). Tinting it says
        # "meant" before anyone has to read that closely.
        self.tree.tag_configure("combined", background="#eef3fb")
        self.tree.tag_configure("done", foreground="#1a7f37")
        self.tree.tag_configure("failed", foreground="#b3261e")

    def _build_options(self):
        box = ttk.LabelFrame(self, text="Output", padding=8)
        box.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        box.columnconfigure(1, weight=1)

        ttk.Label(box, text="Folder").grid(row=0, column=0, sticky="w")
        self.out_var = tk.StringVar()
        ttk.Entry(box, textvariable=self.out_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(box, text="Browse…", command=self.pick_out).grid(row=0, column=2)

        row = ttk.Frame(box)
        row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.style_var = tk.StringVar(value=list(STYLE_LABELS)[0])
        self.naming_var = tk.StringVar(value=list(NAMING_LABELS)[0])
        self.order_var = tk.StringVar(value=list(ORDER_LABELS)[0])
        for label, var, options, width in (("Crops", self.style_var, STYLE_LABELS, 28),
                                           ("Naming", self.naming_var, NAMING_LABELS, 28),
                                           ("Order", self.order_var, ORDER_LABELS, 30)):
            ttk.Label(row, text=label).pack(side="left", padx=(0, 4))
            cb = ttk.Combobox(row, textvariable=var, values=list(options),
                              state="readonly", width=width)
            cb.pack(side="left", padx=(0, 14))
            cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh())

        self.copy_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(box, text="Write the front and back photos too — the original "
                                  "scan, or the face cut out of a combined one",
                        variable=self.copy_var, command=self._refresh)\
            .grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # On by default, and the safer way round: numbering from the top again
        # writes over a previous batch card for card, and nothing in the folder
        # afterwards shows that one went missing. Carrying on costs nothing if
        # the folder turns out to be empty.
        self.continue_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(box, text="Carry on from the cards already in the output "
                                  "folder, instead of numbering from 0001 again",
                        variable=self.continue_var, command=self._refresh)\
            .grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))

        self.preview = ttk.Label(box, foreground="#666")
        self.preview.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # The numbers in the table depend on what is in the output folder, so
        # the table has to be redrawn when that changes. Reading the folder on
        # every keystroke would be a listdir per character over a cloud drive,
        # so a path is only read once it names a folder that exists.
        self.out_var.trace_add("write", lambda *_a: self._out_changed())
        self.out_var.trace_add("write", lambda *_a: self._out_typed())

    def _build_run(self):
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        bar.columnconfigure(1, weight=1)
        self.run_btn = ttk.Button(bar, text="Crop cards", command=self.start)
        self.run_btn.grid(row=0, column=0)
        self.progress = ttk.Progressbar(bar, mode="determinate")
        self.progress.grid(row=0, column=1, sticky="ew", padx=10)
        self.count = ttk.Label(bar, text="")
        self.count.grid(row=0, column=2)
        self.open_btn = ttk.Button(bar, text="Open folder", state="disabled",
                                   command=lambda: _reveal(self.out_var.get()))
        self.open_btn.grid(row=0, column=3, padx=(10, 0))

        ttk.Label(self, text="Log").grid(row=5, column=0, sticky="w", pady=(10, 2))
        wrap = ttk.Frame(self)
        wrap.grid(row=6, column=0, sticky="nsew")
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)
        self.log = tk.Text(wrap, height=8, wrap="word", state="disabled")
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set)

    # ------------------------------------------------------------ state

    def _say(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def crop_settings(self):
        """
        What this tab would crop with, for the Split tab to crop each stack by
        — one set of crop options in the window rather than two that drift.
        Returns (settings for `stacks.crop_stacks`, a line saying what they are).
        """
        style, naming, order = self._opts()
        settings = dict(style=style, naming=naming, order=order,
                        copy_originals=self.copy_var.get(),
                        front=FRONT_LABELS[self.front_var.get()])
        summary = " · ".join([self.style_var.get(), self.naming_var.get().split(" — ")[0],
                              self.front_var.get()]
                             + ([] if self.copy_var.get() else ["crops only"]))
        return settings, summary

    def _opts(self):
        return (STYLE_LABELS[self.style_var.get()],
                NAMING_LABELS[self.naming_var.get()],
                ORDER_LABELS[self.order_var.get()])

    def _start_index(self):
        """The number this batch's first card would be written as, right now."""
        if not self.continue_var.get():
            return 1
        return batch.next_index(self.out_var.get().strip())

    def _set_out(self, folder):
        """Set the output folder without it counting as chosen by hand."""
        self._setting_out = True
        try:
            self.out_var.set(folder)
        finally:
            self._setting_out = False

    def _out_typed(self):
        if not self._setting_out:
            self._out_chosen = bool(self.out_var.get().strip())

    def _out_changed(self):
        """Redraw when the output folder becomes one that exists — see above."""
        out = self.out_var.get().strip()
        if out == self._last_out:
            return
        if out and not os.path.isdir(out):
            return
        self._last_out = out
        self._refresh()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        style, naming, order = self._opts()
        start = self._start_index()
        for i, card in enumerate(self.cards, 1):
            # The row is numbered by its position, the FILES by where the batch
            # lands in the folder. Everything that addresses a row later —
            # progress, a failure, the done tint — uses the position.
            names = [n for role, n in batch.output_names(start + i - 1, card, naming, order)
                     if self.copy_var.get() or role.endswith("crops")]
            self.tree.insert("", "end", iid=str(i), values=(
                i, card.front.name, card.back.name, ", ".join(names)),
                tags=("combined",) if card.combined else ())
        self.count.configure(text=f"{len(self.cards)} card(s)")
        self.run_btn.configure(state="normal" if self.cards else "disabled")
        if self.leftover:
            self.hint.configure(
                foreground="#b3261e",
                text=f"{len(self.leftover)} scan(s) left over and ignored: "
                     + ", ".join(os.path.basename(p) for p in self.leftover)
                     + " — an odd number of files means a pair is missing.")
        else:
            combined = sum(1 for c in self.cards if c.combined)
            if combined and combined == len(self.cards):
                text = ("Every scan holds both faces. Check that the front is the "
                        "half named (1 of 2) before cropping.")
            elif combined:
                text = (f"{combined} of {len(self.cards)} cards have both faces on "
                        "one scan; the rest pair in filename order. Check the rows "
                        "before cropping.")
            else:
                text = ("Scans pair in filename order: first is the front, second is "
                        "the back. Check the pairs below before cropping.")
            self.hint.configure(foreground="#666", text=text)
        if self.cards:
            names = [n for _, n in batch.output_names(start, self.cards[0], naming, order)]
            held = (f"Output folder already holds {start - 1} card(s).  "
                    if start > 1 else "")
            self.preview.configure(
                text=held + "Card 1 will be written as:  " + "   ".join(names))
        else:
            self.preview.configure(text="")

    # ------------------------------------------------------------ actions

    def _pairing(self):
        return (SPLIT_LABELS[self.split_var.get()], FRONT_LABELS[self.front_var.get()],
                BACKGROUND_LABELS[self.bg_var.get()])

    def _needs_images(self, split, front):
        """Whether planning has to open the scans, and so wants a thread."""
        return split == "auto" or front == "auto"

    def _probe(self, path):
        """
        imaging.probe, remembered — see `self.probed`.

        Keyed by the background setting as well as the path: which way round a
        scan is read changes what is found on it, so the answer cached under
        one setting is not the answer under another.
        """
        key = (path, BACKGROUND_LABELS[self.bg_var.get()])
        if key not in self.probed:
            self.probed[key] = imaging.probe(path, key[1])
        return self.probed[key]

    def _adopt(self, paths):
        if not paths:
            return
        if self._cropped:
            # The table is still showing the batch that was just written. The
            # new scans are the next batch, not more of that one — keeping the
            # old rows would crop them all over again, into the new folder.
            self._say("\nStarting a new batch.")
            self.cards, self.leftover, self.batches = [], [], []
            self._cropped = False
        if not self._out_chosen:
            self._set_out(os.path.join(os.path.dirname(os.path.abspath(paths[0])),
                                       "cropped"))
        self.batches.append(list(paths))
        self._replan(added=len(paths))

    def _replan(self, added=None):
        """
        Rebuild every row from the files that were added.

        Any edits — a swapped row, a removed one, a reordered one — are lost,
        and that is the honest outcome: the settings being changed here decide
        which faces make up a card, so the rows they produced are no longer the
        rows the operator approved. Saying so beats silently keeping half of an
        old pairing.
        """
        if self.planner and self.planner.is_alive():
            return
        if added is None and self.cards:
            self._say("Re-pairing every scan — any swaps, removals or reordering "
                      "are undone.")
        split, front, background = self._pairing()
        if self._needs_images(split, front):
            self._say("Examining scans…")
            self._busy(True)

            def work():
                try:
                    plans = [batch.plan_scans(
                        b, split=split, front=front, probe=self._probe,
                        background=background,
                        progress=lambda i, n, p: self.events.put(("examining", i, n)),
                        faces=lambda i, n: self.events.put(("comparing", i, n)))
                        for b in self.batches]
                    self.events.put(("planned", plans, added))
                except Exception:                           # noqa: BLE001
                    self.events.put(("crashed", traceback.format_exc()))

            self.planner = threading.Thread(target=work, daemon=True)
            self.planner.start()
            return
        self._planned([batch.plan_scans(b, split=split, front=front,
                                        background=background)
                       for b in self.batches], added)

    def _planned(self, plans, added=None):
        self._busy(False)
        self.cards = [c for plan in plans for c in plan.cards]
        self.leftover = [p for plan in plans for p in plan.leftover]
        combined = sum(1 for c in self.cards if c.combined)
        files = sum(len(b) for b in self.batches)
        what = f"Added {len(plans[-1].cards)} card(s) from {added} file(s)." \
            if added else f"{len(self.cards)} card(s) from {files} file(s)."
        if combined:
            what += f" {combined} have both faces on one scan."
        self._say(what)
        for plan in plans:
            for note in plan.notes:
                self._say("  " + note)
            for w in plan.warnings:
                self._say("  " + w)
        self._refresh()

    def _row_tags(self, i, state):
        """
        A row's tags once it has finished, keeping the combined tint.

        Treeview REPLACES a row's tags rather than adding to one, so marking a
        row done would otherwise take the tint off exactly the rows where it
        earns its keep — the ones naming the same file twice.
        """
        combined = self.cards[i - 1].combined if i <= len(self.cards) else False
        return ("combined", state) if combined else (state,)

    def _busy(self, on, keep_run=False):
        """
        Lock the controls that would change the rows out from under whatever is
        reading them — the planner examining files, or the run cropping them.

        Both would otherwise let the table be rebuilt mid-flight, and the
        progress and per-row results that come back are addressed BY ROW: a
        table that renumbered underneath them marks the wrong card done.
        """
        for w in (self.split_box, self.front_box, self.bg_box):
            w.configure(state="disabled" if on else "readonly")
        for w in self.locked:
            w.configure(state="disabled" if on else "normal")
        if on and not keep_run:
            self.run_btn.configure(state="disabled")

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select card scans — fronts and backs, in order",
            filetypes=[("Images", " ".join("*" + e for e in imaging.IMAGE_EXTS)),
                       ("All files", "*.*")])
        self._adopt(paths)

    def add_folder(self):
        folder = filedialog.askdirectory(title="Select a folder of card scans")
        if folder:
            self._adopt(batch.list_images(folder))

    def pick_out(self):
        folder = filedialog.askdirectory(title="Where should the cropped cards go?")
        if folder:
            self.out_var.set(folder)

    def clear(self):
        self.cards, self.leftover, self.batches = [], [], []
        self._refresh()

    def _selected(self):
        return sorted(int(i) - 1 for i in self.tree.selection())

    def swap(self):
        """
        Turn a row round.

        Works the same for a combined scan: the two faces carry which half of
        the file they are, so swapping them swaps the halves rather than two
        filenames that happen to be identical.
        """
        for i in self._selected():
            c = self.cards[i]
            c.front, c.back = c.back, c.front
        self._refresh()

    def remove(self):
        for i in reversed(self._selected()):
            del self.cards[i]
        self._refresh()

    def move(self, delta):
        idx = self._selected()
        if not idx:
            return
        order = idx if delta < 0 else list(reversed(idx))
        moved = []
        for i in order:
            j = i + delta
            if 0 <= j < len(self.cards):
                self.cards[i], self.cards[j] = self.cards[j], self.cards[i]
                moved.append(j)
        self._refresh()
        self.tree.selection_set([str(j + 1) for j in moved])

    # ------------------------------------------------------------ running

    def start(self):
        if self.worker and self.worker.is_alive():
            self.stop_flag.set()
            return
        out = self.out_var.get().strip()
        if not out:
            messagebox.showwarning(APP_NAME, "Choose an output folder first.")
            return
        # Writing crops into the folder being read would feed the app its own
        # output on the next run, and the pairing is positional — every card
        # after the first would be assembled from two different cards.
        sources = {os.path.dirname(os.path.abspath(p))
                   for c in self.cards for p in c.sources}
        if os.path.abspath(out) in sources:
            messagebox.showwarning(
                APP_NAME,
                "The output folder is one of the folders the scans came from.\n\n"
                "Crops written there would be picked up as scans next time and "
                "paired into the batch. Choose a separate folder.")
            return
        # Only a warning when the numbering would actually land on top of what
        # is there. Carrying on cannot collide, so warning about it would be
        # the dialog that teaches people to click through dialogs.
        start = self._start_index()
        existing = os.path.isdir(out) and os.listdir(out)
        if start == 1 and existing and not messagebox.askyesno(
                APP_NAME, f"{out}\n\nis not empty, and this batch is numbered from "
                          "0001. Cards already there will be overwritten.\n\nTick "
                          "\"Carry on from the cards already in the output folder\" "
                          "to add to them instead.\n\nOverwrite?"):
            return

        style, naming, order = self._opts()
        plan = batch.Plan(cards=list(self.cards))
        self.progress.configure(maximum=len(plan.cards), value=0)
        self._busy(True, keep_run=True)
        self.run_btn.configure(text="Stop")
        self.open_btn.configure(state="disabled")
        self.stop_flag.clear()
        self._say(f"\nCropping {len(plan.cards)} card(s) into {out}"
                  + (f", numbered from {start:04d} — the folder already holds "
                     f"{start - 1}" if start > 1 else ""))

        def work():
            try:
                done, failed, failures = batch.run(
                    plan, out, naming=naming, order=order, style=style,
                    copy_originals=self.copy_var.get(), start=start,
                    background=BACKGROUND_LABELS[self.bg_var.get()],
                    progress=lambda *a: self.events.put(("card",) + a),
                    should_stop=self.stop_flag.is_set)
                self.events.put(("finished", done, failed, failures))
            except Exception:                               # noqa: BLE001
                self.events.put(("crashed", traceback.format_exc()))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "examining":
                    _, i, total = event
                    self.count.configure(text=f"examining {i} / {total}")
                elif event[0] == "comparing":
                    _, i, total = event
                    self.count.configure(text=f"comparing faces {i} / {total}")
                elif event[0] == "planned":
                    _, plans, added = event
                    self._planned(plans, added)
                elif event[0] == "card":
                    _, i, total, card, names, notes, err = event
                    self.progress.configure(value=i)
                    self.count.configure(text=f"{i} / {total}")
                    if err:
                        self.tree.item(str(i), tags=self._row_tags(i, "failed"))
                        self.tree.set(str(i), "status", f"failed — {err}")
                        self._say(f"[{i}/{total}] FAILED {card.front.name}: {err}")
                    else:
                        self.tree.item(str(i), tags=self._row_tags(i, "done"))
                        self.tree.set(str(i), "status", ", ".join(names))
                        for n in notes:
                            self._say(f"[{i}/{total}] {n}")
                elif event[0] == "finished":
                    _, done, failed, failures = event
                    self._busy(False)
                    self.run_btn.configure(text="Crop cards")
                    # The folder just grew, so the numbers the table showed
                    # are now spent. The table itself is left alone — it is
                    # the record of what this run wrote, tags and all — and
                    # the line under the options says where the next batch
                    # would land. Adding more scans redraws it properly.
                    self._last_out = None
                    self._cropped = True
                    held = batch.next_index(self.out_var.get().strip()) - 1
                    if held:
                        nxt = (f"The next scans you add go in here too, from "
                               f"{held + 1:04d}." if self._out_chosen else
                               "The next scans you add go in a 'cropped' folder "
                               "beside them.")
                        self.preview.configure(
                            text=f"Output folder now holds {held} card(s). {nxt}")
                    self.open_btn.configure(state="normal")
                    self._say(f"Done: {done} card(s) written"
                              + (f", {failed} failed" if failed else "")
                              + (" (stopped early)" if self.stop_flag.is_set() else ""))
                    # The failures again at the end. After a hundred cards the
                    # one that failed has scrolled away, and it is the only
                    # line left that needs acting on.
                    if failures:
                        self._say("Cards to run again:")
                        for i, card, exc in failures:
                            self._say(f"  card {i}: {card.front.name} + "
                                      f"{card.back.name} — {exc}")
                elif event[0] == "crashed":
                    self._busy(False)
                    self.run_btn.configure(text="Crop cards")
                    self._say(event[1])
                    self._refresh()
                    messagebox.showerror(APP_NAME, "The run stopped unexpectedly. "
                                                   "See the log for details.")
        except queue.Empty:
            pass
        self.after(80, self._poll)


class FoldersTab(ttk.Frame):
    """Make the next N `YY.MM.DD - 001` folders for a scanning session."""

    def __init__(self, master, settings):
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        box = ttk.LabelFrame(self, text="Scan folders for the day", padding=8)
        box.grid(row=0, column=0, sticky="ew")
        box.columnconfigure(1, weight=1)

        ttk.Label(box, text="Location").grid(row=0, column=0, sticky="w")
        self.loc_var = tk.StringVar(value=settings.get("folders_location", ""))
        ttk.Entry(box, textvariable=self.loc_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(box, text="Browse…", command=self.pick_location).grid(row=0, column=2)

        ttk.Label(box, text="Date").grid(row=1, column=0, sticky="w", pady=(8, 0))
        row = ttk.Frame(box)
        row.grid(row=1, column=1, columnspan=2, sticky="w", padx=6, pady=(8, 0))
        self.date_var = tk.StringVar(value=folders.date_label())
        ttk.Entry(row, textvariable=self.date_var, width=10).pack(side="left")
        ttk.Button(row, text="Today", command=lambda: self.date_var.set(folders.date_label()))\
            .pack(side="left", padx=(6, 0))
        ttk.Label(row, text="YY.MM.DD", foreground="#666").pack(side="left", padx=(8, 0))

        ttk.Label(box, text="How many").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.count_var = tk.StringVar(value=str(settings.get("folders_count", 5)))
        ttk.Spinbox(box, from_=1, to=999, textvariable=self.count_var, width=6)\
            .grid(row=2, column=1, sticky="w", padx=6, pady=(8, 0))

        self.preview = ttk.Label(box, foreground="#666")
        self.preview.grid(row=3, column=0, columnspan=3, sticky="w", pady=(10, 0))

        bar = ttk.Frame(self)
        bar.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        self.make_btn = ttk.Button(bar, text="Create folders", command=self.make)
        self.make_btn.pack(side="left")
        ttk.Button(bar, text="Open location",
                   command=lambda: _reveal(self.loc_var.get().strip()))\
            .pack(side="left", padx=(10, 0))

        ttk.Label(self, text="Log").grid(row=2, column=0, sticky="w", pady=(10, 2))
        self.log = tk.Text(self, height=8, wrap="word", state="disabled")
        self.log.grid(row=3, column=0, sticky="nsew")

        for var in (self.loc_var, self.date_var, self.count_var):
            var.trace_add("write", lambda *_: self._refresh())
        self._refresh()

    def _say(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _inputs(self):
        """(location, count, label) — or raise ValueError saying what is wrong."""
        location = self.loc_var.get().strip()
        if not location:
            raise ValueError("Choose a location for the folders.")
        try:
            count = int(self.count_var.get())
        except ValueError:
            raise ValueError("How many folders? Enter a whole number.") from None
        if not 1 <= count <= 999:
            raise ValueError("Make between 1 and 999 folders at a time.")
        label = self.date_var.get().strip()
        try:
            folders.parse_date_label(label)
        except ValueError:
            raise ValueError(f"'{label}' is not a date in YY.MM.DD form.") from None
        return location, count, label

    def _refresh(self):
        try:
            location, count, label = self._inputs()
        except ValueError as exc:
            self.preview.configure(text=str(exc), foreground="#b3261e")
            self.make_btn.configure(state="disabled")
            return
        names = folders.plan(location, count, label)
        span = names[0] if count == 1 else f"{names[0]}  to  {names[-1]}"
        already = len(folders.existing_numbers(location, label))
        self.preview.configure(
            foreground="#666",
            text=f"Will create {span}"
                 + (f"   ({already} already exist for {label}, so numbering carries on)"
                    if already else ""))
        self.make_btn.configure(state="normal")

    def pick_location(self):
        folder = filedialog.askdirectory(title="Where should the day's scan folders go?",
                                         initialdir=self.loc_var.get() or None)
        if folder:
            self.loc_var.set(os.path.normpath(folder))

    def make(self):
        try:
            location, count, label = self._inputs()
            made = folders.create(location, count, label)
        except (ValueError, OSError) as exc:
            messagebox.showwarning(APP_NAME, str(exc))
            return
        folders.save_settings(folders_location=location, folders_count=count)
        self._say(f"Created {len(made)} folder(s) in {location}:")
        for path in made:
            self._say("  " + os.path.basename(path))
        self._refresh()


def main():
    from . import guide, shell as shell_mod, ui, updater

    root = tk.Tk()
    root.title(APP_NAME)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{min(1360, sw - 60)}x{min(900, sh - 90)}")
    root.minsize(960, 600)
    ui.apply_theme(root)
    from . import watchdog
    watchdog.start(root)

    settings = folders.load_settings()
    # Imported here rather than at the top: the split tab borrows from this
    # module, and by now this module has finished loading.
    from .condition_tab import ConditionTab
    from .grade_tab import GradeTab
    from .library_tab import LibraryTab
    from .ops_tab import OpsTab
    from .prices_tab import PricesTab
    from .stacks_tab import SplitTab
    from .variant_tab import VariantTab

    sh_ = shell_mod.Shell(root, settings, APP_NAME)
    # Built in dependency order (Split borrows the Crop tab's settings, Card
    # lookup hands titles to the Market page); shown in sidebar order.
    crop = sh_.add_page("crop", App)
    sh_.add_page("folders", lambda m: FoldersTab(m, settings))
    split = sh_.add_page("split", lambda m: SplitTab(m, crop_settings=crop.crop_settings))
    condition = sh_.add_page("condition", ConditionTab)
    grade = sh_.add_page("grade", GradeTab)
    lib = sh_.add_page("library", LibraryTab)
    variants_page = sh_.add_page("variants", VariantTab)
    prices = sh_.add_page("prices", PricesTab)
    try:
        from .lookup_tab import LookupTab

        def price_this(title):
            sh_.show("prices")
            prices.lookup(title)
        lookup = sh_.add_page("lookup", lambda m: LookupTab(m, on_price=price_this))
    except Exception:                                       # noqa: BLE001
        traceback.print_exc()
        lookup = None
    try:
        from .live_tab import LiveTab
        sh_.add_page("live", lambda m: LiveTab(m, actions={
            "show": lambda: sh_.show("live"),
            "lookup": lambda title: lookup is not None and (sh_.show("lookup"),
                                                            lookup.search(title)),
            "market": lambda title: (sh_.show("prices"), prices.lookup(title))}))
    except Exception:                                       # noqa: BLE001
        traceback.print_exc()
    lib.open_in_grade = lambda path: (sh_.show("grade"), grade.load(path))
    if lookup is not None:
        condition.check_catalogue = lambda folder: (sh_.show("lookup"),
                                                    lookup.check_batch(folder))
    ops = sh_.add_page("batch", OpsTab)
    ops.view_in_market = lambda folder: (sh_.show("prices"), prices.open_priced(folder))
    sh_.add_page("home", lambda m: shell_mod.HomePage(m, sh_))

    # Batches: each batch's next step opens its page with the batch loaded.
    from .batches_tab import BatchesTab

    def to_grade(b):
        sh_.show("grade")
        grade.load(b.files["manifest"])

    def to_condition(b):
        sh_.show("condition")
        condition.open_prepared(b.folder)

    def to_variants(b):
        sh_.show("variants")
        if b.files.get("job"):
            variants_page.load(b.files["job"])

    def to_ops(b):
        sh_.show("batch")
        for var, key in ((ops.job_var, "job"), (ops.grades_var, "grades"),
                         (ops.queue_var, "variants")):
            if b.files.get(key):
                var.set(b.files[key])
    # Terapeak checks: the queue of cards a price report sent to a person.
    from .terapeak_tab import TerapeakTab

    def show_sales(path, sku):
        sh_.show("prices")
        prices.open_priced_file(path, sku)
    sh_.add_page("terapeak", lambda m: TerapeakTab(m, show_sales=show_sales))

    # CardUploader jobs: list and fetch with a token from the extension, or
    # collect what it saved to Downloads.
    from .cu_window import JobsWindow

    def open_jobs():
        def fetched(path):
            folders.remember("variants", path)
            for key in ("carduploader", "pricebatch", "labels"):
                page = sh_.objects.get(key)
                if page is not None:
                    page.refresh_jobs()
            board = sh_.objects.get("batches")
            if board is not None:
                board._soon()                               # noqa: SLF001
        JobsWindow(root, on_fetched=fetched)
    sh_.actions = {"jobs": open_jobs, "freezes": sh_.open_freezes}

    # CardUploader: the batches as CardUploader has them, with the app's tools.
    from .cu_tab import CardUploaderTab

    def to_lookup(title):
        if lookup is not None:
            sh_.show("lookup")
            lookup.search(title)
    def to_labels(job_path):
        sh_.show("labels")
        page = sh_.objects.get("labels")
        if page is not None and job_path:
            page.load(job_path)
    sh_.add_page("carduploader", lambda m: CardUploaderTab(m, actions={
        "market": lambda title: (sh_.show("prices"), prices.lookup(title)),
        "lookup": to_lookup, "jobs": open_jobs, "labels": to_labels}))
    # Price batches: a CardUploader job priced by Comp Finder's house rules.
    from .price_batch_tab import PriceBatchTab
    sh_.add_page("pricebatch", lambda m: PriceBatchTab(m, actions={"jobs": open_jobs}))

    # Stream labels: a label per card from a job and its grades.
    from .labels_tab import LabelsTab
    sh_.add_page("labels", lambda m: LabelsTab(m, actions={"jobs": open_jobs}))

    # Live sales: during an eBay Live show, a slot per buyer and a label per sale.
    try:
        from .live_sales_tab import LiveSalesTab
        sh_.add_page("livesales", LiveSalesTab)
    except Exception:                                       # noqa: BLE001
        traceback.print_exc()

    def to_pricebatch(b):
        sh_.show("pricebatch")
        page = sh_.objects.get("pricebatch")
        if page is not None and b.files.get("job"):
            page.load(b.files["job"])

    def price_many(paths):
        sh_.show("pricebatch")
        page = sh_.objects.get("pricebatch")
        if page is not None:
            page.load_many(paths)
    sh_.add_tool("CardUploader jobs…", open_jobs, separator=True)
    # The history the extension saved, filed into the settings folder, is
    # what Make batches reads so a batch code is never reused.
    from .conditioning import settings_dir
    saved_history = os.path.join(settings_dir(), "carduploader-history.json")
    if os.path.exists(saved_history) and not ops.history_var.get():
        ops.history_var.set(saved_history)
    sh_.add_page("batches", lambda m: BatchesTab(m, actions={
        "grade": to_grade, "condition": to_condition, "variants": to_variants,
        "batch": to_ops, "pricebatch": to_pricebatch, "price_many": price_many,
        "jobs": open_jobs,
        "labels": lambda b: to_labels(b.files.get("job"))}))

    workers = (crop, split, condition, ops, grade, prices, lib, lookup)
    busy = lambda: any(                                     # noqa: E731
        t is not None and t.is_alive()
        for o in workers if o is not None
        for t in (getattr(o, "worker", None), getattr(o, "planner", None)))

    # Tools menu: the settings and logins that used to hide on single pages.
    sh_.add_tool("Comp Finder sign-in…", lambda: (sh_.show("prices"), prices.set_login()))
    sh_.add_tool("Import grades into the library…",
                 lambda: (sh_.show("library"), lib.import_folder()))
    sh_.add_tool("Check for updates", lambda: check_updates(), separator=True)

    # Status bar: which build, how big the library is, whether Comp Finder
    # is set up — the things that explain "why did that not work" at a glance.
    mine = updater.current()
    sh_.status("build", f"Build {mine[:7]}" if mine else "Build: from source",
               "Which build this is. A copy run from source never updates itself.")

    def status():
        from . import library
        try:
            st = library.stats()
            sh_.status("library", f"★ {st['cards']} graded · "
                                  f"{sum(g['cards'] for g in st['golden'].values())} golden",
                       "Cards in the grade library, and how many are in golden sets. "
                       "Click to open it.", command=lambda: sh_.show("library"))
        except Exception:                                   # noqa: BLE001
            pass
        from . import compfinder_auth, market
        state, who = market.login_state(), compfinder_auth.signed_in_as()
        sh_.status("cf", f"Comp Finder: {who}" if who and state == "saved"
                   else market.LOGIN_TEXT[state],
                   "Sold-listing searches go through Comp Finder. Click to sign in or out.",
                   command=lambda: (sh_.show("prices"), prices.set_login()))
    sh_.on_status = status

    check_btn = ttk.Button(sh_.status_right, text="Check for updates", style="Ghost.TButton")
    ui.tip(check_btn, "Look for a newer build now, and say what was found either way.")

    def check_updates():
        check_btn.configure(state="disabled", text="Checking…")
        updater.check_now(root, is_busy=busy, done=lambda: check_btn.configure(
            state="normal", text="Check for updates"))
    check_btn.configure(command=check_updates)
    check_btn.pack(side="right")

    # The app froze last time: say so once, and where the report is, so it
    # can be sent rather than described.
    froze = watchdog.unseen()
    if froze:
        def told():
            watchdog.mark_seen()
            sh_.open_freezes()
        sh_.status("freeze", f"⚠ The app stopped responding {len(froze)} time(s) — "
                             "a report was saved (click)",
                   "When the window stops answering, CardCropper writes down where it was "
                   "stuck. Click to open the reports — sending one in is the quickest way "
                   "to get the freeze fixed.", command=told)

    # Open on whichever page was in use last — someone who starts the day by
    # making folders should not have to click across to them every time.
    start = settings.get("tab")
    sh_.show(start if start in sh_.pages else "home")

    # Asked a moment after the window is up, so a slow network never holds it
    # back, and never while something is running — updating restarts the app.
    root.after(1500, lambda: updater.offer(root, is_busy=busy))
    # The settings folder backs itself up once a week, in the background.
    from . import backup
    root.after(6000, lambda: backup.auto())
    # Cardmarket's price guide is downloaded once a day, in the background.
    from . import cardmarket
    root.after(5000, cardmarket.refresh_later)
    sh_.add_tool("Update Cardmarket prices now", lambda: cardmarket.refresh_later(force=True))
    # The watch list checks itself once a week, in the background.
    root.after(4000, prices.auto_check_watch)
    # Closing the app lets go of the job Price batches has open (claims.py),
    # so the other computer is not warned about it until it goes stale.
    def on_close():
        page = sh_.objects.get("pricebatch")
        try:
            if page is not None:
                page.on_exit()
        finally:
            root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
