"""
Live sales (live_sales.py, label_printer.py): a slot per buyer during an eBay
Live show, a label per sale.

What it pins, each a way a card could go in the wrong slot or not at all:

* slots run A1–A10, B1… and a show past its slots carries on rather than
  refusing a buyer;
* a buyer keeps their slot: same username (any case) at the same address is
  the same slot; another address is another slot (another parcel); no
  username is never guessed into somebody's slot;
* an order line is a sale once, however many times the feed shows it;
  orders from before the show and label-printed orders are not sales;
* a sale typed in while the feed was down is matched to its eBay order, not
  printed twice, and the slot is the one the typed sale got;
* a sale that drops off eBay's unshipped list is flagged gone — but not when
  the label-printed read failed, when a vanished order proves nothing;
* Not a stream sale frees a slot left empty, and the slot goes to the next
  new buyer;
* the show survives being reloaded from its file mid-show;
* the label is 51 x 25 mm at the printer's dpi, and the picture handed to
  Windows is laid out as a bottom-up DIB.
"""

import datetime as dt
import os
import shutil
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cardcropper import label_printer, live_sales  # noqa: E402


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


T0 = dt.datetime(2026, 12, 14, 19, 0, tzinfo=dt.timezone.utc)


def line(lid, buyer, ship="SW1A1AA|10 downing st", minutes=5, **kw):
    out = {"orderId": f"o{lid}", "lineItemId": str(lid), "buyer": buyer, "shipKey": ship,
           "title": f"Card {lid}", "quantity": 1, "deliveryName": f"{buyer} Name",
           "deliveryCity": "London",
           "orderDate": live_sales.iso(T0 + dt.timedelta(minutes=minutes)),
           "labelPrinted": False}
    out.update(kw)
    return out


def slot_checks():
    names = [live_sales.slot_name(i) for i in range(31)]
    check(names[:3] == ["A1", "A2", "A3"] and names[9] == "A10" and names[10] == "B1"
          and names[29] == "C10" and names[30] == "D1", f"slot names: {names}")
    for i in (0, 9, 10, 29, 30, 300):
        check(live_sales.slot_index(live_sales.slot_name(i)) == i, f"slot {i} round trip")
    check(live_sales.slot_index("A11") is None and live_sales.slot_index("x") is None,
          "a slot that does not exist was read as one")
    check(live_sales.slot_name(26 * 10) == "AA1", "past Z")
    check([live_sales.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)]
          == ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"], "ordinals")


