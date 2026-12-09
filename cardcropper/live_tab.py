"""
The "Live lookup" page: opens the overlay, and keeps the list of every card
it read during a stream, so a card that went by too fast can be looked at
again — on eBay, in Card lookup, or on the Market page.

The list is also appended to live-lookups.csv in the settings folder, and
what each lot sold for (the overlay's sale box) to live-sales.csv.
"""

import os
import time
import tkinter as tk
import webbrowser
from tkinter import simpledialog, ttk

from PIL import ImageTk

from . import folders, live, ui

COLUMNS = (("time", "Time", 76), ("card", "Card", 180, {"stretch": True}),
           ("number", "No.", 80), ("set", "Set", 140, {"stretch": True}),
           ("printing", "Read as", 90), ("price", "Reference price", 190, {"stretch": True}),
           ("uk", "eBay UK sold", 90, {"anchor": "e"}),
           ("sold", "Sold for", 80, {"anchor": "e"}),
           ("match", "Match", 56, {"anchor": "e"}), ("status", "Status", 80))
GAME_LABELS = {"Auto": "auto", "Pokémon": "pokemon", "Yu-Gi-Oh": "yugioh"}
PREVIEW = 260          # the hover popout's pictures, this tall
PREVIEW_DELAY = 300    # ms the pointer rests on a row before it opens
SALE_BEFORE = 120      # a card read up to this long before its lot was first seen is its card
STATUS_WORDS = {"ok": "matched", "check": "check", "not found": "not found",
                "unsupported": "no catalogue", "no card": "no card", "error": "error"}


