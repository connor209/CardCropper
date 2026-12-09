"""
The live-lookup overlay: a see-through frame that sits on top of everything,
dragged over a stream (eBay Live, Whatnot, anything on screen), with a small
panel beside it saying what card is being shown and roughly what it is worth.

* The frame's middle is genuinely transparent on Windows (a "transparent
  colour" window), so the stream shows through and clicks pass through to it.
* Drag the top bar to move it; drag the ◢ corner to resize. Keep the frame
  around the area where the seller shows cards — tighter is better.
* It reads only when the picture has held still and is a different picture
  from the last one read (live.StillDetector), so a card held up for ten
  seconds is one lookup. ⟳ reads the current picture now.

The screen is captured with Pillow. Tk's coordinates and the screen's pixels
differ by the display scaling on a scaled Windows display, so the scale is
measured once (a full grab against Tk's idea of the screen size) and the
frame's position is converted with it.
"""

import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser

from PIL import Image, ImageGrab, ImageTk

from . import live, ui

KEY = "#ff00fe"          # the colour Windows makes see-through
BAR_BG = "#1f2430"
BAR_FG = "#f2f4f8"
FRAME = "#3451c7"
FRAME_BUSY = "#d97706"
FRAME_OK = "#1a7f37"
BORDER = 4               # px of frame drawn inside the window edge
BAR_H = 28
INTERVAL_MS = 250        # how often the screen is looked at
OUTLINE = "#22c55e"      # the card's outline, once it is held still
OUTLINE_MOVING = "#facc15"
MIN_GAP = 1.5            # seconds between two lookups, at least
STILL_FRAMES = 8         # frames kept while a card holds still; the sharpest is read
PANEL_W = 320
SALE_FRAME = "#9333ea"   # the sale box, so the two frames are not mixed up
SALE_SOLD = "#1a7f37"
IS_WIN = sys.platform.startswith("win")


def measure_scale(root):
    """Screen pixels per Tk pixel (1.25 on a 125%-scaled display Tk is not aware of)."""
    try:
        full = ImageGrab.grab()
        tk_w = root.winfo_screenwidth()
        s = full.size[0] / tk_w if tk_w else 1.0
        return s if 0.5 <= s <= 4.0 else 1.0
    except Exception:                                       # noqa: BLE001
        return 1.0


TILE_BG = "#f4f6fb"
TONES = {"main": "accent", "ok": "ok", "warn": "warn", "muted": "faint", "": "text"}


