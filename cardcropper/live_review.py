"""
Review a live session: every card the overlay read, with the card as it was
captured beside the catalogue picture it chose, so a person can go through
them after the stream and mark each one right or wrong.

Pictures and results come from the snapshot folders live.save_snapshot keeps
(settings folder / live-snapshots / <day> / <time>). Keys: 1 = right,
2 = wrong, 0 = not checked, ↑/↓ = previous/next, S = the candidate sheet.
"""

import os
import tkinter as tk
import webbrowser
from tkinter import ttk

from PIL import Image, ImageTk

from . import live, ui

COLUMNS = (("time", "Time", 76), ("card", "Picked", 190, {"stretch": True}),
           ("status", "Status", 70), ("uk", "UK sold", 80, {"anchor": "e"}),
           ("verdict", "Checked", 70))
FILTERS = (("all", "All"), ("todo", "Not checked"), ("wrong", "Wrong"), ("check", "Flagged"))
PIC = 300               # the captured card and the chosen match, each this tall
FRAME_PIC = (620, 220)  # the whole capture, fitted inside this
MARKS = {"right": "✓ right", "wrong": "✗ wrong", "": ""}


def _time(d):
    t = d.get("time") or ""
    return t if t else os.path.basename(d.get("dir", ""))[:6]


def _uk_short(d):
    uk = d.get("uk") or {}
    if uk.get("price") is not None:
        return f"£{uk['price']:.2f}"
    if uk.get("error"):
        return "—"
    return ""


def keep(d, how):
    if how == "todo":
        return d.get("verdict", "") == ""
    if how == "wrong":
        return d.get("verdict") == "wrong"
    if how == "check":
        return d.get("status") != "ok"
    return True


