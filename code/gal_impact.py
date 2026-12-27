"""Conservative, non-executing signals from a bounded subset of KAG.

Public results contain only ordered menu hashes and explanations. No script,
label, flag, ending title or unreached line is returned or persisted here.
"""
from __future__ import annotations

from collections import defaultdict
import operator
import re
import unicodedata

from reading_book import digest


def _normal(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def key(options):
    return digest([_normal(s) for s in options])


def signal(kind, why, confidence="线索", source="脚本"):
    return dict(kind=kind, reason=why, confidence=confidence, source=source)


def _unknown():
    return signal("unknown", "入口、状态或控制流无法完整核对，暂不能判断。", "待验证")


# Match each attribute at the current offset. Never scan for a later plausible
# assignment inside an unterminated string. All accepted tag names are ASCII.
_TAG = re.compile(r"([A-Za-z_][A-Za-z_0-9]{0,47})(?=\s|$)")
_ATTR = re.compile(r'''\s+([a-zA-Z_]\w{0,47})\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'\[\]]+))(?=\s|$)''')
_LABEL = re.compile(r"\*([\w.-]{1,128})(?:\|.*)?")
_FLAG = r"((?:sf|f)\.[^\W\d]\w{0,63})"
_LITERAL = r"(true|false|0|[1-9][0-9]{0,6})"
_WRITE = re.compile(_FLAG + r"\s*=\s*" + _LITERAL + r"\s*;?")
_READ = re.compile(r"(!)?\s*" + _FLAG + r"(?:\s*(===|!==|==|!=|>=|<=|>|<)\s*" + _LITERAL + r")?")
_COMPARE = {"==": operator.eq, "===": operator.eq, "!=": operator.ne, "!==": operator.ne,
            ">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}
_BLOCKS = {"iscript": "endscript", "script": "endscript", "macro": "endmacro",
           "ignore": "endignore", "html": "endhtml"}
_FORMAT = {"r", "resetfont", "font", "locate", "position"}
_SAFE = _FORMAT | {"p", "l", "cm", "ct", "er", "wait", "wt", "playse", "playbgm", "bg", "image",
                  "layopt", "trans", "stopse", "stopbgm", "fadeoutbgm", "waitclick"}
_PRESENTATION = {"x", "y", "z", "width", "height", "size", "face", "font", "color", "bold", "italic",
                 "graphic", "opacity", "style", "hint", "left", "top", "layer", "page", "name",
                 "clickse", "enterse", "leavese", "color2", "autopos", "visible"}
_UNKNOWN = (":opaque", {})


def _command(s):
    m = _TAG.match(s)
    if not m:
        return _UNKNOWN
    name, attrs, pos = m[1].lower(), {}, m.end()
    if len(s) > 2048:
        return name, {":opaque": ""}
    while pos < len(s):
        attr = _ATTR.match(s, pos)
        if not attr or attr[1].lower() in attrs or len(attrs) >= 32:
            # Even with unsupported parameters a block is still a block.
            return (name, {":opaque": ""}) if name in _BLOCKS or name in ("if", "link", "glink") else _UNKNOWN
        value = next(v for v in attr.groups()[1:] if v is not None)
        attrs[attr[1].lower()] = value
        pos = attr.end()
    return name, attrs


def _pieces(s):
    if s.startswith("@"):
        yield _command(s[1:].strip())
        return
    pos = 0
    while pos < len(s):
        start = s.find("[", pos)
        if start == -1:
            start = len(s)
        if s[pos:start].strip():
            yield ":text", {"text": s[pos:start].strip()}
        if start == len(s):
            return
        end = s.find("]", start + 1)
        if end == -1:
            yield ":incomplete", {}
            return
        if "[" in s[start + 1:end]:
            # Escaped brackets, array access, multi-line and malformed tags
            # must never be downgraded to harmless dialogue.
            head = _TAG.match(s, start + 1)
            if head and (head[1].lower() in _BLOCKS or head[1].lower() == "if"):
                yield head[1].lower(), {":opaque": ""}
            else:
                yield _UNKNOWN
            return
        yield _command(s[start + 1:end].strip())
        pos = end + 1


def _parse(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.count("\n") > 50000:
        raise ValueError("脚本行数过多，请分批选用。")
    rows, labels = [], {}
    block, depth = None, 0
    for raw in text.split("\n"):
        s = raw.strip()
        if not s or s.startswith(";"):
            continue
        if len(s) > 16384:
            raise ValueError("脚本单行过长，请分段选用。")
        if block:
            if s.lower() in ("@" + block, "[" + block + "]"):
                block = None
            continue
        if s.startswith("*"):
            label = _LABEL.fullmatch(s)
            if label:
                name = label[1]
                labels[name] = None if depth or name in labels else len(rows)
            rows.append((":label", {}) if label and not depth else _UNKNOWN)
        else:
            for name, attrs in _pieces(s):
                if name == ":incomplete":
                    # Later lines might still be inside a tag or script.
                    # A partial file cannot establish label uniqueness.
                    return [], {}
                if name in _BLOCKS:
                    block = _BLOCKS[name]
                    rows.append(_UNKNOWN)
                    break
                if name == "if":
                    depth += 1
                    rows.append(("if", attrs) if depth == 1 else _UNKNOWN)
                elif name == "endif":
                    depth = max(0, depth - 1)
                    rows.append(_UNKNOWN)
                elif depth or name in ("else", "elsif"):
                    rows.append(_UNKNOWN)
                else:
                    rows.append((name, attrs))
                if len(rows) > 50000:
                    raise ValueError("脚本指令过多，请分批选用。")
        if len(rows) > 50000:
            raise ValueError("脚本指令过多，请分批选用。")
    return rows, labels


def _static(attrs):
    return not any(k in (":opaque", "cond", "exp", "call", "target") or k.startswith("on") or k.endswith("exp")
                   or v.lstrip().startswith(("&", "%")) for k, v in attrs.items())


def _menus(rows):
    group, blocked = [], False
    i = 0
    while i < len(rows):
        tag, attrs = rows[i]
        i += 1
        if tag in ("s", "stop", ":label"):
            if tag != ":label" and 2 <= len(group) <= 32 and all(g[0] for g in group):
                yield group, blocked or bool(attrs)
            group, blocked = [], False
        elif tag in ("glink", "link"):
            name = attrs.get("text")
            if tag == "link":
                if i + 1 < len(rows) and rows[i][0] == ":text" and rows[i + 1] == ("endlink", {}):
                    name = rows[i][1]["text"]
                    i += 2
                else:
                    blocked = True
            if not name or len(name) > 300 or not name.strip() or name.lstrip().startswith(("&", "%")):
                blocked = True
                name = None
            if len(group) < 33:
                group.append((name, attrs))
        elif group and (tag not in _FORMAT or not _static(attrs)):
            blocked = True


def _target(attrs, labels, menu=False):
    if menu:
        if attrs.keys() - (_PRESENTATION | {"target", "text"}):
            return None
        if any(v.lstrip().startswith(("&", "%")) for v in attrs.values()):
            return None
    elif attrs.keys() != {"target"}:
        return None
    target = attrs.get("target", "")
    return labels.get(target[1:]) if target.startswith("*") else None


def _assignment(attrs):
    if attrs.keys() == {"exp"}:
        return _WRITE.fullmatch(attrs["exp"].strip())
    return None


def _walk(rows, labels, start, budget):
    """Follow straight lines and local unconditional jumps. A cycle is not a join."""
    seen, trail, pos = set(), [], start
    for _ in range(800):
        if pos is None or not 0 <= pos < len(rows):
            break
        if pos in seen:
            return None
        if budget[0] <= 0:
            raise ValueError("可追踪路径过多，请分批分析。")
        budget[0] -= 1
        seen.add(pos)
        tag, attrs = rows[pos]
        trail.append(pos)
        if tag == "jump":
            pos = _target(attrs, labels)
        elif (tag in (":text", ":label") or (tag in _SAFE and _static(attrs))
              or (tag == "eval" and _assignment(attrs))):
            pos += 1
        else:
            break
    else:
        return None
    return trail


def _literal(s):
    return s == "true" if s in ("true", "false") else int(s)


def _distinguishes(expr, writes, diff):
    """Only positive evidence when known constants produce opposite branches."""
    read = _READ.fullmatch(expr.strip())
    if not read:
        return False
    negate, flag, op, rhs = read.groups()
    if flag not in diff or any(flag not in flags for flags in writes) or (negate and op):
        return False
    values = [_literal(flags[flag]) for flags in writes]
    if len({type(v) for v in values}) != 1:
        return False
    if not op:
        return len({bool(v) for v in values}) > 1
    test = _literal(rhs)
    if type(test) is not type(values[0]):
        return False
    return len({_COMPARE[op](v, test) for v in values}) > 1


def _trace(rows, labels, menu, budget):
    starts = [_target(attrs, labels, menu=True) for _, attrs in menu]
    if None in starts or len(set(starts)) != len(starts):
        return _unknown()
    paths = [_walk(rows, labels, pos, budget) for pos in starts]
    if not all(paths):
        return _unknown()
    shared = set.intersection(*(set(path) for path in paths))
    if not shared:
        if (all(rows[p[-1]][0] in ("close", "gotostart") and not rows[p[-1]][1] for p in paths)
                and len({p[-1] for p in paths}) > 1):
            return signal("route", "路径分别抵达不同的结束指令。建议分开留档，是否为不同结局仍需实测。", "较强")
        return _unknown()
    join = next(p for p in paths[0] if p in shared)
    if rows[join][0] != ":label":
        return _unknown()
    arms = [path[:path.index(join)] for path in paths]
    distances = [sum(rows[p][0] == ":text" for p in arm) for arm in arms]
    writes = []
    for arm in arms:
        flags = {}
        for p in arm:
            if rows[p][0] == "eval":
                match = _assignment(rows[p][1])
                if not match:
                    return _unknown()
                flags[match[1]] = match[2]
        writes.append(flags)
    variables = set().union(*(flags.keys() for flags in writes))
    diff = {var for var in variables if len({f.get(var) for f in writes}) > 1}
    if diff:
        # The shared portion is already bounded and stops at the first opaque
        # operation. Do not follow either arm of a dynamic condition.
        for p in paths[0][paths[0].index(join):]:
            tag, attrs = rows[p]
            if tag == "eval":
                match = _assignment(attrs)
                if not match:
                    break
                diff.discard(match[1])
                continue
            elif tag == "if" and attrs.keys() == {"exp"}:
                expr = attrs["exp"]
            elif (tag == "jump" and attrs.keys() == {"cond", "target"}
                  and _target({"target": attrs["target"]}, labels) is not None):
                expr = attrs["cond"]
            else:
                continue
            if _distinguishes(expr, writes, diff):
                return signal("later", "分支写入不同状态，汇合后的条件会得到不同结果。实际剧情差异仍需确认。", "较强")
        return signal("unknown", "分支写入的状态不同，尚未确认会改变后续条件，建议保留存档。", "待验证")
    if max(distances) <= 12:
        return signal("short", f"最长分支在 {max(distances)} 段文字内汇合，未见分支间不同的持久赋值。仅限可追踪的脚本片段。", "较强")
    return signal("unknown", "已找到汇合点，但中间差异较长，暂不判为短期选项。", "待验证")


def analyze(texts):
    """An exact menu must occur only once across all selected scripts."""
    out, size, total, budget = {}, 0, 0, [500000]
    for i, text in enumerate(texts, 1):
        if not isinstance(text, str) or i > 256 or size + len(text) > 8 * 1024 * 1024:
            raise ValueError("请分批分析，每批最多 256 份明文、合计 8,388,608 个字符。")
        size += len(text)
        rows, labels = _parse(text)
        total += len(rows)
        if total > 200000:
            raise ValueError("脚本指令总数过多，请分批分析。")
        for menu, blocked in _menus(rows):
            names = [name for name, _ in menu]
            k = key(names)
            if k in out:
                out[k] = signal("unknown", "同组选项在多处出现，不能确定对应的位置。", "待验证")
                continue
            if len(out) >= 500:
                raise ValueError("单批最多检查 500 组选项。")
            ambiguous = blocked or len({_normal(s) for s in names}) != len(names)
            out[k] = _unknown() if ambiguous else _trace(rows, labels, menu, budget)
    return out


def _merge(groups):
    """Consume child sets small-to-large, avoiding copies at every ancestor."""
    if not groups:
        return set()
    base = max(groups, key=len)
    for group in groups:
        if group is not base:
            base.update(group)
    return base


def played(nodes):
    """Compare actual recorded paths. The book emits parents before children."""
    children = defaultdict(list)
    for node in nodes:
        if node["parent"] is not None:
            children[node["parent"]].append(node)
    result, endings = {}, {}
    for n in reversed(nodes):
        arms = children[n["id"]]
        branches = defaultdict(list)
        for child in arms:
            branches[child["via"]].append(endings.pop(child["id"], set()))
        observed = [v for group in branches.values() if (v := _merge(group))]
        if n["kind"] == "choice":
            if any(a.isdisjoint(b) for i, a in enumerate(observed) for b in observed[i + 1:]):
                result[n["id"]] = signal("route", "至少两个选项下记录了不同的结局。后续选择也可能参与，尚不能单独归因。", "线索", "游玩对照")
            elif (len(branches) >= 2 and all(c["kind"] == "choice" for c in arms)
                  and len({key(c["options"]) for c in arms}) == 1):
                result[n["id"]] = signal("unknown", "多次游玩的下一个选择点相同。可能很快汇合，仍不能排除隐藏状态。", "待验证", "游玩对照")
        titles = _merge(observed)
        if n["kind"] == "end":
            titles.add(_normal(n["title"]))
        endings[n["id"]] = titles
    return result
