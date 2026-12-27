"""Conservative, local choice detection from one visible OCR region.

No outcome is derived from the cursor, highlighting or a subsequent line.
The caller validates any selection evidence separately from text detection.
"""
from __future__ import annotations

from math import isfinite
import re
import unicodedata

_JA = re.compile(r"[ぁ-ゖァ-ヺ一-鿿々]")
_MENU = re.compile(
    r"セーブ|ロード|バックログ|クイック|コンフィグ|メニュー|設定|環境設定|"
    r"ゲーム終了|ゲームを終了|タイトル|メッセージ速度|スキップ|オートモード|"
    r"音量|音声|ギャラリー|オプション|回想|鑑賞|フルスクリーン|ウィンドウ|"
    r"はじめから|始めから|最初から|つづきから|続きから|スタート|コンティニュー|"
    r"データ読込|データを読|おまけ|エクストラ|プレイ開始|新しく始める|"
    r"^([は始]じめる|終了|戻る|キャンセル|読込|保存|再開|閉じる|やめる|"
    r"操作方法|音楽|サウンド|システム|ヘルプ|スタッフ|章選択|シーン選択|"
    r"保存游戏|读取游戏|开始游戏|退出游戏|游戏设置|newgame|continue|"
    r"start|save|load|config|menu|options?|quit|exit|extra|gallery|back)$", re.I)
_PROMPT = re.compile(r"(?:どうする|どちらにする|どこへ行く|選んでください|選択してください)[?。]?")
_CURSOR = re.compile(r"^[▶▷►→➤◆◇●○❯≫＞>]+[\s　]*")
_PROSE = re.compile(r"[「」『』【】。!！?？…、，,：:\r\n]|[.]{2}|[.．]$")


def _key(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _bands(boxes):
    """Rejoin close fragments of a single option. Never join across columns."""
    rows = []
    for x, y, w, h, text in sorted(boxes, key=lambda b: b[1] + b[3] / 2):
        if rows:
            prior = rows[-1][0]
            overlap = min(prior[1]+prior[3], y+h) - max(prior[1], y)
            if overlap >= .55 * min(prior[3], h):
                rows[-1].append((x, y, w, h, text))
                continue
        rows.append([(x, y, w, h, text)])
    result = []
    for fragments in rows:
        fragments.sort()
        x, y, w, h, text = fragments[0]
        right = x + w
        for left, _, w2, h2, part in fragments[1:]:
            if not -.25 * h < left-right < 1.2 * h or not .6*h <= h2 <= 1.6*h:
                return []
            right = left+w2
            text += part
        result.append((x, y, right-x, h, text))
    return result


def candidates(lines, width: int, height: int) -> list[str]:
    """Return 2–8 strings in screen order or [] for an uncertain layout."""
    if not all(type(v) is int and v > 0 for v in (width, height)):
        return []
    boxes = []
    for n, box in enumerate(lines):
        if n >= 40 or not isinstance(box, dict):
            return []
        x, y, w, h = (box.get(k) for k in ("x", "y", "w", "h"))
        text = box.get("text")
        if not isinstance(text, str) or len(text) > 120 or not all(
                type(v) in (float, int) and isfinite(v) for v in (x, y, w, h)):
            return []
        if not (0 <= x < x+w <= width and 0 <= y < y+h <= height):
            return []
        text = _CURSOR.sub("", text.strip())
        if not text:
            continue
        if _MENU.search(_key(text)):
            return []
        if h < 8:
            continue
        boxes.append((x, y, w, h, text))

    rows = []
    for x, y, w, h, text in _bands(boxes):
        key = _key(text)
        if not rows and _PROMPT.fullmatch(key):
            continue
        if (_MENU.search(key) or _PROSE.search(text) or len(text) > 40
                or any(ord(c) < 32 for c in text) or not _JA.search(text)
                or w > .78*width or not .30 <= (x+w/2)/width <= .70):
            return []
        rows.append((x, y+h/2, w, h, text))

    texts = [r[4] for r in rows]
    if not 2 <= len(rows) <= 8 or len(set(map(_key, texts))) != len(texts):
        return []
    lefts, centers, widths, heights, _ = zip(*rows)
    cap = max(heights)
    if cap > min(heights)*1.55 or not .24 <= (centers[0]+centers[-1])/(2*height) <= .76:
        return []
    mids = [x+w/2 for x, w in zip(lefts, widths)]
    middle = (min(lefts)+max(x+w for x, w in zip(lefts, widths)))/2
    if abs(middle-width/2) > .115*width:
        return []
    if (max(mids)-min(mids) > max(.055*width, .7*cap)
            and max(lefts)-min(lefts) > max(.025*width, .5*cap)):
        return []
    gaps = [b-a for a, b in zip(centers, centers[1:])]
    # Wrapped prose usually has a baseline pitch near one character height.
    if min(gaps) < 1.65*cap or max(gaps) > min(7*cap, 1.45*min(gaps)):
        return []
    return texts


class Stable:
    """Emit one candidate per stable display; tolerate one missing OCR frame."""

    def __init__(self):
        self.last = self.current = ()
        self.since = self.when = 0.
        self.empty = 0

    def feed(self, options, when: float) -> list[str] | None:
        if when < self.when or when-self.when > 2:
            self.current = ()
        self.when = when
        if not options:
            self.current = ()
            self.empty += 1
            if self.empty >= 2:
                self.last = ()
            return None
        self.empty = 0
        key = tuple(map(_key, options))
        if key != self.current:
            self.current, self.since = key, when
        elif key != self.last and when-self.since >= .30:
            self.last = key
            return list(options)
        return None


def journal(items) -> tuple[list[str], int | None] | None:
    """A complete, observed list only. Preserve original text and array order."""
    # Unlike OCR, a journal supplies the full list without a layout guess.
    if not isinstance(items, list) or not 2 <= len(items) <= 32:
        return None
    options, selected = [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or type(item.get("selected", False)) is not bool:
            return None
        text = item.get("text")
        if (not isinstance(text, str) or not text.strip() or len(text) > 300
                or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", text)):
            return None
        options.append(text)
        if item.get("selected"):
            selected.append(index)
    return options, selected[0] if len(selected) == 1 else None
