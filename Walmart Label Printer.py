"""
Walmart Label Printer (Windows)

Watches the Downloads folder. When Seller Center saves a "label with packing slip" PDF there, each order
prints on the 4x6 label printer as two labels: the shipping label, then its packing slip.
Runs in the system tray (the icon near the clock): pause/resume, choose printer, print a PDF, quit.

If anything on a page doesn't look exactly like Walmart's layout, NOTHING from that PDF prints and a
warning says why. Better to print one by hand than to print a wrong or partial label.

Build the .exe with "Build Windows EXE.bat" (needs Python on the PC that builds it, not on the PC that runs it).
"""
import sys, os, re, json, time, math, hashlib, threading, queue, uuid, datetime, shutil, subprocess, traceback
from functools import cmp_to_key

APP = "Walmart Label Printer"
VERSION = "1.0"
IS_WIN = sys.platform == "win32"
LABEL_W, LABEL_H = 288.0, 432.0          # 4 x 6 in, in points

# ---------------------------------------------------------------------------------------------------------
# Where settings and the log live (WLP_HOME: a separate place for tests)

def _dirs():
    home = os.environ.get("WLP_HOME")
    if home:
        return (os.path.join(home, "Library", "Application Support", APP), os.path.join(home, "Library", "Logs", APP + ".log"))
    if IS_WIN:
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local"), APP)
        return base, os.path.join(base, APP + ".log")
    return (os.path.expanduser("~/Library/Application Support/" + APP), os.path.expanduser("~/Library/Logs/" + APP + ".log"))

SUPPORT, LOG_FILE = _dirs()
PRINTER_FILE = os.path.join(SUPPORT, "printer.txt")
PRINTED_FILE = os.path.join(SUPPORT, "printed.json")
HEARTBEAT_FILE = os.path.join(SUPPORT, "watching-since.txt")
PAUSED_FILE = os.path.join(SUPPORT, "paused")
QUIT_FILE = os.path.join(SUPPORT, "quit-request")
NO_STARTUP_FILE = os.path.join(SUPPORT, "dont-start-with-windows")
OUTPUT_DIR = os.path.join(SUPPORT, "Last print")

_log_lock = threading.Lock()

def log(s):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with _log_lock:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2_000_000:
                os.replace(LOG_FILE, LOG_FILE + ".old")
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "  " + s + "\n")
    except OSError:
        pass

def say(s):
    """Prints for the command-line test modes (there is no console in the .exe)."""
    try:
        print(s, flush=True)
    except Exception:
        pass

# ---------------------------------------------------------------------------------------------------------
# What the user sees. The default is headless (tests, dry runs): everything goes to the log.

class HeadlessUI:
    quiet = True
    def notify(self, msg): log("notify: " + msg)
    def alert(self, msg, wait=False): log("alert: " + msg)
    def choose_printer(self, prompt): return None
    def open_file(self, path): pass

ui = HeadlessUI()

def notify(msg): ui.notify(msg)
def alert(msg, wait=False): ui.alert(msg, wait)

# ---------------------------------------------------------------------------------------------------------
# Geometry (PDF style: y goes up). Mx is an affine transform; a.then(b) applies a, then b.

class Mx:
    __slots__ = ("a", "b", "c", "d", "tx", "ty")
    def __init__(self, a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0):
        self.a, self.b, self.c, self.d, self.tx, self.ty = float(a), float(b), float(c), float(d), float(tx), float(ty)
    def then(self, o):
        return Mx(self.a * o.a + self.b * o.c, self.a * o.b + self.b * o.d,
                  self.c * o.a + self.d * o.c, self.c * o.b + self.d * o.d,
                  self.tx * o.a + self.ty * o.c + o.tx, self.tx * o.b + self.ty * o.d + o.ty)
    def apply(self, x, y):
        return (self.a * x + self.c * y + self.tx, self.b * x + self.d * y + self.ty)
    def det(self):
        return self.a * self.d - self.b * self.c

IDENT = Mx()