def show_checks(work):
    show = live_sales.Show.new(work, started=T0)
    check(os.path.exists(show.path), "a new show was not saved")

    new, gone = show.take_lines([line(1, "Dave"), line(2, "amy")])
    check([s["slot"] for s in new] == ["A1", "A2"] and not gone, f"first sales: {new}")
    check(all(s["nth"] == 1 for s in new), "a first sale is not NEW")

    # The same lines again, as every poll sends them: nothing new.
    new, gone = show.take_lines([line(1, "Dave"), line(2, "amy")])
    check(not new and not gone, "a sale already seen came back as new")

    # Dave again, different case, same address: same slot, his 2nd.
    new, _ = show.take_lines([line(1, "Dave"), line(2, "amy"), line(3, "DAVE ")])
    check(len(new) == 1 and new[0]["slot"] == "A1" and new[0]["nth"] == 2,
          f"repeat buyer: {new}")

    # Dave to a different address is a different parcel: a new slot.
    new, _ = show.take_lines([line(1, "Dave"), line(2, "amy"), line(3, "DAVE"),
                              line(4, "dave", ship="M11AA|1 other rd")])
    check(new[0]["slot"] == "A3" and new[0]["nth"] == 1, f"second address: {new}")

    # No username: its own slot, never somebody else's.
    base = [line(1, "Dave"), line(2, "amy"), line(3, "DAVE"),
            line(4, "dave", ship="M11AA|1 other rd")]
    new, _ = show.take_lines(base + [line(5, None), line(6, "")])
    check([s["slot"] for s in new] == ["A4", "A5"], f"no-username orders: {new}")
    base += [line(5, None), line(6, "")]

    # A sale in the very second Start was pressed counts.
    edge = live_sales.Show.new(work, started=T0.replace(microsecond=700000))
    new, _ = edge.take_lines([line(50, "quick", minutes=0)])
    check(len(new) == 1, "a sale in the second Start was pressed was missed")
    edge.end()

    # Before the show and label-printed: not sales.
    new, _ = show.take_lines(base + [line(7, "early", minutes=-30),
                                     line(8, "posted", labelPrinted=True)])
    check(not new, f"an old or label-printed order became a sale: {new}")
    base += [line(7, "early", minutes=-30), line(8, "posted", labelPrinted=True)]

    # Amy's order vanishes while the label-printed read failed: proves nothing.
    without_amy = [l for l in base if l["lineItemId"] != "2"]
    new, gone = show.take_lines(without_amy, labelled_ok=False)
    check(not gone, "a sale was called gone when the label-printed read had failed")
    new, gone = show.take_lines(without_amy, labelled_ok=True)
    check([s["lineItemId"] for s in gone] == ["2"], f"gone: {gone}")
    new, gone = show.take_lines(without_amy, labelled_ok=True)
    check(not gone, "the same gone sale was reported twice")
    base = without_amy

    # Typed while the feed was down, then the order arrives: matched, not reprinted.
    typed = show.type_sale("@Zoe_Cards", "Mew 151")
    check(typed["slot"] == "A6" and typed["source"] == "typed", f"typed: {typed}")
    again = show.type_sale("zoe_cards", "Pikachu")
    check(again["slot"] == "A6" and again["nth"] == 2, f"typed repeat: {again}")
    new, _ = show.take_lines(base + [line(9, "zoe_cards", ship="B11AA|5 high st")])
    check(not new, f"an order matched to a typed sale was printed again: {new}")
    rows = {r["slot"]: r for r in show.slot_rows()}
    check(rows["A6"]["items"] == 2 and rows["A6"]["deliveryName"] == "zoe_cards Name",
          f"typed + matched counted wrong: {rows['A6']}")
    # Her second typed sale's order: matched too, and her third sale is her 3rd.
    base += [line(9, "zoe_cards", ship="B11AA|5 high st")]
    new, _ = show.take_lines(base + [line(10, "zoe_cards", ship="B11AA|5 high st")])
    check(not new, "the second typed sale's order was printed again")
    base += [line(10, "zoe_cards", ship="B11AA|5 high st")]
    new, _ = show.take_lines(base + [line(11, "Zoe_Cards", ship="B11AA|5 high st")])
    check(len(new) == 1 and new[0]["slot"] == "A6" and new[0]["nth"] == 3,
          f"after matching, a new sale: {new}")
    base += [line(11, "Zoe_Cards", ship="B11AA|5 high st")]

    # Not a stream sale: a slot left empty is freed and handed out again.
    a4 = next(s for s in show.sales if s["slot"] == "A4")
    show.ignore(a4["n"])
    check("A4" not in show.used_slots(), "an emptied slot was not freed")
    new, _ = show.take_lines(base + [line(12, "newbie")])
    check(new[0]["slot"] == "A4", f"a freed slot was not reused: {new}")
    base += [line(12, "newbie")]
    a1 = next(s for s in show.sales if s["slot"] == "A1")
    show.ignore(a1["n"])
    check("A1" in show.used_slots(), "a slot with another sale in it was freed")

    # Reload from the file, mid-show.
    again = live_sales.Show.load(show.path)
    check(again.slots == show.slots and again.sales == show.sales, "reload lost something")
    check(live_sales.open_show(work).path == show.path, "the open show was not found")
    new, _ = again.take_lines(base)
    check(not new, "a reloaded show printed old sales again")

    hits = again.find("dave")
    check([h["slot"] for h in hits] == ["A1", "A3"], f"find: {hits}")

    path = again.write_packing_list(os.path.join(work, "pack.csv"))
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    check(text.splitlines()[0].startswith("Slot,Buyer") and "A6,Zoe_Cards" in text,
          f"packing list: {text[:300]}")

    again.end()
    check(live_sales.open_show(work) is None, "an ended show was offered to resume")

    # A show past its slots carries on.
    small = live_sales.Show.new(work, started=T0, rows=1, per_row=2)
    new, _ = small.take_lines([line(100 + i, f"b{i}") for i in range(3)])
    check([s["slot"] for s in new] == ["A1", "A2", "B1"] and small.overflowed(),
          f"overflow: {new}")

    # Comp Finder's refusals are read as refusals.
    try:
        live_sales.read_answer({"ok": False, "error": "eBay account not connected."})
        check(False, "a refusal was read as an answer")
    except RuntimeError as e:
        check("not connected" in str(e), str(e))
    lines, ok = live_sales.read_answer({"ok": True, "lines": [], "labelledError": "x"})
    check(lines == [] and ok is False, "labelledError not passed on")


