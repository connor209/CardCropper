"""
The "Live lookup" page: opens the overlay, and keeps the list of every card
it read during a stream, so a card that went by too fast can be looked at
again — on eBay, in Card lookup, or on the Market page.

The list is also appended to live-lookups.csv in the settings folder.
"""

import os
import tkinter as tk
import webbrowser
from tkinter import simpledialog, ttk

from . import folders, live, ui

COLUMNS = (("time", "Time", 64), ("card", "Card", 180, {"stretch": True}),
           ("number", "No.", 80), ("set", "Set", 140, {"stretch": True}),
           ("printing", "Read as", 90), ("price", "Reference price", 190, {"stretch": True}),
           ("match", "Match", 56, {"anchor": "e"}), ("status", "Status", 80))
GAME_LABELS = {"Auto": "auto", "Pokémon": "pokemon", "Yu-Gi-Oh": "yugioh"}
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
        self.worker = None         # the overlay's thread, for the app's busy check

        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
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
        key = ttk.Button(bar, text="API key…", command=self.set_key)
        key.pack(side="left", padx=(12, 0))
        ui.tip(key, "The Anthropic API key used to read cards (kept in the settings folder). "
                    "Each card read is one short request.")
        clear = ttk.Button(bar, text="Clear list", command=self.clear)
        clear.pack(side="right")
        ui.tip(clear, "Empty the list on screen. live-lookups.csv keeps every card.")
        hist = ttk.Button(bar, text="History file", command=self.open_history)
        hist.pack(side="right", padx=(0, 6))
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

    def on_show(self):
        problem = live.ready()
        self.ready_lbl.configure(
            text=problem or f"Ready. Cards are read by {live.MODEL}; prices are Cardmarket's "
                            "daily guide and TCGplayer, as reference only.")

    def game(self):
        return GAME_LABELS.get(self.game_var.get(), "auto")

    def toggle_overlay(self):
        if self.overlay is not None and not self.overlay.closed:
            self.overlay.close()
            return
        from .live_overlay import LiveOverlay
        self.overlay = LiveOverlay(self.winfo_toplevel(), game=self.game,
                                   on_result=self.add, on_close=self._closed,
                                   on_more=self._more,
                                   geometry=folders.load_settings().get("live_geometry"))
        self.open_btn.configure(text="Close overlay")

    def _closed(self, geometry):
        folders.save_settings(live_geometry=geometry)
        self.overlay = None
        self.open_btn.configure(text="Open overlay")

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

    def add(self, res):
        live.record(res)
        if res.status == "no card":
            return
        card = res.card
        r = res.reading or {}
        tag = {"ok": (), "check": ("check",), "error": ("bad",)}.get(res.status, ("faint",))
        values = (res.when, card.name if card else (r.get("name") or "—"),
                  (card.number if card else r.get("number", "")),
                  (card.set_name if card else r.get("set", "")),
                  r.get("printing", "") if r.get("printing") != "unknown" else "",
                  res.headline if res.status != "error" else res.error[:80],
                  f"{res.score:.2f}" if res.score is not None else "",
                  STATUS_WORDS.get(res.status, res.status))
        iid = self.tv.insert("", 0, values=values, tags=tag)
        self.results[iid] = res
        self.tv.selection_set(iid)

    def clear(self):
        self.tv.delete(*self.tv.get_children())
        self.results.clear()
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
        parts = [res.label, res.headline] + list(res.lines) + [f"• {f}" for f in res.findings]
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

    def open_history(self):
        path = os.path.join(live.settings_dir(), live.HISTORY_FILE)
        if not os.path.exists(path):
            self.detail.configure(text="Nothing has been read yet — the history file is made "
                                       "with the first card.")
            return
        try:
            os.startfile(path)                              # noqa: S606 (Windows)
        except AttributeError:
            webbrowser.open("file://" + path)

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