class R:
    """Rectangle (x0, y0) - (x1, y1), y up. A null rectangle has null=True."""
    __slots__ = ("x0", "y0", "x1", "y1", "null")
    def __init__(self, x0, y0, x1, y1, null=False):
        self.x0, self.x1 = min(x0, x1), max(x0, x1)
        self.y0, self.y1 = min(y0, y1), max(y0, y1)
        self.null = null
    @property
    def w(self): return self.x1 - self.x0
    @property
    def h(self): return self.y1 - self.y0
    def inset(self, dx, dy):
        if self.null: return self
        nx0, nx1, ny0, ny1 = self.x0 + dx, self.x1 - dx, self.y0 + dy, self.y1 - dy
        if nx0 > nx1 or ny0 > ny1: return NULL_R
        return R(nx0, ny0, nx1, ny1)
    def contains(self, o):
        return (not self.null and not o.null and o.x0 >= self.x0 and o.x1 <= self.x1 and o.y0 >= self.y0 and o.y1 <= self.y1)
    def contains_pt(self, p):
        return not self.null and self.x0 <= p[0] < self.x1 and self.y0 <= p[1] < self.y1
    def intersects(self, o):
        return (not self.null and not o.null and self.x0 <= o.x1 and o.x0 <= self.x1 and self.y0 <= o.y1 and o.y0 <= self.y1)
    def intersection(self, o):
        if not self.intersects(o): return NULL_R
        return R(max(self.x0, o.x0), max(self.y0, o.y0), min(self.x1, o.x1), min(self.y1, o.y1))
    def area(self):
        return 0.0 if self.null else self.w * self.h
    def apply(self, m):
        if self.null: return self
        pts = [m.apply(x, y) for x, y in ((self.x0, self.y0), (self.x1, self.y0), (self.x0, self.y1), (self.x1, self.y1))]
        return R(min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    def same(self, o):
        return (not self.null and not o.null and self.x0 == o.x0 and self.y0 == o.y0 and self.x1 == o.x1 and self.y1 == o.y1)
    def integral_text(self):
        x0, y0, x1, y1 = math.floor(self.x0), math.floor(self.y0), math.ceil(self.x1), math.ceil(self.y1)
        return "(%.1f, %.1f, %.1f, %.1f)" % (x0, y0, x1 - x0, y1 - y0)

NULL_R = R(0, 0, 0, 0, null=True)

def near(a, b, tol=8.0): return abs(a - b) <= tol

def is_label_size(w, h):
    """A shipping label: 4 in wide and 5.5 to 7 in tall (4x6, 4x6.75 ...), in either orientation."""
    short, long_ = min(w, h), max(w, h)
    return near(short, LABEL_W) and 396 - 8 <= long_ <= 504 + 8

def _round_half_away(x):
    return math.copysign(math.floor(abs(x) + 0.5), x)

def quarter_turn(t):
    """How far a transform turns its content, in degrees: 0, 90, -90 or 180."""
    turns = _round_half_away(math.atan2(t.b, t.a) / (math.pi / 2))
    if turns <= -2: turns += 4
    return int(turns) * 90

def uniform_scale(t):
    sx, sy = math.hypot(t.a, t.b), math.hypot(t.c, t.d)
    if sx <= 0 or sy <= 0 or abs(sx - sy) / max(sx, sy) >= 0.03: return None
    return sx

# ---------------------------------------------------------------------------------------------------------
# Finding what Walmart placed on a page: every form and picture (at any depth), the text runs, and thin bars.

class PlanError(Exception):
    @property
    def message(self): return self.args[0]

class Placed:
    __slots__ = ("rect", "is_image", "t", "form_box", "pixels")
    def __init__(self, rect, is_image, t, form_box=None, pixels=None):
        self.rect, self.is_image, self.t, self.form_box, self.pixels = rect, is_image, t, form_box, pixels
    def to_display(self, m):
        return Placed(self.rect.apply(m), self.is_image, self.t.then(m), self.form_box, self.pixels)

class TextRun:
    __slots__ = ("at", "t")
    def __init__(self, at, t): self.at, self.t = at, t

def _num(o):
    try:
        return float(o)
    except Exception:
        return None

def _nums(operands, n):
    if len(operands) < n: return None
    v = [_num(x) for x in list(operands)[-n:]]
    return None if any(x is None for x in v) else v

def _rect_of(arr):
    try:
        v = [float(x) for x in arr]
    except Exception:
        return None
    return R(v[0], v[1], v[2], v[3]) if len(v) >= 4 else None

def _matrix_of(arr):
    try:
        v = [float(x) for x in arr]
    except Exception:
        return None
    return Mx(*v[:6]) if len(v) >= 6 else None

def _inherited(obj, key):
    for _ in range(64):   # Resources, boxes and Rotate can be inherited from the page tree
        if obj is None: return None
        try:
            if key in obj: return obj[key]
            obj = obj.get("/Parent")
        except Exception:
            return None
    return None

def _xobjects(resources):
    try:
        return resources.get("/XObject") if resources is not None else None
    except Exception:
        return None

class _Scan:
    def __init__(self):
        self.draws = 0                         # forms + pictures drawn; a crafted file could draw millions
        self.placed, self.runs, self.bars = [], [], []
        self.tm = self.tlm = IDENT
        self.leading, self.font_size, self.hscale = 0.0, 1.0, 1.0

    def add_run(self, ctm):
        # A negative font size or horizontal scale flips the text.
        flip_x = (-1 if self.font_size < 0 else 1) * (-1 if self.hscale < 0 else 1)
        m = Mx(flip_x, 0, 0, -1 if self.font_size < 0 else 1, 0, 0).then(self.tm).then(ctm)
        self.runs.append(TextRun((m.tx, m.ty), m))

    def next_line(self, tx, ty):
        self.tlm = Mx(1, 0, 0, 1, tx, ty).then(self.tlm)
        self.tm = self.tlm

    def run(self, source, xobjects, ctm, depth):
        import pikepdf
        try:
            instructions = pikepdf.parse_content_stream(source)
        except Exception:
            if depth == 0: raise PlanError("A page couldn't be read, so nothing was printed.")
            return
        stack = []
        for inst in instructions:
            operands, op = inst.operands, str(inst.operator)
            if op == "q":
                stack.append(ctm)
            elif op == "Q":
                if stack: ctm = stack.pop()
            elif op == "cm":
                v = _nums(operands, 6)
                if v: ctm = Mx(*v).then(ctm)
            elif op == "Do":
                self.draws += 1
                if self.draws > 5000 or not operands or xobjects is None: continue
                try:
                    xo = xobjects.get(operands[-1])
                    sub = str(xo.get("/Subtype")) if xo is not None else ""
                except Exception:
                    continue
                if sub == "/Form":
                    bbox = _rect_of(xo.get("/BBox"))
                    if bbox is None: continue
                    m = _matrix_of(xo.get("/Matrix")) or IDENT
                    t = m.then(ctm)
                    self.placed.append(Placed(bbox.apply(t), False, t, (bbox.w, bbox.h), None))
                    if depth >= 6: continue   # look inside forms up to 6 levels deep
                    res = xo.get("/Resources")
                    inner = _xobjects(res) if res is not None else xobjects   # no own resources: uses its parent's
                    saved = (self.tm, self.tlm, self.leading, self.font_size, self.hscale)
                    self.run(xo, inner, t, depth + 1)
                    self.tm, self.tlm, self.leading, self.font_size, self.hscale = saved
                elif sub == "/Image":
                    try:
                        w, h = int(xo.get("/Width", 0)), int(xo.get("/Height", 0))
                    except Exception:
                        w = h = 0
                    self.placed.append(Placed(R(0, 0, 1, 1).apply(ctm), True, ctm, None, (w, h)))
            elif op == "INLINE IMAGE":   # pictures written straight into the page's drawing instructions
                self.draws += 1
                w = h = 0
                try:
                    img = operands[0]
                    w, h = int(img.width), int(img.height)
                except Exception:
                    pass
                self.placed.append(Placed(R(0, 0, 1, 1).apply(ctm), True, ctm, None, (w, h)))
            elif op == "BT":
                self.tm = self.tlm = IDENT
            elif op == "Tm":
                v = _nums(operands, 6)
                if v: self.tlm = Mx(*v); self.tm = self.tlm
            elif op == "Td":
                v = _nums(operands, 2)
                if v: self.next_line(v[0], v[1])
            elif op == "TD":
                v = _nums(operands, 2)
                if v: self.leading = -v[1]; self.next_line(v[0], v[1])
            elif op == "TL":
                v = _nums(operands, 1)
                if v: self.leading = v[0]
            elif op == "T*":
                self.next_line(0, -self.leading)
            elif op == "Tf":
                v = _nums(operands, 1)
                if v: self.font_size = v[0]
            elif op == "Tz":
                v = _nums(operands, 1)
                if v: self.hscale = v[0]
            elif op == "re":
                v = _nums(operands, 4)
                if v:
                    r = R(v[0], v[1], v[0] + v[2], v[1] + v[3]).apply(ctm)
                    thin, long_ = min(r.w, r.h), max(r.w, r.h)
                    # Remember thin, tall-ish bars only (what a barcode is made of).
                    if 0.2 < thin < 4 and long_ > 12 and len(self.bars) < 20000: self.bars.append(r)
            elif op in ("Tj", "TJ"):
                self.add_run(ctm)
            elif op in ("'", '"'):
                self.next_line(0, -self.leading); self.add_run(ctm)

def scan_placed(page_obj):
    s = _Scan()
    s.run(page_obj, _xobjects(_inherited(page_obj, "/Resources")), IDENT, 0)
    if s.draws > 5000:
        raise PlanError("The PDF is too complicated to check safely, so nothing was printed.")
    return s.placed, s.runs, s.bars

# ---------------------------------------------------------------------------------------------------------
# Page geometry, as displayed (after the page's own rotation and crop box), y up.

class PageView:
    def __init__(self, index, w, h, to_display):
        self.index, self.w, self.h, self.to_display = index, w, h, to_display

def view_of(index, page_obj):
    media = _rect_of(_inherited(page_obj, "/MediaBox")) or R(0, 0, 612, 792)
    crop = _rect_of(_inherited(page_obj, "/CropBox"))
    box = crop.intersection(media) if crop is not None else media
    if box.null or box.w <= 0 or box.h <= 0: box = media
    try:
        rot = int(_inherited(page_obj, "/Rotate") or 0) % 360
    except Exception:
        rot = 0
    if rot % 90: rot = 0
    x0, y0, w, h = box.x0, box.y0, box.w, box.h
    if rot == 0:
        return PageView(index, w, h, Mx(1, 0, 0, 1, -x0, -y0))
    if rot == 90:
        return PageView(index, h, w, Mx(0, -1, 1, 0, -y0, w + x0))
    if rot == 180:
        return PageView(index, w, h, Mx(-1, 0, 0, -1, w + x0, h + y0))
    return PageView(index, h, w, Mx(0, 1, -1, 0, h + y0, -x0))

def _page_image(fz_page, zoom, clip=None):
    """The page as displayed, rendered in gray at `zoom` (1 = 72 dpi). clip is in display points, y down."""
    import pymupdf
    from PIL import Image
    kw = {}
    if clip is not None:
        kw["clip"] = pymupdf.Rect(*clip)
    pix = fz_page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False, annots=False, **kw)
    return Image.frombytes("L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride)

def ink_box(fz_page, pv, blanked):
    """Bounding box of everything printed on the page outside `blanked`, in display space (216 dpi check)."""
    from PIL import ImageDraw
    k = 3.0
    img = _page_image(fz_page, k)
    draw = ImageDraw.Draw(img)
    for r in blanked:
        rr = r.inset(-1.5, -1.5)
        draw.rectangle([math.floor(rr.x0 * k), math.floor((pv.h - rr.y1) * k),
                        math.ceil(rr.x1 * k) - 1, math.ceil((pv.h - rr.y0) * k) - 1], fill=255)
    bb = img.point(lambda v: 255 if v < 230 else 0).getbbox()
    if not bb: return None
    min_x, min_row, max_x1, max_row1 = bb
    return R(min_x / k, pv.h - max_row1 / k, max_x1 / k, pv.h - min_row / k)

# ---------------------------------------------------------------------------------------------------------
# Planning the output labels

LABEL, SLIP = "shipping label", "packing slip"

class Piece:
    """`turn` is how much the content is turned on the displayed page; the output turns it back upright."""
    __slots__ = ("pv", "rect", "kind", "turn")
    def __init__(self, pv, rect, kind, turn): self.pv, self.rect, self.kind, self.turn = pv, rect, kind, turn

def is_walmart_slip_text(text):
    t = text.lower()
    return all(w in t for w in ("order #", "order date", "ship to", "bill to", "item number", "walmart"))

CARRIER_WORDS = re.compile(r"(?i)\b(tracking|usps|fedex|ups|dhl|ontrac|lasership|priority mail|ground advantage|first[- ]class)\b")

def has_carrier_text(text):
    return CARRIER_WORDS.search(text) is not None

def label_candidates(placed, full):
    """Walmart's shipping label: a 4x6 form holding the label picture (at any size), a label picture with
    Walmart's 2:3 shape, or anything 4" wide and 5.5-7" tall holding a picture."""
    images = [p for p in placed if p.is_image]
    def holds_picture(p):
        return any(p.rect.inset(-1, -1).contains(i.rect) and i.rect.area() > 0.5 * p.rect.area() for i in images)
    found = []
    for p in placed:
        if not full.inset(-4, -4).contains(p.rect): continue
        ok = False
        if not p.is_image and p.form_box and is_label_size(*p.form_box):
            sc = uniform_scale(p.t)
            if sc is not None and 0.4 <= sc <= 1.1 and holds_picture(p): ok = True
        if not ok and p.is_image and p.pixels and p.pixels[0] > 0 and p.pixels[1] > 0:
            px_shape = min(p.pixels) / max(p.pixels)
            shape = min(p.rect.w, p.rect.h) / max(p.rect.w, p.rect.h) if max(p.rect.w, p.rect.h) > 0 else 0
            if abs(px_shape - 2.0 / 3.0) < 0.01 and abs(shape - px_shape) < 0.03 and 115 <= min(p.rect.w, p.rect.h) <= 300:
                ok = True
        if not ok and is_label_size(p.rect.w, p.rect.h) and (p.is_image or holds_picture(p)): ok = True
        if ok: found.append(p)
    # Keep each label once: the biggest one wins over a picture inside it.
    unique = []
    for c in sorted(found, key=lambda p: -p.rect.area()):
        if not any(u.rect.inset(-6, -6).contains(c.rect) for u in unique): unique.append(c)
    # Top to bottom (labels within 20pt of each other count as one row), then left to right.
    def order(a, b):
        if abs(a.rect.y1 - b.rect.y1) > 20: return -1 if a.rect.y1 > b.rect.y1 else 1
        return -1 if a.rect.x0 < b.rect.x0 else (1 if a.rect.x0 > b.rect.x0 else 0)
    return sorted(unique, key=cmp_to_key(order))

def text_turn(runs, box):
    """Which way the text inside `box` runs, as the turn that makes it upright (None if there isn't enough text)."""
    inside = [r for r in runs if box.inset(-4, -4).contains_pt(r.at)]
    if len(inside) < 3: return None
    votes = {}
    for r in inside:
        q = quarter_turn(r.t)
        votes[q] = votes.get(q, 0) + 1
    best, count = max(votes.items(), key=lambda kv: kv[1])
    if count < 0.8 * len(inside): return None
    return 180 if best == -180 else best

class Doc:
    """A PDF opened twice: pikepdf to read how it's built, PyMuPDF for text and drawing."""
    def __init__(self, path):
        import pikepdf, pymupdf
        self.path = path
        self.pk = pikepdf.open(path)
        try:
            self.fz = pymupdf.open(path)
        except Exception:
            self.pk.close(); raise
        self.count = len(self.pk.pages)
        if self.count != len(self.fz) or self.count == 0:
            self.close()
            raise ValueError("pages couldn't be counted")
        self._texts = None
    def texts(self):
        if self._texts is None:
            out = []
            for i in range(self.count):
                try:
                    out.append(self.fz[i].get_text())
                except Exception:
                    out.append("")
            self._texts = out
        return self._texts
    def close(self):
        for d in (getattr(self, "fz", None), getattr(self, "pk", None)):
            try:
                if d is not None: d.close()
            except Exception:
                pass

def _det(t): return t.det()

def plan(doc):
    pieces, page_kinds = [], []
    texts = doc.texts()
    if doc.count == 0: raise PlanError("The PDF has no pages.")
    for n in range(1, doc.count + 1):
        try:
            page_obj = doc.pk.pages[n - 1].obj
        except Exception:
            raise PlanError("Page %d couldn't be read, so nothing was printed." % n)
        pv = view_of(n - 1, page_obj)
        full = R(0, 0, pv.w, pv.h)
        slip_text = n - 1 < len(texts) and is_walmart_slip_text(texts[n - 1])
        placed0, runs0, bars0 = scan_placed(page_obj)
        runs = [TextRun(pv.to_display.apply(*r.at), r.t.then(pv.to_display)) for r in runs0]
        placed = [p.to_display(pv.to_display) for p in placed0]
        labels = label_candidates(placed, full)
        bars = [b.apply(pv.to_display) for b in bars0]
        if n - 1 < len(texts) and has_carrier_text(texts[n - 1]):
            raise PlanError("Page %d has shipping-label text that isn't part of Walmart's label picture, so nothing was printed." % n)

        # Which way is up for a label: the label picture's own turn (a form around it may be turned differently).
        def label_turn(l):
            pics = [p for p in placed if p.is_image and l.rect.inset(-2, -2).contains(p.rect)]
            if pics:
                pic = max(pics, key=lambda p: p.rect.area())
                if pic.rect.area() > 0.5 * l.rect.area(): return quarter_turn(pic.t)
            return quarter_turn(l.t)

        # Once turned upright, a label must be portrait, 4 wide by 5.5-7 tall in shape.
        for l in labels:
            sideways = label_turn(l) in (90, -90)
            w, h = (l.rect.h, l.rect.w) if sideways else (l.rect.w, l.rect.h)
            if not (w < h and 288.0 / 512.0 < w / h < 296.0 / 388.0):
                raise PlanError("Page %d has a shipping label in a shape or direction that doesn't match Walmart's 4x6 label, so nothing was printed." % n)
        # A barcode outside the labels means a label we didn't recognize: stop rather than print it as a "slip".
        loose = [b for b in bars if not any(l.rect.inset(-2, -2).contains(b) for l in labels)]
        if len(loose) >= 20:
            raise PlanError("Page %d has a barcode outside the shipping label, so nothing was printed." % n)
        # Text under a label means the label covers part of the packing slip.
        if any(l.rect.inset(2, 2).contains_pt(r.at) for l in labels for r in runs):
            raise PlanError("Page %d has a packing slip that overlaps the label, so it can't be cut cleanly. Nothing was printed." % n)
        # A mirrored label would print with an unreadable barcode.
        if any(l.t.det() < 0 for l in labels):
            raise PlanError("Page %d has a mirrored shipping label, so nothing was printed." % n)
        # Any picture, or label-sized block, that isn't one of the recognized labels means a layout we don't know.
        def inside_label(p): return any(l.rect.inset(-6, -6).contains(p.rect) for l in labels)
        if any(not inside_label(p) and ((p.is_image and p.rect.w > 12 and p.rect.h > 12) or
                                         (not p.is_image and p.form_box and is_label_size(*p.form_box))) for p in placed):
            raise PlanError("Page %d has a label or picture that isn't Walmart's 4x6 layout, so nothing was printed." % n)

        # Everything else printed on the page must be the order's Walmart packing slip.
        rest = ink_box(doc.fz[n - 1], pv, [l.rect for l in labels])
        if rest is not None:
            if not slip_text:
                raise PlanError("Page %d has something that isn't a Walmart label or packing slip, so nothing was printed." % n)
            if any(l.rect.inset(1, 1).intersects(rest) for l in labels):
                raise PlanError("Page %d has a packing slip that overlaps the label, so it can't be cut cleanly. Nothing was printed." % n)
            if len(labels) > 1:
                raise PlanError("Page %d has %d labels and a packing slip, so it can't tell which slip goes with which label. Nothing was printed." % (n, len(labels)))
            # Which way is up for the slip: the direction its text runs; else the smallest block around it; else the page.
            slip_turn = quarter_turn(pv.to_display)
            around = [p for p in placed if not p.is_image and p.rect.inset(-8, -8).contains(rest)
                      and not any(l.rect.same(p.rect) for l in labels)]
            if around:
                tightest = min(around, key=lambda p: p.rect.area())
                slip_turn = quarter_turn(tightest.t)
                if any(not l.rect.contains(tightest.rect) and l.rect.intersection(tightest.rect).area() > 0.02 * tightest.rect.area() for l in labels):
                    raise PlanError("Page %d has a packing slip that overlaps the label, so it can't be cut cleanly. Nothing was printed." % n)
            slip_runs = [r for r in runs if rest.inset(-4, -4).contains_pt(r.at)]
            mirrored = [r for r in slip_runs if r.t.det() < 0]
            if slip_runs and len(mirrored) * 2 > len(slip_runs):
                raise PlanError("Page %d has a mirrored packing slip, so nothing was printed." % n)
            t = text_turn(runs, rest)
            if t is not None: slip_turn = t
            # A little white margin around the slip, but never reaching into a label.
            cut = rest.inset(-6, -6).intersection(full)
            if any(l.rect.intersects(cut) for l in labels): cut = rest.inset(-0.5, -0.5).intersection(full)
            for l in labels: pieces.append(Piece(pv, l.rect, LABEL, label_turn(l)))
            pieces.append(Piece(pv, cut, SLIP, slip_turn))
            page_kinds.append((len(labels), True))
        else:
            if slip_text:
                raise PlanError("Page %d has a packing slip that overlaps the label, so it can't be cut cleanly. Nothing was printed." % n)
            if is_label_size(pv.w, pv.h) and not labels:
                raise PlanError("Page %d is 4x6 but isn't a Walmart shipping label, so nothing was printed." % n)
            for l in labels: pieces.append(Piece(pv, l.rect, LABEL, label_turn(l)))
            if labels: page_kinds.append((len(labels), False))
    # Labels and slips must stay in step: in a PDF that pairs labels with slips, every slip needs its label.
    if any(k == (1, True) for k in page_kinds) and any(k[1] and k[0] == 0 for k in page_kinds):
        raise PlanError("Some pages have a packing slip without its shipping label, so labels and slips would get out of order. Nothing was printed.")
    if not pieces: raise PlanError("Nothing to print was found in the PDF.")
    return pieces

def summary(pieces):
    labels = sum(1 for p in pieces if p.kind == LABEL)
    slips = sum(1 for p in pieces if p.kind == SLIP)
    parts = []
    if labels: parts.append("%d shipping label%s" % (labels, "" if labels == 1 else "s"))
    if slips: parts.append("%d packing slip%s" % (slips, "" if slips == 1 else "s"))
    return " + ".join(parts)

# ---------------------------------------------------------------------------------------------------------
# Drawing the 4x6 output (one picture per label, at the printer's own resolution)

def piece_scale(p):
    r = p.rect
    sideways = p.turn in (90, -90)
    w, h = (r.h, r.w) if sideways else (r.w, r.h)
    s = min(LABEL_W / w, LABEL_H / h)
    if p.kind == LABEL and near(w, LABEL_W, 2) and near(h, LABEL_H, 2): s = 1.0   # already 4x6: exact, no scaling
    return min(s, 2.6 if p.kind == LABEL else 2.0)

def render_images(doc, pieces, dpi_x, dpi_y=None):
    """Each piece as a 4x6 gray picture at the given resolution, upright and centred."""
    from PIL import Image
    dpi_y = dpi_y or dpi_x
    W, H = int(round(4 * dpi_x)), int(round(6 * dpi_y))
    out = []
    for p in pieces:
        s = piece_scale(p)
        r = p.rect
        zx, zy = s * dpi_x / 72.0, s * dpi_y / 72.0
        clip = (r.x0, p.pv.h - r.y1, r.x1, p.pv.h - r.y0)   # display points, y down
        if p.turn in (90, -90): zx, zy = zy, zx            # the picture is turned a quarter after drawing
        img = _page_image_xy(doc.fz[p.pv.index], zx, zy, clip)
        if p.turn == 90: img = img.transpose(Image.Transpose.ROTATE_270)
        elif p.turn == -90: img = img.transpose(Image.Transpose.ROTATE_90)
        elif p.turn == 180: img = img.transpose(Image.Transpose.ROTATE_180)
        page = Image.new("L", (W, H), 255)
        page.paste(img, (int(round((W - img.width) / 2)), int(round((H - img.height) / 2))))
        out.append(page)
    return out

def _page_image_xy(fz_page, zx, zy, clip):
    import pymupdf
    from PIL import Image
    pix = fz_page.get_pixmap(matrix=pymupdf.Matrix(zx, zy), colorspace=pymupdf.csGRAY, alpha=False, annots=False,
                             clip=pymupdf.Rect(*clip))
    return Image.frombytes("L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride)

def save_pdf(images, dpi, path):
    first, rest = images[0], images[1:]
    first.save(path, "PDF", resolution=float(dpi), save_all=True, append_images=rest, title="Walmart labels 4x6")

def timestamp():
    now = datetime.datetime.now()
    return now.strftime("%Y-%m-%d %H.%M.%S.") + "%03d" % (now.microsecond // 1000) + "-" + uuid.uuid4().hex[:4].upper()

def output_path(prefix="Walmart labels 4x6"):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    # Keep only the last 30.
    try:
        files = sorted((os.path.join(OUTPUT_DIR, f) for f in os.listdir(OUTPUT_DIR)), key=os.path.getmtime, reverse=True)
        for f in files[29:]:
            try: os.remove(f)
            except OSError: pass
    except OSError:
        pass
    return os.path.join(OUTPUT_DIR, "%s %s.pdf" % (prefix, timestamp()))

# ---------------------------------------------------------------------------------------------------------
# Printer (Windows)

def saved_printer():
    try:
        with open(PRINTER_FILE, encoding="utf-8") as f:
            name = f.read().strip()
        return name or None
    except OSError:
        return None

def save_printer(name):
    os.makedirs(SUPPORT, exist_ok=True)
    with open(PRINTER_FILE, "w", encoding="utf-8") as f:
        f.write(name)

def printers():
    if not IS_WIN: return []
    import win32print
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    try:
        return [p[2] for p in win32print.EnumPrinters(flags, None, 1)]
    except Exception as e:
        log("can't list printers: %s" % e)
        return []

def _size_tuple(s):
    if isinstance(s, dict): return (int(s.get("x", 0)), int(s.get("y", 0)))
    try:
        return (int(s[0]), int(s[1]))
    except Exception:
        return (0, 0)

def pick_four_by_six(sizes):
    """Index of the 4x6 paper in a list of (width, height) in tenths of a mm, or None."""
    best, err = None, None
    for i, s in enumerate(sizes):
        short, long_ = sorted(_size_tuple(s))
        if abs(short - 1016) <= 20 and abs(long_ - 1524) <= 30:   # 4x6 in, or 100x150 mm
            e = abs(short - 1016) + abs(long_ - 1524)
            if err is None or e < err: best, err = i, e
    return best

def is_label_sized(width_tenth_mm, height_tenth_mm):
    short, long_ = sorted((width_tenth_mm, height_tenth_mm))
    return 0 < short <= 1080 and long_ >= 508

def _paper_lists(name, port):
    import win32print, win32con
    try:
        ids = list(win32print.DeviceCapabilities(name, port, win32con.DC_PAPERS) or [])
        sizes = list(win32print.DeviceCapabilities(name, port, win32con.DC_PAPERSIZE) or [])
        return ids, sizes
    except Exception:
        return [], []

def printer_default_is_label_sized(name):
    import win32print
    try:
        h = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(h, 2)
        finally:
            win32print.ClosePrinter(h)
        dm = info.get("pDevMode")
        if dm is None: return False
        import win32con
        if dm.Fields & (win32con.DM_PAPERWIDTH | win32con.DM_PAPERLENGTH) and dm.PaperWidth > 0 and dm.PaperLength > 0:
            return is_label_sized(dm.PaperWidth, dm.PaperLength)
        ids, sizes = _paper_lists(name, info.get("pPortName") or "")
        if dm.PaperSize in ids and len(sizes) == len(ids):
            return is_label_sized(*_size_tuple(sizes[ids.index(dm.PaperSize)]))
        return is_label_sized(dm.PaperWidth, dm.PaperLength)
    except Exception:
        return False

LABEL_WORDS = ["label", "4x6", "zebra", "zdesigner", "rollo", "dymo", "munbyn", "thermal", "zd4", "zp4", "gk4", "lp2844",
               "ql-", "jadens", "itari", "phomemo", "idprt", "polono", "beeprt", "nelko", "arkscan", "xprinter", "hprt", "tsc "]

def preselect_printer(names):
    """The saved printer, else one named like a label printer, else one whose default paper is label-sized, else the first."""
    s = saved_printer()
    if s in names: return s
    for n in names:
        if any(w in n.lower() for w in LABEL_WORDS): return n
    for n in names:
        if printer_default_is_label_sized(n): return n
    return names[0]

def ensure_printer(ask_prompt):
    names = printers()
    p = saved_printer()
    if p and p in names: return p
    if not names:
        alert("No printers are set up on this PC. Add your label printer in Settings > Bluetooth & devices > Printers & scanners, then try again.")
        return None
    return ui.choose_printer(ask_prompt)

def print_pieces(doc, pieces, printer_name, title="Walmart labels", output_file=None):
    """Prints on the label printer at its own resolution. Returns (ok, detail, saved_pdf_path)."""
    import win32print, win32ui, win32con, win32gui
    from PIL import Image, ImageWin
    dm = None
    try:
        h = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(h, 2)
            dm = info.get("pDevMode")
            if dm is not None:
                ids, sizes = _paper_lists(printer_name, info.get("pPortName") or "")
                i = pick_four_by_six(sizes) if len(sizes) == len(ids) else None
                if i is not None:
                    dm.PaperSize = ids[i]
                    dm.Fields = (dm.Fields | win32con.DM_PAPERSIZE) & ~(win32con.DM_PAPERLENGTH | win32con.DM_PAPERWIDTH)
                dm.Orientation = win32con.DMORIENT_PORTRAIT; dm.Fields |= win32con.DM_ORIENTATION
                try:
                    win32print.DocumentProperties(0, h, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                except Exception:
                    pass
        finally:
            win32print.ClosePrinter(h)
    except Exception as e:
        return False, "The printer couldn't be opened: %s" % e, None

    dc = None
    started = False
    try:
        dc = win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer_name, dm))
        dpi_x, dpi_y = dc.GetDeviceCaps(win32con.LOGPIXELSX), dc.GetDeviceCaps(win32con.LOGPIXELSY)
        phys_w, phys_h = dc.GetDeviceCaps(win32con.PHYSICALWIDTH), dc.GetDeviceCaps(win32con.PHYSICALHEIGHT)
        off_x, off_y = dc.GetDeviceCaps(win32con.PHYSICALOFFSETX), dc.GetDeviceCaps(win32con.PHYSICALOFFSETY)
        rx, ry = min(dpi_x, 600), min(dpi_y, 600)   # render at the printer's own resolution (capped)
        images = render_images(doc, pieces, rx, ry)
        out = output_path()
        try:
            save_pdf(images, rx, out)
        except Exception as e:
            log("couldn't keep a copy of the labels: %s" % e)
            out = None
        # Place each 4x6 picture on the physical page; if the paper is landscape, turn it.
        landscape = phys_w > phys_h
        if output_file: dc.StartDoc(title, output_file)   # (self-test: print to a file)
        else: dc.StartDoc(title)
        started = True
        for img in images:
            pic = img.transpose(Image.Transpose.ROTATE_90) if landscape else img
            want_w = (6 if landscape else 4) * dpi_x
            want_h = (4 if landscape else 6) * dpi_y
            f = min(phys_w / want_w, phys_h / want_h)
            f = 1.0 if f >= 0.97 else f                     # paper is (about) 4x6: exact size
            dw, dh = int(want_w * f), int(want_h * f)
            x0 = int((phys_w - dw) / 2) - off_x
            y0 = int((phys_h - dh) / 2) - off_y
            dc.StartPage()
            ImageWin.Dib(pic.convert("RGB")).draw(dc.GetHandleOutput(), (x0, y0, x0 + dw, y0 + dh))
            dc.EndPage()
        dc.EndDoc()
        started = False
        pw, ph = (phys_h, phys_w) if landscape else (phys_w, phys_h)
        size_note = "" if abs(pw / dpi_x - 4) < 0.15 and abs(ph / dpi_y - 6) < 0.15 else \
            " (the printer's paper is set to %.2f x %.2f in)" % (pw / dpi_x, ph / dpi_y)
        return True, size_note, out
    except Exception as e:
        if started:
            try: dc.AbortDoc()
            except Exception: pass
        return False, str(e), None
    finally:
        if dc is not None:
            try: dc.DeleteDC()
            except Exception: pass

def print_labels(doc, pieces, dry_run):
    """Prints the pieces on the saved label printer, asking for one if needed. Returns (ok, message)."""
    if dry_run:
        log("dry run: would print %s (%s)" % (os.path.basename(output_path()), summary(pieces)))
        return True, "Would print %s." % summary(pieces)
    printer = ensure_printer("Which printer has the 4x6 labels? (You only need to pick this once.)")
    if not printer:
        out = output_path()
        save_pdf(render_images(doc, pieces, 300), 300, out)
        ui.open_file(out)
        return False, "No label printer was chosen, so the 4x6 labels opened instead. Print them from there."
    ok, detail, out = print_pieces(doc, pieces, printer)
    if ok:
        return True, "Printing %s on %s.%s" % (summary(pieces), printer, detail)
    try:
        out = output_path()
        save_pdf(render_images(doc, pieces, 300), 300, out)
        ui.open_file(out)
        extra = "\n\nThe 4x6 labels opened so you can print them by hand."
    except Exception:
        extra = ""
    return False, "The printer %s didn't accept the labels:\n%s%s" % (printer, detail, extra)

# ---------------------------------------------------------------------------------------------------------
# Automatic mode: watch Downloads for Walmart label PDFs

WALMART_NAME = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}( \(\d+\)|-\d+)?\.pdf$", re.I)

def has_walmart_name(path):
    return WALMART_NAME.match(os.path.basename(path)) is not None

def load_handled():
    try:
        with open(PRINTED_FILE, encoding="utf-8") as f:
            m = json.load(f)
        cutoff = time.time() - 30 * 86400   # remember 30 days
        return {k: v for k, v in m.items() if isinstance(v, dict) and v.get("time", 0) > cutoff}
    except (OSError, ValueError):
        return {}

def save_handled(m):
    try:
        os.makedirs(SUPPORT, exist_ok=True)
        tmp = PRINTED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f)
        os.replace(tmp, PRINTED_FILE)
    except OSError:
        pass

