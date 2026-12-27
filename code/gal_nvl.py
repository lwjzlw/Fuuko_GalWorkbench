"""Read Japanese NVL pages on black or dimmed scene backgrounds."""
from __future__ import annotations

from hashlib import blake2b
import re
from statistics import median


_KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
_JA = re.compile(r"[ぁ-ゖァ-ヺ一-鿿々]")
_STOP = re.compile(r"[。！？!?]+[」』】）”]*")
_NEXT = re.compile(r"(?<=[。！？!?」』】）”])[>＞▶▷▼▽▾]+$")


def _page_icon(image, row):
    """A folded-page cursor can be read as a kanji as it bobs up and down."""
    size = row["h"]
    x, y = row["x"], row["y"]
    mask = image.crop((x, y, x+row["w"]+2, y+size)).convert("L").point(
        lambda v: 255 if v >= 155 else 0)
    cols = bytes(mask.getprojection()[0]).rstrip(b"\0")
    left = cols.rfind(b"\0")+1
    gap = left - len(cols[:left].rstrip(b"\0"))
    width = len(cols)-left
    if gap < .45*size or not .55*size <= width <= 1.05*size:
        return False
    icon = mask.crop((left, 0, len(cols), size))
    icon = icon.crop(icon.getbbox())
    if abs(icon.height-width) > 2:
        return False
    data = icon.tobytes()
    # Left and lower rules are solid. The top right corner is folded in.
    return (data[::width].count(255) >= .9*icon.height
            and data[-width:].count(255) >= .9*width
            and .5*width <= data[:width].count(255) < .89*width
            and not data[width-1])


class Reader:
    """One per game window. Stable receives the same pair on a held frame.

    active also covers a recognized but unfinished page, so the caller can
    suppress bottom/center OCR of fragments while letters are appearing.
    """
    def __init__(self, read):
        self.read = read
        self.active = False
        self._frame = self._pair = None
        self._page = ""

    def detect(self, image):
        from PIL import Image

        # Reject ordinary scenes before OCR. Only retain a frame digest.
        w, h = image.size
        thumb = image.resize((160, 120), Image.Resampling.NEAREST).convert("L")
        histogram = thumb.histogram()
        scenic = sum(histogram[:32]) < 160*120*.69
        if sum(histogram[155:]) < 18 or (scenic and sum(histogram[226:]) > 160*120*.07):
            self.active = False
            self._frame = self._pair = None
            self._page = ""
            return None
        gray = image.convert("L")
        limit = 226 if scenic else 160
        mask = gray.point(lambda x: 255 if x >= limit else 0)
        ink = mask.getbbox()
        if scenic and ink:
            # A dimmed illustration with bright top-aligned text. Reject
            # highlights, HUDs and bottom-only captions before running OCR.
            x,y,right,bottom=ink
            if not (.012*w < x < .22*w and .01*h < y < .14*h and
                    right-x > .18*w and bottom < .97*h and bottom-y >= .018*h):
                ink = None
            else:
                rows=bytes(mask.getprojection()[1])[y:bottom]
                if max(map(len,rows.split(b"\0"))) > .088*h:
                    ink = None
                # Keep antialiased dots and voicing marks in the OCR input.
                image = gray.point(lambda v: min(255,max(0,(v-128)*2))).convert('RGB')
        if not ink or not (ink[1] < .17*h or .31*h <= ink[1] and ink[3] < .65*h):
            self.active = False
            self._frame = self._pair = None
            self._page = ""
            return None
        frame = (image.size, blake2b(gray.tobytes(), digest_size=16).digest())
        if self._frame == frame:
            return self._pair
        pair = self._recognize(image, w, h)
        self._frame, self._pair = frame, pair
        return pair

    def _recognize(self, image, w, h):
        import gal_visual
        from gal_live import reading_order, _CONTROLS

        self.active = False
        lines = self.read(image)
        if gal_visual.system_screen(lines):
            self._page = ""
            return None
        rows = [r for r in reading_order(lines)
                if r["h"] >= max(8, h*.018) and _JA.search(r["text"])]
        if not 1 <= len(rows) <= 24 or gal_visual.system_screen(rows):
            return None
        first = rows[0]
        centered = (len(rows) == 1 and .31*h <= first["y"] < .60*h
                    and abs(first["x"]+first["w"]/2-w/2) < .14*w)
        if not centered and (first["y"] >= .17*h or any(r["x"] > .22*w for r in rows)):
            return None
        size = median(r["h"] for r in rows)
        if (size > .09*h or any(not .55*size <= r["h"] <= 1.5*size for r in rows)
                or any(not .7*size <= b["y"]-a["y"] <= 3.6*size for a,b in zip(rows, rows[1:]))):
            return None
        # Read in visual order, not engine output order. The last visual
        # line can be a continuation of a sentence that began one row above.
        page = _NEXT.sub("", "".join(r["text"].strip() for r in rows))
        if re.search(r"[。！？!?][^。！？!?」』】）”]$", page) and _page_icon(image, rows[-1]):
            page = page[:-1]
        if (_CONTROLS.search(page) or len(page) > 1800 or len(_KANA.findall(page)) < 3
                or len(_JA.findall(page)) < .52*len(page)):
            return None
        self.active = True
        if page == self._page and self._pair:
            return self._pair
        stops = list(_STOP.finditer(page))
        if not stops or stops[-1].end() != len(page):
            return None
        # Exact continuation also covers words added on the same physical
        # row. If the old OCR has drifted, never repeat the entire backlog.
        start = (len(self._page) if self._page and len(page)>len(self._page) and page.startswith(self._page)
                 else stops[-2].end() if len(stops) > 1 else 0)
        text = page[start:].strip()
        if not 3 <= len(text) <= 700 or not _KANA.search(text):
            return None
        self._page = page
        return "", text
