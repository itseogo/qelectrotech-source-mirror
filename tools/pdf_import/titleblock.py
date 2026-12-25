# Copyright 2006-2026 The QElectroTech Team
# This file is part of QElectroTech.
#
# QElectroTech is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 2 of the License, or
# (at your option) any later version.
#
# QElectroTech is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with QElectroTech.  If not, see <http://www.gnu.org/licenses/>.
"""The title block of a folio, read back from the PDF.

QElectroTech draws a title block below a transform of its own, from its
top left corner (TitleBlockTemplate::render()): the outline, then each
cell as a rectangle, a text cell's string being " label: value" when the
cell shows its label, else " value", the value's variables (%author,
%{title}...) replaced by the folio's fields. The PDF shows the strings,
not which of their words were a variable.

A template of the collection (titleblocks/) is recognised by its cells:
the widths of its columns follow from the width of the title block
(columnsWidth(): pixels, a share of the whole, a share of what is left),
its rows are pixels. Where its cells are those drawn, each text cell's
string is compared with its value: a value holding one variable gives
that variable, read from the string. Where no template fits, a string
"label: value" whose label names a field of a template of the collection
gives that field.
"""

import os
import re
import xml.etree.ElementTree as ET

import pdf_reader as R

# the folio fields the scripting API sets (set_folio), by the variable
# naming them in a template; "folio" and "date" are read apart
FIELDS = {"author": "author", "title": "title", "filename": "filename", "plant": "plant",
          "locmach": "locmach", "indexrev": "indexrev"}
# variables QElectroTech computes itself: nothing to read back
COMPUTED = {"folio-id", "folio-total", "previous-folio-num", "next-folio-num",
            "folio_designation", "folio_group", "folio_subgroup", "version", "auto_page_num",
            "projectpath", "projectfilename", "projecttitle", "saveddate", "savedtime",
            "savedfilename", "savedfilepath", "saveddate-eu", "saveddate-us"}
VARIABLE = re.compile(r"%\{([^}]+)\}|%([A-Za-z_][\w-]*)")
TOLERANCE = 0.6         # px between a cell drawn and a cell of a template
# the longest string a cell may have to be read; a longer one matches no
# template. The match itself (_shortest()) takes a time proportional to
# the length times the number of fixed texts of the value, so this is a
# second guard: it keeps a hostile PDF's cell out of the fields and of
# the open questions. The longest cell of the 27 examples has 153
# characters.
MAX_CELL_TEXT = 500
# a template larger than this is not read: the largest shipped one, with
# its logos, has 448679 bytes
MAX_TEMPLATE_BYTES = 4 * 1024 * 1024


class Cell:
    __slots__ = ("row", "col", "rowspan", "colspan", "kind", "name", "values", "labels",
                 "show_label")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))