def last_heartbeat():
    try:
        with open(HEARTBEAT_FILE, encoding="utf-8") as f:
            return float(f.read().strip())
    except (OSError, ValueError):
        return None

def beat():
    try:
        os.makedirs(SUPPORT, exist_ok=True)
        tmp = HEARTBEAT_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(repr(time.time()))
        os.replace(tmp, HEARTBEAT_FILE)
    except OSError:
        pass

def is_paused(): return os.path.exists(PAUSED_FILE)

def has_label_picture(doc):
    for i in range(doc.count):
        try:
            page_obj = doc.pk.pages[i].obj
            pv = view_of(i, page_obj)
            placed = [p.to_display(pv.to_display) for p in scan_placed(page_obj)[0]]
            if label_candidates(placed, R(0, 0, pv.w, pv.h)): return True
        except Exception:
            continue
    return False

def looks_walmartish(text):
    t = text.lower()
    return "walmart" in t and ("order #" in t or "packing slip" in t or "ship to" in t)

DONE, NOT_READY = "done", "not ready"
_last_hash_at_path = {}

def handle_new_pdf(path, dry_run, handled):
    name = os.path.basename(path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        log("can't read yet: " + name); return NOT_READY
    # A finished PDF ends with %%EOF; a download still being written usually doesn't.
    if not data or b"%%EOF" not in data[-2048:]:
        log("not a complete PDF yet: " + name); return NOT_READY
    try:
        doc = Doc(path)
    except Exception:
        log("not a complete PDF yet: " + name); return NOT_READY
    try:
        return _handle(path, name, data, doc, dry_run, handled)
    finally:
        doc.close()

def _handle(path, name, data, doc, dry_run, handled):
    digest = hashlib.sha256(data).hexdigest()
    def remember(outcome, note=None):
        handled[digest] = {"time": time.time(), "outcome": outcome, "note": note}
        save_handled(handled)

    # The same file just touched again on disk (not a new download): nothing to do.
    if _last_hash_at_path.get(path) == digest:
        log("unchanged, already handled: " + name); return DONE
    _last_hash_at_path[path] = digest
    # The exact same file again: never handle it twice.
    h = handled.get(digest)
    if h:
        t = datetime.datetime.fromtimestamp(h["time"]).strftime("%m/%d %I:%M %p").lstrip("0")
        log("skipped exact copy of a file already handled (%s) at %s: %s" % (h["outcome"], t, name))
        if h["outcome"] == "printed":
            notify("Skipped %s: the same labels were already printed at %s. To print them again, right-click the Walmart Label Printer icon near the clock and choose Print a Walmart PDF." % (name, t))
        else:
            alert("%s wasn't printed: it's the same file that was refused at %s.\n\n%s\n\nPrint this one by hand." % (name, t, h.get("note") or ""))
        return DONE

    # Only Walmart label-with-packing-slip (or packing-slip) PDFs: every page must carry a Walmart packing slip.
    texts = doc.texts()
    slip_pages = sum(1 for t in texts if is_walmart_slip_text(t))
    if len(texts) != doc.count or slip_pages != doc.count:
        labels_only = False
        if slip_pages == 0 and has_walmart_name(path):
            try:
                labels_only = all(p.kind == LABEL for p in plan(doc))
            except PlanError:
                labels_only = False
        if slip_pages > 0:
            log("stopped on %s: only %d of %d pages have a Walmart packing slip" % (name, slip_pages, doc.count))
            why = "Only %d of its %d pages have a complete Walmart packing slip." % (slip_pages, doc.count)
            alert("%s wasn't printed. %s Print it by hand." % (name, why))
            remember("refused", why)
        elif labels_only:
            log("not auto-printed (labels only, no packing slips): " + name)
            notify("%s has shipping labels only, so it wasn't auto-printed. In Seller Center set Print output type to LABEL_WITH_PACKING_SLIP." % name)
            remember("labels only")
        elif any(looks_walmartish(t) for t in texts) or (has_walmart_name(path) and has_label_picture(doc)):
            why = "It doesn't look like Walmart's label-with-packing-slip PDF (the packing slip wording wasn't found)."
            log("stopped on %s: %s" % (name, why))
            alert("%s wasn't printed. %s\n\nIf it is a Walmart label PDF, print it by hand." % (name, why))
            remember("refused", why)
        else:
            log("ignored (not a Walmart label PDF): " + name)
        return DONE

    try:
        pieces = plan(doc)
    except PlanError as e:
        log("stopped on %s: %s" % (name, e.message))
        alert("%s wasn't printed.\n\n%s\n\nPrint this one by hand." % (name, e.message))
        remember("refused", e.message)
        return DONE

    if is_paused():
        _last_hash_at_path.pop(path, None)
        log("paused, not printing " + name)
        notify("Auto-print is paused, so %s weren't printed." % summary(pieces))
        return DONE

    try:
        ok, message = print_labels(doc, pieces, dry_run)
    except Exception as e:
        log("error printing %s: %s" % (name, traceback.format_exc()))
        alert("Couldn't print the labels from %s: %s" % (name, e))
        return DONE
    log("%s: %s" % (name, message))
    if ok:
        remember("printed")
        notify(message)
    else:
        alert(message)
    return DONE

def _created(st):
    return getattr(st, "st_birthtime", None) or st.st_ctime

def file_identity(st):
    """Path + identity on disk, so a new download saved under an old name (or replacing it) counts as new."""
    return "%s|%s|%s" % (st.st_ino, _created(st), st.st_mtime)

def _hidden(entry, st):
    if entry.name.startswith("."): return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & 0x2)   # FILE_ATTRIBUTE_HIDDEN