def rehearsal_checks(work):
    """A rehearsal: three days of orders, its own file, TEST on every label."""
    show = live_sales.Show.new(work, started=T0, rehearsal=True)
    check(os.path.basename(show.path).startswith("rehearsal-"), show.path)
    new, _ = show.take_lines([line(1, "old", minutes=-2 * 24 * 60), line(2, "older",
                                                                           minutes=-4 * 24 * 60),
                              line(3, "old")])
    check([s["buyer"] for s in new] == ["old", "old"] and new[1]["nth"] == 2,
          f"a rehearsal takes the last three days: {new}")
    check(all(s.get("rehearsal") for s in new), "rehearsal sales not marked")
    check("TEST" in live_sales.label_lines(new[0])[3], "a rehearsal label does not say TEST")
    check(live_sales.open_show(work) is None, "a rehearsal was offered to resume as a show")
    again = live_sales.Show.load(show.path)
    check(again.rehearsal, "a reloaded rehearsal forgot it was one")
    real = live_sales.Show.new(work, started=T0)
    n, _ = real.take_lines([line(1, "old", minutes=-2 * 24 * 60)])
    check(not n, "a real show took a two-day-old order")
    real.end()
    show.end()


def label_checks():
    sale = {"n": 7, "slot": "B4", "buyer": "a_very_long_username_indeed_yes", "nth": 3,
            "quantity": 2, "at": live_sales.iso(T0),
            "title": "Charizard ex 199/165 Pokemon 151 Special Illustration Rare English NM"}
    img = live_sales.render_label(sale, dpi=203, adjust={})
    check(img.size == (408, 200), f"51 x 25 mm at 203 dpi should be 408 x 200, got {img.size}")
    check(img.mode == "1", "the label is not black and white")
    # The badge is black on the left, and something is printed on the right.
    px = img.convert("L").load()
    check(px[8, 100] == 0 and px[8, 30] == 0, "no badge on the left")
    right = sum(1 for x in range(220, 400) for y in range(0, 200) if px[x, y] == 0)
    check(right > 300, "nothing printed beside the badge")
    slot, buyer, title, tag = live_sales.label_lines(sale)
    check(slot == "B4" and "REPEAT · 3rd" in tag and "×2" in tag and "#7" in tag, tag)
    check("NEW BUYER" in live_sales.label_lines(dict(sale, nth=1))[3], "new buyer tag")

    bits, w, h = label_printer.dib_bytes(img)
    stride = (w * 3 + 3) & ~3
    check(len(bits) == stride * h, "DIB rows not padded to four bytes")
    # Bottom-up: the DIB's first row is the image's last.
    from PIL import Image
    probe = Image.new("RGB", (3, 2), (255, 255, 255))
    probe.putpixel((0, 1), (10, 20, 30))
    b, _, _ = label_printer.dib_bytes(probe)
    check(b[:3] == bytes((30, 20, 10)), f"DIB is not bottom-up BGR: {b[:3]}")

    dm = bytearray(220)
    label_printer.set_paper(dm, (51, 25))
    fields = struct.unpack_from("<I", dm, 72)[0]
    check(fields & 0xF == 0xF, "paper fields not flagged")
    check(struct.unpack_from("<hhhh", dm, 76) == (1, 0, 250, 510), "paper size in DEVMODE")
    label_printer.set_paper(dm, (51, 25), rotate=True)
    check(struct.unpack_from("<hh", dm, 80) == (510, 250), "rotated paper size")
    check(label_printer.guess_label_printer(["Microsoft Print to PDF", "Zretti Label Printer"])
          == "Zretti Label Printer", "the Zretti was not picked out")
    if label_printer.IS_WINDOWS:
        # The ctypes signatures, against the real spooler (the build machine
        # has at least Microsoft's own printers). Nothing is printed.
        names = label_printer.printers()
        check(isinstance(names, list) and all(isinstance(n, str) for n in names),
              f"printers: {names}")
        default = label_printer.default_printer()
        check(isinstance(default, str), "default printer")
        if default:
            check(label_printer.dpi_of(default) > 0, "dpi of the default printer")
    else:
        try:
            label_printer.print_image("x", img, (51, 25))
            check(False, "printing off Windows did not say so")
        except label_printer.PrintError:
            pass