class Template:
    """A title block template of a collection: @p name as QElectroTech
    names it (its file's name), its columns and rows, its cells."""

    def __init__(self, name, xml):
        self.name = name
        root = ET.fromstring(xml)
        grid = root.find("grid")
        self.columns = []
        for c in (grid.get("cols") or "").split(";"):
            c = c.strip()
            if not c:
                continue
            if c.endswith("px"):
                self.columns.append(("px", int(float(c[:-2]))))
            elif c.startswith("t") and c.endswith("%"):
                self.columns.append(("total", int(float(c[1:-1]))))
            elif c.startswith("r") and c.endswith("%"):
                self.columns.append(("rest", int(float(c[1:-1]))))
            else:
                self.columns.append(("px", int(float(c))))
        self.rows = [int(float(r)) for r in (grid.get("rows") or "").split(";") if r.strip()]
        self.cells = []
        for e in grid:
            if e.tag not in ("field", "logo"):
                continue
            values = [(t.text or "") for t in e.iter("translation") if _under(e, "value", t)]
            labels = [(t.text or "").strip() for t in e.iter("translation") if _under(e, "label", t)]
            self.cells.append(Cell(row=int(e.get("row", 0)), col=int(e.get("col", 0)),
                                   rowspan=int(e.get("rowspan") or 0),
                                   colspan=int(e.get("colspan") or 0),
                                   kind=e.tag, name=e.get("name"), values=values,
                                   labels=[x for x in labels if x],
                                   show_label=e.get("displaylabel") == "true"))

    @property
    def height(self):
        return sum(self.rows)

    def widths(self, total):
        """TitleBlockTemplate::columnsWidth()."""
        out = [0] * len(self.columns)
        fixed, relative = 0, []
        for i, (kind, v) in enumerate(self.columns):
            if kind == "px":
                out[i] = v
                fixed += v
            elif kind == "total":
                out[i] = _qround(total * v / 100.0)
                relative.append(i)
                fixed += out[i]
        rest, rel_sum = total - fixed, 0
        for i, (kind, v) in enumerate(self.columns):
            if kind == "rest":
                out[i] = _qround(rest * v / 100.0)
                relative.append(i)
                rel_sum += out[i]
        if relative:
            diff = total - fixed - rel_sum
            if diff and abs(diff) <= len(relative) * 0.5:
                share = 1 if diff > 0 else -1
                while diff:
                    for i in relative:
                        out[i] += share
                        diff -= share
                        if not diff:
                            break
        return out

    def rects(self, total):
        """[(x, y, w, h, Cell)]: the cells QElectroTech draws at the width
        @p total, spanned cells and cells of no kind left out."""
        widths = self.widths(total)
        cols, rows = len(widths), len(self.rows)
        covered = set()
        for c in self.cells:
            for i in range(c.col, min(cols, c.col + 1 + c.colspan)):
                for j in range(c.row, min(rows, c.row + 1 + c.rowspan)):
                    if (i, j) != (c.col, c.row):
                        covered.add((i, j))
        out = []
        for c in self.cells:
            if (c.col, c.row) in covered or c.col >= cols or c.row >= rows:
                continue
            x, y = sum(widths[:c.col]), sum(self.rows[:c.row])
            w = sum(widths[c.col:min(cols, c.col + 1 + c.colspan)])
            h = sum(self.rows[c.row:min(rows, c.row + 1 + c.rowspan)])
            out.append((x, y, w, h, c))
        return out


def _under(field, tag, translation):
    part = field.find(tag)
    return part is not None and any(t is translation for t in part.iter("translation"))


def _qround(v):
    return int(v + 0.5) if v >= 0 else -int(-v + 0.5)


def templates(folder, skipped=None):
    """The templates of the collection in @p folder (titleblocks/); each
    one not read is added to @p skipped as (file name, why).

    A template with a document type or entities is not read: QElectroTech
    writes none (TitleBlockTemplate::saveToXmlFile()), and expat, which
    ElementTree uses, expands internal entities. Expat 2.4 and later stop
    an expansion out of proportion with the input, but a Python may be
    linked with an older expat."""
    out = []
    if not folder or not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".titleblock"):
            continue
        path = os.path.join(folder, name)
        why = None
        try:
            if os.path.getsize(path) > MAX_TEMPLATE_BYTES:
                why = f"larger than {MAX_TEMPLATE_BYTES} bytes"
            else:
                with open(path, "rb") as f:
                    data = f.read(MAX_TEMPLATE_BYTES + 1)
                if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
                    why = "it declares a document type or entities"
                else:
                    out.append(Template(name[:-len(".titleblock")], data.decode("utf-8")))
        except (OSError, ET.ParseError, ValueError) as e:
            why = f"not read: {e}"
        if why and skipped is not None:
            skipped.append((name, why))
    return out


def default_folder(common_elements):
    """titleblocks/ beside the common collection of elements, as in the
    source tree and in an installation."""
    env = os.environ.get("QET_COMMON_TBT_DIR")
    if env:
        return env
    if not common_elements:
        return ""
    return os.path.join(os.path.dirname(os.path.normpath(common_elements)), "titleblocks")