class LiveTab(ttk.Frame):
    def __init__(self, master, actions=None):
        super().__init__(master, padding=10)
        self.grid(sticky="nsew")
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.actions = actions or {}
        self.overlay = None
        self.results = {}          # tree iid -> live.Result
        self.added = {}            # tree iid -> time.time() it was read
        self.recorded = {}         # id -> live.Result already written to the CSV
        self.worker = None         # the overlay's thread, for the app's busy check

        top = ttk.Frame(self)
        top.grid(row=0, column=0, sticky="ew")
        bar = ttk.Frame(top)                # the buttons
        bar.pack(fill="x")
        opts = ttk.Frame(top)               # the settings, on a line of their own
        opts.pack(fill="x", pady=(6, 0))
        self.open_btn = ttk.Button(bar, text="Open overlay", style="Accent.TButton",
                                   command=self.toggle_overlay)
        self.open_btn.pack(side="left")
        ui.tip(self.open_btn, "A see-through frame that stays on top. Drag it over the card on "
                              "a live stream; the card is read once it is held still, and its "
                              "reference prices appear beside the frame.")
        ttk.Label(bar, text="Game").pack(side="left", padx=(12, 4))
        saved = folders.load_settings().get("live_game", "Auto")
        self.game_var = tk.StringVar(value=saved if saved in GAME_LABELS else "Auto")
        game = ttk.Combobox(bar, textvariable=self.game_var, values=tuple(GAME_LABELS),
                            width=10, state="readonly")
        game.pack(side="left")
        game.bind("<<ComboboxSelected>>",
                  lambda _e: folders.save_settings(live_game=self.game_var.get()))
        ui.tip(game, "Tell the reader which game the stream sells. Auto works it out from "
                     "the card.")
        settings = folders.load_settings()
        self.snap_var = tk.BooleanVar(value=settings.get("live_snapshots", True))
        snap = ttk.Checkbutton(opts, text="Keep pictures", variable=self.snap_var,
                               command=lambda: folders.save_settings(
                                   live_snapshots=self.snap_var.get()))
        snap.pack(side="left")
        ui.tip(snap, "Save the frame, the card as captured and the printing chosen for every "
                     "read, so you can check them afterwards with Review….")
        self.track_var = tk.BooleanVar(value=settings.get("live_track", True))
        track = ttk.Checkbutton(opts, text="Find card edges", variable=self.track_var,
                                command=lambda: folders.save_settings(
                                    live_track=self.track_var.get()))
        track.pack(side="left", padx=(12, 0))
        ui.tip(track, "Follow the card's outline as it moves (drawn on the frame) and cut the "
                      "card out along it before matching — usually the better match. Untick "
                      "if the outline keeps landing on the wrong thing: the card is then read "
                      "once the whole picture holds still, and cut out roughly.")
        self.trust_var = tk.BooleanVar(value=settings.get("live_trust_picture", False))
        trust = ttk.Checkbutton(opts, text="Trust clear picture matches",
                                variable=self.trust_var,
                                command=lambda: folders.save_settings(
                                    live_trust_picture=self.trust_var.get()))
        trust.pack(side="left", padx=(12, 0))
        ui.tip(trust, "When the card's picture matches one catalogue card very closely and no "
                      "other comes near, take it without reading the card — about a second "
                      "instead of several, and no request. Its language, printing and any "
                      "grade are then not checked. Off until Review… shows the picture alone "
                      "is reliable on your streams.")
        self.only_var = tk.BooleanVar(value=settings.get("live_pictures_only", False))
        only = ttk.Checkbutton(opts, text="Pictures only (no Claude)", variable=self.only_var,
                               command=self._pictures_only)
        only.pack(side="left", padx=(12, 0))
        ui.tip(only, "Never ask Claude: every card is the picture model's closest match — free, "
                     "and well under a second. Marked to check when another card comes near "
                     "or a reprint shares its picture (only the set number tells those apart). "
                     "Its language, printing and any grade are not checked, and only English "
                     "Pokémon cards are found. The sale box (£) still reads with Claude.")
        self._trust_box = trust
        self.uk_var = tk.BooleanVar(value=settings.get("live_uk", True))
        uk = ttk.Checkbutton(opts, text="eBay UK sold", variable=self.uk_var,
                             command=lambda: folders.save_settings(live_uk=self.uk_var.get()))
        uk.pack(side="left", padx=(12, 0))
        ui.tip(uk, "Also look up recent eBay UK sales through Comp Finder (the Market page's "
                   "sign-in), priced by the same house rules. It arrives a little after the "
                   "reference prices.")
        mods = ttk.Button(bar, text="Modifiers…", command=self.edit_modifiers)
        mods.pack(side="left", padx=(12, 0))
        ui.tip(mods, "The buttons under a read card on the overlay (Reverse Holo, Stamped…): "
                     "press one and the card is priced and searched again with it.")
        key = ttk.Button(bar, text="API key…", command=self.set_key)
        key.pack(side="left", padx=(6, 0))
        ui.tip(key, "The Anthropic API key used to read cards (kept in the settings folder). "
                    "Each card read is one short request.")
        clear = ttk.Button(bar, text="Clear list", command=self.clear)
        clear.pack(side="right")
        ui.tip(clear, "Empty the list on screen. live-lookups.csv keeps every card.")
        sales = ttk.Button(bar, text="Sales file",
                           command=lambda: self.open_history(live.SALES_FILE))
        sales.pack(side="right", padx=(0, 6))
        ui.tip(sales, "Open live-sales.csv: what each lot sold for (the overlay's £ sale box), "
                      "beside the card read for it and its reference and UK prices.")
        hist = ttk.Button(bar, text="History file", command=self.open_history)
        hist.pack(side="right", padx=(0, 6))
        review = ttk.Button(bar, text="Review…", command=self.open_review)
        review.pack(side="right", padx=(0, 6))
        ui.tip(review, "Go through the cards read today, the captured card beside the one "
                       "picked, and mark each right or wrong (keys 1 and 2).")
        ui.tip(hist, "Open live-lookups.csv: every card read, with its prices and links.")

        self.ready_lbl = ttk.Label(self, style="Small.TLabel")
        self.ready_lbl.grid(row=1, column=0, sticky="w", pady=(6, 6))

        wrap, self.tv = ui.tree(self, COLUMNS, height=14)
        wrap.grid(row=2, column=0, sticky="nsew")
        self.tv.tag_configure("check", foreground=ui.C["warn"])
        self.tv.tag_configure("bad", foreground=ui.C["bad"])
        self.tv.tag_configure("faint", foreground=ui.C["faint"])
        self.tv.bind("<<TreeviewSelect>>", lambda _e: self._selected())
        self.tv.bind("<Double-1>", lambda _e: self.open_ebay())
        self.preview = HoverPreview(self.tv, self.results.get)

        detail = ttk.Frame(self)
        detail.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        detail.columnconfigure(0, weight=1)
        self.detail = ttk.Label(detail, justify="left", anchor="w", wraplength=900,
                                text="Cards the overlay reads appear here, newest first.")
        self.detail.grid(row=0, column=0, sticky="ew")
        btns = ttk.Frame(detail)
        btns.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.ebay_btn = ttk.Button(btns, text="eBay sold ↗", command=self.open_ebay,
                                   state="disabled")
        self.ebay_btn.pack(side="left")
        self.lookup_btn = ttk.Button(btns, text="Card lookup", command=self.to_lookup,
                                     state="disabled")
        self.lookup_btn.pack(side="left", padx=(6, 0))
        ui.tip(self.lookup_btn, "Open this card on the Card lookup page: every printing and "
                                "all the reference prices.")
        self.market_btn = ttk.Button(btns, text="UK sold prices", command=self.to_market,
                                     state="disabled")
        self.market_btn.pack(side="left", padx=(6, 0))
        ui.tip(self.market_btn, "Search recent eBay UK sales for this card on the Market page "
                                "(Comp Finder) — slower, but a real UK price.")
        self.on_show()

    # ------------------------------------------------------------ overlay

    def _pictures_only(self):
        folders.save_settings(live_pictures_only=self.only_var.get())
        # Trusting clear matches means nothing when Claude is never asked.
        self._trust_box.configure(state="disabled" if self.only_var.get() else "normal")
        self.on_show()

    def on_show(self):
        only = getattr(self, "only_var", None) is not None and self.only_var.get()
        if only and hasattr(self, "_trust_box"):
            self._trust_box.configure(state="disabled")
        problem = "" if only else live.ready()
        from . import card_index
        pics = " ".join(p for p in (card_index.describe(), card_index.describe_model()) if p)
        self.ready_lbl.configure(
            text=problem or ("Ready. Pictures only: cards are matched by picture, Claude is "
                             "not asked" if only else f"Ready. Cards are read by {live.MODEL}")
            + "; prices are Cardmarket's daily guide and TCGplayer, as reference only."
                            + (f" {pics}" if pics else ""))

    def game(self):
        return GAME_LABELS.get(self.game_var.get(), "auto")

    def toggle_overlay(self):
        if self.overlay is not None and not self.overlay.closed:
            self.overlay.close()
            return
        self._load_index()
        settings = folders.load_settings()
        from .live_overlay import LiveOverlay
        self.overlay = LiveOverlay(self.winfo_toplevel(), game=self.game,
                                   on_result=self.add, on_close=self._closed,
                                   on_more=self._more, on_update=self.uk_arrived,
                                   snapshots=self.snap_var.get, uk=self.uk_var.get,
                                   track=self.track_var.get, on_sale=self.sold,
                                   modifiers=self.modifiers,
                                   trust_picture=self.trust_var.get,
                                   pictures_only=self.only_var.get,
                                   on_sale_box=self._sale_box,
                                   sale_geometry=settings.get("live_sale_geometry"),
                                   sale_open=settings.get("live_sale_open", False),
                                   geometry=settings.get("live_geometry"))
        self.open_btn.configure(text="Close overlay")

    def _load_index(self):
        """Fetch/load the picture index off the window's thread, ready for the first card."""
        import threading
        from . import card_index

        t = threading.Thread(target=lambda: (card_index.current(), card_index.card_data(),
                                             card_index.card_numbers()), daemon=True)
        t.start()

        def check():                        # Tk only from its own thread: look back later
            if t.is_alive():
                self.after(500, check)
            else:
                self.on_show()
        self.after(500, check)

    def _closed(self, geometry):
        from . import card_index
        card_index.flush()
        folders.save_settings(live_geometry=geometry)
        for res in self.results.values():
            if (res.uk or {}).get("pending"):
                res.uk = {}         # the overlay is shut: keep the row without it
                self._record(res)
        self.overlay = None
        self.open_btn.configure(text="Open overlay")

    def _sale_box(self, is_open, geometry):
        folders.save_settings(live_sale_open=is_open, live_sale_geometry=geometry)

    def sold(self, sale):
        """
        The sale box saw a lot finish: put the price against the card read for
        it — the newest read from while the lot was up — and keep it in
        live-sales.csv either way.
        """
        res = self.card_for(sale)
        if res is not None:
            res.sold = sale
            try:
                live.write_result(res)
            except OSError:
                pass
            for iid, r in self.results.items():
                if r is res:
                    self.tv.item(iid, values=self._values(res))
            if self.current() is res:
                self._selected()
        live.record_sale(sale, res)
        self.detail_note(live.sale_line(sale) + (f" — {res.label}" if res is not None else
                                                 " — no card read for it"))

    def card_for(self, sale):
        start = sale.get("first_seen", time.time()) - SALE_BEFORE
        end = sale.get("ended", time.time()) + 2
        best = None
        for iid, res in self.results.items():
            at = self.added.get(iid, 0)
            if res.sold or res.status == "error" or not start <= at <= end:
                continue
            if best is None or at > self.added[best]:
                best = iid
        return self.results[best] if best is not None else None

    def detail_note(self, text):
        if self.current() is None:
            self.detail.configure(text=text)

    def _more(self, res):
        self.winfo_toplevel().deiconify()
        self.winfo_toplevel().lift()
        for iid, r in self.results.items():
            if r is res:
                self.tv.selection_set(iid)
                self.tv.see(iid)
        show = self.actions.get("show")
        if show:
            show()

    # ------------------------------------------------------------ the list

    def _values(self, res):
        card = res.card
        r = res.reading or {}
        uk = res.uk or {}
        uk_text = (f"£{uk['price']:.2f} ({uk['n']})" if uk.get("price") is not None else
                   "…" if uk.get("pending") else "none" if uk.get("n") == 0 else
                   "—" if uk.get("error") else "")
        return (res.when, card.name if card else (r.get("name") or "—"),
                (card.number if card else r.get("number", "")),
                (card.set_name if card else r.get("set", "")),
                ", ".join(res.modifiers) if res.modifiers else
                r.get("printing", "") if r.get("printing") != "unknown" else "",
                res.headline if res.status != "error" else res.error[:80], uk_text,
                live.money(res.sold.get("price"), res.sold.get("currency"))
                + ("?" if res.sold.get("outcome") == "ended" else "")
                if res.sold.get("price") is not None else
                "unsold" if res.sold.get("outcome") == "unsold" else "",
                f"{res.score:.2f}" if res.score is not None else "",
                STATUS_WORDS.get(res.status, res.status))

    def add(self, res):
        if not (res.uk or {}).get("pending"):
            self._record(res)       # else once its UK price is in (uk_arrived)
        if res.status == "no card":
            return
        tag = {"ok": (), "check": ("check",), "error": ("bad",)}.get(res.status, ("faint",))
        iid = self.tv.insert("", 0, values=self._values(res), tags=tag)
        self.results[iid] = res
        self.added[iid] = time.time()
        self.tv.selection_set(iid)

    def uk_arrived(self, res):
        """A lookup's eBay UK sold price arrived — or a modifier changed its search."""
        if not (res.uk or {}).get("pending"):
            self._record(res)
        for iid, r in self.results.items():
            if r is res:
                self.tv.item(iid, values=self._values(res))
        if self.current() is res:
            self._selected()

    def open_review(self):
        from .live_review import ReviewWindow
        ReviewWindow(self.winfo_toplevel())

    def _record(self, res):
        """One row in live-lookups.csv per lookup, however its UK price arrives."""
        if id(res) not in self.recorded:
            self.recorded[id(res)] = res
            live.record(res)

    def clear(self):
        self.tv.delete(*self.tv.get_children())
        self.results.clear()
        self.added.clear()
        self.recorded = {k: r for k, r in self.recorded.items()
                         if (r.uk or {}).get("pending")}
        self._selected()

    def current(self):
        sel = self.tv.selection()
        return self.results.get(sel[0]) if sel else None

    def _selected(self):
        res = self.current()
        for b in (self.ebay_btn, self.lookup_btn, self.market_btn):
            b.configure(state="disabled")
        if res is None:
            self.detail.configure(text="")
            return
        parts = ([res.label, live.sale_line(res.sold), res.headline, live.uk_line(res.uk)]
                 + list(res.lines) + [f"• {f}" for f in res.findings])
        if res.error:
            parts.append(res.error)
        self.detail.configure(text="\n".join(p for p in parts if p))
        if res.ebay_url:
            self.ebay_btn.configure(state="normal")
        if res.title and res.status != "error":
            if self.actions.get("lookup"):
                self.lookup_btn.configure(state="normal")
            if self.actions.get("market"):
                self.market_btn.configure(state="normal")

    def open_ebay(self):
        res = self.current()
        if res is not None and res.ebay_url:
            webbrowser.open(res.ebay_url)

    def to_lookup(self):
        res = self.current()
        if res is not None and self.actions.get("lookup"):
            self.actions["lookup"](res.title)

    def to_market(self):
        res = self.current()
        if res is not None and self.actions.get("market"):
            self.actions["market"](res.title)

    def open_history(self, name=live.HISTORY_FILE):
        path = os.path.join(live.settings_dir(), name)
        if not os.path.exists(path):
            self.detail.configure(
                text="Nothing has been read yet — the history file is made with the first card."
                if name == live.HISTORY_FILE else
                "No sales yet — open the sale box (£ on the overlay's bar) over the auction "
                "panel; each lot's final price is kept here.")
            return
        try:
            os.startfile(path)                              # noqa: S606 (Windows)
        except AttributeError:
            webbrowser.open("file://" + path)

    def modifiers(self):
        saved = folders.load_settings().get("live_modifiers")
        if isinstance(saved, list) and saved:
            return [str(m) for m in saved if str(m).strip()]
        return list(live.MODIFIERS)

    def edit_modifiers(self):
        text = simpledialog.askstring(
            "Modifiers",
            "The buttons under a read card, separated by commas.\nReverse Holo, Holo, 1st "
            "Edition and Shadowless change the printing priced; any other word (Stamped, "
            "Promo…) is added to the eBay searches.\nLeave empty for the usual ones.",
            parent=self, initialvalue=", ".join(self.modifiers()))
        if text is None:
            return
        words = [w.strip() for w in text.split(",") if w.strip()]
        folders.save_settings(live_modifiers=words or None)

    def set_key(self):
        cur = live.api_key()
        shown = f"…{cur[-4:]}" if cur else "none"
        key = simpledialog.askstring(
            "Anthropic API key",
            f"Paste an Anthropic API key (current: {shown}).\nLeave empty to remove the saved "
            "one. $ANTHROPIC_API_KEY, if set, is used instead.", parent=self, show="•")
        if key is None:
            return
        live.save_api_key(key)
        self.on_show()


