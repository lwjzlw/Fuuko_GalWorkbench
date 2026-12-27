"""Recognize a centered stack of blue, ruled choice buttons on a supplied frame.

No window access. One row may have a different hover color. Color contributes
to geometry validation only and never establishes which choice was selected.
"""
from __future__ import annotations

import re
import unicodedata
from statistics import median


_WIDTH = 120
_MENU = re.compile(
    r"^(?:chapter|stage|episode|第.{1,5}[章話话幕節节]|章节选择|章選択|"
    r"load|save|config|settings?|option|exit|quit|start|continue|back|"
    r"キャンセル|ロード|セーブ|タイトル|回想|返回|取消|关闭|退出|读档|存档)"
    r"(?:\d.*|[.:\-_].*|$)", re.I)
_LABEL = re.compile(r"[A-Za-zぁ-ゖァ-ヺ一-鿿々]")


def _edges(image):
    """Keep long horizontal edges centered in the frame, not full-screen cuts."""
    from PIL import Image, ImageChops

    h = image.height - 1
    a = image.crop((0, 0, _WIDTH, h))
    b = image.crop((0, 1, _WIDTH, h + 1))
    r, g, b = ImageChops.difference(a, b).split()
    energy = ImageChops.lighter(ImageChops.lighter(r, g), b)
    mask = energy.point(lambda x: 255 if x >= 18 else 0)
    box = (38, 0, 82, h)
    scores = mask.crop(box).resize((1, h), Image.Resampling.BOX).tobytes()
    values = energy.crop(box).resize((1, h), Image.Resampling.BOX).tobytes()
    bits = mask.tobytes()
    edges = []
    for y, score in enumerate(scores):
        if score < 199:
            continue
        line = bits[_WIDTH*y:_WIDTH*(y+1)]
        if line[:22].count(255) > 10 or line[-22:].count(255) > 10:
            continue
        # Tolerate short gaps caused by glassy borders or a cursor.
        left = line.rfind(b"\0\0\0", 0, 42) + 3
        right = line.find(b"\0\0\0", 78)
        if not 45 <= right-left <= 85 or abs(left+right-_WIDTH) > 10:
            continue
        edge = (y+1, left, right, values[y])
        if edges and edge[0] - edges[-1][0] <= max(2, .009*h):
            if edge[-1] > edges[-1][-1]:
                edges[-1] = edge
        else:
            edges.append(edge)
    return edges