def watch(folder, dry_run, stop_event=None):
    log("watching %s%s" % (folder, " (dry run)" if dry_run else ""))
    handled = load_handled()
    seen, pending, not_ready = {}, {}, {}
    no_access, need_seed, last_beat = False, True, 0.0
    # Files that arrived while it wasn't running are still handled if they are newer than the last time it ran
    # (at most 30 minutes back). First run ever: only files that arrive from now on.
    now0 = time.time()
    hb = last_heartbeat()
    since = min(max(hb, now0 - 1800), now0) if hb is not None else now0

    while not (stop_event and stop_event.is_set()):
        try:
            try:
                entries = []
                with os.scandir(folder) as it:
                    for e in it:
                        if not e.name.lower().endswith(".pdf"): continue
                        try:
                            st = e.stat()
                        except OSError:
                            continue
                        if not e.is_file() or _hidden(e, st): continue
                        entries.append((e.path, st))
            except OSError as err:
                beat()   # still running: after a restart, don't print what arrived while access was missing
                if not no_access:
                    log("can't read %s: %s" % (folder, err))
                    alert("Walmart Label Printer can't see your Downloads folder (%s), so labels won't print automatically.\n\nIt starts working again as soon as the folder is back." % folder)
                    no_access = True
                time.sleep(1.0)
                continue
            if no_access:
                # Access just came back: don't print a backlog that may already have been printed by hand.
                no_access = False
                since = time.time(); need_seed = True
                notify("Auto-print can see your Downloads folder again. Labels saved while it couldn't weren't printed.")
            now = time.time()
            if need_seed:
                for path, st in entries:
                    if _created(st) < since: seen[path] = file_identity(st)
                need_seed = False
            for path, st in entries:
                ident = file_identity(st)
                if seen.get(path) == ident: continue
                # Only new downloads: an old file that was edited, re-saved or put back is left alone.
                if _created(st) < now - 1800:
                    log("left alone (created over 30 minutes ago): " + os.path.basename(path))
                    seen[path] = ident; continue
                size = st.st_size
                # Wait until the download has finished: same file and size for 2 seconds, and a complete PDF.
                prev = pending.get(path)
                looks = prev[2] + 1 if prev and prev[0] == ident and prev[1] == size else 0
                pending[path] = (ident, size, looks)
                if size <= 0 or looks < 2: continue
                nr = not_ready.get(path)
                if nr and nr[0] == ident and nr[1] == size:
                    # Not a complete PDF at this size yet: try again every 3 seconds for up to 2 minutes.
                    if now - nr[3] < 3: continue
                    if now - nr[2] > 120:
                        log("gave up on %s: never became a readable PDF" % os.path.basename(path))
                        alert("%s couldn't be read as a PDF, so it wasn't printed." % os.path.basename(path))
                        seen[path] = ident; not_ready.pop(path, None)
                        continue
                outcome = handle_new_pdf(path, dry_run, handled)
                if outcome == DONE:
                    seen[path] = ident
                    pending.pop(path, None); not_ready.pop(path, None)
                    beat(); last_beat = time.time()
                else:
                    first = nr[2] if nr and nr[0] == ident and nr[1] == size else now
                    not_ready[path] = (ident, size, first, now)
            if now - last_beat > 10 or now < last_beat:
                beat(); last_beat = now
            # Forget files that were deleted or renamed.
            present = {p for p, _ in entries}
            for d in (seen, pending, not_ready):
                for k in [k for k in d if k not in present]: del d[k]
        except Exception:
            log("watcher error: " + traceback.format_exc())
        time.sleep(1.0)

