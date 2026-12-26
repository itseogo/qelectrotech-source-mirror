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
"""Fallback importer for non-QElectroTech vector schematic PDFs.

Converts third-party CAD vector PDFs (e.g. Caddy++ / SEE Electrical /
EPLAN prints) into an editable QElectroTech project (.qet):
- Detects landscape-in-portrait orientation and rotates the drawing upright
- Strips the PDF's outer border, column header strip, and bottom title block
  so QElectroTech's own frame, column grid (aligned to the original
  Strompfade / columns), and bottom title block are used cleanly
- Extracts long H/V lines as QElectroTech conductors between clustered
  embedded device elements with auto-created terminals
- Preserves readable PDF text objects as editable QET free texts, and
  clusters vectorized text strokes (< 8 px) into movable label overlays.
"""
import hashlib
import math
import os
import re
import uuid as _uuid
from xml.sax.saxutils import escape as _escape

_NS = _uuid.UUID("c1b2a3d4-5e6f-4a7b-8c9d-0e1f2a3b4c5d")
COL_HEADER_H = 20.0
BORDER_MARGIN = 5.0
_ORIENT_INT = {"n": 0, "e": 1, "s": 2, "w": 3}


def _escape_attr(text):
    return _escape(str(text), {'"': "&quot;"})


def _num(v):
    v = round(v, 2)
    return str(int(v)) if v == int(v) else f"{v:g}"


def _flatten_sp(sp, xform, steps=6):
    pts = [xform(*sp.start)]
    for seg in sp.segments:
        if seg[0] == "C":
            p0 = pts[-1]
            c1, c2, p3 = xform(*seg[1]), xform(*seg[2]), xform(*seg[3])
            for k in range(1, steps + 1):
                t = k / steps
                u = 1 - t
                pts.append((
                    u ** 3 * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * p3[0],
                    u ** 3 * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * p3[1],
                ))
        else:
            pts.append(xform(*seg[-1]))
    if sp.closed and len(pts) > 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.1:
        pts.append(pts[0])
    return pts


def detect_drawing_area(page, content):
    """Detect orientation, inner drawing rectangle (excluding PDF border,
    column header strip, and bottom title block), and column count.

    Returns (xform, cols, colsize, rows, rowsize, clip_raw, rotated_90).
    """
    mx0, my0, mx1, my1 = page.media_box
    pw, ph = mx1 - mx0, my1 - my0

    # Landscape schematic printed on portrait sheet (ph > pw):
    # raw y = horizontal (left..right), raw x = vertical (top..bottom).
    if ph > pw:
        long_h = []  # constant y (left/right edges of landscape sheet)
        long_v = []  # constant x (top/bottom edges & titleblock separator)
        for path in content.paths:
            for sp in path.subpaths:
                pts = [sp.start] + [s[-1] for s in sp.segments]
                if len(pts) < 2:
                    continue
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                if y1 - y0 < 0.8 and x1 - x0 > pw * 0.5:
                    long_h.append((y0, x0, x1))
                elif x1 - x0 < 0.8 and y1 - y0 > ph * 0.5:
                    long_v.append((x0, y0, y1))

        y_left = min((y for y, _, _ in long_h if y < ph * 0.15), default=my0 + 20.0)
        y_right = max((y for y, _, _ in long_h if y > ph * 0.85), default=my1 - 20.0)

        top_lines = sorted({round(x, 1) for x, _, _ in long_v if x < pw * 0.12})
        if len(top_lines) >= 2 and 4.0 <= (top_lines[1] - top_lines[0]) <= 25.0:
            xh0, x_top = top_lines[0], top_lines[1]
        elif top_lines:
            xh0, x_top = top_lines[0], top_lines[0]
        else:
            xh0, x_top = mx0 + 30.0, mx0 + 40.0

        bot_lines = sorted({round(x, 1) for x, _, _ in long_v if x > pw * 0.75})
        x_bot = bot_lines[0] if bot_lines else mx1 - 50.0

        cols = 10
        if x_top > xh0 + 3.0:
            xh1 = x_top
            ticks = []
            for path in content.paths:
                for sp in path.subpaths:
                    pts = [sp.start] + [s[-1] for s in sp.segments]
                    if len(pts) < 2:
                        continue
                    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                    if (max(ys) - min(ys) < 0.8
                            and min(xs) <= xh0 + 1.0 and max(xs) >= xh1 - 1.0
                            and max(xs) - min(xs) <= (xh1 - xh0) + 3.0):
                        ty = round(min(ys), 1)
                        if y_left - 1.0 <= ty <= y_right + 1.0:
                            ticks.append(ty)
            ticks = sorted(set(ticks))
            if 4 <= len(ticks) - 1 <= 24:
                cols = len(ticks) - 1

        colsize = 110.0
        target_w = cols * colsize
        scale = target_w / max(1.0, (y_right - y_left))
        target_h = max(80.0, (x_bot - x_top) * scale)
        rows = max(4, min(20, round(target_h / 80.0)))
        rowsize = round(target_h / rows, 1)

        ox = BORDER_MARGIN
        oy = BORDER_MARGIN + COL_HEADER_H

        def xform(x, y):
            return (y - y_left) * scale + ox, (x - x_top) * scale + oy

        clip = (x_top + 0.8, y_left + 0.8, x_bot - 0.8, y_right - 0.8)
        return xform, cols, colsize, rows, rowsize, clip, True

    # Standard landscape PDF (pw >= ph)
    cols, colsize = 10, 110.0
    scale = (cols * colsize) / max(1.0, pw)
    target_h = max(80.0, ph * scale)
    rows = max(4, min(20, round(target_h / 80.0)))
    rowsize = round(target_h / rows, 1)
    ox = BORDER_MARGIN
    oy = BORDER_MARGIN + COL_HEADER_H

    def xform(x, y):
        return (x - mx0) * scale + ox, (my1 - y) * scale + oy

    clip = (mx0 + 2.0, my0 + 2.0, mx1 - 2.0, my1 - 2.0)
    return xform, cols, colsize, rows, rowsize, clip, False