# -- the drawing ----------------------------------------------------------------
class Drawn:
    """A title block as the PDF draws it: its size, its cells and its
    texts, in its own coordinates (from its top left corner)."""

    def __init__(self, width, height, rects, texts):
        self.width, self.height, self.rects, self.texts = width, height, rects, texts


def drawn(paths, texts):
    """The Drawn title block of the @p paths symbol_match left as the
    title block's, with the @p texts (TextItems) drawn there; None when
    they show no outline."""
    rects = set()
    back = None
    for p in paths:
        try:
            inv = R.inverse(p.ctm)
        except R.PdfError:
            continue
        for start, segs, closed in _local(inv, p.subpaths):
            pts = [start] + [s[-1] for s in segs]
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            if len(pts) >= 4 and all(s[0] == "L" for s in segs) and _axis_box(pts):
                rects.add((round(min(xs), 1), round(min(ys), 1),
                           round(max(xs) - min(xs), 1), round(max(ys) - min(ys), 1)))
                if back is None:
                    back = inv
    if not rects or back is None:
        return None
    outline = max(rects, key=lambda r: r[2] * r[3])
    if abs(outline[0]) > 1 or abs(outline[1]) > 1:
        return None
    local = []
    for t in texts:
        # the middle of its baseline: a text starts on the edge of its cell
        ox, oy = R.apply(back, *t.origin)
        ex, ey = R.apply(back, *(t.end or t.origin))
        local.append(((ox + ex) / 2, (oy + ey) / 2, (t.text or "").strip()))
    return Drawn(outline[2], outline[3], rects - {outline}, local)


def _local(inv, subpaths):
    """(start, [segments], closed) of PathItem subpaths through @p inv."""
    out = []
    for sp in subpaths:
        start = R.apply(inv, *sp.start)
        segs = [(seg[0],) + tuple(R.apply(inv, *q) for q in seg[1:]) for seg in sp.segments]
        if sp.closed and segs and segs[-1][-1] != start:
            segs.append(("L", segs[-1][-1], start))
        out.append((start, segs, sp.closed))
    return out


def _axis_box(pts):
    for a, b in zip(pts, pts[1:]):
        if abs(a[0] - b[0]) > 0.05 and abs(a[1] - b[1]) > 0.05:
            return False
    return True


def recognise(templates_, d):
    """(Template, share of its cells drawn) of the template drawn as @p d,
    or (None, best share) when none is drawn so: every cell of the
    template drawn, and every cell drawn a cell of the template."""
    best, best_share = None, 0.0
    for t in templates_:
        if abs(t.height - d.height) > TOLERANCE:
            continue
        cells = [r[:4] for r in t.rects(int(round(d.width)))]
        if not cells:
            continue
        found = sum(1 for c in cells if any(_same(c, r) for r in d.rects))
        explained = sum(1 for r in d.rects if any(_same(c, r) for c in cells))
        share = min(found / len(cells), explained / len(d.rects) if d.rects else 1.0)
        if share > best_share:
            best, best_share = t, share
    if best is not None and best_share >= 0.999:
        return best, best_share
    return None, best_share


def _same(a, b):
    return all(abs(u - v) <= TOLERANCE for u, v in zip(a, b))


# -- the fields -----------------------------------------------------------------
def _pieces(value):
    """([fixed texts], [variable names]) of a cell's value: one fixed text
    more than variables, the first before the first variable, the last
    after the last one (either may be empty)."""
    fixed, names, last = [], [], 0
    for m in VARIABLE.finditer(value):
        fixed.append(value[last:m.start()])
        names.append(m.group(1) or m.group(2))
        last = m.end()
    fixed.append(value[last:])
    return fixed, names