def bands(image) -> list[tuple[int, int, int, int]]:
    """Return complete button rectangles in source pixels, or [] if unclear."""
    from PIL import Image, ImageChops

    width, height = image.size
    if width < 300 or height < 180:
        return []
    # Keep vertical detail for 1px rules. Only sample 120 columns, including
    # both outer margins so a text box or letterbox edge cannot pass alone.
    h = min(height, 1080)
    small = image.resize((_WIDTH, h), Image.Resampling.NEAREST).convert("RGB")
    edges = _edges(small)
    # A single isolated rule through bottom dialogue is not another button.
    # Keep partial rows near the menu so incomplete stacks still fail closed.
    if len(edges)>=5 and len(edges)%2 and edges[-1][0]>.82*h and edges[-1][0]-edges[-2][0]>.22*h:
        edges.pop()
    if len(edges) < 4:
        return []
    pairs = []
    for first, second in zip(edges, edges[1:]):
        top, l1, r1, _ = first
        bottom, l2, r2, _ = second
        if not .038*h <= bottom-top <= .079*h:
            continue
        if max(abs(l1-l2), abs(r1-r2)) > 6:
            continue
        pairs.append((top, bottom, (l1+l2)/2, (r1+r2)/2))
    # Chapter lists often use exactly the same artwork. Do not silently take
    # the first few rows of a long list or reinterpret a partial stack.
    if not 2 <= len(pairs) <= 6 or len(edges) != 2*len(pairs):
        return []
    tops, bottoms, lefts, rights = zip(*pairs)
    sizes = [b-a for a, b in zip(tops, bottoms)]
    pitches = [b-a for a, b in zip(tops, tops[1:])]
    size = median(sizes)
    if (max(sizes) > 1.21*min(sizes) or max(pitches) > 1.14*min(pitches)
            or min(pitches) < 1.22*size or max(pitches) > 1.95*size
            or max(lefts)-min(lefts) > 6 or max(rights)-min(rights) > 6
            or not .21 <= (tops[0]+bottoms[-1])/(2*h) <= .79):
        return []
    r, g, b = small.split()
    blue = ImageChops.darker(ImageChops.subtract(b, r, 1, -29),
                             ImageChops.subtract(b, g, 1, -9)).point(lambda x: 255 if x else 0)
    blue_rows = 0
    for top, bottom, _, _ in pairs:
        inset = max(1, round((bottom-top)*.16))
        core = blue.crop((38, top+inset, 82, bottom-inset))
        if core.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)) >= 155:
            blue_rows += 1
    if blue_rows < len(pairs)-1:
        return []
    # Normalize slight asymmetry introduced by a soft-edged horizontal fade.
    half = round(width * median([r-l for l, r in zip(lefts, rights)]) / (2*_WIDTH))
    return [(width//2-half, round(a*height/h), width//2+half, round(b*height/h)) for a, b in zip(tops, bottoms)]


def _line(rows, width, height):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
        return
    parts = []
    for row in rows:
        if not isinstance(row, dict):
            return
        x, y, w, h = (row.get(k) for k in ("x", "y", "w", "h"))
        text = row.get("text")
        if (not isinstance(text, str) or not text.strip() or len(text) > 80
                or not all(type(v) is int for v in (x, y, w, h))
                or not (0 <= x < x+w <= width and 0 <= y < y+h <= height)
                or abs(y+h/2-height/2) > .26*height or h < height*.21):
            return
        parts.append((x, y, w, h, text.strip()))
    parts.sort()
    text, right = "", None
    for x, _, w, _, part in parts:
        if right is not None:
            if not -.12*height <= x-right <= height:
                return
            if text[-1].isascii() and part[0].isascii() and x-right > .10*height:
                text += " "
        text += part
        right = x+w
    left = parts[0][0]
    if abs((left+right-width)/2) > .10*width or not _LABEL.search(text):
        return
    top = min(p[1] for p in parts)
    bottom = max(p[1]+p[3] for p in parts)
    return dict(text=text, x=left, y=top, w=right-left, h=bottom-top)


def _finish_label(crop, white, row, read):
    """Retry missed, widely spaced glyphs without inventing punctuation."""
    from PIL import Image

    mask = white.point(lambda value: 255 if value >= 180 else 0)
    box = mask.getbbox()
    if not box:
        return row
    left, _, right, _ = box
    slack = max(3, crop.height//8)
    if (right-left > .9*crop.width  # A bright hover fill, not white lettering.
            or left >= row["x"]-slack and right <= row["x"]+row["w"]+slack
            or abs((left+right-crop.width)/2) > .10*crop.width):
        return row
    columns = bytes(mask.getprojection()[0])
    # Preserve the source coordinates. Only the retry image closes large gaps.
    gap = max(3, round(.18*crop.height))
    cuts = [(m.start()+gap, m.end()) for m in re.finditer(b"\0+", columns)
            if m.start() > left and m.end() < right and m.end()-m.start() > 1.5*gap]
    if not cuts or len(cuts) > 10:
        return
    removed = sum(b-a for a, b in cuts)
    retry = Image.new("RGB", (crop.width-removed, crop.height))
    dest = source = 0
    for end, start in cuts + [(crop.width, crop.width)]:
        retry.paste(crop.crop((source, 0, end, crop.height)), (dest, 0))
        dest += end-source
        source = start
    complete = _line(read(retry), *retry.size)
    if (complete and complete["x"] <= left+slack
            and complete["x"]+complete["w"] >= right-removed-slack):
        return dict(complete, x=left, w=right-left)


def read_bands(image, read) -> list[dict]:
    """OCR one label at a time, returning every source-space line or none."""
    try:
        return _read_bands(image, read)
    except (RuntimeError, OSError, ValueError):
        # Optional OCR language missing, worker timeout or malformed image.
        # Never return just the first choices of an incomplete menu.
        return []


def _read_bands(image, read):
    from PIL import ImageChops

    lines, labels = [], set()
    for left, top, right, bottom in bands(image):
        dx, dy = round(.115*(right-left)), max(1, round(.024*(bottom-top)))
        x, y = left+dx, top+dy
        crop = image.crop((x, y, right-dx, bottom-dy)).convert("RGB")
        r, g, b = crop.split()
        white = ImageChops.darker(ImageChops.darker(r, g), b)
        row = _line(read(crop), *crop.size)
        if row is None:
            ink = white.point(lambda value: min(255, max(0, (value-100)*2)))
            row = _line(read(ink.convert("RGB")), *crop.size)
        if row:
            row = _finish_label(crop, white, row, read)
        if row is None:
            return []
        label = "".join(unicodedata.normalize("NFKC", row["text"]).casefold().split())
        if label in labels or _MENU.match(label) or any(ord(c) < 32 for c in row["text"]):
            return []
        labels.add(label)
        lines.append(dict(row, x=row["x"]+x, y=row["y"]+y))
    return lines