def _cluster_boxes(items, gap):
    """Spatial union-find clustering of (bbox, payload) within @p gap px."""
    n = len(items)
    if n == 0:
        return []
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    cell = max(gap * 2.0, 12.0)
    grid = {}
    for i, (b, _) in enumerate(items):
        gx0, gy0 = int((b[0] - gap) // cell), int((b[1] - gap) // cell)
        gx1, gy1 = int((b[2] + gap) // cell), int((b[3] + gap) // cell)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                grid.setdefault((gx, gy), []).append(i)

    for bucket in grid.values():
        if len(bucket) > 80:
            bucket_s = sorted(bucket, key=lambda idx: items[idx][0][0])
            for k, i in enumerate(bucket_s):
                bi = items[i][0]
                for j in bucket_s[k + 1:]:
                    bj = items[j][0]
                    if bj[0] > bi[2] + gap:
                        break
                    if not (bi[3] + gap < bj[1] or bj[3] + gap < bi[1]):
                        union(i, j)
        else:
            for k, i in enumerate(bucket):
                bi = items[i][0]
                for j in bucket[k + 1:]:
                    bj = items[j][0]
                    if not (bi[2] + gap < bj[0] or bj[2] + gap < bi[0]
                            or bi[3] + gap < bj[1] or bj[3] + gap < bi[1]):
                        union(i, j)

    groups = {}
    for i, (b, payload) in enumerate(items):
        r = find(i)
        if r not in groups:
            groups[r] = [list(b), [payload]]
        else:
            gb = groups[r][0]
            gb[0] = min(gb[0], b[0])
            gb[1] = min(gb[1], b[1])
            gb[2] = max(gb[2], b[2])
            gb[3] = max(gb[3], b[3])
            groups[r][1].append(payload)
    return list(groups.values())


def _make_elmt(name, polylines, terminals):
    """Build an embedded QET <definition> XML for a clustered symbol."""
    lines_xml = []
    xs, ys = [], []
    for pts, closed in polylines:
        xs += [p[0] for p in pts]
        ys += [p[1] for p in pts]
        style = "line-style:normal;line-weight:normal;filling:none;color:black"
        if len(pts) == 2 and not closed:
            lines_xml.append(
                f'<line x1="{_num(pts[0][0])}" y1="{_num(pts[0][1])}" '
                f'x2="{_num(pts[1][0])}" y2="{_num(pts[1][1])}" '
                f'end1="none" end2="none" length1="1.5" length2="1.5" '
                f'antialias="false" style="{style}"/>'
            )
        else:
            coords = " ".join(f'x{i}="{_num(p[0])}" y{i}="{_num(p[1])}"'
                              for i, p in enumerate(pts, 1))
            lines_xml.append(
                f'<polygon {coords} closed="{"true" if closed else "false"}" '
                f'antialias="false" style="{style}"/>'
            )
    for tx, ty, orient, uid in terminals:
        xs.append(tx)
        ys.append(ty)
        lines_xml.append(
            f'<terminal x="{_num(tx)}" y="{_num(ty)}" orientation="{orient}" '
            f'uuid="{uid}" name="" type="Generic"/>'
        )
    x0 = math.floor(min(xs + [0]) / 10) * 10
    y0 = math.floor(min(ys + [0]) / 10) * 10
    x1 = math.ceil(max(xs + [0]) / 10) * 10
    y1 = math.ceil(max(ys + [0]) / 10) * 10
    h = hashlib.sha1("".join(lines_xml).encode("utf-8")).hexdigest()
    el_uid = "{" + str(_uuid.uuid5(_NS, h)) + "}"
    xml = (
        f'<definition version="0.100.0" type="element" link_type="simple" '
        f'width="{max(10, x1 - x0)}" height="{max(10, y1 - y0)}" '
        f'hotspot_x="{-x0}" hotspot_y="{-y0}">\n'
        f'<uuid uuid="{el_uid}"/>\n'
        f'<names><name lang="en">{_escape_attr(name)}</name></names>\n'
        f'<elementInformations/>\n'
        f'<description>\n' + "\n".join(lines_xml) + "\n</description>\n</definition>"
    )
    return h[:12], xml


def _questions_path(target):
    return re.sub(r"\.qet$", "", target) + "_open_questions.txt"


def convert(doc, source, target, progress=None):
    """Convert a non-QElectroTech vector PDF document @p doc to @p target."""
    def _prog(pct, step):
        if progress is not None:
            progress(pct, step)

    pages = doc.pages()
    total = len(pages)
    embedded_defs = {}
    diagrams_xml = []
    totals = {"devices": 0, "conductors": 0, "vec_texts": 0, "texts": 0, "shapes": 0}
    default_border = (10, 110.0, 8, 83.0)

    for p_idx, page in enumerate(pages):
        _prog(10 + int(75 * p_idx / max(1, total)), f"folio {p_idx + 1}/{total}")
        c = page.content()
        xform, cols, colsize, rows, rowsize, clip, rotated = detect_drawing_area(page, c)
        if p_idx == 0:
            default_border = (cols, colsize, rows, rowsize)
        cx0, cy0, cx1, cy1 = clip

        wires = []
        sym_items = []
        glyph_items = []
        free_shapes = []

        for path in c.paths:
            if not path.stroke and not path.fill:
                continue
            for sp in path.subpaths:
                raw_pts = [sp.start] + [s[-1] for s in sp.segments]
                if len(raw_pts) < 2:
                    continue
                rxs, rys = [q[0] for q in raw_pts], [q[1] for q in raw_pts]
                if min(rxs) < cx0 or max(rxs) > cx1 or min(rys) < cy0 or max(rys) > cy1:
                    continue
                pts = _flatten_sp(sp, xform)
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
                w, h = bx1 - bx0, by1 - by0
                length = max(w, h)
                if length < 8.0:
                    glyph_items.append(((bx0, by0, bx1, by1), (pts, sp.closed)))
                elif len(pts) == 2 and not sp.closed and (w < 0.8 or h < 0.8) and length >= 20.0:
                    wires.append((pts[0], pts[1]))
                else:
                    sym_items.append(((bx0, by0, bx1, by1), (pts, sp.closed)))

        sym_clusters = _cluster_boxes(sym_items, gap=5.0)
        text_clusters = _cluster_boxes(glyph_items, gap=4.0)

        elements_xml = []
        conductors_xml = []
        inputs_xml = []
        free_shapes_xml = []
        dev_records = []

        for ci, (box, polys) in enumerate(sym_clusters):
            if (box[2] - box[0]) > 260 or (box[3] - box[1]) > 260:
                for pts, closed in polys:
                    free_shapes.append((pts, closed))
                continue
            cx = round((box[0] + box[2]) / 2.0 / 5.0) * 5.0
            cy = round((box[1] + box[3]) / 2.0 / 5.0) * 5.0
            el_uid = "{" + str(_uuid.uuid5(_NS, f"p{p_idx}/dev/{ci}/{cx}/{cy}")) + "}"
            dev_records.append([el_uid, box, cx, cy, polys, []])

        def find_dev_for_point(px, py):
            best, bd = None, 8.0
            for d in dev_records:
                b = d[1]
                dx = max(b[0] - px, 0.0, px - b[2])
                dy = max(b[1] - py, 0.0, py - b[3])
                dist = math.hypot(dx, dy)
                if dist < bd:
                    best, bd = d, dist
            return best

        next_term_id = 0

        def add_or_get_term(dev, px, py, other_x, other_y):
            nonlocal next_term_id
            lx, ly = round(px - dev[2], 1), round(py - dev[3], 1)
            for tx, ty, orient, tuid, tid in dev[5]:
                if math.hypot(tx - lx, ty - ly) < 3.0:
                    return tid
            dx, dy = other_x - px, other_y - py
            if abs(dx) > abs(dy):
                orient = "e" if dx > 0 else "w"
            else:
                orient = "s" if dy > 0 else "n"
            tuid = "{" + str(_uuid.uuid5(_NS, f"{dev[0]}/t/{len(dev[5])}/{lx}/{ly}")) + "}"
            tid = next_term_id
            next_term_id += 1
            dev[5].append((lx, ly, orient, tuid, tid))
            return tid

        for p0, p1 in wires:
            d0 = find_dev_for_point(*p0)
            d1 = find_dev_for_point(*p1)
            if d0 is not None and d1 is not None and d0 is not d1:
                t0 = add_or_get_term(d0, p0[0], p0[1], p1[0], p1[1])
                t1 = add_or_get_term(d1, p1[0], p1[1], p0[0], p0[1])
                conductors_xml.append(
                    f'            <conductor bicolor="false" color2="#000000" condsize="1" '
                    f'displaytext="0" terminal1="{t0}" terminal2="{t1}" type="multi" num=""/>'
                )
                totals["conductors"] += 1
            else:
                free_shapes.append(([p0, p1], False))

        for el_uid, box, cx, cy, polys, terms in dev_records:
            local_polys = [([(p[0] - cx, p[1] - cy) for p in pts], cl) for pts, cl in polys]
            key, xml = _make_elmt(
                f"Device p{p_idx + 1}",
                local_polys,
                [(tx, ty, orient, uid) for tx, ty, orient, uid, _ in terms],
            )
            el_name = f"dev_{key}.elmt"
            embedded_defs[el_name] = xml
            t_nodes = "".join(
                f'<terminal id="{tid}" orientation="{_ORIENT_INT[orient]}" '
                f'x="{_num(tx)}" y="{_num(ty)}"/>'
                for tx, ty, orient, _, tid in terms
            )
            elements_xml.append(
                f'            <element orientation="0" type="embed://import/generic_pdf/{el_name}" '
                f'uuid="{el_uid}" x="{_num(cx)}" y="{_num(cy)}">'
                f'<terminals>{t_nodes}</terminals><inputs/><elementInformations/></element>'
            )
            totals["devices"] += 1

        for ti, (box, polys) in enumerate(text_clusters):
            if len(polys) < 2:
                continue
            cx = round((box[0] + box[2]) / 2.0, 1)
            cy = round((box[1] + box[3]) / 2.0, 1)
            local_polys = [([(p[0] - cx, p[1] - cy) for p in pts], cl) for pts, cl in polys]
            key, xml = _make_elmt(f"Text p{p_idx + 1}", local_polys, [])
            el_name = f"txt_{key}.elmt"
            embedded_defs[el_name] = xml
            el_uid = "{" + str(_uuid.uuid5(_NS, f"p{p_idx}/txt/{ti}/{cx}/{cy}")) + "}"
            elements_xml.append(
                f'            <element orientation="0" type="embed://import/generic_pdf/{el_name}" '
                f'uuid="{el_uid}" x="{_num(cx)}" y="{_num(cy)}">'
                f'<terminals/><inputs/><elementInformations/></element>'
            )
            totals["vec_texts"] += 1

        # Preserve real PDF text objects inside the drawing area as QET free texts
        for t in c.texts:
            txt = (t.text or "").strip()
            if not txt:
                continue
            rx, ry = t.origin
            if rx < cx0 or rx > cx1 or ry < cy0 or ry > cy1:
                continue
            sx, sy = xform(rx, ry)
            fsize = max(5, min(24, round(abs(t.size or 8.0) * 1.1)))
            inputs_xml.append(
                f'            <input font="Sans Serif,{fsize},-1,5,50,0,0,0,0,0" '
                f'rotation="0" text="{_escape_attr(txt)}" '
                f'x="{_num(sx)}" y="{_num(sy - fsize)}"/>'
            )
            totals["texts"] += 1

        for pts, closed in free_shapes:
            if len(pts) == 2 and not closed:
                free_shapes_xml.append(
                    f'            <shape closed="false" is_movable="1" type="Line" '
                    f'x1="{_num(pts[0][0])}" y1="{_num(pts[0][1])}" '
                    f'x2="{_num(pts[1][0])}" y2="{_num(pts[1][1])}" z="0">'
                    f'<pen color="#000000" style="Qt::SolidLine" widthF="1"/></shape>'
                )
            else:
                p_nodes = "".join(f'<point x="{_num(p[0])}" y="{_num(p[1])}"/>' for p in pts)
                free_shapes_xml.append(
                    f'            <shape closed="{"true" if closed else "false"}" '
                    f'is_movable="1" type="Polygon" z="0">'
                    f'<pen color="#000000" style="Qt::SolidLine" widthF="1"/>'
                    f'<points>{p_nodes}</points></shape>'
                )
            totals["shapes"] += 1

        height = round(rows * rowsize + COL_HEADER_H, 1)
        inputs_block = (
            '        <inputs>\n' + "\n".join(inputs_xml) + '\n        </inputs>\n'
            if inputs_xml else ""
        )
        diagrams_xml.append(
            f'    <diagram cols="{cols}" colsize="{_num(colsize)}" displayAt="bottom" '
            f'displaycols="true" displayrows="false" folio="%id/%total" height="{_num(height)}" '
            f'order="{p_idx + 1}" rows="{rows}" rowsize="{_num(rowsize)}" '
            f'title="PDF {p_idx + 1}" version="0.200.1">\n'
            f'        <defaultconductor type="multi"/>\n'
            f'        <elements>\n' + "\n".join(elements_xml) + '\n        </elements>\n'
            f'        <conductors>\n' + "\n".join(conductors_xml) + '\n        </conductors>\n'
            + inputs_block
            + f'        <shapes>\n' + "\n".join(free_shapes_xml) + '\n        </shapes>\n'
            f'    </diagram>'
        )

    _prog(90, "write")
    dcols, dcolsize, drows, drowsize = default_border
    title = os.path.splitext(os.path.basename(source))[0]
    cat_xml = "\n".join(
        f'                <element name="{name}">\n{xml}\n                </element>'
        for name, xml in embedded_defs.items()
    )
    proj_xml = (
        f'<project title="{_escape_attr(title)}" version="0.200.1">\n'
        f'    <properties/>\n'
        f'    <newdiagrams>\n'
        f'        <border cols="{dcols}" colsize="{_num(dcolsize)}" displaycols="true" '
        f'displayrows="false" rows="{drows}" rowsize="{_num(drowsize)}"/>\n'
        f'        <inset/>\n'
        f'        <conductors type="multi"/>\n'
        f'        <report label="%f-%c"/>\n'
        f'    </newdiagrams>\n'
        + "\n".join(diagrams_xml) + "\n"
        f'    <collection>\n'
        f'        <category name="import">\n'
        f'            <names><name lang="en">Imported elements</name></names>\n'
        f'            <category name="generic_pdf">\n'
        f'                <names><name lang="en">Generic PDF</name></names>\n'
        + cat_xml + "\n"
        f'            </category>\n'
        f'        </category>\n'
        f'    </collection>\n'
        f'</project>\n'
    )
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.write(proj_xml)

    qpath = _questions_path(target)
    with open(qpath, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            f"Open questions of the generic vector PDF import of {os.path.basename(source)}\n"
            f"Project: {title}  ·  {total} folios  ·  {totals['devices']} embedded devices, "
            f"{totals['conductors']} conductors, {totals['shapes']} shapes\n"
            f"Texts: {totals['texts']} editable texts, {totals['vec_texts']} vectorized text "
            f"blocks (movable overlays)\n\n"
            f"- This PDF was not created by QElectroTech; the generic vector fallback was used.\n"
            f"- The original PDF frame and title block were replaced by QElectroTech's own frame "
            f"and bottom title block.\n"
            f"- Symbols are embedded in the project under import/generic_pdf and can be replaced "
            f"with collection elements as needed.\n"
        )
    print(
        f"generic: {total} folios, {totals['devices']} devices, "
        f"{totals['conductors']} conductors, {totals['texts']} texts, "
        f"{totals['vec_texts']} vectorized text blocks, {totals['shapes']} shapes",
        flush=True,
    )
    _prog(100, "done")
    return target