def _shortest(fixed, text):
    """The values of the variables, each as short as it can be in turn,
    when @p text reads as the value whose fixed texts are @p fixed; None
    when it does not. A value has no line break.

    This is what a regular expression with (.*?) for each variable gives,
    without its backtracking: each fixed text is looked for from the
    left, where it first occurs. A later place can only make the next
    value longer, so if the first fails every later one fails too; the one
    exception is a fixed text holding a line break, whose place the first
    line break then fixes. The time is the length of @p text times the
    number of fixed texts."""
    if len(fixed) == 1:
        return () if text == fixed[0] else None
    if not text.startswith(fixed[0]) or not text.endswith(fixed[-1]):
        return None
    cur, end = len(fixed[0]), len(text) - len(fixed[-1])
    if end < cur:
        return None
    values = []
    for part in fixed[1:-1]:
        nl = text.find("\n", cur)
        nl = len(text) if nl < 0 else nl
        k = part.find("\n")
        if k < 0:
            at = text.find(part, cur, min(nl, end))
        else:
            at = nl - k
            if at < cur or at + len(part) > end or not text.startswith(part, at):
                at = -1
        if at < 0:
            return None
        values.append(text[cur:at])
        cur = at + len(part)
    if text.find("\n", cur, end) >= 0:
        return None
    values.append(text[cur:end])
    return tuple(values)


def _longest(fixed, text):
    """As _shortest(), each value as long as it can be in turn, as (.*)
    gives: the same search from the right."""
    back = _shortest([part[::-1] for part in reversed(fixed)], text[::-1])
    return None if back is None else tuple(v[::-1] for v in reversed(back))


def _strip_label(text, cell):
    """The value part of a cell's string: after "label:" when the cell
    shows its label (in the language QElectroTech ran in, which may be
    none of the template's: then up to the first colon)."""
    if not cell.show_label or not cell.labels:
        return text
    for label in cell.labels:
        if text.startswith(label + ":"):
            return text[len(label) + 1:].strip()
    head, colon, rest = text.partition(":")
    if colon and 0 < len(head) <= 40:
        return rest.strip()
    return None


def read_cells(template, d):
    """({variable: value} read for sure, [(variable, string)] read
    unsure, [string] of cells whose string their value does not give)
    from the texts of the Drawn @p d, of the @p template. A string the
    template cannot have drawn means another template drawn alike (one
    of a project, copied and changed)."""
    sure, unsure, odd = {}, [], []
    by_cell = {}
    rects = template.rects(int(round(d.width)))
    for x, y, s in d.texts:
        for cx, cy, cw, ch, cell in rects:
            if cell.kind == "field" and cx <= x <= cx + cw and cy <= y <= cy + ch + 1:
                by_cell.setdefault(id(cell), (cell, []))[1].append(s)
                break
        else:
            odd.append(s)
    for cell, strings in by_cell.values():
        text = " ".join(strings).strip()
        if len(text) > MAX_CELL_TEXT:
            odd.append(text)        # no template draws it: none is matched
            continue
        rest = _strip_label(text, cell)
        read = False
        for value in cell.values or [""]:
            fixed, names = _pieces(value.strip())
            if rest is None:
                break
            shortest = _shortest(fixed, rest)
            if shortest is None:
                continue
            read = True
            if len(names) > 1 and _longest(fixed, rest) != shortest:
                unsure.extend((n, rest) for n in names)
                break
            for n, v in zip(names, shortest):
                v = v.strip()
                if n in sure and sure[n] != v:
                    unsure.append((n, v))
                elif v:
                    sure[n] = v
            break
        if not read:
            odd.append(text)
    return sure, unsure, odd


# Additional multilingual label aliases (German, English, French) for
# custom title blocks not matching a collection template.
EXTRA_LABELS = {
    "author": "author", "autor": "author", "ersteller": "author",
    "bearbeiter": "author", "gezeichnet": "author", "zeichner": "author",
    "auteur": "author", "dessinateur": "author", "drawn by": "author",
    "created by": "author",
    "title": "title", "titel": "title", "bezeichnung": "title",
    "blattname": "title", "blattbezeichnung": "title", "planteil": "title",
    "titre": "title", "folio title": "title", "sheet title": "title",
    "file": "filename", "filename": "filename", "datei": "filename",
    "dateiname": "filename", "fichier": "filename",
    "plant": "plant", "anlage": "plant", "projekt": "plant",
    "project": "plant", "installation": "plant", "bauvorhaben": "plant",
    "loc": "locmach", "location": "locmach", "ort": "locmach",
    "einbauort": "locmach", "localisation": "locmach",
    "rev": "indexrev", "revision": "indexrev", "index": "indexrev",
    "änderungsindex": "indexrev", "stand": "indexrev", "indice": "indexrev",
    "folio": "folio", "blatt": "folio", "seite": "folio",
    "page": "folio", "sheet": "folio",
    "date": "date", "datum": "date", "erstell datum": "date",
    "erstelldatum": "date", "änderungsdatum": "date", "änderung datum": "date",
}