class ReviewWindow:
    def __init__(self, master, root=None, day=None):
        self.root = root                # snapshots folder; None = the settings folder's
        self.rows = []
        self.by_iid = {}
        self._photos = []
        w = self.win = tk.Toplevel(master)
        w.title("Review live lookups")
        w.configure(bg=ui.C["bg"])
        w.geometry("1200x760")
        w.columnconfigure(1, weight=1)
        w.rowconfigure(1, weight=1)

        bar = ttk.Frame(w, padding=(10, 8))
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(bar, text="Day").pack(side="left")
        self.day_var = tk.StringVar()
        self.days = ttk.Combobox(bar, textvariable=self.day_var, width=12, state="readonly")
        self.days.pack(side="left", padx=(4, 12))
        self.days.bind("<<ComboboxSelected>>", lambda _e: self.load())
        self.filter_var = tk.StringVar(value="all")
        ui.segmented(bar, self.filter_var, FILTERS, command=self.refill).pack(side="left")
        self.summary = ttk.Label(bar, style="Small.TLabel")
        self.summary.pack(side="left", padx=(14, 0))
        b = ttk.Button(bar, text="Open folder", command=self.open_folder)
        b.pack(side="right")
        ui.tip(b, "The pictures and result.json of the selected lookup.")
        b = ttk.Button(bar, text="Export day…", command=self.export)
        b.pack(side="right", padx=(0, 6))
        ui.tip(b, "Every read of this day in one zip — pictures, results, your marks and "
                  "timings — to send on (upload it to Claude to have the misses looked at).")
        b = ttk.Button(bar, text="Reload", command=self.load)
        b.pack(side="right", padx=(0, 6))

        wrap, self.tv = ui.tree(w, COLUMNS, height=20)
        wrap.grid(row=1, column=0, sticky="nsw", padx=(10, 6), pady=(0, 10))
        self.tv.tag_configure("right", foreground=ui.C["ok"])
        self.tv.tag_configure("wrong", foreground=ui.C["bad"])
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self.show())

        right = ttk.Frame(w)
        right.grid(row=1, column=1, sticky="nsew", padx=(0, 10), pady=(0, 10))
        right.columnconfigure(0, weight=1)
        right.columnconfigure(1, weight=1)
        heads = (("Captured from the stream", 0), ("CardCropper's pick", 1))
        for text, col in heads:
            ttk.Label(right, text=text, style="Small.TLabel").grid(row=0, column=col, sticky="w")
        bg = ui.C["surface"]
        self.card_pic = tk.Label(right, bg=bg, height=PIC // 16)
        self.card_pic.grid(row=1, column=0, sticky="nsew", padx=(0, 4))
        self.match_pic = tk.Label(right, bg=bg)
        self.match_pic.grid(row=1, column=1, sticky="nsew", padx=(4, 0))
        self.name = ttk.Label(right, font=(ui._family(), 12, "bold"), anchor="w")
        self.name.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.text = ttk.Label(right, justify="left", anchor="nw", wraplength=640)
        self.text.grid(row=3, column=0, columnspan=2, sticky="ew")

        btns = ttk.Frame(right)
        btns.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 6))
        self.right_btn = ttk.Button(btns, text="✓ Right  (1)", style="Accent.TButton",
                                    command=lambda: self.mark("right"))
        self.right_btn.pack(side="left")
        self.wrong_btn = ttk.Button(btns, text="✗ Wrong  (2)", command=lambda: self.mark("wrong"))
        self.wrong_btn.pack(side="left", padx=(6, 0))
        self.clear_btn = ttk.Button(btns, text="Not checked  (0)", command=lambda: self.mark(""))
        self.clear_btn.pack(side="left", padx=(6, 0))
        self.sheet_btn = ttk.Button(btns, text="Candidates  (S)", command=self.open_sheet)
        self.sheet_btn.pack(side="left", padx=(18, 0))
        ui.tip(self.sheet_btn, "The numbered printings the reader chose between — if the "
                               "right one is there, it was a picking mistake; if not, the "
                               "search missed it.")
        self.ebay_btn = ttk.Button(btns, text="eBay sold ↗", command=self.open_ebay)
        self.ebay_btn.pack(side="left", padx=(6, 0))

        ttk.Label(right, text="The whole frame", style="Small.TLabel").grid(
            row=5, column=0, columnspan=2, sticky="w")
        self.frame_pic = tk.Label(right, bg=bg)
        self.frame_pic.grid(row=6, column=0, columnspan=2, sticky="w")

        for key, verdict in (("1", "right"), ("2", "wrong"), ("0", "")):
            w.bind(key, lambda _e, v=verdict: self.mark(v))
        w.bind("s", lambda _e: self.open_sheet())
        w.bind("<Down>", lambda _e: self.step(1))
        w.bind("<Up>", lambda _e: self.step(-1))
        self.tv.bind("<Down>", lambda _e: (self.step(1), "break")[1])
        self.tv.bind("<Up>", lambda _e: (self.step(-1), "break")[1])

        self.fill_days(day)
        w.focus_set()

    # ------------------------------------------------------------ loading

    def fill_days(self, day=None):
        days = live.snapshot_days(self.root)
        self.days.configure(values=days)
        if day in days:
            self.day_var.set(day)
        elif days:
            self.day_var.set(days[0])
        else:
            self.day_var.set("")
        self.load()

    def load(self):
        day = self.day_var.get()
        self.rows = live.load_snapshots(day, self.root) if day else []
        self.refill()
        if not self.rows:
            self.name.configure(text="Nothing to review yet")
            self.text.configure(text="Leave the overlay running over a stream; every card it "
                                     "reads is kept here with its pictures.")

    def refill(self):
        keep_sel = self.current()
        self.tv.delete(*self.tv.get_children())
        self.by_iid.clear()
        how = self.filter_var.get()
        for d in self.rows:
            if not keep(d, how):
                continue
            card = " ".join(p for p in (d.get("name"), d.get("number")) if p) or "—"
            iid = self.tv.insert("", "end", values=(
                _time(d), card, d.get("status", ""), _uk_short(d),
                MARKS.get(d.get("verdict", ""), "")), tags=(d.get("verdict") or "",))
            self.by_iid[iid] = d
        self.summary.configure(text=live.review_summary(self.rows))
        target = None
        for iid, d in self.by_iid.items():
            if keep_sel is not None and d["dir"] == keep_sel["dir"]:
                target = iid
        target = target or next(iter(self.by_iid), None)
        if target:
            self.tv.selection_set(target)
            self.tv.see(target)
        else:
            self.show()

    def current(self):
        sel = self.tv.selection()
        return self.by_iid.get(sel[0]) if sel else None

    # ------------------------------------------------------------ one lookup

    def _pic(self, label, path, box):
        try:
            im = Image.open(path)
            im.thumbnail(box, Image.LANCZOS)
        except OSError:
            label.configure(image="", text="(no picture)", fg=ui.C["faint"])
            return
        ph = ImageTk.PhotoImage(im)
        self._photos.append(ph)
        label.configure(image=ph, text="")

    def show(self):
        d = self.current()
        self._photos = []
        state = "normal" if d else "disabled"
        for b in (self.right_btn, self.wrong_btn, self.clear_btn):
            b.configure(state=state)
        if d is None:
            for lbl in (self.card_pic, self.match_pic, self.frame_pic):
                lbl.configure(image="", text="")
            self.name.configure(text="")
            self.text.configure(text="")
            self.sheet_btn.configure(state="disabled")
            self.ebay_btn.configure(state="disabled")
            return
        folder = d["dir"]
        self._pic(self.card_pic, os.path.join(folder, "card.jpg"), (PIC, PIC))
        self._pic(self.match_pic, os.path.join(folder, "match.jpg"), (PIC, PIC))
        self._pic(self.frame_pic, os.path.join(folder, "frame.jpg"), FRAME_PIC)
        self.name.configure(text=d.get("label") or d.get("name") or "—")
        r = d.get("reading") or {}
        read = " ".join(p for p in (r.get("name"), r.get("number"), r.get("set")) if p)
        lines = [f"Read from the stream: {read or '—'}"
                 + (f" · {r['printing']}" if r.get("printing") not in (None, "", "unknown")
                    else ""),
                 f"Chosen: {d.get('method') or '—'} · cut out by {d.get('found_by') or '—'} · "
                 f"{len(d.get('sheet') or [])} candidate(s) · {d.get('status', '')}"
                 + (f" · picture match {d['match']}" if d.get("match") else ""),
                 d.get("headline") or ""]
        uk = live.uk_line(d.get("uk"))
        if uk:
            lines.append(uk)
        sold = live.sale_line(d.get("sold"))
        if sold:
            lines.append(sold)
        steps = d.get("timings") or {}
        if steps:
            lines.append("Took " + " · ".join(f"{k} {v:.1f}s" for k, v in steps.items())
                         + (f" — {d['seconds']:.1f}s in all" if d.get("seconds") else ""))
        lines += [f"• {f['text']}" for f in d.get("findings") or []]
        if d.get("error"):
            lines.append(d["error"])
        self.text.configure(text="\n".join(x for x in lines if x))
        self.sheet_btn.configure(state="normal" if os.path.exists(
            os.path.join(folder, "sheet.jpg")) else "disabled")
        self.ebay_btn.configure(state="normal" if d.get("ebay") else "disabled")

    def mark(self, verdict):
        d = self.current()
        if d is None:
            return
        try:
            saved = live.set_verdict(d["dir"], verdict)
        except (OSError, ValueError) as exc:
            self.text.configure(text=f"Could not save: {exc}")
            return
        d["verdict"] = saved["verdict"]
        sel = self.tv.selection()[0]
        vals = list(self.tv.item(sel, "values"))
        vals[-1] = MARKS.get(verdict, "")
        self.tv.item(sel, values=vals, tags=(verdict,))
        self.summary.configure(text=live.review_summary(self.rows))
        if verdict:
            self.step(1)

    def step(self, n):
        items = self.tv.get_children()
        if not items:
            return
        sel = self.tv.selection()
        i = items.index(sel[0]) + n if sel else 0
        i = max(0, min(len(items) - 1, i))
        self.tv.selection_set(items[i])
        self.tv.see(items[i])

    def open_sheet(self):
        d = self.current()
        if d is None:
            return
        path = os.path.join(d["dir"], "sheet.jpg")
        if not os.path.exists(path):
            return
        top = tk.Toplevel(self.win)
        top.title("Candidates shown to the reader")
        try:
            im = Image.open(path)
            im.thumbnail((1100, 900), Image.LANCZOS)
        except OSError:
            top.destroy()
            return
        ph = ImageTk.PhotoImage(im)
        lbl = tk.Label(top, image=ph)
        lbl.image = ph
        lbl.pack()
        names = [f"{i + 1}. {c.get('name', '')} {c.get('number', '')} · {c.get('set', '')}"
                 for i, c in enumerate(d.get("sheet") or [])]
        ttk.Label(top, text="   ".join(names), wraplength=1100, justify="left",
                  style="Small.TLabel").pack(fill="x", padx=8, pady=6)
        top.bind("<Escape>", lambda _e: top.destroy())

    def open_ebay(self):
        d = self.current()
        if d and d.get("ebay"):
            webbrowser.open(d["ebay"])

    def export(self):
        day = self.day_var.get()
        if not day:
            return
        from tkinter import filedialog, messagebox
        rows = live.load_snapshots(day, self.root)
        failed = sum(d.get("status") == "error" for d in rows)
        errors = True
        if failed and failed < len(rows):
            errors = not messagebox.askyesno(
                "Export day", f"{failed} of {len(rows)} reads failed outright (an error, nothing "
                "read). Leave those out?", parent=self.win)
        start = os.path.join(os.path.expanduser("~"), "Downloads")
        path = filedialog.asksaveasfilename(
            parent=self.win, title="Export the day's reads",
            initialdir=start if os.path.isdir(start) else os.path.expanduser("~"),
            initialfile=f"cardcropper-live-{day}.zip", defaultextension=".zip",
            filetypes=[("Zip", "*.zip")])
        if not path:
            return
        try:
            n, size = live.export_day(day, path, self.root, errors=errors)
        except OSError as exc:
            messagebox.showerror("Export day", f"Could not write the zip:\n{exc}", parent=self.win)
            return
        messagebox.showinfo("Export day", f"{n} reads exported ({size / 1e6:.1f} MB) to\n{path}",
                            parent=self.win)

    def open_folder(self):
        d = self.current()
        path = d["dir"] if d else (self.root or live.snapshots_root())
        if not os.path.isdir(path):
            return
        try:
            os.startfile(path)                              # noqa: S606 (Windows)
        except AttributeError:
            webbrowser.open("file://" + path)