# ---------------------------------------------------------------------------------------------------------
# Windows: tray icon, dialogs, start-with-Windows, single copy running, installing itself

def downloads_folder():
    if IS_WIN:
        try:
            import ctypes
            class GUID(ctypes.Structure):
                _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]
            u = uuid.UUID("374DE290-123F-4565-9164-39C4925E467B")   # FOLDERID_Downloads
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
                path = p.value
                ctypes.windll.ole32.CoTaskMemFree(p)
                if path and os.path.isdir(path): return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")

INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Programs", APP)
INSTALLED_EXE = os.path.join(INSTALL_DIR, APP + ".exe")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SHORTCUT = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Microsoft", "Windows", "Start Menu", "Programs", APP + ".lnk")

def make_start_menu_shortcut():
    """So it can be found in Start (search "Walmart") and turned back on after Quit."""
    try:
        import win32com.client
        sc = win32com.client.Dispatch("WScript.Shell").CreateShortcut(SHORTCUT)
        sc.TargetPath = INSTALLED_EXE
        sc.WorkingDirectory = INSTALL_DIR
        sc.Description = "Prints Walmart labels and packing slips as 4x6 labels"
        sc.Save()
    except Exception as e:
        log("couldn't make the Start menu shortcut: %s" % e)
MUTEX_NAME = "Local\\WalmartLabelPrinter.SingleCopy"

