"""
The "Live sales" page: watches your eBay orders during an eBay Live show,
gives each buyer a slot, and prints a label per sale saying which slot the
card goes in — see live_sales.py for the rules, label_printer.py for the
printing.

Three threads, so the window never waits on the network or the printer:
the watcher asks Comp Finder for orders, the printer prints one label at a
time, and the page (Tk's own thread) folds what they report into the show.
"""

import os
import queue
import sys
import threading
import time

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import folders, label_printer, live_sales, ui

NEW_BG, REPEAT_BG, IDLE_BG = "#1a7f37", "#c2410c", "#5f6b7a"


def _sound(repeat):
    """A chime for a new buyer, a different one for a repeat. Never raises."""
    try:
        if sys.platform.startswith("win"):
            import winsound
            alias = "SystemExclamation" if repeat else "SystemAsterisk"
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception:                                      # noqa: BLE001
        pass


class LiveSalesTab(ttk.Frame):
    def __init__(self, master, actions=None):
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.actions = actions or {}
        self.settings = folders.load_settings()
        self.events = queue.Queue()
        self.print_jobs = queue.Queue()
        self.show = None
        self.watching = threading.Event()
        self.worker = None
        self.last_ok = None
        self.last_error = ""
        self.alerts = []                # sales gone from eBay, newest last
        self.big = None                 # the pop-out display, when open
        self.drip = []                  # rehearsal sales waiting their turn
        self.drip_print = True          # a rehearsal prints its labels
        self._drip_id = None
        self.preview_img = None
        self._dpi = {}

        self._build_printer_bar()
        self._build_show_bar()
        self._build_middle()
        self._build_table()
        self._build_entry()

        self.printer = threading.Thread(target=self._print_loop, daemon=True)
        self.printer.start()
        self._tick_id = None
        self.after(200, self._pump)
        self._resume_open_show()

    # ------------------------------------------------------------ layout

    def _build_printer_bar(self):
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
        ttk.Label(bar, text="Label printer").pack(side="left")
        names = label_printer.printers()
        saved = self.settings.get("live_printer") or ""
        pick = saved if saved in names else (label_printer.guess_label_printer(names)
                                             or label_printer.default_printer())
        self.printer_var = tk.StringVar(value=pick or saved)
        self.printer_box = ttk.Combobox(bar, textvariable=self.printer_var, values=names,
                                        width=34, state="readonly" if names else "normal")
        self.printer_box.pack(side="left", padx=(6, 8))
        self.printer_box.bind("<<ComboboxSelected>>", lambda _e: self._save_prefs())
        ui.tip(self.printer_box, "The printer the labels go to — your Zretti, the one Stream "
                                 "labels print on. Labels print straight to it, no print box.")
        self.own_paper = tk.BooleanVar(value=bool(self.settings.get("live_own_paper")))
        c = ttk.Checkbutton(bar, text="Use the printer's paper setting", variable=self.own_paper,
                            command=self._save_prefs)
        c.pack(side="left")
        ui.tip(c, "Off: the printer is asked for a 51 × 25 mm page per label. Tick it if the "
                  "test label comes out wrong and the printer is already set up for 51 × 25 "
                  "in its own settings.")
        self.rotate = tk.BooleanVar(value=bool(self.settings.get("live_rotate")))
        c = ttk.Checkbutton(bar, text="Rotate", variable=self.rotate, command=self._save_prefs)
        c.pack(side="left", padx=(8, 0))
        ui.tip(c, "Turn the label a quarter turn — for a roll that feeds the other way round.")
        b = ttk.Button(bar, text="Test print", command=self.test_print)
        b.pack(side="left", padx=(8, 0))
        ui.tip(b, "Print one sample label to check size and position before the show. Margins "
                  "and nudges are the ones set on Stream labels → Layout….")

    def _build_show_bar(self):
        bar = ttk.Frame(self)
        bar.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        top = ttk.Frame(bar)
        top.pack(fill="x")
        self.start_btn = ttk.Button(top, text="▶ Start show", style="Accent.TButton",
                                    command=self.start)
        self.start_btn.pack(side="left")
        ui.tip(self.start_btn, "Start watching your eBay orders. Every new sale gets its "
                               "buyer's slot and a label.")
        self.rehearse_btn = ttk.Button(top, text="Rehearsal…", command=self.rehearse)
        self.rehearse_btn.pack(side="left", padx=(6, 0))
        ui.tip(self.rehearse_btn, f"A practice show on your real orders: every unshipped order "
                                  f"from the last {live_sales.REHEARSAL_DAYS} days comes in as "
                                  f"if it sold now, one every {live_sales.REHEARSAL_GAP} "
                                  f"seconds — slots, repeats, labels (marked TEST) and the "
                                  f"packing list, end to end. Nothing on eBay is changed.")
        ttk.Label(top, text="Count sales from").pack(side="left", padx=(10, 4))
        self.since_var = tk.StringVar(value=live_sales.SINCE_CHOICES[0][0])
        self.since_box = ttk.Combobox(top, textvariable=self.since_var, state="readonly",
                                      width=12, values=[c[0] for c in live_sales.SINCE_CHOICES])
        self.since_box.pack(side="left")
        ui.tip(self.since_box, "Sales from before this are left alone — normal eBay orders "
                               "waiting to be posted are not stream sales. Pick earlier if "
                               "the stream started before you pressed Start.")
        self.stop_btn = ttk.Button(top, text="■ End show…", command=self.end, state="disabled")
        self.stop_btn.pack(side="left", padx=(10, 0))
        ui.tip(self.stop_btn, "Stop watching, save the packing list, and free every slot for "
                              "the next show.")
        self.pause_btn = ttk.Button(top, text="Pause", style="Ghost.TButton",
                                    command=self.pause, state="disabled")
        self.pause_btn.pack(side="left", padx=(6, 0))
        ui.tip(self.pause_btn, "Stop watching for now; the show and its slots are kept.")
        ui.more_menu(top, [
            ("Big display window…", self.open_big),
            ("Packing list…", self.packing_list),
            ("Open the shows folder", self.open_folder),
            ("Slots per show…", self.set_slots),
            ("Check every… seconds", self.set_interval),
        ]).pack(side="right")
        self.status = ttk.Label(bar, text="", style="Muted.TLabel")
        self.status.pack(side="top", anchor="w", pady=(6, 0))

    def _build_middle(self):
        mid = ttk.Frame(self)
        mid.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        mid.columnconfigure(1, weight=1)

        self.card = tk.Frame(mid, bg=IDLE_BG, width=330, height=170)
        self.card.grid(row=0, column=0, sticky="nsw")
        self.card.grid_propagate(False)
        self.card.columnconfigure(0, weight=1)
        self.big_slot = tk.Label(self.card, text="—", bg=IDLE_BG, fg="white",
                                 font=(ui._family(), 64, "bold"))
        self.big_slot.grid(row=0, column=0, sticky="ew", pady=(6, 0))
        self.big_who = tk.Label(self.card, text="No show running", bg=IDLE_BG, fg="white",
                                font=(ui._family(), 13, "bold"))
        self.big_who.grid(row=1, column=0, sticky="ew")
        self.big_tag = tk.Label(self.card, text="", bg=IDLE_BG, fg="white",
                                font=(ui._family(), 11))
        self.big_tag.grid(row=2, column=0, sticky="ew")

        right = ttk.Frame(mid)
        right.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
        right.columnconfigure(0, weight=1)
        self.alert = tk.Label(right, text="", bg=ui.C["bad"], fg="white", anchor="w",
                              justify="left", padx=8, pady=4, font=(ui._family(), 10, "bold"))
        self.alert.bind("<Button-1>", lambda _e: self._dismiss_alert())
        self.slots_frame = ttk.Frame(right)
        self.slots_frame.grid(row=1, column=0, sticky="nw")
        self.preview = ttk.Label(right)
        self.preview.grid(row=2, column=0, sticky="w", pady=(6, 0))
        ui.tip(self.preview, "The selected sale's label, as it prints.")

    def _build_table(self):
        cols = [("n", "#", 40, {"anchor": "e"}), ("time", "Time", 72),
                ("slot", "Slot", 50, {"anchor": "center"}), ("buyer", "Buyer", 150),
                ("nth", "Buyer's", 70), ("title", "Card", 360, {"stretch": True}),
                ("state", "Label", 140)]
        wrap, self.tv = ui.tree(self, cols, height=10, selectmode="extended")
        wrap.grid(row=3, column=0, sticky="nsew", pady=(10, 0))
        self.tv.tag_configure("repeat", foreground=REPEAT_BG)
        self.tv.tag_configure("gone", foreground=ui.C["bad"])
        self.tv.tag_configure("ignored", foreground=ui.C["faint"])
        self.tv.tag_configure("failed", background="#fde8e7")
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self._show_preview())
        self.tv.bind("<Double-1>", lambda _e: self.reprint())
        acts = ttk.Frame(self)
        acts.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        b = ttk.Button(acts, text="Reprint", command=self.reprint)
        b.pack(side="left")
        ui.tip(b, "Print the selected sales' labels again (double-click a sale does the same).")
        b = ttk.Button(acts, text="Not a stream sale", style="Ghost.TButton",
                       command=lambda: self.ignore(True))
        b.pack(side="left", padx=(6, 0))
        ui.tip(b, "An ordinary eBay sale that happened during the show. It is taken off the "
                  "show; a slot left empty goes to the next new buyer.")
        b = ttk.Button(acts, text="Put back", style="Ghost.TButton",
                       command=lambda: self.ignore(False))
        b.pack(side="left", padx=(6, 0))
        ui.tip(b, "Undo Not a stream sale.")

    def _build_entry(self):
        row = ttk.Frame(self)
        row.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(row, text="Type a sale: buyer").pack(side="left")
        self.typed_buyer = tk.StringVar()
        e = ttk.Entry(row, textvariable=self.typed_buyer, width=20)
        e.pack(side="left", padx=(6, 6))
        e.bind("<Return>", lambda _e: self.type_sale())
        ui.tip(e, "The buyer's eBay username, for a sale the feed has not shown (it is down, "
                  "or slow). When the eBay order arrives it is matched to this sale, not "
                  "printed twice.")
        ttk.Label(row, text="card").pack(side="left")
        self.typed_title = tk.StringVar()
        e2 = ttk.Entry(row, textvariable=self.typed_title, width=28)
        e2.pack(side="left", padx=(6, 6))
        e2.bind("<Return>", lambda _e: self.type_sale())
        b = ttk.Button(row, text="Add & print", command=self.type_sale)
        b.pack(side="left")
        ui.tip(b, "Give the buyer their slot (the one they have, or the next) and print.")

        ttk.Label(row, text="Find buyer").pack(side="left", padx=(20, 6))
        self.find_var = tk.StringVar()
        f = ttk.Entry(row, textvariable=self.find_var, width=18)
        f.pack(side="left")
        f.bind("<KeyRelease>", lambda _e: self._find())
        ui.tip(f, "Type a username or delivery name: which slot is theirs.")
        self.find_out = ttk.Label(row, text="", style="Muted.TLabel")
        self.find_out.pack(side="left", padx=(8, 0))

    # ------------------------------------------------------------ prefs

    def _save_prefs(self):
        folders.save_settings(live_printer=self.printer_var.get(),
                              live_own_paper=bool(self.own_paper.get()),
                              live_rotate=bool(self.rotate.get()))

    def _rows(self):
        return (int(self.settings.get("live_rows") or live_sales.DEFAULT_ROWS),
                int(self.settings.get("live_per_row") or live_sales.DEFAULT_PER_ROW))

    def _interval(self):
        try:
            return max(2, min(120, int(self.settings.get("live_interval")
                                       or live_sales.DEFAULT_INTERVAL)))
        except (TypeError, ValueError):
            return live_sales.DEFAULT_INTERVAL

    def set_slots(self):
        rows, per = self._rows()
        if self.show and self.show.sales:
            messagebox.showinfo("Slots per show", "Change the slots between shows — this "
                                "show already has buyers in its slots.", parent=self)
            return
        text = simpledialog.askstring(
            "Slots per show", "Rows × slots per row (A1–A10, B1–B10… is 3 × 10):",
            initialvalue=f"{rows} x {per}", parent=self)
        if not text:
            return
        try:
            r, p = [int(x) for x in text.lower().replace("×", "x").split("x")]
            if not (1 <= r <= 26 and 1 <= p <= 99):
                raise ValueError
        except ValueError:
            messagebox.showerror("Slots per show", "Write it as rows x slots, e.g. 3 x 10.",
                                 parent=self)
            return
        self.settings.update(live_rows=r, live_per_row=p)
        folders.save_settings(live_rows=r, live_per_row=p)
        if self.show and not self.show.sales:
            self.show.rows, self.show.per_row = r, p
            self.show.save()
        self._draw_slots()

    def set_interval(self):
        n = simpledialog.askinteger("Check for sales", "Seconds between checks (2–120):",
                                    initialvalue=self._interval(), minvalue=2, maxvalue=120,
                                    parent=self)
        if n:
            self.settings["live_interval"] = n
            folders.save_settings(live_interval=n)

    # ------------------------------------------------------------ the show

    def _resume_open_show(self):
        try:
            show = live_sales.open_show()
        except Exception:                                  # noqa: BLE001
            show = None
        if show is not None:
            self.show = show
            self._refresh_all()
            started = show.started.astimezone().strftime("%a %H:%M")
            self.status.configure(text=f"Show from {started} is still open — press "
                                       f"▶ Resume watching to carry on, or End show…")
            self.start_btn.configure(text="▶ Resume watching")
            self.stop_btn.configure(state="normal")

    def rehearse(self):
        if self.show is not None:
            messagebox.showinfo("Rehearsal", "End the show that is open first.", parent=self)
            return
        ans = messagebox.askyesnocancel(
            "Rehearsal",
            f"Every unshipped order from the last {live_sales.REHEARSAL_DAYS} days comes in "
            f"as if it had just sold, one every {live_sales.REHEARSAL_GAP} seconds: slots, "
            f"repeat buyers and the packing list, exactly as in a show. Nothing on eBay "
            f"changes, and new orders that arrive meanwhile join in.\n\n"
            f"Print a label for each? (They say TEST.)\n\n"
            f"Yes — print them.   No — on screen only.", parent=self)
        if ans is None:
            return
        self.drip_print = bool(ans)
        rows, per = self._rows()
        self.show = live_sales.Show.new(live_sales.shows_folder(), rows=rows, per_row=per,
                                        rehearsal=True)
        self.start(rehearsal=True)

    def _drip_next(self):
        self._drip_id = None
        if not self.drip or self.show is None:
            return
        sale = self.drip.pop(0)
        if self.drip_print:
            self._queue_print(sale)
        else:
            sale["screen_only"] = True
            self.show.save()
        self._set_big(sale)
        _sound(int(sale.get("nth") or 1) > 1)
        self._refresh_all()
        self._drip_id = (self.after(live_sales.REHEARSAL_GAP * 1000, self._drip_next)
                         if self.drip else None)

    def start(self, rehearsal=False):
        if not self.printer_var.get() and not (rehearsal and not self.drip_print):
            if not messagebox.askyesno("Live sales", "No label printer is chosen, so nothing "
                                       "will print. Start anyway?", parent=self):
                return
        if self.show is None:
            minutes = dict(live_sales.SINCE_CHOICES).get(self.since_var.get(), 0)
            rows, per = self._rows()
            self.show = live_sales.Show.new(live_sales.shows_folder(), since_minutes=minutes,
                                            rows=rows, per_row=per)
        self.watching.set()
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._watch_loop, daemon=True)
            self.worker.start()
        self.start_btn.configure(state="disabled", text="▶ Start show")
        self.since_box.configure(state="disabled")
        self.rehearse_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.pause_btn.configure(state="normal")
        self._set_big(None)
        self._refresh_all()

    def pause(self):
        self.watching.clear()
        self.start_btn.configure(state="normal", text="▶ Resume watching")
        self.pause_btn.configure(state="disabled")
        self._tick()

    def end(self):
        if self.show is None:
            return
        waiting = [s for s in self.show.sales if not s.get("printed") and not s.get("ignored")]
        what = "rehearsal" if self.show.rehearsal else "show"
        msg = f"End the {what}? Every slot is freed for the next one, and the packing " \
              f"list is saved."
        if waiting:
            msg += f"\n\n{len(waiting)} label(s) have not printed."
        if not messagebox.askyesno(f"End {what}", msg, parent=self):
            return
        self.watching.clear()
        self.drip.clear()
        if self._drip_id:
            self.after_cancel(self._drip_id)
            self._drip_id = None
        self.show.end()
        path = os.path.splitext(self.show.path)[0] + "-packing.csv"
        try:
            self.show.write_packing_list(path)
        except OSError as e:
            messagebox.showerror("Packing list", f"Could not save it: {e}", parent=self)
            path = None
        self.show = None
        self.alerts.clear()
        self._dismiss_alert()
        self.start_btn.configure(state="normal", text="▶ Start show")
        self.since_box.configure(state="readonly")
        self.rehearse_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.pause_btn.configure(state="disabled")
        self._set_big(None)
        self._refresh_all()
        if path:
            self.status.configure(text=f"{what.capitalize()} ended. Packing list: {path}")

    # ------------------------------------------------------------ threads

    def _watch_loop(self):
        from . import house_api
        while True:
            self.watching.wait()
            try:
                res = house_api.http_get(live_sales.PENDING_PATH, timeout=90)
                self.events.put(("answer", res))
            except Exception as e:                         # noqa: BLE001
                self.events.put(("error", str(e) or e.__class__.__name__))
            end = time.time() + self._interval()
            while time.time() < end and self.watching.is_set():
                time.sleep(0.25)

    def _print_loop(self):
        while True:
            sale, printer, own_paper, rotate = self.print_jobs.get()
            try:
                if printer not in self._dpi:
                    self._dpi[printer] = label_printer.dpi_of(printer)
                img = live_sales.render_label(sale, dpi=self._dpi[printer])
                label_printer.print_image(printer, img, live_sales.LABEL_SIZE, rotate=rotate,
                                          set_size=not own_paper)
                self.events.put(("printed", sale.get("n")))
            except Exception as e:                         # noqa: BLE001
                self.events.put(("print_failed", sale.get("n"), str(e)))

    def _queue_print(self, sale):
        self.print_jobs.put((dict(sale), self.printer_var.get(), bool(self.own_paper.get()),
                             bool(self.rotate.get())))

    def _pump(self):
        try:
            while True:
                ev = self.events.get_nowait()
                self._handle(ev)
        except queue.Empty:
            pass
        self.after(200, self._pump)

    def _handle(self, ev):
        kind = ev[0]
        if kind == "answer":
            if self.show is None:
                return
            try:
                lines, labelled_ok = live_sales.read_answer(ev[1])
            except RuntimeError as e:
                self.last_error = str(e)
                self._tick()
                return
            self.last_ok, self.last_error = time.time(), ""
            new, gone = self.show.take_lines(lines, labelled_ok)
            if self.show.rehearsal:
                # One at a time, as a show would bring them.
                idle = not self.drip
                self.drip.extend(new)
                if idle and self.drip:
                    self._drip_next()
                new = []
            for sale in new:
                self._queue_print(sale)
            if new:
                self._set_big(new[-1])
                _sound(int(new[-1].get("nth") or 1) > 1)
            for s in gone:
                self.alerts.append(s)
            if gone:
                self._show_alert()
            if new or gone:
                self._refresh_all()
            self._tick()
        elif kind == "error":
            self.last_error = ev[1]
            self._tick()
        elif kind == "printed":
            if self.show is not None:
                try:
                    self.show.mark_printed(ev[1])
                    s = self.show.sale(ev[1])
                    s.pop("print_error", None)
                except KeyError:
                    pass
                self._refresh_row(ev[1])
        elif kind == "print_failed":
            n, msg = ev[1], ev[2]
            if n == 0:
                messagebox.showerror("Test print", msg, parent=self)
                return
            if self.show is not None:
                try:
                    self.show.sale(n)["print_error"] = msg
                except KeyError:
                    pass
                self._refresh_row(n)
            self.status.configure(text=f"Label #{n} did not print: {msg}")

    def _tick(self):
        if self.show is None:
            self.status.configure(text="" if not self.last_error else self.last_error)
        elif self.watching.is_set():
            buyers = len(self.show.slots)
            sales = sum(1 for s in self.show.sales if not s.get("ignored")
                        and not s.get("matched"))
            if self.show.rehearsal:
                sales -= len(self.drip)
                left = f" · {len(self.drip)} to come" if self.drip else ""
                text = f"REHEARSAL · {sales} sales · {buyers} buyers{left}"
                if self.last_error:
                    text += f" · ⚠ {self.last_error}"
            elif self.last_error:
                text = f"⚠ {self.last_error} — still trying. Type sales in below meanwhile."
            elif self.last_ok:
                ago = int(time.time() - self.last_ok)
                text = f"● Watching eBay · checked {ago}s ago · {sales} sales · {buyers} buyers"
            else:
                text = "● Watching eBay · first check…"
            if self.show.overflowed():
                text += f" · past {self.show.capacity} slots"
            self.status.configure(text=text)
        if getattr(self, "_tick_id", None):
            self.after_cancel(self._tick_id)
            self._tick_id = None
        if self.watching.is_set():
            self._tick_id = self.after(1000, self._tick)

    # ------------------------------------------------------------ actions

    def type_sale(self):
        if self.show is None:
            messagebox.showinfo("Type a sale", "Start the show first.", parent=self)
            return
        try:
            sale = self.show.type_sale(self.typed_buyer.get(), self.typed_title.get())
        except ValueError as e:
            messagebox.showinfo("Type a sale", str(e), parent=self)
            return
        self.typed_buyer.set("")
        self.typed_title.set("")
        self._queue_print(sale)
        self._set_big(sale)
        _sound(int(sale.get("nth") or 1) > 1)
        self._refresh_all()

    def _selected(self):
        if self.show is None:
            return []
        out = []
        for iid in self.tv.selection():
            try:
                out.append(self.show.sale(int(iid)))
            except (KeyError, ValueError):
                pass
        return out

    def reprint(self):
        for s in self._selected():
            if not s.get("matched") or s.get("source") != "typed":
                self._queue_print(s)

    def ignore(self, flag):
        for s in self._selected():
            self.show.ignore(s["n"], flag)
        self._refresh_all()

    def test_print(self):
        sample = {"n": 0, "slot": "B4", "buyer": "test_buyer_123", "nth": 3, "quantity": 1,
                  "title": "Charizard ex 199/165 Pokemon 151 Special Illustration Rare",
                  "at": live_sales.iso(live_sales.now_utc())}
        if not self.printer_var.get():
            messagebox.showinfo("Test print", "Choose the label printer first.", parent=self)
            return
        self._save_prefs()
        self._queue_print(sample)

    def _find(self):
        if self.show is None:
            self.find_out.configure(text="")
            return
        q = self.find_var.get()
        hits = self.show.find(q) if q.strip() else []
        if not q.strip():
            text = ""
        elif not hits:
            text = "no slot"
        else:
            text = "   ".join(f"{h['slot']}: {h['buyer'] or h['deliveryName']} ({h['sales']})"
                              for h in hits[:4])
        self.find_out.configure(text=text)

    def packing_list(self):
        if self.show is None:
            self.open_folder()
            return
        path = os.path.splitext(self.show.path)[0] + "-packing.csv"
        try:
            self.show.write_packing_list(path)
        except OSError as e:
            messagebox.showerror("Packing list", f"Could not save it: {e}", parent=self)
            return
        self._open(path)

    def open_folder(self):
        folder = live_sales.shows_folder()
        os.makedirs(folder, exist_ok=True)
        self._open(folder)

    def _open(self, path):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)                          # noqa: S606
            else:
                messagebox.showinfo("Saved", path, parent=self)
        except OSError as e:
            messagebox.showerror("Open", str(e), parent=self)

    # ------------------------------------------------------------ display

    def _set_big(self, sale):
        if sale is None:
            bg, slot, who, tag = IDLE_BG, "—", ("Waiting for a sale" if self.show
                                                 else "No show running"), ""
        else:
            repeat = int(sale.get("nth") or 1) > 1
            bg = REPEAT_BG if repeat else NEW_BG
            slot = f"→ {sale['slot']}"
            who = sale.get("buyer") or "(no username)"
            tag = (f"REPEAT · {live_sales.ordinal(int(sale['nth']))} purchase"
                   if repeat else "NEW BUYER")
        for w in (self.card, self.big_slot, self.big_who, self.big_tag):
            w.configure(bg=bg)
        self.big_slot.configure(text=slot)
        self.big_who.configure(text=who)
        self.big_tag.configure(text=tag)
        if self.big is not None:
            try:
                self.big.show(bg, slot, who, tag)
            except tk.TclError:
                self.big = None

    def open_big(self):
        if self.big is not None:
            try:
                self.big.win.lift()
                return
            except tk.TclError:
                self.big = None
        self.big = BigDisplay(self)
        self.big.show(self.card.cget("bg"), self.big_slot.cget("text"),
                      self.big_who.cget("text"), self.big_tag.cget("text"))

    def _show_alert(self):
        if not self.alerts:
            self.alert.grid_remove()
            return
        s = self.alerts[-1]
        more = f"  (+{len(self.alerts) - 1} more)" if len(self.alerts) > 1 else ""
        self.alert.configure(text=f"⚠ Gone from eBay — probably cancelled: #{s['n']} "
                                  f"{s.get('buyer') or ''} · {s.get('title', '')[:50]} → "
                                  f"pull it from {s['slot']}.{more}   (click to dismiss)")
        self.alert.grid(row=0, column=0, sticky="ew", pady=(0, 6))

    def _dismiss_alert(self):
        if self.alerts:
            self.alerts.pop()
        self._show_alert()

    def _draw_slots(self):
        for w in self.slots_frame.winfo_children():
            w.destroy()
        rows, per = (self.show.rows, self.show.per_row) if self.show else self._rows()
        held = {}
        if self.show:
            for key, v in self.show.slots.items():
                held[v["slot"]] = (v.get("buyer") or v.get("deliveryName") or "?",
                                   self.show.count(key))
        n = rows * per
        extra = sorted((s for s in held if (live_sales.slot_index(s, per) or 0) >= n),
                       key=lambda s: live_sales.slot_index(s, per) or 0)
        names = [live_sales.slot_name(i, per) for i in range(n)] + extra
        for i, name in enumerate(names):
            r, c = divmod(i, per)
            who = held.get(name)
            bg = ui.C["accent_soft"] if who else ui.C["surface"]
            cell = tk.Label(self.slots_frame, bg=bg, relief="solid", bd=1, width=11, height=2,
                            justify="center", font=(ui._family(), 8),
                            text=f"{name}\n{who[0][:9]} ×{who[1]}" if who else name,
                            fg=ui.C["text"] if who else ui.C["faint"])
            cell.grid(row=r, column=c, padx=1, pady=1)
            if who:
                ui.tip(cell, f"{name}: {who[0]} — {who[1]} sale(s)")

    def _row_values(self, s):
        when = live_sales.parse_time(s.get("at"))
        nth = int(s.get("nth") or 1)
        if s.get("ignored"):
            state = "not a stream sale"
        elif s.get("source") == "typed" and s.get("matched"):
            state = "typed · eBay order found"
        elif s.get("matchedTyped"):
            state = f"matched typed #{s['matchedTyped']}"
        elif s.get("print_error"):
            state = "✗ not printed"
        elif s.get("screen_only") and not s.get("printed"):
            state = "on screen only"
        elif s.get("printed"):
            state = "✓ printed"
        else:
            state = "printing…"
        if s.get("gone"):
            state = "GONE from eBay · " + state
        title = s.get("title") or ""
        if int(s.get("quantity") or 1) > 1:
            title = f"×{s['quantity']}  {title}"
        if s.get("source") == "typed":
            title = "(typed) " + title
        if s.get("rehearsal"):
            title = "TEST · " + title
        return (s["n"], when.astimezone().strftime("%H:%M:%S") if when else "", s["slot"],
                s.get("buyer") or "", "new" if nth == 1 else live_sales.ordinal(nth),
                title, state)

    def _row_tags(self, s):
        tags = []
        if s.get("ignored"):
            tags.append("ignored")
        elif s.get("gone"):
            tags.append("gone")
        elif int(s.get("nth") or 1) > 1:
            tags.append("repeat")
        if s.get("print_error") and not s.get("printed"):
            tags.append("failed")
        return tags

    def _refresh_row(self, n):
        if self.show is None:
            return
        try:
            s = self.show.sale(n)
        except KeyError:
            return
        iid = str(n)
        if self.tv.exists(iid):
            self.tv.item(iid, values=self._row_values(s), tags=self._row_tags(s))

    def _refresh_all(self):
        sel = set(self.tv.selection())
        self.tv.delete(*self.tv.get_children())
        if self.show is not None:
            waiting = {s["n"] for s in self.drip}
            for s in reversed(self.show.sales):
                if s["n"] in waiting:
                    continue
                iid = str(s["n"])
                self.tv.insert("", "end", iid=iid, values=self._row_values(s),
                               tags=self._row_tags(s))
            keep = [i for i in sel if self.tv.exists(i)]
            if keep:
                self.tv.selection_set(keep)
        self._draw_slots()
        self._find()

    def _show_preview(self):
        sel = self._selected()
        if not sel:
            return
        try:
            from PIL import ImageTk
            img = live_sales.render_label(sel[0], dpi=150).convert("L")
            self.preview_img = ImageTk.PhotoImage(img)
            self.preview.configure(image=self.preview_img)
        except Exception:                                  # noqa: BLE001
            pass


class BigDisplay:
    """The slot, huge, in a window of its own — drag it to a second screen."""

    def __init__(self, page):
        self.win = tk.Toplevel(page)
        self.win.title("Live sales — slot")
        self.win.geometry("560x320")
        self.win.attributes("-topmost", True)
        self.win.columnconfigure(0, weight=1)
        self.win.rowconfigure(0, weight=1)
        self.slot = tk.Label(self.win, font=(ui._family(), 120, "bold"), fg="white")
        self.slot.grid(row=0, column=0, sticky="nsew")
        self.who = tk.Label(self.win, font=(ui._family(), 22, "bold"), fg="white")
        self.who.grid(row=1, column=0, sticky="ew")
        self.tag = tk.Label(self.win, font=(ui._family(), 16), fg="white")
        self.tag.grid(row=2, column=0, sticky="ew", pady=(0, 10))

    def show(self, bg, slot, who, tag):
        for w in (self.win, self.slot, self.who, self.tag):
            w.configure(bg=bg)
        self.slot.configure(text=slot)
        self.who.configure(text=who)
        self.tag.configure(text=tag)
