"""
Printing a label straight to a Windows printer, with no dialog.

Stream labels go through a PDF and the PDF reader's print box, which is fine
for a run of 200 before a show and no good mid-show, a sale every half
minute. Here the label is drawn as a picture (live_sales.render_label) and
handed to the printer's own Windows driver through GDI — the same route any
Windows program's Print takes, minus the box. It talks to Windows through
`ctypes`, so nothing is installed: it runs from the .exe and from the .bat
launcher alike.

**Paper size.** By default the driver is asked for a page the size of the
label (51 x 25 mm), so a printer whose default paper is a 4x6 shipping
label does not feed six inches per sale. Some drivers ignore that and use
their own stock setting; **Use the printer's paper setting** skips asking.
**Rotate** turns the label a quarter turn, for a roll fed the other way.
Both are found with **Test print** on the Live sales page.

The picture is placed at the page's physical corner (the driver's printable
area starts a little in from it), at the printer's own dots per inch, so a
millimetre on the label is a millimetre on paper.
"""

import struct
import sys

IS_WINDOWS = sys.platform.startswith("win")


class PrintError(RuntimeError):
    pass


# DEVMODEW field offsets (wingdi.h): after the 32-WCHAR device name.
_DM_FIELDS = 72
_DM_ORIENTATION = 76
_DM_PAPERSIZE = 78
_DM_PAPERLENGTH = 80
_DM_PAPERWIDTH = 82
DM_ORIENTATION, DM_PAPERSIZE, DM_PAPERLENGTH, DM_PAPERWIDTH = 0x1, 0x2, 0x4, 0x8
DMORIENT_PORTRAIT = 1
DM_OUT_BUFFER, DM_IN_BUFFER = 2, 8


def paper_tenths(size_mm, rotate=False):
    """(width, length) in tenths of a mm, as DEVMODE wants them."""
    w, h = size_mm
    if rotate:
        w, h = h, w
    return int(round(w * 10)), int(round(h * 10))


def set_paper(devmode, size_mm, rotate=False):
    """Ask for a page of `size_mm` in a DEVMODEW buffer (a writable bytes-like)."""
    w, h = paper_tenths(size_mm, rotate)
    fields = struct.unpack_from("<I", devmode, _DM_FIELDS)[0]
    fields |= DM_ORIENTATION | DM_PAPERSIZE | DM_PAPERLENGTH | DM_PAPERWIDTH
    struct.pack_into("<I", devmode, _DM_FIELDS, fields)
    struct.pack_into("<h", devmode, _DM_ORIENTATION, DMORIENT_PORTRAIT)
    struct.pack_into("<h", devmode, _DM_PAPERSIZE, 0)      # 0: length and width rule
    struct.pack_into("<h", devmode, _DM_PAPERLENGTH, h)
    struct.pack_into("<h", devmode, _DM_PAPERWIDTH, w)


def dib_bytes(img):
    """
    A PIL image as a bottom-up 24-bit DIB's pixel bytes (BGR, rows padded to
    four bytes) -> (bytes, width, height).
    """
    import numpy as np
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    h, w = rgb.shape[:2]
    stride = (w * 3 + 3) & ~3
    out = np.zeros((h, stride), dtype=np.uint8)
    out[:, :w * 3] = rgb[::-1, :, ::-1].reshape(h, w * 3)
    return out.tobytes(), w, h


# ---------------------------------------------------------------- Windows

def _api():
    import ctypes
    from ctypes import wintypes as wt
    winspool = ctypes.WinDLL("winspool.drv")
    gdi32 = ctypes.WinDLL("gdi32")

    winspool.OpenPrinterW.argtypes = [wt.LPWSTR, ctypes.POINTER(wt.HANDLE), ctypes.c_void_p]
    winspool.OpenPrinterW.restype = wt.BOOL
    winspool.ClosePrinter.argtypes = [wt.HANDLE]
    winspool.ClosePrinter.restype = wt.BOOL
    winspool.DocumentPropertiesW.argtypes = [wt.HWND, wt.HANDLE, wt.LPWSTR, ctypes.c_void_p,
                                             ctypes.c_void_p, wt.DWORD]
    winspool.DocumentPropertiesW.restype = ctypes.c_long
    winspool.GetDefaultPrinterW.argtypes = [wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    winspool.GetDefaultPrinterW.restype = wt.BOOL
    winspool.EnumPrintersW.argtypes = [wt.DWORD, wt.LPWSTR, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                                       ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD)]
    winspool.EnumPrintersW.restype = wt.BOOL

    gdi32.CreateDCW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p]
    gdi32.CreateDCW.restype = wt.HDC
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.GetDeviceCaps.argtypes = [wt.HDC, ctypes.c_int]
    gdi32.GetDeviceCaps.restype = ctypes.c_int
    gdi32.StartDocW.argtypes = [wt.HDC, ctypes.c_void_p]
    gdi32.StartDocW.restype = ctypes.c_int
    gdi32.StartPage.argtypes = [wt.HDC]
    gdi32.EndPage.argtypes = [wt.HDC]
    gdi32.EndDoc.argtypes = [wt.HDC]
    gdi32.AbortDoc.argtypes = [wt.HDC]
    gdi32.StretchDIBits.argtypes = [wt.HDC] + [ctypes.c_int] * 8 + [
        ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.DWORD]
    gdi32.StretchDIBits.restype = ctypes.c_int
    return ctypes, wt, winspool, gdi32