def startup_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False

def set_startup(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, '"%s"' % (INSTALLED_EXE if getattr(sys, "frozen", False) else sys.executable))
        else:
            try: winreg.DeleteValue(k, APP)
            except OSError: pass
    try:
        if on:
            if os.path.exists(NO_STARTUP_FILE): os.remove(NO_STARTUP_FILE)
        else:
            os.makedirs(SUPPORT, exist_ok=True); open(NO_STARTUP_FILE, "w").close()
    except OSError:
        pass

_mutex = None

_k32 = None

def _kernel32():
    global _k32
    if _k32 is None:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR); k.CreateMutexW.restype = wintypes.HANDLE
        k.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR); k.OpenMutexW.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = (wintypes.HANDLE,); k.CloseHandle.restype = wintypes.BOOL
        _k32 = k
    return _k32

def other_copy_running():
    k = _kernel32()
    h = k.OpenMutexW(0x00100000, False, MUTEX_NAME)   # SYNCHRONIZE
    if h:
        k.CloseHandle(h)
        return True
    return False

def take_single_copy_lock():
    """True if this is the only copy running (two copies would print every label twice)."""
    global _mutex
    import ctypes
    _mutex = _kernel32().CreateMutexW(None, False, MUTEX_NAME)
    return bool(_mutex) and ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS

def message_box(text, style=0x30, wait=True):
    """Windows message box, always on top. style 0x30 = warning, 0x40 = info, 0x24 = yes/no question."""
    import ctypes
    flags = style | 0x40000 | 0x10000    # MB_TOPMOST | MB_SETFOREGROUND
    if wait:
        return ctypes.windll.user32.MessageBoxW(None, text, APP, flags)
    threading.Thread(target=ctypes.windll.user32.MessageBoxW, args=(None, text, APP, flags), daemon=True).start()
    return None

def _is_installed_copy():
    try:
        return os.path.exists(INSTALLED_EXE) and os.path.samefile(sys.executable, INSTALLED_EXE)
    except OSError:
        return False

def install_and_launch():
    """Running the downloaded .exe: copy it to a permanent place, set it to start with Windows, start it."""
    if other_copy_running():
        os.makedirs(SUPPORT, exist_ok=True)
        open(QUIT_FILE, "w").close()             # ask the running copy to close
        for _ in range(150):
            if not other_copy_running(): break
            time.sleep(0.1)
        else:
            message_box("The Walmart Label Printer that's already running didn't close. Right-click its icon near the clock, choose Quit, and open this file again.")
            return
    os.makedirs(INSTALL_DIR, exist_ok=True)
    tmp = INSTALLED_EXE + ".new"
    try:
        shutil.copy2(sys.executable, tmp)
        for _ in range(20):
            try:
                os.replace(tmp, INSTALLED_EXE); break
            except PermissionError:
                time.sleep(0.5)
        else:
            raise PermissionError("the old copy is still in use")
    except Exception as e:
        message_box("Walmart Label Printer couldn't be installed: %s\n\nRestart the PC and open this file again." % e)
        return
    make_start_menu_shortcut()
    if not os.path.exists(NO_STARTUP_FILE):
        try: set_startup(True)
        except OSError as e: log("couldn't set start with Windows: %s" % e)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI", "TCL_", "TK_"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen([INSTALLED_EXE, "--after-install"], close_fds=True, env=env, cwd=INSTALL_DIR,
                     creationflags=0x00000008 | 0x00000200)   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

def test_label_image(dpi_x, dpi_y):
    from PIL import Image, ImageDraw, ImageFont
    W, H = int(round(4 * dpi_x)), int(round(6 * dpi_y))
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    m = int(0.08 * dpi_x)
    d.rectangle([m, m, W - 1 - m, H - 1 - m], outline=0, width=max(2, int(dpi_x / 50)))
    try:
        font = ImageFont.truetype("arialbd.ttf", int(dpi_y * 0.22)); small = ImageFont.truetype("arial.ttf", int(dpi_y * 0.13))
    except Exception:
        try:
            font, small = ImageFont.load_default(int(dpi_y * 0.22)), ImageFont.load_default(int(dpi_y * 0.13))
        except Exception:
            font = small = ImageFont.load_default()
    y = int(0.5 * dpi_y)
    for line, f in (("TEST LABEL", font), ("Walmart Label Printer", small), ("", small),
                    ("The box should sit just", small), ("inside the label's edges", small),
                    ("and this text should be", small), ("upright and sharp.", small)):
        tw = d.textlength(line, font=f)
        d.text(((W - tw) / 2, y), line, fill=0, font=f)
        y += int(dpi_y * 0.32)
    unit = max(1, int(round(dpi_x / 100)))     # barcode-like bars, 1-3 units wide with gaps
    x, i = int(0.7 * dpi_x), 0
    while x < int(3.3 * dpi_x):
        bw = unit * (1 + i % 3)
        d.rectangle([x, int(4.4 * dpi_y), x + bw - 1, int(5.4 * dpi_y)], fill=0)
        x += bw + unit * (1 + (i * 7) % 3); i += 1
    return img

def print_test_label(printer_name):
    import win32print, win32ui, win32con, win32gui
    from PIL import ImageWin
    try:
        h = win32print.OpenPrinter(printer_name)
        try:
            info = win32print.GetPrinter(h, 2); dm = info.get("pDevMode")
            if dm is not None:
                ids, sizes = _paper_lists(printer_name, info.get("pPortName") or "")
                i = pick_four_by_six(sizes) if len(sizes) == len(ids) else None
                if i is not None:
                    dm.PaperSize = ids[i]
                    dm.Fields = (dm.Fields | win32con.DM_PAPERSIZE) & ~(win32con.DM_PAPERLENGTH | win32con.DM_PAPERWIDTH)
                dm.Orientation = win32con.DMORIENT_PORTRAIT; dm.Fields |= win32con.DM_ORIENTATION
                try: win32print.DocumentProperties(0, h, printer_name, dm, dm, win32con.DM_IN_BUFFER | win32con.DM_OUT_BUFFER)
                except Exception: pass
        finally:
            win32print.ClosePrinter(h)
        dc = win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer_name, dm))
        try:
            dpi_x, dpi_y = dc.GetDeviceCaps(win32con.LOGPIXELSX), dc.GetDeviceCaps(win32con.LOGPIXELSY)
            phys_w, phys_h = dc.GetDeviceCaps(win32con.PHYSICALWIDTH), dc.GetDeviceCaps(win32con.PHYSICALHEIGHT)
            off_x, off_y = dc.GetDeviceCaps(win32con.PHYSICALOFFSETX), dc.GetDeviceCaps(win32con.PHYSICALOFFSETY)
            from PIL import Image
            img = test_label_image(min(dpi_x, 600), min(dpi_y, 600))
            landscape = phys_w > phys_h
            if landscape: img = img.transpose(Image.Transpose.ROTATE_90)
            want_w, want_h = (6 if landscape else 4) * dpi_x, (4 if landscape else 6) * dpi_y
            f = min(phys_w / want_w, phys_h / want_h); f = 1.0 if f >= 0.97 else f
            dw, dh = int(want_w * f), int(want_h * f)
            x0, y0 = int((phys_w - dw) / 2) - off_x, int((phys_h - dh) / 2) - off_y
            dc.StartDoc("Walmart Label Printer test")
            try:
                dc.StartPage()
                ImageWin.Dib(img.convert("RGB")).draw(dc.GetHandleOutput(), (x0, y0, x0 + dw, y0 + dh))
                dc.EndPage(); dc.EndDoc()
            except Exception:
                try: dc.AbortDoc()
                except Exception: pass
                raise
            pw, ph = (phys_h, phys_w) if landscape else (phys_w, phys_h)
            note = "" if abs(pw / dpi_x - 4) < 0.15 and abs(ph / dpi_y - 6) < 0.15 else \
                "\n\nNote: the printer's paper is set to %.2f x %.2f in, not 4 x 6. Set the label size to 4 x 6 in the printer's settings." % (pw / dpi_x, ph / dpi_y)
            return True, note
        finally:
            dc.DeleteDC()
    except Exception as e:
        return False, str(e)