class HoverPreview:
    """
    Rest the pointer on a row: a popout with the card as it was captured
    beside the catalogue picture picked for it, to see at a glance whether
    the reader got it right.
    """

    def __init__(self, tv, result_of):
        self.tv = tv
        self.result_of = result_of
        self.row = None
        self.job = None
        self.win = None
        self._photos = []
        tv.bind("<Motion>", self._motion, add="+")
        tv.bind("<Leave>", lambda _e: self.hide(), add="+")
        tv.bind("<ButtonPress>", lambda _e: self.hide(), add="+")
        tv.bind("<MouseWheel>", lambda _e: self.hide(), add="+")

    def _motion(self, e):
        row = self.tv.identify_row(e.y)
        if row == self.row:
            if self.win is not None:
                self._place(e.x_root, e.y_root)
            return
        self.hide()
        self.row = row
        if row:
            self.job = self.tv.after(PREVIEW_DELAY, lambda: self.show(row, e.x_root, e.y_root))

    def _pic(self, parent, im, caption):
        f = tk.Frame(parent, bg=ui.C["surface"])
        tk.Label(f, text=caption, bg=ui.C["surface"], fg=ui.C["muted"],
                 font=(ui._family(), 9)).pack(anchor="w")
        if im is None:
            tk.Label(f, text="(no picture)", bg=ui.C["surface"], fg=ui.C["faint"],
                     width=24, height=8).pack()
        else:
            im = im.copy()
            im.thumbnail((PREVIEW * 3 // 4, PREVIEW))
            ph = ImageTk.PhotoImage(im)
            self._photos.append(ph)
            tk.Label(f, image=ph, bg=ui.C["surface"]).pack()
        return f

    def show(self, row, x, y):
        self.job = None
        res = self.result_of(row)
        if res is None or (res.frame is None and res.image is None):
            return
        self.win = w = tk.Toplevel(self.tv)
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=ui.C["border"])
        body = tk.Frame(w, bg=ui.C["surface"], padx=8, pady=6)
        body.pack(padx=1, pady=1)
        pics = tk.Frame(body, bg=ui.C["surface"])
        pics.pack()
        self._pic(pics, res.frame, "Captured").pack(side="left")
        self._pic(pics, res.image, "Picked").pack(side="left", padx=(8, 0))
        sub = res.label
        if res.score is not None:
            sub += f"  ·  picture match {res.score:.2f}"
        tk.Label(body, text=sub, bg=ui.C["surface"], fg=ui.C["text"], anchor="w",
                 font=(ui._family(), 9), wraplength=PREVIEW * 3 // 2 + 8,
                 justify="left").pack(fill="x", pady=(4, 0))
        self._place(x, y)

    def _place(self, x, y):
        w = self.win
        w.update_idletasks()
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        nx = x + 18 if x + 18 + ww < sw else x - ww - 18
        ny = min(max(0, y - wh // 2), sh - wh)
        w.geometry(f"+{nx}+{ny}")

    def hide(self):
        if self.job is not None:
            self.tv.after_cancel(self.job)
            self.job = None
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
            self.win = None
        self._photos = []
        self.row = None