SPACE_PREFIX_LABELS = {
    "datei": "filename", "file": "filename", "fichier": "filename",
}

_DATE_OR_NAV = re.compile(
    r"^(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2}|\d+\s*/\s*\d+|\d+|"
    r"(nächstes|vorheriges|next|previous|gesamt|total|blatt|seite|folio|page)\b.*)$",
    re.I,
)


def _norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def _label_votes(templates_):
    votes = {}
    for t in templates_:
        for c in t.cells:
            for value in c.values:
                _, names = _pieces(value.strip())
                if len(names) == 1 and value.strip() in (f"%{names[0]}", f"%{{{names[0]}}}"):
                    for lab in set(x.lower() for x in c.labels):
                        votes.setdefault(lab, {}).setdefault(names[0], 0)
                        votes[lab][names[0]] += 1
    return votes


def _resolve_label(label, votes):
    key = _norm(label).rstrip(":").strip().lower()
    count = votes.get(key)
    if count:
        ranked = sorted(count.items(), key=lambda kv: -kv[1])
        if len(ranked) > 1 and ranked[0][1] * 2 <= sum(count.values()):
            return None, [n for n, _ in ranked]
        return ranked[0][0], []
    if key in EXTRA_LABELS:
        return EXTRA_LABELS[key], []
    return None, []


def read_labels(templates_, texts):
    """({variable: value} read for sure, [(variable, string)] unsure)
    from @p texts (strings) of a title block no template fits: a string
    "label: value" whose label, in the templates of the collection (or
    common multilingual aliases), names a field."""
    votes = _label_votes(templates_)
    sure, unsure = {}, []
    for raw in texts:
        s = _norm(raw)
        if not s or len(s) > MAX_CELL_TEXT:
            continue
        head, colon, value = s.partition(":")
        field, ambiguous = (None, [])
        if colon:
            value = value.strip()
            if value:
                field, ambiguous = _resolve_label(head, votes)
        if not field and not ambiguous:
            parts = s.split(" ", 1)
            if len(parts) == 2 and parts[0].lower() in SPACE_PREFIX_LABELS and parts[1].strip():
                field = SPACE_PREFIX_LABELS[parts[0].lower()]
                value = parts[1].strip()
        if ambiguous:
            unsure.extend((n, value) for n in ambiguous)
            continue
        if not field or not value:
            continue
        if field in sure and sure[field] != value:
            unsure.append((field, value))
        else:
            sure[field] = value
    return sure, unsure