class WindowsApp:
    """Tray icon + dialogs. Tk runs on the main thread; the tray and the watcher run beside it."""
    quiet = False

    def __init__(self):
        import tkinter as tk
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp dialogs on high-resolution screens
        except Exception:
            pass
        self.tk = tk
        self.root = tk.Tk(); self.root.withdraw()
        self.calls = queue.Queue()
        self.main_thread = threading.current_thread()
        self.icon = None
        self.stop = threading.Event()
        self.busy = False
        self.watch_quit_file = False      # only the tray copy closes for a newer copy being installed

    # --- run code on the Tk thread and wait for the answer
    def on_main(self, fn):
        if threading.current_thread() is self.main_thread: return fn()
        done, box = threading.Event(), {}
        self.calls.put((fn, done, box))
        done.wait()
        return box.get("r")

    def _pump(self):
        self.root.after(200, self._pump)        # first, so it keeps running while a dialog is open
        while not self.busy:                    # one dialog at a time
            self.busy = True
            try:
                fn, done, box = self.calls.get_nowait()
            except queue.Empty:
                self.busy = False
                break
            try:
                box["r"] = fn()
            except Exception:
                log("dialog error: " + traceback.format_exc())
            finally:
                self.busy = False
            done.set()
        if self.watch_quit_file and os.path.exists(QUIT_FILE):              # a newer copy being installed asked this one to close
            try: os.remove(QUIT_FILE)
            except OSError: pass
            log("closing so a newer copy can start")
            self.quit()

    # --- what the shared code calls
    def notify(self, msg):
        log("notify: " + msg)
        try:
            if self.icon is not None: self.icon.notify(msg[:250], APP)
        except Exception:
            pass

    def alert(self, msg, wait=False):
        log("alert: " + msg)
        message_box(msg, 0x30, wait)

    def open_file(self, path):
        try: os.startfile(path)
        except OSError as e: log("couldn't open %s: %s" % (path, e))

    def choose_printer(self, prompt):
        names = printers()
        if not names:
            self.alert("No printers are set up on this PC. Add your label printer in Settings > Bluetooth & devices > Printers & scanners, then try again.")
            return None
        chosen = self.on_main(lambda: self._printer_dialog(prompt, names, preselect_printer(names)))
        if chosen:
            save_printer(chosen)
            log("printer chosen: " + chosen)
            self._refresh()
        return chosen

    def _printer_dialog(self, prompt, names, pre):
        tk = self.tk
        from tkinter import ttk
        win = tk.Toplevel(self.root)
        win.title(APP); win.resizable(False, False); win.attributes("-topmost", True)
        ttk.Label(win, text=prompt, wraplength=420, justify="left").pack(padx=18, pady=(16, 8), anchor="w")
        lb = tk.Listbox(win, height=min(10, max(4, len(names))), width=52, exportselection=False, activestyle="none")
        for n in names: lb.insert("end", n)
        i = names.index(pre)
        lb.selection_set(i); lb.see(i); lb.activate(i)
        lb.pack(padx=18, fill="x")
        result = {}
        def ok(*_):
            sel = lb.curselection()
            if sel: result["v"] = names[sel[0]]
            win.destroy()
        def cancel(*_): win.destroy()
        bar = ttk.Frame(win); bar.pack(padx=18, pady=14, fill="x")
        ttk.Button(bar, text="Cancel", command=cancel).pack(side="right")
        b = ttk.Button(bar, text="Use this printer", command=ok, default="active"); b.pack(side="right", padx=(0, 8))
        lb.bind("<Double-Button-1>", ok); win.bind("<Return>", ok); win.bind("<Escape>", cancel)
        win.protocol("WM_DELETE_WINDOW", cancel)
        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_reqwidth()) // 2; y = (win.winfo_screenheight() - win.winfo_reqheight()) // 3
        win.geometry("+%d+%d" % (x, y))
        win.deiconify(); win.lift(); win.focus_force(); lb.focus_set()
        win.grab_set(); self.root.wait_window(win)
        return result.get("v")

    # --- tray
    def _image(self, paused):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        color = (130, 130, 130, 255) if paused else (0, 113, 206, 255)     # gray when paused
        d.rounded_rectangle([10, 2, 54, 62], radius=6, fill=(255, 255, 255, 255), outline=color, width=4)
        for i, x in enumerate(range(17, 48, 4)):
            d.rectangle([x, 36, x + (2 if i % 2 else 1), 54], fill=(0, 0, 0, 255))
        d.rectangle([17, 10, 47, 14], fill=color); d.rectangle([17, 19, 40, 23], fill=color)
        if paused:
            d.rectangle([22, 24, 29, 50], fill=(200, 40, 40, 255)); d.rectangle([35, 24, 42, 50], fill=(200, 40, 40, 255))
        return img

    def _title(self):
        return (APP + ": " + self._status())[:127]   # Windows tray tips hold at most 127 characters

    def _status(self):
        if is_paused(): return "Auto-print is PAUSED"
        p = saved_printer()
        return "Auto-print is on" + ((" - printer: " + p) if p else " - no printer chosen yet")

    def _refresh(self):
        if self.icon is None: return
        try:
            self.icon.icon = self._image(is_paused())
            self.icon.title = self._title()
            if threading.current_thread() is getattr(self.icon, "_thread", None):
                self.icon.update_menu()   # menu text also refreshes by itself each time the menu opens
        except Exception:
            pass

    def toggle_pause(self, *_):
        if is_paused():
            try: os.remove(PAUSED_FILE)
            except OSError: pass
            log("resumed"); self.notify("Auto-print is on again. New Walmart label PDFs in Downloads will print.")
        else:
            os.makedirs(SUPPORT, exist_ok=True); open(PAUSED_FILE, "w").close()
            log("paused"); self.notify("Auto-print is paused. Walmart label PDFs won't print until you resume.")
        self._refresh()

    def pick_printer(self, *_):
        threading.Thread(target=self._pick_printer_then_test, daemon=True).start()

    def _pick_printer_then_test(self):
        p = self.choose_printer("Which printer has the 4x6 labels?")
        if p and message_box("Labels will print on:\n%s\n\nPrint a test label now to check the size?" % p, 0x24) == 6:
            self.test_label()

    def test_label(self, *_):
        p = saved_printer()
        if not p:
            self.pick_printer(); return
        def go():
            ok, note = print_test_label(p)
            if ok: message_box("A test label was sent to %s.%s" % (p, note), 0x40)
            else: message_box("The test label couldn't be printed on %s:\n%s" % (p, note))
        threading.Thread(target=go, daemon=True).start()

    def print_pdf(self, *_):
        def ask():
            from tkinter import filedialog
            return filedialog.askopenfilename(title="Choose a Walmart label PDF to print", parent=self.root,
                                              initialdir=downloads_folder(), filetypes=[("PDF files", "*.pdf")])
        def go():
            path = self.on_main(ask)
            if path: manual_print(path)
        threading.Thread(target=go, daemon=True).start()

    def open_last(self, *_):
        os.makedirs(OUTPUT_DIR, exist_ok=True); self.open_file(OUTPUT_DIR)

    def open_log(self, *_):
        if os.path.exists(LOG_FILE): self.open_file(LOG_FILE)

    def toggle_startup(self, *_):
        try:
            set_startup(not startup_enabled())
        except OSError as e:
            self.alert("Couldn't change that: %s" % e)
        self._refresh()

    def show_status(self, *_):
        message_box("%s\n\nWatching: %s\nStarts with Windows: %s\n\nRight-click this icon for options." %
                    (self._status(), downloads_folder(), "yes" if startup_enabled() else "no"), 0x40, wait=False)

    def uninstall(self, *_):
        def go():
            if message_box("Remove Walmart Label Printer from this PC?\n\nAuto-print stops, and its settings and saved labels are deleted.", 0x24) != 6:
                return
            try: set_startup(False)
            except OSError: pass
            try: os.remove(SHORTCUT)
            except OSError: pass
            log("uninstalling")
            message_box("Walmart Label Printer will now close and be removed.", 0x40)
            loop = ('for /l %%i in (1,1,30) do (rmdir /s /q "%s" 2>nul & rmdir /s /q "%s" 2>nul & '
                    'if not exist "%s" if not exist "%s" exit /b & timeout /t 1 /nobreak >nul)') % (INSTALL_DIR, SUPPORT, INSTALL_DIR, SUPPORT)
            subprocess.Popen('cmd /c ' + loop, creationflags=0x08000000, close_fds=True,   # CREATE_NO_WINDOW
                             cwd=os.environ.get("TEMP") or os.environ.get("SystemRoot") or "C:\\")
            self.quit()
        threading.Thread(target=go, daemon=True).start()

    def quit(self, *_):
        log("quit")
        self.stop.set()
        threading.Thread(target=self._stop_icon, daemon=True).start()
        try: self.root.after(0, self.root.destroy)
        except Exception: pass

    def _stop_icon(self):
        # The tray can't be stopped until it has finished starting; wait for that (up to 10 s).
        for _ in range(100):
            if self.icon is None or getattr(self.icon, "_running", True): break
            time.sleep(0.1)
        try:
            if self.icon is not None: self.icon.stop()
        except Exception:
            pass

    def run(self, after_install=False):
        import pystray
        from pystray import MenuItem as Item, Menu
        menu = Menu(
            Item(lambda _: self._status(), self.show_status, enabled=False),
            Item(lambda _: "Resume auto-print" if is_paused() else "Pause auto-print", self.toggle_pause),
            Menu.SEPARATOR,
            Item("Print a Walmart PDF now...", self.print_pdf),
            Item("Choose label printer...", self.pick_printer),
            Item("Print a test label", self.test_label),
            Item("Open the last printed labels", self.open_last),
            Item("Open the log", self.open_log),
            Menu.SEPARATOR,
            Item("Start with Windows", self.toggle_startup, checked=lambda _: startup_enabled()),
            Item("Quit (turn off auto-print)", self.quit),
            Item("Uninstall...", self.uninstall),
            Item("Status", self.show_status, default=True, visible=False),
        )
        self.icon = pystray.Icon("WalmartLabelPrinter", self._image(is_paused()), self._title(), menu)
        self.watch_quit_file = True
        self.icon.run_detached()
        folder = downloads_folder()
        threading.Thread(target=watch, args=(folder, False, self.stop), daemon=True).start()
        if after_install:
            threading.Thread(target=self._welcome, daemon=True).start()
        self.root.after(200, self._pump)
        self.root.mainloop()
        self.stop.set()
        self._stop_icon()

    def _welcome(self):
        if not saved_printer():
            time.sleep(0.5)
            p = self.choose_printer("Which printer has the 4x6 labels? (You only need to pick this once.)")
        else:
            p = saved_printer()
        msg = ("Auto-print is on.\n\n"
               "In Seller Center set Print output type to LABEL_WITH_PACKING_SLIP. When the label PDF lands in Downloads, "
               "each order prints as a 4x6 shipping label followed by its 4x6 packing slip.\n\n"
               "The label icon near the clock (click ^ if you don't see it) has Pause, Choose printer and Quit.")
        if p:
            if message_box(msg + "\n\nLabels print on: %s\n\nPrint a test label now to check the size?" % p, 0x24) == 6:
                self.test_label()
        else:
            message_box(msg + "\n\nNo label printer was chosen yet: right-click the icon and choose Choose label printer.", 0x40)