def window_checks(work):
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception:                                       # noqa: BLE001 — no display
        return
    try:
        from cardcropper import ui
        from cardcropper.live_sales_tab import LiveSalesTab
        ui.apply_theme(root)
        frame = tk.Frame(root)
        frame.grid()
        printed = []
        real = (label_printer.print_image, label_printer.dpi_of)
        label_printer.print_image = lambda name, img, size, **kw: printed.append((name, img))
        label_printer.dpi_of = lambda name: 203
        tab = LiveSalesTab(frame)
        tab.printer_var.set("Zretti")
        tab.show = live_sales.Show.new(work, started=T0)
        tab.watching.set()
        tab._handle(("answer", {"ok": True, "lines": [line(1, "dave"), line(2, "dave")]}))
        check(len(tab.tv.get_children()) == 2, "sales not listed")
        check(tab.big_slot.cget("text") == "→ A1" and "REPEAT" in tab.big_tag.cget("text"),
              f"big display: {tab.big_slot.cget('text')} {tab.big_tag.cget('text')}")
        # The printer thread prints both, one at a time, off the page's thread.
        import time
        end = time.time() + 10
        while len(printed) < 2 and time.time() < end:
            time.sleep(0.05)
        check([p[0] for p in printed] == ["Zretti", "Zretti"]
              and printed[0][1].size == (408, 200), f"labels not printed: {printed}")
        while not tab.events.empty():
            tab._handle(tab.events.get())
        check(tab.show.sale(1)["printed"] and tab.show.sale(2)["printed"],
              "a printed label was not recorded")
        tab.show.sale(2)["printed"] = False
        tab._handle(("print_failed", 2, "jammed"))
        check("not printed" in tab.tv.item("2", "values")[-1], "a failed print was not shown")
        tab._handle(("answer", {"ok": True, "lines": [line(2, "dave")]}))
        check(tab.alerts and tab.alert.winfo_manager(), "a gone sale raised no alert")
        tab.typed_buyer.set("amy")
        tab.type_sale()
        check(tab.show.sales[-1]["slot"] == "A2", "typed sale slot")
        tab.find_var.set("am")
        tab._find()
        check("A2" in tab.find_out.cget("text"), "find buyer")
        tab._handle(("error", "Not signed in."))
        tab._tick()
        check("Not signed in" in tab.status.cget("text"), "a refusal was not shown")
        tab.watching.clear()
        tab.show.end()
        tab.show = None

        # A rehearsal: sales come one at a time, the rest wait their turn.
        from tkinter import messagebox
        asked = messagebox.askyesnocancel
        messagebox.askyesnocancel = lambda *a, **k: False      # on screen only
        try:
            tab.rehearse()
        finally:
            messagebox.askyesnocancel = asked
        check(tab.show is not None and tab.show.rehearsal, "rehearsal did not start")
        tab.watching.clear()                                   # no network in the test
        # A rehearsal replays the last REHEARSAL_DAYS of real time, so these
        # orders are dated from now, not from T0 (which falls out of the window).
        def ago(minutes):
            return live_sales.iso(dt.datetime.now(dt.timezone.utc)
                                  - dt.timedelta(minutes=minutes))
        tab._handle(("answer", {"ok": True, "lines": [
            line(30, "x", orderDate=ago(60 * 24)), line(31, "y", orderDate=ago(60)),
            line(32, "x", orderDate=ago(30))]}))
        shown = len(tab.tv.get_children())
        check(shown == 1 and len(tab.drip) == 2, f"rehearsal did not drip: {shown} {tab.drip}")
        check("on screen only" in tab.tv.item(tab.tv.get_children()[0], "values")[-1],
              "a screen-only rehearsal claimed to print")
        tab._drip_next()
        tab._drip_next()
        check(len(tab.tv.get_children()) == 3 and not tab.drip, "rehearsal did not finish")
        check("REPEAT" in tab.big_tag.cget("text"), "x's second order was not a repeat")
        asked2 = messagebox.askyesno
        messagebox.askyesno = lambda *a, **k: True
        try:
            tab.end()
        finally:
            messagebox.askyesno = asked2
        check(tab.show is None and str(tab.rehearse_btn.cget("state")) == "normal",
              "ending a rehearsal")
        root.update_idletasks()
    finally:
        label_printer.print_image, label_printer.dpi_of = real
        root.destroy()


def main():
    work = tempfile.mkdtemp(prefix="cc-live-sales-")
    try:
        slot_checks()
        show_checks(work)
        rehearsal_checks(os.path.join(work, "reh"))
        label_checks()
        window_checks(os.path.join(work, "win"))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("live sales: ok")


if __name__ == "__main__":
    main()