class ResultPanel:
    """
    The small always-on-top card beside the frame: the two pictures, the
    card's name, the modifier buttons, then one small box per price source
    (Cardmarket, TCGplayer, eBay UK sold, what it sold for), and below them
    only what needs checking.
    """

    IMG = (96, 134)
    CHIPS_PER_ROW = 4
    TILES_PER_ROW = 2

    def __init__(self, master, on_more=None, on_modify=None, modifiers=lambda: live.MODIFIERS):
        self.on_more = on_more
        self.on_modify = on_modify      # (res, [words]) a modifier was pressed
        self.modifiers = modifiers      # () -> the words offered
        self.result = None
        self.chip_labels = {}
        self.tile_widgets = []          # [(source, value label)], for tests and redraws
        self._photos = []
        w = self.win = tk.Toplevel(master)
        w.withdraw()
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=ui.C["border"])
        bg = ui.C["surface"]
        body = self.body = tk.Frame(w, bg=bg, padx=10, pady=8)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        font = self.font = ui._family() if hasattr(ui, "_family") else "Segoe UI"
        inner = PANEL_W - 22

        pics = tk.Frame(body, bg=bg)
        pics.pack(anchor="w")
        self.cat_pic = tk.Label(pics, bg=bg)
        self.cat_pic.pack(side="left")
        self.frame_pic = tk.Label(pics, bg=bg)
        self.frame_pic.pack(side="left", padx=(6, 0))
        self.status = tk.Label(pics, bg=bg, fg=ui.C["faint"], font=(font, 8), anchor="nw",
                               justify="left", wraplength=inner - 2 * self.IMG[0] - 16)
        self.status.pack(side="left", fill="y", padx=(8, 0))

        self.name = tk.Label(body, bg=bg, fg=ui.C["text"], anchor="w", justify="left",
                             wraplength=inner, font=(font, 11, "bold"))
        self.name.pack(fill="x", pady=(6, 0))
        self.chips = tk.Frame(body, bg=bg)
        self.chips.pack(fill="x", pady=(4, 0))
        # A transient line: "Reading the card to confirm…", "Looking it up again…".
        self.price = tk.Label(body, bg=bg, fg=ui.C["muted"], anchor="w", justify="left",
                              wraplength=inner, font=(font, 9))
        self.price.pack(fill="x")
        self.tiles = tk.Frame(body, bg=bg)
        self.tiles.pack(fill="x", pady=(4, 0))
        for c in range(self.TILES_PER_ROW):
            self.tiles.columnconfigure(c, weight=1, uniform="tile")
        self.lines = tk.Label(body, bg=bg, fg=ui.C["faint"], anchor="w", justify="left",
                              wraplength=inner, font=(font, 8))
        self.lines.pack(fill="x", pady=(4, 0))
        self.findings = tk.Frame(body, bg=bg)
        self.findings.pack(fill="x", pady=(2, 0))
        btns = tk.Frame(body, bg=bg)
        btns.pack(fill="x", pady=(6, 0))
        self.ebay = ttk_button(btns, "eBay sold ↗", self.open_ebay)
        self.ebay.pack(side="left")
        self.more = ttk_button(btns, "In CardCropper…", self._more)
        self.more.pack(side="left", padx=(6, 0))
        self.caveat = tk.Label(btns, text="ⓘ", bg=bg, fg=ui.C["faint"], font=(font, 10),
                               cursor="question_arrow")
        self.caveat.pack(side="right")
        ui.tip(self.caveat, live.CAVEAT)

    def place(self, x, y):
        self.win.geometry(f"+{int(x)}+{int(y)}")

    # ------------------------------------------------------------ pieces

    def _clear(self, frame):
        for c in frame.winfo_children():
            c.destroy()

    def _pic(self, label, im):
        if im is None:
            label.configure(image="")
            return
        im = im.convert("RGB").copy()
        im.thumbnail(self.IMG, Image.LANCZOS)
        ph = ImageTk.PhotoImage(im)
        self._photos.append(ph)
        label.configure(image=ph)

    def _tiles(self, tiles):
        """One small box per price source, two to a row."""
        self._clear(self.tiles)
        self.tile_widgets = []
        for n, t in enumerate(tiles):
            box = tk.Frame(self.tiles, bg=TILE_BG, highlightthickness=1,
                           highlightbackground=ui.C["border"], padx=7, pady=4)
            box.grid(row=n // self.TILES_PER_ROW, column=n % self.TILES_PER_ROW, sticky="nsew",
                     padx=(0 if n % self.TILES_PER_ROW == 0 else 3,
                           3 if n % self.TILES_PER_ROW == 0 else 0), pady=(0, 6))
            tk.Label(box, text=t["source"].upper(), bg=TILE_BG, fg=ui.C["faint"],
                     font=(self.font, 7, "bold"), anchor="w").pack(fill="x")
            value = tk.Label(box, text=t["value"], bg=TILE_BG,
                             fg=ui.C[TONES.get(t.get("tone", ""), "text")],
                             font=(self.font, 13, "bold"), anchor="w")
            value.pack(fill="x")
            if t.get("sub"):
                tk.Label(box, text=t["sub"], bg=TILE_BG, fg=ui.C["muted"], font=(self.font, 7),
                         anchor="w", justify="left",
                         wraplength=(PANEL_W - 22) // self.TILES_PER_ROW - 20).pack(fill="x")
            self.tile_widgets.append((t["source"], value))

    def _findings(self, findings, limit=3):
        self._clear(self.findings)
        colours = {"warn": ui.C["warn"], "ok": ui.C["ok"], "note": ui.C["muted"]}
        for f in findings[:limit]:
            level = getattr(f, "level", "note")
            tk.Label(self.findings, text=("⚠ " if level == "warn" else "• ") + str(f),
                     bg=ui.C["surface"], fg=colours.get(level, ui.C["muted"]), anchor="w",
                     justify="left", wraplength=PANEL_W - 22,
                     font=(self.font, 8)).pack(fill="x")

    # ------------------------------------------------------------ states

    def show_text(self, title, text=""):
        self.result = None
        self._photos = []
        self.cat_pic.configure(image="")
        self.frame_pic.configure(image="")
        self.status.configure(text="")
        self.name.configure(text=title)
        self.price.configure(text="")
        self.lines.configure(text=text)
        self._tiles([])
        self._findings([])
        self._chips(None)
        self.win.deiconify()

    def show_early(self, quick):
        """The best picture match, the moment it is found — before the card is read."""
        card = quick["cards"][0]
        sim = quick["hits"][0][2]
        self.result = None
        self._photos = []
        self._pic(self.cat_pic, quick["short"][0][1])
        self._pic(self.frame_pic, quick["card_img"])
        num = card.number
        if card.set_total and num.isdigit():
            num = f"{num}/{card.set_total}"
        self.name.configure(text=f"{card.name} {num} · {card.set_name}")
        twins = quick.get("twins", 0)
        self.status.configure(text=f"Closest picture\nlikeness {sim:.2f}\n" + (
            f"same picture as {twins} other\nprinting{'s' if twins > 1 else ''} — the\n"
            "set number settles it" if twins else f"of {len(quick['hits'])} candidates"))
        self.price.configure(text="Reading the card to confirm…", fg=ui.C["muted"])
        self.lines.configure(text="")
        self._tiles([])
        self._findings([])
        self._chips(None)
        self.win.deiconify()

    def show(self, res):
        self.result = res
        self._photos = []
        self._pic(self.cat_pic, res.image)
        self._pic(self.frame_pic, res.frame)
        r = res.reading or {}
        self.price.configure(text="")
        if res.status == "error":
            self.name.configure(text="Could not read the card")
            self.status.configure(text="")
            self.lines.configure(text=res.error[:300])
            self._tiles([])
        elif res.status == "no card":
            self.name.configure(text="No card in view")
            self.status.configure(text="")
            self.lines.configure(text="Hold a card still inside the frame, or press ⟳.")
            self._tiles([])
        else:
            self.name.configure(text=res.label)
            words = {"ok": ("✓ matched", ui.C["ok"]), "check": ("⚠ check", ui.C["warn"]),
                     "not found": ("not in the catalogue", ui.C["warn"]),
                     "unsupported": ("no catalogue", ui.C["muted"])}
            word, colour = words.get(res.status, (res.status, ui.C["muted"]))
            facts = [word]
            if res.score is not None:
                facts.append(f"likeness {res.score:.2f}")
            facts.append(f"{res.seconds:.1f}s · {res.when}")
            self.status.configure(text="\n".join(facts), fg=colour)
            tiles = live.price_tiles(res)
            self._tiles(tiles)
            meta = []
            if res.modifiers:
                meta.append(f"Searched as: {res.title}")
            elif r.get("printing") and r["printing"] != "unknown":
                meta.append(f"Read as {r['printing']}")
            if not tiles:
                meta.append("No price found for it.")
            self.lines.configure(text="\n".join(meta))
        self._findings(res.findings)
        self._chips(res)
        self.ebay.configure(state="normal" if res.ebay_url else "disabled")
        self.more.configure(state="normal" if self.on_more and res.status not in
                            ("error", "no card") else "disabled")
        self.win.deiconify()

    def _chips(self, res):
        """The modifier buttons for a read card (none while nothing is read)."""
        self._clear(self.chips)
        self.chip_labels = {}
        if res is None or self.on_modify is None or res.status in ("error", "no card"):
            return
        on = {m.casefold() for m in res.modifiers}
        words = list(dict.fromkeys(list(self.modifiers()) + list(res.modifiers)))
        for n, word in enumerate(words):
            sel = word.casefold() in on
            lbl = tk.Label(self.chips, text=("✓ " if sel else "") + word, cursor="hand2",
                           bg=ui.C["accent"] if sel else ui.C["border"],
                           fg="#ffffff" if sel else ui.C["text"], padx=6, pady=1,
                           font=(self.font, 8, "bold" if sel else "normal"))
            lbl.grid(row=n // self.CHIPS_PER_ROW, column=n % self.CHIPS_PER_ROW, sticky="w",
                     padx=(0, 4), pady=(0, 3))
            lbl.bind("<Button-1>", lambda _e, w=word: self._press(w))
            self.chip_labels[word] = lbl
        ui.tip(self.chips, "Add what the stream cannot show — the price and the eBay "
                           "searches are looked up again with it.")

    def _press(self, word):
        res = self.result
        if res is None or self.on_modify is None:
            return
        mods = live.toggle_modifier(res.modifiers, word)
        res.modifiers = mods            # shown at once; priced on the overlay's thread
        self._chips(res)
        self.price.configure(text="Looking it up again…", fg=ui.C["muted"])
        self.on_modify(res, mods)

    def update_uk(self, res):
        """The eBay UK sold price arrived for the card shown: show it again."""
        if res is self.result:
            self.show(res)

    def open_ebay(self):
        if self.result is not None and self.result.ebay_url:
            webbrowser.open(self.result.ebay_url)

    def _more(self):
        if self.on_more and self.result is not None:
            self.on_more(self.result)

    def destroy(self):
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def ttk_button(parent, text, command):
    from tkinter import ttk
    return ttk.Button(parent, text=text, command=command, takefocus=False)


class LiveOverlay:
    """
    The frame. `game()` returns the game to hint ('auto', 'pokemon', 'yugioh');
    `on_result(res)` is told of every lookup; `on_close()` when it is shut.
    """

    def __init__(self, master, game=lambda: "auto", on_result=None, on_close=None,
                 on_more=None, geometry=None, runner=None, grabber=None,
                 snapshots=lambda: True, uk=lambda: False, on_update=None, uk_price=None,
                 track=lambda: True, on_sale=None, sale_reader=None, sale_geometry=None,
                 sale_open=False, on_sale_box=None, modifiers=lambda: live.MODIFIERS,
                 modify=None, trust_picture=lambda: False, pictures_only=lambda: False):
        self.master = master
        self.game = game
        self.on_result = on_result
        self.on_close = on_close
        self.runner = runner or live.run
        self.snapshots = snapshots      # () -> keep pictures of each lookup for review
        self.track = track              # () -> find the card's edges (outline) or not
        self.uk = uk                    # () -> also fetch eBay UK sold prices
        self.on_update = on_update      # (res) once its UK price is in
        self.uk_price = uk_price or live.uk_price
        self.uk_cache = {}              # search title -> uk dict, this session
        self.seen = {}                  # card id -> (when, Result): read this session
        self.scenes = []                # live.scene_sig of views read lately
        self._scene = None              # the view being read now
        self.uk_queue = queue.Queue()
        self.uk_thread = None
        self.grabber = grabber
        self.on_sale = on_sale          # (sale) a lot finished, read by the sale box
        self.sale_reader = sale_reader
        self.sale_geometry = sale_geometry
        self.on_sale_box = on_sale_box  # (open, geometry) the sale box opened / shut
        self.sale_box = None
        self.modify = modify or live.apply_modifiers    # (res, mods) re-search with them
        self.trust_picture = trust_picture  # () -> take a clear picture match unread
        self.pictures_only = pictures_only  # () -> never ask Claude
        self.mod_queue = queue.Queue()
        self.mod_thread = None
        self.detector = live.StillDetector()
        from . import live_detect
        self.tracker = live_detect.CardTracker() if live_detect.available() else None
        self.quad = None
        self.events = queue.Queue()
        self.worker = None
        self.paused = False
        self.last_call = 0.0
        self.count = 0
        self.closed = False
        self._drag = None
        self.state = ""
        self._still = []         # (sharpness, frame, outline) since the card stopped moving
        self._frame_colour = FRAME

        w = self.win = tk.Toplevel(master)
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=KEY)
        self.hollow = False
        if IS_WIN:
            try:
                w.attributes("-transparentcolor", KEY)
                self.hollow = True
            except tk.TclError:
                pass
        self.fill = KEY if self.hollow else "#000000"
        if not self.hollow:
            # Elsewhere the middle cannot be see-through: dim the whole window
            # instead, and hide it for the instant each frame is captured.
            w.configure(bg=self.fill)
            try:
                w.attributes("-alpha", 0.35)
            except tk.TclError:
                pass
        w.geometry(geometry or self._default_geometry())

        bar = self.bar = tk.Frame(w, bg=BAR_BG, height=BAR_H)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        font = ui._family() if hasattr(ui, "_family") else "Segoe UI"
        self.title = tk.Label(bar, text="Live lookup", bg=BAR_BG, fg=BAR_FG, font=(font, 9),
                              anchor="w", padx=8)
        self.title.pack(side="left", fill="x", expand=True)
        for text, cmd, tip in (("✕", self.close, "Close the overlay."),
                               ("⟳", self.look_now, "Read the picture in the frame now — "
                                "afresh, even a card read earlier this session."),
                               ("⏸", self.toggle_pause, "Pause / resume watching (the sale "
                                                        "box too)."),
                               ("£", self.toggle_sale, "Sale box: a second frame to lay over "
                                                       "the auction panel (lot, price, timer). "
                                                       "It records what each lot sold for.")):
            b = tk.Label(bar, text=text, bg=BAR_BG, fg=BAR_FG, font=(font, 11), padx=8,
                         cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda _e, c=cmd: c())
            ui.tip(b, tip)
            if text == "⏸":
                self.pause_btn = b
        for wdg in (bar, self.title):
            wdg.bind("<ButtonPress-1>", self._start_move)
            wdg.bind("<B1-Motion>", self._move)

        self.canvas = tk.Canvas(w, bg=self.fill, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.grip = tk.Label(w, text="◢", bg=BAR_BG, fg=BAR_FG, font=(font, 10),
                             cursor="size_nw_se" if IS_WIN else "bottom_right_corner")
        self.grip.place(relx=1.0, rely=1.0, anchor="se")
        self.grip.bind("<ButtonPress-1>", self._start_resize)
        self.grip.bind("<B1-Motion>", self._resize)
        ui.tip(self.grip, "Drag to resize the frame.")
        w.bind("<Configure>", lambda _e: self._place_panel(), add="+")

        self.panel = ResultPanel(master, on_more=on_more, on_modify=self._modify,
                                 modifiers=modifiers)
        w.update_idletasks()
        self.scale = measure_scale(master) if grabber is None else 1.0
        self._place_panel()
        self.panel.show_text("Watching", "Hold a card still inside the frame. It is read "
                                         "once it stops moving.")
        self._draw()
        self._tick_job = w.after(INTERVAL_MS, self._tick)
        self._poll_job = w.after(100, self._poll)
        if sale_open:
            self.toggle_sale()

    # ------------------------------------------------------------ geometry

    def _default_geometry(self):
        sw, sh = self.master.winfo_screenwidth(), self.master.winfo_screenheight()
        w, h = 300, 420 + BAR_H
        return f"{w}x{h}+{max(0, sw // 2 - w)}+{max(0, sh // 2 - h // 2)}"

    def geometry(self):
        return self.win.geometry()

    def _draw(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10:
            return
        col = self._frame_colour
        c.create_rectangle(BORDER // 2, BORDER // 2, w - BORDER // 2 - 1, h - BORDER // 2 - 1,
                           outline=col, width=BORDER)
        # Corner brackets, so the frame reads as a viewfinder.
        k = min(26, w // 5, h // 5)
        for (x, y, dx, dy) in ((0, 0, 1, 1), (w, 0, -1, 1), (0, h, 1, -1), (w, h, -1, -1)):
            c.create_line(x + dx * 2, y + dy * (k + 2), x + dx * 2, y + dy * 2,
                          x + dx * (k + 2), y + dy * 2, fill=col, width=BORDER + 3)

    def _start_move(self, e):
        self._drag = (e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y())

    def _move(self, e):
        if not self._drag:
            return
        x0, y0, wx, wy = self._drag
        self.win.geometry(f"+{wx + e.x_root - x0}+{wy + e.y_root - y0}")

    def _start_resize(self, e):
        self._drag = (e.x_root, e.y_root, self.win.winfo_width(), self.win.winfo_height())

    def _resize(self, e):
        if not self._drag:
            return
        x0, y0, w, h = self._drag
        nw, nh = max(140, w + e.x_root - x0), max(140, h + e.y_root - y0)
        self.win.geometry(f"{nw}x{nh}")

    def _place_panel(self):
        if self.closed:
            return
        w = self.win
        x, y, ww = w.winfo_x(), w.winfo_y(), w.winfo_width()
        sw = self.master.winfo_screenwidth()
        px = x + ww + 8
        if px + PANEL_W > sw:
            px = max(0, x - PANEL_W - 8)
        self.panel.place(px, y)

    def region(self):
        """The inside of the frame, in screen pixels: (left, top, right, bottom)."""
        c = self.canvas
        s = self.scale
        x, y = c.winfo_rootx() + BORDER, c.winfo_rooty() + BORDER
        w, h = c.winfo_width() - 2 * BORDER, c.winfo_height() - 2 * BORDER
        return (int(x * s), int(y * s), int((x + w) * s), int((y + h) * s))

    # ------------------------------------------------------------ watching

    def grab(self):
        if self.grabber is not None:
            return self.grabber(self.region())
        box = self.region()
        if box[2] - box[0] < 20 or box[3] - box[1] < 20:
            return None
        if self.hollow:
            return ImageGrab.grab(bbox=box, all_screens=True)
        self.win.withdraw()
        self.panel.win.withdraw()
        self.win.update()
        try:
            return ImageGrab.grab(bbox=box)
        finally:
            self.win.deiconify()
            self.panel.win.deiconify()

    def _status(self, text, colour=None):
        self.title.configure(text=text)
        colour = colour or FRAME
        if colour != self._frame_colour:
            self._frame_colour = colour
            self._draw()

    def _busy(self):
        return self.worker is not None and self.worker.is_alive()

    def _tick(self):
        if self.closed:
            return
        try:
            if not self.paused:
                img = self.grab()
                if img is not None:
                    self._watch(img)
        except Exception as exc:                            # noqa: BLE001
            self._status(f"Capture failed: {exc}"[:60], FRAME_BUSY)
        self._tick_job = self.win.after(INTERVAL_MS, self._tick)

    def _watch(self, img):
        """
        Follow the card (its outline, drawn on the frame) and read it once it
        has held still. Where no card outline can be found, fall back to the
        whole picture holding still.
        """
        now = time.monotonic()
        frame_state = self.detector.feed(img, now)
        tracking = self.tracker is not None and self.track()
        if tracking:
            card_state, quad = self.tracker.feed(img, now)
        else:
            card_state, quad = "none", None
            if self.quad is not None and self.tracker is not None:
                self.tracker = type(self.tracker)()     # switched off: start afresh next time
        self.quad = quad
        self._draw_quad(quad, card_state)
        state = card_state if quad is not None else frame_state
        if self._busy():
            if state == "new":
                # Settled while the last card is still being read: not "seen"
                # yet — read it as soon as that read is done.
                (self.tracker if quad is not None else self.detector).reset()
            if state in ("waiting", "new", "same"):
                self._keep_still(img, quad)
            else:
                self._still = []
            return
        self.state = state
        if state in ("waiting", "new"):
            self._keep_still(img, quad)
        else:
            self._still = []
        if state == "new" and now - self.last_call >= MIN_GAP:
            # The sharpest of the frames it was held still for; on a tie, the newest.
            _, img, quad = max(reversed(self._still), key=lambda f: f[0]) \
                if self._still else (0, img, quad)
            self._still = []
            self._start(img, quad)
        elif state == "new":
            # Too soon after the last read: forget it, read it on a later tick.
            (self.tracker if quad is not None else self.detector).reset()
        else:
            self._status({"moving": "Live lookup · moving…",
                          "waiting": "Live lookup · holding still…",
                          "blank": "Live lookup · nothing in view",
                          "same": f"Live lookup · watching ({self.count} read)"}
                         .get(state, "Live lookup"))

    def _keep_still(self, img, quad):
        """A frame of the card held still, with how sharp it is (the last few are kept)."""
        try:
            self._still.append((live.sharpness(img, quad), img, quad))
        except Exception:                                   # noqa: BLE001
            self._still.append((0.0, img, quad))
        del self._still[:-STILL_FRAMES]

    def _draw_quad(self, quad, state):
        """The card's outline on the frame: yellow while it moves, green once still."""
        c = self.canvas
        c.delete("quad")
        if quad is None:
            return
        s = self.scale or 1.0
        pts = []
        for x, y in quad.points:
            pts += [x / s + BORDER, y / s + BORDER]
        c.create_polygon(*pts, outline=OUTLINE if state in ("waiting", "same", "new")
                         else OUTLINE_MOVING, fill="", width=3, tags="quad")

    def recent(self, card_id):
        """This session's last answer for a card, if it was read lately (live.seen_again)."""
        entry = self.seen.get(card_id)
        if entry and time.monotonic() - entry[0] < live.REUSE_FOR:
            return entry[1]
        return None

    def _remember(self, res):
        """A read worth answering from when the card comes back (not one that was only a guess)."""
        if res.card is not None and res.status in ("ok", "check") and not res.error and \
                res.method not in ("pictures only", "picture only (not read)"):
            self.seen[res.card.id] = (time.monotonic(), res)

    def _start(self, img, quad=None, fresh=False):
        self.last_call = time.monotonic()
        try:
            sig = live.scene_sig(img)
        except Exception:                                   # noqa: BLE001
            sig = None
        if not fresh and sig is not None and live.same_scene(sig, self.scenes):
            # The same view as one read already — the back wall between
            # cards, most often: nothing new to read, and the last card stays.
            self._status("Live lookup · same view as before, not read again (⟳ reads it)")
            return
        self._scene = sig
        self.count += 1
        only = self.pictures_only()
        self._status("Live lookup · matching the picture…" if only else
                     "Live lookup · reading the card…", FRAME_BUSY)
        game = self.game()
        detect = self.track()

        trust = self.trust_picture()

        def work():
            res = self.runner(img, game=game, quad=quad, detect=detect,
                              early=lambda q: self.events.put(("early", q)),
                              trust_picture=trust, **({"pictures_only": True} if only else {}),
                              **({} if fresh or only else {"recent": self.recent}))
            if self.snapshots():
                live.save_snapshot(res, img)
            want_uk = self.uk() and res.status in ("ok", "check", "not found") and res.title
            if want_uk:
                cached = self.uk_cache.get(live.uk_title(res))
                res.uk = dict(cached) if cached else {"pending": True}
            self.events.put(("result", res))
            if want_uk and not cached:
                self._queue_uk(res)
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                kind, res = self.events.get_nowait()
                if kind == "early":
                    self.panel.show_early(res)
                    continue
                if kind == "modified":
                    self._remember(res)         # with the modifiers pressed since
                    self.panel.update_uk(res)
                    if self.on_update:
                        self.on_update(res)
                    continue
                if kind == "uk":
                    self.panel.update_uk(res)
                    if self.on_update:
                        self.on_update(res)
                    continue
                self._remember(res)
                if self._scene is not None and res.status != "error":
                    self.scenes = (self.scenes + [self._scene])[-live.SCENE_KEEP:]
                self._scene = None
                self.panel.show(res)
                self._status(f"Live lookup · {res.label[:40]}" if res.status not in
                             ("error", "no card") else "Live lookup · watching",
                             FRAME_OK if res.status == "ok" else FRAME)
                if self.on_result:
                    self.on_result(res)
        except queue.Empty:
            pass
        self._poll_job = self.win.after(100, self._poll)

    def _queue_uk(self, res):
        """
        UK sold prices come one card at a time on their own thread (Comp Finder
        shares SoldComps' rate limit and can take a minute), so a slow one never
        holds up reading the next card.
        """
        self.uk_queue.put(res)
        if self.uk_thread is None or not self.uk_thread.is_alive():
            self.uk_thread = threading.Thread(target=self._uk_work, daemon=True)
            self.uk_thread.start()

    def _uk_work(self):
        while not self.closed:
            try:
                res = self.uk_queue.get(timeout=1)
            except queue.Empty:
                return
            key = live.uk_title(res)
            if key in self.uk_cache:
                res.uk = dict(self.uk_cache[key])
            else:
                self.uk_price(res)
                if live.uk_title(res) != key:
                    # A modifier changed the search while this one was out: the
                    # new search is queued behind it, and this answer is stale.
                    res.uk = {"pending": True}
                    continue
                if not res.uk.get("error"):
                    self.uk_cache[key] = dict(res.uk)
            try:
                live.write_result(res)
            except OSError:
                pass
            self.events.put(("uk", res))

    def _modify(self, res, mods):
        """A modifier pressed on the panel: search again with it, on its own thread."""
        self.mod_queue.put((res, list(mods)))
        if self.mod_thread is None or not self.mod_thread.is_alive():
            self.mod_thread = threading.Thread(target=self._mod_work, daemon=True)
            self.mod_thread.start()

    def _mod_work(self):
        while not self.closed:
            try:
                res, mods = self.mod_queue.get(timeout=1)
            except queue.Empty:
                return
            if res.modifiers != mods:
                continue                # pressed again since: only the latest counts
            try:
                self.modify(res, mods)
            except Exception as exc:                        # noqa: BLE001
                res.findings.insert(0, live._finding(f"Could not look it up again: {exc}",
                                                     "warn"))
            if res.modifiers != mods:
                continue
            want_uk = self.uk() and res.title and res.status in ("ok", "check", "not found")
            if want_uk:
                cached = self.uk_cache.get(live.uk_title(res))
                res.uk = dict(cached) if cached else {"pending": True}
            try:
                live.write_result(res)
            except OSError:
                pass
            self.events.put(("modified", res))
            if want_uk and not cached:
                self._queue_uk(res)

    def look_now(self):
        """Read whatever is in the frame now, still or not."""
        if self._busy():
            return
        try:
            img = self.grab()
        except Exception as exc:                            # noqa: BLE001
            self._status(f"Capture failed: {exc}"[:60], FRAME_BUSY)
            return
        if img is not None:
            self.detector.prev = live.thumb(img)
            self.detector.last_read = live.thumb(img)
            quad = None
            if self.tracker is not None and self.track():
                from . import live_detect
                quad = live_detect.best_card(img)
            self._start(img, quad, fresh=True)      # ⟳ reads afresh, never from earlier

    def toggle_sale(self):
        """Open or shut the sale box."""
        if self.sale_box is not None and not self.sale_box.closed:
            self.sale_box.close()
            return
        self.sale_box = SaleBox(self.master, reader=self.sale_reader, on_sale=self._sold,
                                geometry=self.sale_geometry, grabber=self.grabber,
                                scale=self.scale, on_close=self._sale_closed,
                                paused=lambda: self.paused)
        if self.on_sale_box:
            self.on_sale_box(True, self.sale_box.geometry())

    def _sold(self, sale):
        if self.on_sale:
            self.on_sale(sale)

    def _sale_closed(self, geometry):
        self.sale_geometry = geometry
        if self.on_sale_box:
            self.on_sale_box(False, geometry)

    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.configure(text="▶" if self.paused else "⏸")
        self._status("Live lookup · paused" if self.paused else "Live lookup · watching")

    def close(self):
        if self.closed:
            return
        self.closed = True
        geo = self.win.geometry()
        if self.sale_box is not None and not self.sale_box.closed:
            # Shut with the overlay, but opened again with it next time.
            self.sale_box.on_close = None
            g = self.sale_box.close()
            if self.on_sale_box:
                self.on_sale_box(True, g)
        for job in (self._tick_job, self._poll_job):
            try:
                self.win.after_cancel(job)
            except tk.TclError:
                pass
        self.panel.destroy()
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_close:
            self.on_close(geo)


class SaleBox:
    """
    A second, smaller frame, laid over the stream's auction panel (lot
    number, price, countdown). It reads the panel with Claude — as seldom as
    the timer allows (live.SaleTracker) — and tells `on_sale(sale)` when a
    lot has finished and what it went for.
    """

    def __init__(self, master, reader=None, on_sale=None, geometry=None, grabber=None,
                 scale=None, on_close=None, paused=lambda: False):
        self.master = master
        self.paused = paused            # () -> the overlay is paused: so is this
        self.reader = reader or live.read_sale
        self.on_sale = on_sale
        self.on_close = on_close
        self.grabber = grabber
        self.tracker = live.SaleTracker()
        self.events = queue.Queue()
        self.worker = None
        self.next_at = time.monotonic() + 0.5
        self.reads = 0
        self.sales = 0
        self.closed = False
        self._drag = None
        self._colour = SALE_FRAME

        w = self.win = tk.Toplevel(master)
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=KEY)
        self.hollow = False
        if IS_WIN:
            try:
                w.attributes("-transparentcolor", KEY)
                self.hollow = True
            except tk.TclError:
                pass
        self.fill = KEY if self.hollow else "#000000"
        if not self.hollow:
            w.configure(bg=self.fill)
            try:
                w.attributes("-alpha", 0.35)
            except tk.TclError:
                pass
        w.geometry(geometry or self._default_geometry())

        bar = tk.Frame(w, bg=BAR_BG, height=BAR_H)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        font = ui._family() if hasattr(ui, "_family") else "Segoe UI"
        self.title = tk.Label(bar, text="Sale box · lay me over the auction panel", bg=BAR_BG,
                              fg=BAR_FG, font=(font, 9), anchor="w", padx=8)
        self.title.pack(side="left", fill="x", expand=True)
        x = tk.Label(bar, text="✕", bg=BAR_BG, fg=BAR_FG, font=(font, 11), padx=8,
                     cursor="hand2")
        x.pack(side="right")
        x.bind("<Button-1>", lambda _e: self.close())
        ui.tip(x, "Close the sale box.")
        for wdg in (bar, self.title):
            wdg.bind("<ButtonPress-1>", self._start_move)
            wdg.bind("<B1-Motion>", self._move)
        ui.tip(self.title, "Cover the lot number, price and timer. The final price of each "
                           "lot is recorded against the card read for it.")
        self.canvas = tk.Canvas(w, bg=self.fill, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        grip = tk.Label(w, text="◢", bg=BAR_BG, fg=BAR_FG, font=(font, 10),
                        cursor="size_nw_se" if IS_WIN else "bottom_right_corner")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<ButtonPress-1>", self._start_resize)
        grip.bind("<B1-Motion>", self._resize)
        w.update_idletasks()
        if scale is not None:
            self.scale = scale
        else:
            self.scale = measure_scale(master) if grabber is None else 1.0
        self._draw()
        self._tick_job = w.after(INTERVAL_MS, self._tick)

    def _default_geometry(self):
        sw, sh = self.master.winfo_screenwidth(), self.master.winfo_screenheight()
        w, h = 360, 150 + BAR_H
        return f"{w}x{h}+{max(0, sw // 2 - w // 2)}+{max(0, sh - h - 120)}"

    def geometry(self):
        return self.win.geometry()

    def _draw(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10:
            return
        c.create_rectangle(BORDER // 2, BORDER // 2, w - BORDER // 2 - 1, h - BORDER // 2 - 1,
                           outline=self._colour, width=BORDER)

    def _start_move(self, e):
        self._drag = (e.x_root, e.y_root, self.win.winfo_x(), self.win.winfo_y())

    def _move(self, e):
        if self._drag:
            x0, y0, wx, wy = self._drag
            self.win.geometry(f"+{wx + e.x_root - x0}+{wy + e.y_root - y0}")

    def _start_resize(self, e):
        self._drag = (e.x_root, e.y_root, self.win.winfo_width(), self.win.winfo_height())

    def _resize(self, e):
        if self._drag:
            x0, y0, w, h = self._drag
            self.win.geometry(f"{max(120, w + e.x_root - x0)}x{max(60, h + e.y_root - y0)}")

    def region(self):
        c = self.canvas
        s = self.scale
        x, y = c.winfo_rootx() + BORDER, c.winfo_rooty() + BORDER
        w, h = c.winfo_width() - 2 * BORDER, c.winfo_height() - 2 * BORDER
        return (int(x * s), int(y * s), int((x + w) * s), int((y + h) * s))

    def grab(self):
        box = self.region()
        if self.grabber is not None:
            return self.grabber(box)
        if box[2] - box[0] < 20 or box[3] - box[1] < 10:
            return None
        if self.hollow:
            return ImageGrab.grab(bbox=box, all_screens=True)
        self.win.withdraw()
        self.win.update()
        try:
            return ImageGrab.grab(bbox=box)
        finally:
            self.win.deiconify()

    def _status(self, text, colour=None):
        self.title.configure(text=text)
        colour = colour or SALE_FRAME
        if colour != self._colour:
            self._colour = colour
            self._draw()

    def _tick(self):
        if self.closed:
            return
        self._take()
        busy = self.worker is not None and self.worker.is_alive()
        if self.paused():
            self._status("Sale box · paused")
        elif not busy and time.monotonic() >= self.next_at:
            try:
                img = self.grab()
            except Exception as exc:                        # noqa: BLE001
                img = None
                self._status(f"Sale box · capture failed: {exc}"[:60], FRAME_BUSY)
                self.next_at = time.monotonic() + 5
            if img is not None:
                self.reads += 1

                def work(img=img):
                    try:
                        self.events.put(("reading", self.reader(img)))
                    except Exception as exc:                # noqa: BLE001
                        self.events.put(("error", str(exc) or exc.__class__.__name__))
                self.worker = threading.Thread(target=work, daemon=True)
                self.worker.start()
        self._tick_job = self.win.after(INTERVAL_MS, self._tick)

    def _take(self):
        """Readings back from the worker → the tracker → finished lots."""
        try:
            while True:
                kind, r = self.events.get_nowait()
                if kind == "error":
                    self._status(f"Sale box · read failed: {r}"[:70], FRAME_BUSY)
                    self.next_at = time.monotonic() + 10
                    continue
                sales, wait = self.tracker.feed(r)
                self.next_at = time.monotonic() + wait
                self._show(r)
                for sale in sales:
                    self.sales += 1
                    self._status(f"Sale · {live.sale_line(sale)}"[:70], SALE_SOLD)
                    if self.on_sale:
                        self.on_sale(sale)
        except queue.Empty:
            pass

    def _show(self, r):
        state = r.get("state")
        if state in ("none", "waiting"):
            self._status("Sale box · waiting for a lot" if state == "waiting" else
                         "Sale box · no auction panel in the frame")
            return
        cur = r.get("currency") or "£"
        left = r.get("time_left")
        parts = [r.get("lot") or r.get("title") or "lot", live.money(r.get("price"), cur),
                 f"{left // 60}:{left % 60:02d}" if left is not None and state == "bidding"
                 else state]
        self._status("Sale · " + " · ".join(p for p in parts if p))

    def close(self):
        """Shut it; returns its last geometry."""
        if self.closed:
            return self._geo
        self.closed = True
        geo = self._geo = self.win.geometry()
        try:
            self.win.after_cancel(self._tick_job)
        except tk.TclError:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_close:
            self.on_close(geo)
        return geo