def manual_print(path):
    """Print one PDF chosen by hand (tray menu, or a PDF dropped on the .exe)."""
    name = os.path.basename(path)
    log("print by hand: " + path)
    try:
        doc = Doc(path)
    except Exception:
        alert("%s couldn't be read as a PDF." % name, wait=True); return False
    try:
        try:
            pieces = plan(doc)
        except PlanError as e:
            log("stopped: " + e.message)
            alert(e.message + "\n\nThe original PDF will open so you can print it normally.", wait=True)
            ui.open_file(path)
            return False
        ok, message = print_labels(doc, pieces, False)
        log("%s: %s" % (name, message))
        if ok: notify(message)
        else: alert(message, wait=True)
        return ok
    finally:
        doc.close()

# ---------------------------------------------------------------------------------------------------------
# Self-test (run by the GitHub build on a real Windows machine, against the built .exe)

def make_sample_pdf(path):
    """A Walmart-style page: a 4x6 label picture on top, a packing slip under it. No real customer data."""
    import pymupdf, io
    from PIL import Image, ImageDraw
    pic = Image.new("L", (812, 1218), 255)
    d = ImageDraw.Draw(pic)
    d.rectangle([6, 6, 805, 1211], outline=0, width=6)
    d.rectangle([40, 40, 240, 260], fill=0)
    for i in range(60):
        d.rectangle([100 + i * 10, 850, 100 + i * 10 + (2 + i % 3), 1050], fill=0)
    buf = io.BytesIO(); pic.save(buf, "PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(165, 0, 453, 432), stream=buf.getvalue())
    y = 470
    for line in ("Sample Shop                                Walmart Marketplace",
                 "Order #: 100000000000001          Order Date: 2026-01-01",
                 "From              Ship to              Bill to",
                 "Sample Shop       Test Person          Test Person",
                 "QTY   Item Number   Description",
                 "1     12345678901   Sample item"):
        page.insert_text((180, y), line, fontsize=8); y += 14
    doc.save(path); doc.close()

def self_test(folder):
    os.makedirs(folder, exist_ok=True)
    results, ok_all = [], True
    def check(name, ok, detail=""):
        nonlocal ok_all
        ok_all = ok_all and ok
        results.append("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  (" + detail + ")") if detail else ""))
    def skip(name, why): results.append("SKIP  %s  (%s)" % (name, why))
    sample = os.path.join(folder, "sample.pdf")
    try:
        make_sample_pdf(sample)
        doc = Doc(sample)
        try:
            pieces = plan(doc)
            check("split a Walmart-style page", summary(pieces) == "1 shipping label + 1 packing slip", summary(pieces))
            check("label first, then its slip", [p.kind for p in pieces] == [LABEL, SLIP])
            imgs = render_images(doc, pieces, 203)
            check("4x6 pictures at 203 dpi", all(i.size == (812, 1218) for i in imgs), str([i.size for i in imgs]))
            if IS_WIN:
                names = printers()
                check("list printers", isinstance(names, list), ", ".join(names))
                pdf_printer = next((n for n in names if n.lower() == "microsoft print to pdf"), None)
                if pdf_printer:
                    printed = os.path.join(folder, "printed.pdf")
                    ok, detail, _ = print_pieces(doc, pieces, pdf_printer, output_file=printed)
                    check("print through Windows printing", ok, detail)
                    import pymupdf
                    for _ in range(60):
                        if os.path.exists(printed) and os.path.getsize(printed) > 0: break
                        time.sleep(0.5)
                    time.sleep(1)
                    try:
                        n = len(pymupdf.open(printed))
                    except Exception as e:
                        n = "unreadable: %s" % e
                    check("printed 2 pages (label, slip)", n == 2, str(n))
                else:
                    skip("print through Windows printing", "no Microsoft Print to PDF on this machine")
        finally:
            doc.close()
    except Exception:
        check("split and print", False, traceback.format_exc()[-600:])
    try:
        bad = os.path.join(folder, "not-walmart.pdf")
        import pymupdf
        d = pymupdf.open(); pg = d.new_page(); pg.insert_text((72, 72), "Walmart receipt - Total $12.34"); d.save(bad); d.close()
        d = Doc(bad)
        try:
            plan(d); check("a receipt is refused", False)
        except PlanError:
            check("a receipt is refused", True)
        finally:
            d.close()
    except Exception:
        check("a receipt is refused", False, traceback.format_exc()[-300:])
    if IS_WIN:
        try:
            check("find the Downloads folder", os.path.isdir(downloads_folder()), downloads_folder())
            import tkinter, pystray, win32print, win32ui, win32gui, win32com.client   # all bundled in the .exe
            r = tkinter.Tk(); r.withdraw(); r.update(); r.destroy()
            check("window and tray libraries load", True)
            WindowsApp._image(None, True); WindowsApp._image(None, False)
            img = test_label_image(203, 203)
            check("test label picture", img.size == (812, 1218))
            check("only one copy can run", take_single_copy_lock() and other_copy_running())
        except Exception:
            check("Windows libraries", False, traceback.format_exc()[-600:])
    if os.environ.get("WLP_HOME"):
        try:
            watched = os.path.join(folder, "watched")
            os.makedirs(watched, exist_ok=True)
            stop = threading.Event()
            threading.Thread(target=watch, args=(watched, True, stop), daemon=True).start()
            time.sleep(2)
            shutil.copy(sample, os.path.join(watched, "0e1f2a3b-4c5d-6e7f-8091-a2b3c4d5e6f7.pdf"))
            found = False
            for _ in range(40):
                time.sleep(0.5)
                try:
                    with open(LOG_FILE, encoding="utf-8") as f:
                        if "0e1f2a3b-4c5d-6e7f-8091-a2b3c4d5e6f7.pdf: Would print 1 shipping label + 1 packing slip" in f.read():
                            found = True; break
                except OSError:
                    pass
            stop.set()
            check("watching Downloads: a new Walmart PDF is picked up", found)
        except Exception:
            check("watching Downloads", False, traceback.format_exc()[-600:])
    else:
        skip("watching Downloads", "WLP_HOME not set")
    results.append("ALL PASSED" if ok_all else "SOME FAILED")
    with open(os.path.join(folder, "selftest.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(results) + "\n")
    say("\n".join(results))
    return 0 if ok_all else 1

# ---------------------------------------------------------------------------------------------------------
# Entry points

def main(argv):
    global ui
    args = argv[1:]
    if args[:1] == ["--version"]:
        say("%s %s" % (APP, VERSION)); return 0

    # Testing: --split in.pdf out.pdf  (same output as the Mac version)
    if len(args) >= 3 and args[0] == "--split":
        try:
            doc = Doc(args[1])
        except Exception:
            say("Can't read %s" % args[1]); return 1
        try:
            pieces = plan(doc)
            save_pdf(render_images(doc, pieces, 300), 300, args[2])
            for i, p in enumerate(pieces):
                say("label %d: %s from %dx%d page, area %s, turned %d" % (i + 1, p.kind, int(p.pv.w), int(p.pv.h), p.rect.integral_text(), p.turn))
            say("OK: " + summary(pieces))
            return 0
        except PlanError as e:
            say("STOP: " + e.message); return 2
        finally:
            doc.close()

    # Build check on Windows: --self-test folder  (writes folder/selftest.txt, exit code 0 = all passed)
    if len(args) >= 2 and args[0] == "--self-test":
        return self_test(args[1])

    # Testing: --watch [folder] [--dry-run]
    if args[:1] == ["--watch"]:
        dry = "--dry-run" in args
        folder = next((a for a in args[1:] if not a.startswith("--")), downloads_folder())
        if not dry and IS_WIN:
            ui = WindowsApp()
        watch(folder, dry)
        return 0

    if not IS_WIN:
        say("Usage: --split in.pdf out.pdf | --watch [folder] --dry-run | --version"); return 1

    # A PDF given to the .exe (dropped on it, or Open with): print just that one.
    pdfs = [a for a in args if a.lower().endswith(".pdf") and os.path.isfile(a)]
    if pdfs:
        app = WindowsApp(); ui = app
        def job():
            try:
                manual_print(pdfs[-1])
            except Exception as e:
                log("print by hand failed: " + traceback.format_exc())
                message_box("Couldn't print %s:\n%s" % (os.path.basename(pdfs[-1]), e))
            finally:
                app.on_main(app.root.destroy)
        threading.Thread(target=job, daemon=True).start()
        app.root.after(200, app._pump); app.root.mainloop()
        return 0

    # The downloaded .exe: install it to a permanent place, then start that copy.
    if getattr(sys, "frozen", False) and not _is_installed_copy():
        install_and_launch()
        return 0

    if not take_single_copy_lock():
        message_box("Walmart Label Printer is already running.\n\nLook for its label icon near the clock (click ^ if you don't see it).", 0x40)
        return 0
    if os.path.exists(QUIT_FILE):
        try: os.remove(QUIT_FILE)
        except OSError: pass
    log("started %s %s" % (APP, VERSION))
    app = WindowsApp(); ui = app
    app.run(after_install="--after-install" in args)
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except SystemExit:
        raise
    except Exception:
        log("crash: " + traceback.format_exc())
        if IS_WIN:
            try: message_box("Walmart Label Printer hit an error and stopped:\n\n%s" % traceback.format_exc()[-800:])
            except Exception: pass
        raise