def read_custom_cells(templates_, d):
    """Read fields from a Drawn custom title block @p d using both
    inline labels (read_labels) and adjacent label-cell -> value-cell
    pairs. Returns (sure, unsure, unexplained_cells) where
    unexplained_cells maps relative cell key (rx, ry, rw, rh) -> (text, area)."""
    votes = _label_votes(templates_)
    cells = []
    used_texts = set()
    for r in sorted(d.rects, key=lambda r: (round(r[1], 1), round(r[0], 1))):
        rx, ry, rw, rh = r
        parts = []
        for idx, (x, y, s) in enumerate(d.texts):
            if idx in used_texts:
                continue
            if rx - 1 <= x <= rx + rw + 1 and ry - 1 <= y <= ry + rh + 1:
                parts.append(s)
                used_texts.add(idx)
        text = _norm(" ".join(parts))
        if text:
            cells.append((r, text))
    # Fallback: if no cell rectangles captured texts, just run read_labels
    if not cells:
        sure, unsure = read_labels(templates_, [s for _, _, s in d.texts])
        return sure, unsure, {}

    sure, unsure = {}, []
    explained = set()

    def record(field, val):
        if field in sure and sure[field] != val:
            unsure.append((field, val))
        elif val:
            sure[field] = val

    # 1. Inline label: value or space-prefix labels inside a single cell
    for i, (_, text) in enumerate(cells):
        s_one, u_one = read_labels(templates_, [text])
        if s_one or u_one:
            explained.add(i)
            for k, v in s_one.items():
                record(k, v)
            unsure.extend(u_one)

    # 2. Adjacent label-only cell -> value cell (right neighbour, else below)
    for i, ((rx, ry, rw, rh), text) in enumerate(cells):
        if i in explained:
            continue
        field, ambiguous = _resolve_label(text, votes)
        if not field or ambiguous:
            continue
        # Right neighbour in the same row band
        best_j, best_dist = None, None
        for j, ((nx, ny, nw, nh), ntext) in enumerate(cells):
            if j == i or j in explained:
                continue
            nf, _ = _resolve_label(ntext, votes)
            if nf:
                continue
            if field not in ("date", "folio") and (_DATE_OR_NAV.match(ntext) or ":" in ntext):
                continue
            same_row = abs((ry + rh / 2) - (ny + nh / 2)) <= max(rh, nh) * 0.45
            if same_row and nx >= rx + rw - 2:
                dist = nx - (rx + rw)
                if dist <= max(rw, nw) * 1.5 and (best_dist is None or dist < best_dist):
                    best_j, best_dist = j, dist
        # Else neighbour directly below in the same column band
        if best_j is None:
            for j, ((nx, ny, nw, nh), ntext) in enumerate(cells):
                if j == i or j in explained:
                    continue
                nf, _ = _resolve_label(ntext, votes)
                if nf:
                    continue
                same_col = abs((rx + rw / 2) - (nx + nw / 2)) <= max(rw, nw) * 0.45
                if same_col and ny >= ry + rh - 2:
                    dist = ny - (ry + rh)
                    if dist <= max(rh, nh) * 1.5 and (best_dist is None or dist < best_dist):
                        best_j, best_dist = j, dist
        if best_j is not None:
            explained.add(i)
            explained.add(best_j)
            val = cells[best_j][1]
            if len(val) <= MAX_CELL_TEXT:
                record(field, val)

    # 3. Unexplained cells in normalized coordinates (for cross-folio title inference)
    unexplained = {}
    if d.width > 0 and d.height > 0:
        for i, ((rx, ry, rw, rh), text) in enumerate(cells):
            if i in explained or len(text) > MAX_CELL_TEXT:
                continue
            key = (round(rx / d.width, 1), round(ry / d.height, 1),
                   round(rw / d.width, 1), round(rh / d.height, 1))
            area = (rw / d.width) * (rh / d.height)
            unexplained[key] = (text, area)
    return sure, unsure, unexplained


def infer_custom_titles(custom_blocks):
    """Given {folio: unexplained_cells} from read_custom_cells() across
    all folios that had a custom title block with no explicit title field,
    find the cell position(s) whose text varies across folios (the folio
    title) and return {folio: title}."""
    if len(custom_blocks) < 2:
        return {}
    by_key = {}
    for folio, cells in custom_blocks.items():
        for key, (text, area) in cells.items():
            if not text or _DATE_OR_NAV.match(text):
                continue
            by_key.setdefault(key, []).append((folio, text, area))
    candidates = []
    for key, entries in by_key.items():
        distinct = {t for _, t, _ in entries}
        if len(distinct) < 2:
            continue
        avg_area = sum(a for _, _, a in entries) / len(entries)
        if avg_area < 0.08:
            continue
        score = (len(entries), round(avg_area, 3), len(distinct))
        candidates.append((score, entries))
    candidates.sort(key=lambda item: item[0], reverse=True)
    titles = {}
    for _, entries in candidates:
        for folio, text, _ in entries:
            if folio not in titles:
                titles[folio] = text
    return titles
