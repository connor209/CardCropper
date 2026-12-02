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
PANEL_W = 320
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


class ResultPanel:
    """The small always-on-top card beside the frame."""

    IMG = (104, 145)

    def __init__(self, master, on_more=None):
        self.on_more = on_more
        self.result = None
        self._photos = []
        w = self.win = tk.Toplevel(master)
        w.withdraw()
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        w.configure(bg=ui.C["border"])
        body = self.body = tk.Frame(w, bg=ui.C["surface"], padx=10, pady=8)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        pics = tk.Frame(body, bg=ui.C["surface"])
        pics.pack(anchor="w")
        self.cat_pic = tk.Label(pics, bg=ui.C["surface"])
        self.cat_pic.pack(side="left")
        self.frame_pic = tk.Label(pics, bg=ui.C["surface"])
        self.frame_pic.pack(side="left", padx=(6, 0))

        font = ui._family() if hasattr(ui, "_family") else "Segoe UI"
        self.name = tk.Label(body, bg=ui.C["surface"], fg=ui.C["text"], anchor="w",
                             justify="left", wraplength=PANEL_W - 24,
                             font=(font, 11, "bold"))
        self.name.pack(fill="x", pady=(6, 0))
        self.price = tk.Label(body, bg=ui.C["surface"], fg=ui.C["accent"], anchor="w",
                              justify="left", wraplength=PANEL_W - 24, font=(font, 13, "bold"))
        self.price.pack(fill="x", pady=(2, 0))
        self.lines = tk.Label(body, bg=ui.C["surface"], fg=ui.C["muted"], anchor="w",
                              justify="left", wraplength=PANEL_W - 24, font=(font, 9))
        self.lines.pack(fill="x")
        self.findings = tk.Frame(body, bg=ui.C["surface"])
        self.findings.pack(fill="x", pady=(4, 0))
        self.caveat = tk.Label(body, text=live.CAVEAT, bg=ui.C["surface"], fg=ui.C["faint"],
                               anchor="w", justify="left", wraplength=PANEL_W - 24,
                               font=(font, 8))
        self.caveat.pack(fill="x", pady=(4, 0))
        btns = tk.Frame(body, bg=ui.C["surface"])
        btns.pack(fill="x", pady=(6, 0))
        self.ebay = ttk_button(btns, "eBay sold ↗", self.open_ebay)
        self.ebay.pack(side="left")
        self.more = ttk_button(btns, "In CardCropper…", self._more)
        self.more.pack(side="left", padx=(6, 0))
        self.font = font

    def place(self, x, y):
        self.win.geometry(f"+{int(x)}+{int(y)}")

    def show_text(self, title, text=""):
        self.result = None
        self._photos = []
        self.cat_pic.configure(image="")
        self.frame_pic.configure(image="")
        self.name.configure(text=title)
        self.price.configure(text="")
        self.lines.configure(text=text)
        for c in self.findings.winfo_children():
            c.destroy()
        self.win.deiconify()

    def _pic(self, label, im):
        if im is None:
            label.configure(image="")
            return
        im = im.convert("RGB").copy()
        im.thumbnail(self.IMG, Image.LANCZOS)
        ph = ImageTk.PhotoImage(im)
        self._photos.append(ph)
        label.configure(image=ph)

    def show(self, res):
        self.result = res
        self._photos = []
        self._pic(self.cat_pic, res.image)
        self._pic(self.frame_pic, res.frame)
        r = res.reading or {}
        if res.status == "error":
            self.name.configure(text="Could not read the card")
            self.price.configure(text="")
            self.lines.configure(text=res.error[:300])
        elif res.status == "no card":
            self.name.configure(text="No card in view")
            self.price.configure(text="")
            self.lines.configure(text="Hold a card still inside the frame, or press ⟳.")
        else:
            self.name.configure(text=res.label)
            self.price.configure(text=res.headline,
                                 fg=ui.C["accent"] if res.status == "ok" else ui.C["warn"])
            extra = list(res.lines)
            if r.get("printing") and r["printing"] != "unknown":
                extra.insert(0, f"Read as: {r['printing']}")
            extra.append(f"{res.seconds:.1f}s · {res.when}"
                         + (f" · picture match {res.score:.2f}" if res.score is not None
                            else ""))
            uk = live.uk_line(res.uk)
            if uk:
                extra.insert(0, uk)
            self.lines.configure(text="\n".join(extra))
        for c in self.findings.winfo_children():
            c.destroy()
        colours = {"warn": ui.C["warn"], "ok": ui.C["ok"], "note": ui.C["muted"]}
        for f in res.findings[:5]:
            tk.Label(self.findings, text=("⚠ " if getattr(f, "level", "") == "warn" else "• ")
                     + str(f), bg=ui.C["surface"], anchor="w", justify="left",
                     fg=colours.get(getattr(f, "level", "note"), ui.C["muted"]),
                     wraplength=PANEL_W - 24, font=(self.font, 9)).pack(fill="x")
        self.ebay.configure(state="normal" if res.ebay_url else "disabled")
        self.more.configure(state="normal" if self.on_more and res.status not in
                            ("error", "no card") else "disabled")
        self.win.deiconify()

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
                 track=lambda: True):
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
        self.uk_queue = queue.Queue()
        self.uk_thread = None
        self.grabber = grabber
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
                               ("⟳", self.look_now, "Read the picture in the frame now."),
                               ("⏸", self.toggle_pause, "Pause / resume watching.")):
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

        self.panel = ResultPanel(master, on_more=on_more)
        w.update_idletasks()
        self.scale = measure_scale(master) if grabber is None else 1.0
        self._place_panel()
        self.panel.show_text("Watching", "Hold a card still inside the frame. It is read "
                                         "once it stops moving.")
        self._draw()
        self._tick_job = w.after(INTERVAL_MS, self._tick)
        self._poll_job = w.after(100, self._poll)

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
        if self._busy():
            return
        state = card_state if quad is not None else frame_state
        self.state = state
        if state == "new" and now - self.last_call >= MIN_GAP:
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

    def _start(self, img, quad=None):
        self.last_call = time.monotonic()
        self.count += 1
        self._status("Live lookup · reading the card…", FRAME_BUSY)
        game = self.game()
        detect = self.track()

        def work():
            res = self.runner(img, game=game, quad=quad, detect=detect)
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
                if kind == "uk":
                    self.panel.update_uk(res)
                    if self.on_update:
                        self.on_update(res)
                    continue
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
                if not res.uk.get("error"):
                    self.uk_cache[key] = dict(res.uk)
            try:
                live.write_result(res)
            except OSError:
                pass
            self.events.put(("uk", res))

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
            self._start(img, quad)

    def toggle_pause(self):
        self.paused = not self.paused
        self.pause_btn.configure(text="▶" if self.paused else "⏸")
        self._status("Live lookup · paused" if self.paused else "Live lookup · watching")

    def close(self):
        if self.closed:
            return
        self.closed = True
        geo = self.win.geometry()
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