def printers():
    """Every printer this computer can print to, by name (empty off Windows)."""
    if not IS_WINDOWS:
        return []
    ctypes, wt, winspool, _ = _api()

    class PRINTER_INFO_4(ctypes.Structure):
        _fields_ = [("pPrinterName", wt.LPWSTR), ("pServerName", wt.LPWSTR),
                    ("Attributes", wt.DWORD)]
    flags = 0x2 | 0x4                       # PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
    needed, count = wt.DWORD(0), wt.DWORD(0)
    winspool.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(needed), ctypes.byref(count))
    if not needed.value:
        return []
    buf = ctypes.create_string_buffer(needed.value)
    if not winspool.EnumPrintersW(flags, None, 4, buf, needed, ctypes.byref(needed),
                                  ctypes.byref(count)):
        return []
    arr = ctypes.cast(buf, ctypes.POINTER(PRINTER_INFO_4))
    return sorted({arr[i].pPrinterName for i in range(count.value) if arr[i].pPrinterName},
                  key=str.lower)


def default_printer():
    if not IS_WINDOWS:
        return ""
    ctypes, wt, winspool, _ = _api()
    size = wt.DWORD(0)
    winspool.GetDefaultPrinterW(None, ctypes.byref(size))
    if not size.value:
        return ""
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if winspool.GetDefaultPrinterW(buf, ctypes.byref(size)) else ""


def guess_label_printer(names):
    """The printer most likely to be the label printer, by its name."""
    for word in ("zretti", "vretti", "label", "thermal", "4x6", "zebra", "rollo", "munbyn"):
        for n in names:
            if word in n.lower():
                return n
    return ""


def _devmode(api, name, size_mm, rotate):
    ctypes, wt, winspool, _ = api
    h = wt.HANDLE()
    if not winspool.OpenPrinterW(name, ctypes.byref(h), None):
        raise PrintError(f"Windows could not open the printer “{name}”. Is it still installed?")
    try:
        n = winspool.DocumentPropertiesW(None, h, name, None, None, 0)
        if n <= 0:
            return None
        dm = ctypes.create_string_buffer(n)
        if winspool.DocumentPropertiesW(None, h, name, dm, None, DM_OUT_BUFFER) < 0:
            return None
        set_paper(dm, size_mm, rotate)
        # Let the driver merge the request into its own settings.
        winspool.DocumentPropertiesW(None, h, name, dm, dm, DM_IN_BUFFER | DM_OUT_BUFFER)
        return dm
    finally:
        winspool.ClosePrinter(h)


def dpi_of(name):
    """The printer's dots per inch (203 if it cannot be asked)."""
    if not IS_WINDOWS or not name:
        return 203
    api = _api()
    _, _, _, gdi32 = api
    hdc = gdi32.CreateDCW("WINSPOOL", name, None, None)
    if not hdc:
        return 203
    try:
        return gdi32.GetDeviceCaps(hdc, 88) or 203       # LOGPIXELSX
    finally:
        gdi32.DeleteDC(hdc)


def print_image(name, img, size_mm, rotate=False, set_size=True, doc="Live sale label"):
    """
    Print `img` (drawn at the printer's dpi, `size_mm` across) on printer
    `name`, one page. Raises PrintError with a sentence a person can act on.
    """
    if not IS_WINDOWS:
        raise PrintError("Printing straight to a printer needs Windows.")
    if not name:
        raise PrintError("Choose the label printer first.")
    api = _api()
    ctypes, wt, _, gdi32 = api
    dm = _devmode(api, name, size_mm, rotate) if set_size else None
    hdc = gdi32.CreateDCW("WINSPOOL", name, None, dm)
    if not hdc:
        raise PrintError(f"Windows could not start a print job on “{name}”.")
    try:
        if rotate:
            img = img.rotate(90, expand=True)
        dpi_x = gdi32.GetDeviceCaps(hdc, 88) or 203           # LOGPIXELSX
        dpi_y = gdi32.GetDeviceCaps(hdc, 90) or dpi_x         # LOGPIXELSY
        off_x = gdi32.GetDeviceCaps(hdc, 112)                 # PHYSICALOFFSETX
        off_y = gdi32.GetDeviceCaps(hdc, 113)                 # PHYSICALOFFSETY
        w_mm, h_mm = (size_mm[1], size_mm[0]) if rotate else size_mm
        dest_w = int(round(w_mm / 25.4 * dpi_x))
        dest_h = int(round(h_mm / 25.4 * dpi_y))
        bits, iw, ih = dib_bytes(img)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long),
                        ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD),
                        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                        ("biClrImportant", wt.DWORD)]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 1)]

        class DOCINFOW(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_int), ("lpszDocName", wt.LPCWSTR),
                        ("lpszOutput", wt.LPCWSTR), ("lpszDatatype", wt.LPCWSTR),
                        ("fwType", wt.DWORD)]

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = iw
        bmi.bmiHeader.biHeight = ih                       # positive: bottom-up rows
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biSizeImage = len(bits)
        di = DOCINFOW()
        di.cbSize = ctypes.sizeof(DOCINFOW)
        di.lpszDocName = doc
        if gdi32.StartDocW(hdc, ctypes.byref(di)) <= 0:
            raise PrintError(f"“{name}” would not take a print job. Is it switched on "
                             "and not paused?")
        try:
            gdi32.StartPage(hdc)
            buf = ctypes.create_string_buffer(bits, len(bits))
            done = gdi32.StretchDIBits(hdc, -off_x, -off_y, dest_w, dest_h, 0, 0, iw, ih,
                                       buf, ctypes.byref(bmi), 0, 0x00CC0020)  # SRCCOPY
            gdi32.EndPage(hdc)
            if done == 0:
                gdi32.AbortDoc(hdc)
                raise PrintError(f"The driver for “{name}” refused the label picture.")
            gdi32.EndDoc(hdc)
        except PrintError:
            raise
        except Exception as e:                            # noqa: BLE001
            gdi32.AbortDoc(hdc)
            raise PrintError(f"Printing failed: {e}") from None
    finally:
        gdi32.DeleteDC(hdc)
