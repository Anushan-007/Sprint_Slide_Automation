"""Puts new sprint content into an existing review deck WITHOUT changing its design.

Nothing is drawn. Every value is written into something the template already has: a table row, a bullet,
a picture frame, a box of the metrics grid, or the text after a label such as "Sprint Number:".
Titles, colours, fonts, positions and decoration are never touched. When content needs more room the
same slide is repeated; when a slide has nothing to show it is hidden, not deleted.
"""
import copy
import io
import random
import re
from datetime import date

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.util import Inches

R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NAMES = {"goal": "Sprint goal", "planned": "Planned work", "demo": "Feature demonstration", "issues": "Known issues",
         "challenges": "Challenges", "metrics": "Metrics", "bugs": "Bug slides", "prs": "PR pending", "next": "Next steps"}
SLIDE_WORDS = [("prs", r"\bprs? pending|pending (prs?|pull)|pull requests?"), ("goal", r"sprint goals?|goals? recap"),
               ("demo", r"demonstration|\bdemo\b"), ("issues", r"known issues?|limitations?"), ("challenges", r"challenges?"),
               ("metrics", r"metrics?|progress summary"), ("next", r"next steps?"), ("bugs", r"\bbugs?\b"),
               ("planned", r"\bplanned\b|sprint plan|completed work")]
COLUMNS = [("id", r"\bid\b"), ("status", r"status|state"), ("who", r"owner|assign|developer"), ("priority", r"priority"),
           ("date", r"date"), ("severity", r"severity"), ("desc", r"description|remarks?|notes?"),
           ("title", r"bug|work|task|feature|title|item")]
GRID = [("name", r"^(name|member)"), ("dev", r"^dev"), ("analysis", r"^analy"), ("test", r"^(test|qa)"), ("kt", r"^kt"),
        ("docs", r"^doc"), ("meet", r"^meet"), ("total", r"^total")]
BOTTOM = .91            # content may use the slide down to this share of its height


def norm(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def pick(words, text):
    return next((k for k, rx in words if re.search(rx, norm(text))), None)


# ---------- slides ----------
def renumber(prs):
    """python-pptx names a new slide by slide count, which collides once slides were deleted."""
    prs.part.rename_slide_parts([e.rId for e in prs.slides._sldIdLst])


def position(prs, slide):
    return [s.slide_id for s in prs.slides].index(slide.slide_id)


def clone(prs, src, after):
    renumber(prs)
    new = prs.slides.add_slide(src.slide_layout)
    for sh in list(new.shapes):
        sh._element.getparent().remove(sh._element)
    ids = {}
    for rid, rel in src.part.rels.items():
        if not rel.reltype.endswith(("/slideLayout", "/notesSlide")):
            ids[rid] = (new.part.rels.get_or_add_ext_rel(rel.reltype, rel.target_ref) if rel.is_external
                        else new.part.rels.get_or_add(rel.reltype, rel.target_part))
    old, el = src._element, copy.deepcopy(src._element)
    for e in el.iter():
        for a, v in e.attrib.items():
            if a.startswith(R) and v in ids:
                e.set(a, ids[v])
    # keep python-pptx's own cSld/spTree objects (it caches them) and swap what is inside
    tree, cs = new.shapes._spTree, new._element.cSld
    for c in list(tree):
        tree.remove(c)
    for c in list(el.cSld.spTree):
        tree.append(c)
    for c in list(cs):
        if c is not tree:
            cs.remove(c)
    before = True
    for c in list(el.cSld):
        if c.tag == qn("p:spTree"):
            before = False
        elif before:
            tree.addprevious(c)
        else:
            cs.append(c)
    for c in list(new._element):
        if c is not cs:
            new._element.remove(c)
    for c in list(el):
        if c.tag != qn("p:cSld"):
            new._element.append(c)
    for a, v in old.attrib.items():
        new._element.set(a, v)
    lst = prs.slides._sldIdLst
    item = lst[-1]
    lst.remove(item)
    lst.insert(position(prs, after) + 1, item)
    return next(s for s in prs.slides if s.slide_id == new.slide_id)


def delete(prs, slide):
    el = prs.slides._sldIdLst[position(prs, slide)]
    prs.part.drop_rel(el.rId)
    prs.slides._sldIdLst.remove(el)


def show(slide, visible):
    if visible:
        slide._element.attrib.pop("show", None)
    else:
        slide._element.set("show", "0")


def drop_unused(slide):
    """Forget pictures and links no longer on the slide, so old screenshots do not stay inside the file."""
    used = {v for e in slide._element.iter() for a, v in e.attrib.items() if a.startswith(R)}
    for rid, rel in list(slide.part.rels.items()):
        if rid not in used and rel.reltype.endswith(("/image", "/hyperlink")):
            slide.part.rels.pop(rid)


# ---------- text ----------
def runs_of(p):
    return [r for r in p.iterchildren(qn("a:r"))]


def rtext(r):
    return r.find(qn("a:t")).text or ""


def ptext(p):
    return "".join(rtext(r) if r.tag == qn("a:r") else "\n" for r in p.iterchildren(qn("a:r"), qn("a:br")))


def main_run(p, link=None):
    """The run whose formatting represents the paragraph."""
    rs = [r for r in runs_of(p) if rtext(r).strip()]
    if link is not None:
        rs = [r for r in rs if (r.find(".//" + qn("a:hlinkClick")) is not None) == link] or rs
    return max(rs, key=lambda r: len(rtext(r)), default=None)


def write(p, parts, part):
    """Replace a paragraph's text. parts = [(text, url or None)]; formatting comes from its own runs."""
    plain, linked = main_run(p, False), main_run(p, True)
    base = plain if plain is not None else linked
    if base is None:
        base = p.makeelement(qn("a:r"), {})
        end = p.find(qn("a:endParaRPr"))
        if end is not None:
            rpr = copy.deepcopy(end)
            rpr.tag = qn("a:rPr")
            base.append(rpr)
        base.append(base.makeelement(qn("a:t"), {}))
    new = []
    for text, url in parts:
        r = copy.deepcopy(linked if url and linked is not None else base)
        r.find(qn("a:t")).text = text
        for h in list(r.iter(qn("a:hlinkClick"))):
            if url:
                h.set(R + "id", part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True))
            else:
                h.getparent().remove(h)
        new.append(r)
    for c in list(p):
        if c.tag in (qn("a:r"), qn("a:br"), qn("a:fld")):
            p.remove(c)
    at = 1 if p.find(qn("a:pPr")) is not None else 0
    for i, r in enumerate(new):
        p.insert(at + i, r)


def size_of(p, default=18):
    r = main_run(p)
    rpr = r.find(qn("a:rPr")) if r is not None else p.find(qn("a:endParaRPr"))
    return int(rpr.get("sz")) / 100 if rpr is not None and rpr.get("sz") else default


def lines_needed(text, width, pt):
    per = max(1, int(width / 12700 / (pt * .53)))
    n, cur = 1, 0
    for w in str(text).split():
        if cur and cur + 1 + len(w) > per:
            n, cur = n + 1, 0
        cur += len(w) + (1 if cur else 0)
        n, cur = n + cur // (per + 1), cur % (per + 1) if cur > per else cur
    return n


def split(items, height, room):
    pages, cur, used = [], [], 0
    for it in items:
        h = height(it)
        if cur and used + h > room:
            pages.append(cur)
            cur, used = [], 0
        cur.append(it)
        used += h
    return pages + ([cur] if cur else [])


# ---------- finding things on a slide ----------
def texts(slide):
    return [s for s in slide.shapes if s.has_text_frame and s.text_frame.text.replace("\u200b", "").strip()]


def title_of(slide, prs):
    top = [s for s in texts(slide) if s.top < prs.slide_height * .3]
    ph = [s for s in top if s.is_placeholder and "TITLE" in str(s.placeholder_format.type)]
    return (ph or sorted(top, key=lambda s: s.top) or [None])[0]


def body_box(slide, title):
    """The biggest text box that is not the title."""
    c = [s for s in texts(slide) if title is None or s._element is not title._element]
    return max(c, key=lambda s: len(s.text_frame.text), default=None)


def data_table(slide):
    """(shape, {column index: key}) of the first table that really has headings."""
    for s in slide.shapes:
        if getattr(s, "has_table", False) and s.has_table and len(s.table.rows) > 1:
            keys = {}
            for i, c in enumerate(s.table.rows[0].cells):
                k = pick(COLUMNS, c.text)
                if k and k not in keys.values():
                    keys[i] = k
            if "title" in keys.values():
                return s, keys
    return None, {}


def grid_of(slide):
    """Rows of a table drawn with separate boxes: [[(shape, text)]] from top to bottom, headings first."""
    rows = []
    for s in sorted((s for s in texts(slide) if len(s.text_frame.text) < 40), key=lambda s: s.top):
        if rows and abs(rows[-1][0].top - s.top) < Inches(.2):
            rows[-1].append(s)
        else:
            rows.append([s])
    rows = [sorted(r, key=lambda s: s.left) for r in rows]
    head = next((i for i, r in enumerate(rows) if len(r) > 2 and any(pick(GRID, s.text_frame.text) == "name" for s in r)), None)
    return [] if head is None else [r for r in rows[head:] if len(r) > 2]


# ---------- filling ----------
def cell_link(row, key, text):
    """[(text, url)] - the item number is the link, as in 'Bug 123: title'."""
    url = row.get("url")
    if not url:
        return [(text, None)]
    if key == "id":
        return [(text, url)]
    if key == "title" and row.get("id") and text.startswith(row["id"]):
        return [(row["id"], url), (text[len(row["id"]):], None)]
    return [(text, None)]


def table_pages(slide, rows, H):
    sh, keys = data_table(slide)
    t = sh.table
    body = list(t.rows)[1:]
    # the model row: one line per cell, no stacked paragraphs
    model = next((r for r in body if all(len([p for p in c.text_frame.paragraphs if p.text.strip()]) <= 1 and "\v" not in c.text
                                         for c in r.cells) and any(c.text.strip() for c in r.cells)), body[0])
    widths = [c.width for c in t.columns]

    def height(row):
        need = 0
        for i, k in keys.items():
            p = model.cells[i].text_frame.paragraphs[0]._p
            pt = size_of(p)
            need = max(need, lines_needed(row.get(k, ""), widths[i] - Inches(.2), pt) * pt * 1.2 * 12700 + Inches(.1))
        return max(need, model.height)

    return split(rows, height, H * BOTTOM - sh.top - t.rows[0].height), height, copy.deepcopy(model._tr)


def fill_table(slide, rows, height, model):
    sh, keys = data_table(slide)
    tbl = sh.table._tbl
    for tr in list(tbl.tr_lst)[1:]:
        tbl.remove(tr)
    total = tbl.tr_lst[0].h
    for row in rows or [{}]:
        tr = copy.deepcopy(model)
        for e in tr.iter():
            if e.tag.endswith("}rowId"):
                e.set("val", str(random.randint(1, 2 ** 32 - 1)))
        tbl.append(tr)
        tr.h = int(height(row))
        total += tr.h
        fallback = next((r for r in map(main_run, tr.iter(qn("a:p"))) if r is not None), None)
        for i, tc in enumerate(tr.tc_lst):
            key = keys.get(i)
            ps = list(tc.txBody.iterchildren(qn("a:p")))
            keep = next((p for p in ps if ptext(p).strip()), ps[0])
            for p in ps:
                if p is not keep:
                    tc.txBody.remove(p)
            text = str(row.get(key, "")) if key else ""
            if main_run(keep) is None and fallback is not None and text:   # the template's cell was empty
                r = copy.deepcopy(fallback)
                keep.insert(1 if keep.find(qn("a:pPr")) is not None else 0, r)
                r.find(qn("a:rPr")).attrib.pop("b", None)
            write(keep, cell_link(row, key, text) if text else [], slide.part)
    sh._element.xfrm.ext.cy = int(total)


def fill_grid(slide, rows):
    g = grid_of(slide)
    keys = {i: pick(GRID, s.text_frame.text) for i, s in enumerate(g[0])}
    body = g[1:]
    pitch = body[1][0].top - body[0][0].top if len(body) > 1 else int(body[0][0].height * 1.3)
    first, last = body[0][0].top, body[-1][0]
    frame = next((s for s in slide.shapes if not (s.has_text_frame and s.text_frame.text.strip()) and s.shape_type != MSO_SHAPE_TYPE.GROUP
                  and s.top <= g[0][0].top and s.top + s.height >= last.top + last.height and s.left <= g[0][0].left
                  and s.height < Inches(9)), None)
    pad = frame.top + frame.height - (last.top + last.height) if frame is not None else 0
    while len(body) < len(rows):
        new = []
        for s in body[-1]:
            el = copy.deepcopy(s._element)
            body[-1][-1]._element.addnext(el)
            el.nvSpPr.cNvPr.set("id", str(max(int(e.get("id")) for e in slide._element.iter(qn("p:cNvPr"))) + 1))
            new.append(next(x for x in slide.shapes if x._element is el))
        for s in new:
            s.top = s.top + pitch
        body.append(new)
    for r in body[max(len(rows), 1):]:
        for s in r:
            s._element.getparent().remove(s._element)
    body = body[:max(len(rows), 1)]
    for n, (shapes, row) in enumerate(zip(body, rows or [{}])):
        for i, s in enumerate(shapes):
            if len(rows) != len(g) - 1:                     # keep hand-placed rows where they are otherwise
                s.top = first + n * pitch
            k = keys.get(i)
            if k:
                write(s.text_frame.paragraphs[0]._p, [(str(row.get(k, "-")) or "-", None)], slide.part)
    if frame is not None and len(rows) != len(g) - 1:
        frame.height = body[-1][0].top + body[-1][0].height + pad - frame.top
    return [k for k in keys.values() if k]


def grid_capacity(slide, H):
    g = grid_of(slide)
    pitch = g[2][0].top - g[1][0].top if len(g) > 2 else int(g[1][0].height * 1.3)
    return max(1, int((H * BOTTOM - g[1][0].top) // pitch))


def set_paragraphs(box, new):
    body = box.text_frame._txBody
    for p in list(body.iterchildren(qn("a:p"))):
        body.remove(p)
    for p in new:
        body.append(p)


def bullet_shape(slide, box):
    """(left margin, right margin, characters per line, bullets, size) that keep long bullets clear of pictures."""
    ps = [p._p for p in box.text_frame.paragraphs if p.text.strip()]
    pt = size_of(max(ps, key=lambda p: len(ptext(p))))
    right = box.left + box.width
    mid = box.left + box.width // 2
    for s in slide.shapes:
        if s._element is not box._element and s.left > mid and s.top < box.top + box.height and s.top + s.height > box.top + Inches(1):
            right = min(right, s.left - Inches(.2))
    left = min((s.left for s in texts(slide) if s._element is not box._element), default=box.left)
    left = max(left, box.left)
    return left - box.left, box.left + box.width - right, right - left - Inches(.5), len(ps), pt


def bullet_pages(slide, box, lines):
    _, _, w, n, pt = bullet_shape(slide, box)
    return split(lines, lambda t: lines_needed(t, w, pt), n)


def fill_bullets(slide, box, lines):
    """One line per bullet. The text area only changes when a line is longer than any the template had.
    Unused lines stay as empty paragraphs so the text keeps its position."""
    ml, mr, w, _, pt = bullet_shape(slide, box)
    ps = [p._p for p in box.text_frame.paragraphs]
    rows = len(lines)
    if max(map(len, lines), default=0) > max(len(ptext(p)) for p in ps):
        rows = sum(lines_needed(t, w, pt) for t in lines)
        box.text_frame.margin_left, box.text_frame.margin_right = ml, mr
    model = next(p for p in ps if ptext(p).strip())
    blank = copy.deepcopy(model)
    write(blank, [], slide.part)
    out = []
    for t in lines:
        p = copy.deepcopy(model)
        out.append(p)
        write(p, [(t, None)], slide.part)
    set_paragraphs(box, out + [copy.deepcopy(blank) for _ in range(max(0, len(ps) - rows))])


def fill_headed(slide, box, lines):
    """Lines equal to one of the box's own headings ('Limitation') get that heading's look, others the body look."""
    ps = [p._p for p in box.text_frame.paragraphs if p.text.strip()]
    heads = {norm(ptext(p)): p for p in ps if (lambda r: r is not None and r.find(qn("a:rPr")) is not None and r.find(qn("a:rPr")).get("b") == "1")(main_run(p))}
    model = next((p for p in ps if norm(ptext(p)) not in heads), ps[0])
    out = []
    if not any(norm(t) and norm(t) not in heads for t in lines):     # nothing written: keep the headings for next time
        lines = [x for p in heads.values() for x in (ptext(p).strip(), "")]
    for t in lines:
        h = heads.get(norm(t))
        p = copy.deepcopy(h if h is not None else model)
        write(p, [(t, None)] if t else [], slide.part)
        out.append(p)
    if not out:
        out = [copy.deepcopy(model)]
        write(out[0], [], slide.part)
    set_paragraphs(box, out)


def pr_models(box):
    ps = [p._p for p in box.text_frame.paragraphs if p.text.strip()]
    item = lambda p: re.match(r"\s*(pull request|pr)\b\W*\d+", ptext(p), re.I)
    clean = [p for p in ps if item(p) and len(runs_of(p)) >= 2 and re.search(r"\d", rtext(runs_of(p)[0]))]
    items = clean or [p for p in ps if item(p)] or ps
    head = next((p for p in ps if not item(p)), items[0])
    return head, items[0]


def fill_prs(slide, box, lines):
    head, item = pr_models(box)
    out = []
    for ln in lines:
        p = copy.deepcopy(item if ln.get("id") else head)
        write(p, [(ln["id"], ln.get("url")), (": " + ln["title"], None)] if ln.get("id") else [(ln["title"], None)], slide.part)
        out.append(p)
    set_paragraphs(box, out)


def frames_of(slide, prs):
    area = prs.slide_width * prs.slide_height
    return [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE and .02 < s.width * s.height / area < .9]


def fit(fr, size):
    k = min(fr.width / size[0], fr.height / size[1])
    return int(size[0] * k), int(size[1] * k)


def fill_frames(slide, prs, title, caption, images):
    for i, fr in enumerate(frames_of(slide, prs)):
        if i >= len(images):
            fr._element.getparent().remove(fr._element)
            continue
        im = images[i]
        w, h = fit(fr, im["size"])
        _, rid = slide.part.get_or_add_image_part(io.BytesIO(im["data"]))
        fill = fr._element.find(qn("p:blipFill"))
        blip = fill.find(qn("a:blip"))
        blip.set(R + "embed", rid)
        blip.attrib.pop(R + "link", None)
        for c in list(blip):
            blip.remove(c)
        crop = fill.find(qn("a:srcRect"))
        if crop is not None:
            fill.remove(crop)
        fr.left, fr.top = fr.left + (fr.width - w) // 2, fr.top + (fr.height - h) // 2
        fr.width, fr.height = w, h
        nv = fr._element.nvPicPr.cNvPr
        nv.set("descr", "Screenshot: " + caption)
        for h in nv.findall(qn("a:hlinkClick")):
            nv.remove(h)
    box = body_box(slide, title)
    if box is not None:
        ps = [p._p for p in box.text_frame.paragraphs]
        model = next(p for p in ps if ptext(p).strip())
        for p in ps:
            if p is not model and ptext(p).strip():
                p.getparent().remove(p)
        write(model, [(caption, None)] if caption else [], slide.part)


# ---------- labels: "Sprint Number: 96", "START: 14.12.2026" ----------
def fill_labels(prs, sprint, presented_on, presented_by):
    found = set()
    d = lambda x: date.fromisoformat(x) if x else None
    labels = [("number", r"sprint\s*(number|no\.?|#)?\s*:", re.sub(r"\D*(\d+).*", r"\1", sprint["name"]) or sprint["name"]),
              ("date", r"(presentation\s+)?date\s*:", d(presented_on)), ("by", r"present(ed|er)(\s*by)?\s*:", presented_by),
              ("start", r"start(\s*date)?\s*:", d(sprint["start"])), ("end", r"end(\s*date)?\s*:", d(sprint["end"]))]
    for slide in prs.slides:
        for sh in texts(slide):
            for para in sh.text_frame.paragraphs:
                p, full = para._p, "".join(rtext(r) for r in runs_of(para._p))
                for key, rx, value in labels:
                    m = re.match(r"[\s\xa0]*" + rx, full, re.I)
                    if not m or value in (None, ""):
                        continue
                    old = full[m.end():].strip()
                    if isinstance(value, date):
                        sep = re.search(r"\d([./-])", old)
                        s = sep[1] if sep else "."
                        value = value.strftime(f"%Y{s}%m{s}%d" if re.match(r"\d{4}", old) else f"%d{s}%m{s}%Y")
                    pos, done = 0, False
                    for r in runs_of(p):
                        t = rtext(r)
                        cut = max(0, m.end() - pos)
                        pos += len(t)
                        if cut >= len(t):
                            continue
                        rest = t[cut:]
                        lead = rest[:len(rest) - len(rest.lstrip())]
                        if done:
                            r.find(qn("a:t")).text = ""
                        elif rest.strip():
                            r.find(qn("a:t")).text, done = t[:cut] + lead + value, True
                    if not done and runs_of(p):
                        runs_of(p)[-1].find(qn("a:t")).text += " " + value
                    for r in runs_of(p):
                        if not rtext(r):
                            p.remove(r)
                    found.add(key)
                    break
    return found


# ---------- team name on the cover ----------
def fill_team_name(prs, team):
    """Find the team-name text box on the first slide and write *team* into it.

    Criteria for the box: exactly one paragraph, whole text (stripped) is under
    40 characters, and the first or last word is 'team' (case-insensitive).

    Only the run that holds the name is changed; space runs and all formatting
    are preserved.  If the name does not fit on one line the run's font size is
    reduced in 0.5 pt steps, but never below 60 % of the original.

    Returns a log note (str) if the box could not be found unambiguously.
    """
    if not team:
        return ""
    slide = prs.slides[0]
    candidates = []
    for sh in texts(slide):
        tf = sh.text_frame
        if len(tf.paragraphs) != 1:
            continue
        whole = tf.text.strip()
        if not whole or len(whole) >= 40:
            continue
        words = whole.split()
        if words[0].lower() != "team" and words[-1].lower() != "team":
            continue
        candidates.append(sh)
    if not candidates:
        return "Cover: no team name box found; the team name was not written."
    if len(candidates) > 1:
        return ("Cover: more than one team name box found; "
                "the team name was not written.")
    sh = candidates[0]
    p = sh.text_frame.paragraphs[0]._p
    name_run = next((r for r in runs_of(p) if rtext(r).strip()), None)
    if name_run is None:
        return "Cover: team name run is empty; the team name was not written."
    name_run.find(qn("a:t")).text = team
    # Reduce font size if the name does not fit on one line (down to 60 % floor)
    rpr = name_run.find(qn("a:rPr"))
    if rpr is not None and rpr.get("sz"):
        orig_sz = int(rpr.get("sz"))          # hundredths of a point
        min_sz = max(1, orig_sz * 6 // 10)   # 60 % floor
        sz = orig_sz
        while lines_needed(team, sh.width, sz / 100) > 1 and sz - 50 >= min_sz:
            sz -= 50                           # step: 0.5 pt = 50 hundredths
        if sz != orig_sz:
            rpr.set("sz", str(sz))
    return ""


# ---------- main ----------
def build(template, sec, cover):
    """sec: goal/issues/challenges = [line], planned/metrics/bugs/next = [row dict], prs = [row dict],
    demo = [(caption, [image])]. Returns (log, bytes) where bytes is the deck as a .pptx in memory."""
    prs, log = Presentation(template), []
    H = prs.slide_height
    if not len(prs.slides):
        raise ValueError("The template has no slides. Save it as .pptx with its slides in place.")
    groups = {}
    for slide in prs.slides:
        t = title_of(slide, prs)
        key = pick(SLIDE_WORDS, t.text_frame.text) if t is not None else None
        if key is None and data_table(slide)[0] is not None and "id" in data_table(slide)[1].values():
            key = "bugs"
        if key == "bugs":
            words = [w for w in re.findall(r"\b[A-Z]{3,6}\b", t.text_frame.text) if w not in ("BUG", "BUGS", "TASK", "TASKS", "UAT", "AND", "THE")] if t is not None else []
            own = any("ourself" in s.text_frame.text.lower() or "by us" in s.text_frame.text.lower() for s in texts(slide))
            key = ("bugs", words[0] if words else "", own)
        if key:
            groups.setdefault(key, []).append(slide)
    if not groups:
        raise ValueError("No slide title in this template matches a sprint section.")

    # bugs go to the slide of their client ("SQLD UAT - ..."), and everything else to "Bugs / Tasks - Assigned"
    bug_rows = {k: [] for k in groups if isinstance(k, tuple)}
    for row in sec["bugs"]:
        cand = [k for k in bug_rows if k[1] and re.search(rf"\b{k[1]}\b", row["title"], re.I)]
        cand = [k for k in cand if k[2] == bool(row.get("own"))] or cand or [k for k in bug_rows if not k[1]]
        if cand:
            bug_rows[cand[0]].append(row)
        else:
            log.append(f"{row['id']}: no bug slide fits it (the bug slides are for {', '.join(sorted({k[1] for k in bug_rows})) or 'nothing'}).")

    def spread(slides, pages, fill):
        """Fill one slide per page, repeating the first slide as needed, and drop last sprint's extra ones."""
        first = slides[0]
        for s in slides[1:]:
            delete(prs, s)
        made = [first]
        for _ in pages[1:]:
            made.append(clone(prs, first, made[-1]))
        for s, page in zip(made, pages):
            fill(s, page)
            show(s, True)
            drop_unused(s)
        return made

    for key, slides in groups.items():
        kind = key[0] if isinstance(key, tuple) else key
        first = slides[0]
        title = title_of(first, prs)
        name = f"'{title.text_frame.text.strip(chr(0x200b) + ' ')}'" if title is not None else NAMES[kind]
        rows = bug_rows[key] if kind == "bugs" else sec[kind]
        n_before = len(prs.slides)
        made = []

        if kind == "demo":
            shots = [(cap, ims[i:i + big]) for big in [max(len(frames_of(s, prs)) for s in slides)] if big
                     for cap, ims in rows for i in range(0, len(ims), big)]
            if not shots:
                for s in slides[1:]:
                    delete(prs, s)
                fill_frames(first, prs, title, "", [])
                show(first, False)
                drop_unused(first)
                log.append(f"{name}: no screenshots were ticked, so the slide is hidden.")
                continue

            def score(s, ims):       # an exact number of frames first, then the largest pictures
                fr = frames_of(s, prs)
                return (len(fr) >= len(ims), -abs(len(fr) - len(ims)), sum(a * b for a, b in (fit(f, i["size"]) for f, i in zip(fr, ims))))
            last = slides[-1]
            for cap, ims in shots:
                last = clone(prs, max(slides, key=lambda s: score(s, ims)), last)
                fill_frames(last, prs, title_of(last, prs), cap, ims)
                show(last, True)
                drop_unused(last)
                made.append(last)
            for s in slides:
                delete(prs, s)
        elif kind in ("issues", "challenges"):
            box = body_box(first, title)
            if box is None:
                log.append(f"{name}: no text box found, left unchanged.")
                continue
            lines = rows
            heads = {norm(p.text) for p in box.text_frame.paragraphs if p.runs and p.runs[0].font.bold}
            real = [x for x in lines if x.strip() and norm(x) not in heads]
            fill_headed(first, box, lines)
            show(first, bool(real))
            if not real:
                log.append(f"{name}: nothing written, so the slide is hidden.")
        elif not rows:
            sh, _ = data_table(first)
            box = body_box(first, title)
            for s in slides[1:]:
                delete(prs, s)
            if kind == "prs" and box is not None:
                fill_prs(first, box, [{"title": "No pending pull requests"}])
            elif sh is not None:
                _, h, model = table_pages(first, [], H)
                fill_table(first, [], h, model)
            elif kind == "goal" and box is not None:
                fill_bullets(first, box, [])
            show(first, kind in ("prs", "next"))
            drop_unused(first)
            log.append(f"{name}: nothing for this sprint, " + ("last sprint's rows were cleared." if kind in ("prs", "next") else "so the slide is hidden."))
        elif kind == "metrics" and grid_of(first):
            cap = grid_capacity(first, H)
            used = []
            made = spread(slides, [rows[i:i + cap] for i in range(0, len(rows), cap)], lambda s, pg: used.append(fill_grid(s, pg)))
            lost = [k for k in ("dev", "analysis", "test", "kt", "docs", "meet") if k not in used[0] and any(str(r.get(k, "-")) not in ("-", "", "0") for r in rows)]
            if lost:
                log.append(f"{name}: the template has no column for {', '.join(lost)}; those hours are only in Total.")
        elif kind == "prs":
            box = body_box(first, title)
            if box is None:
                log.append(f"{name}: no text box found, left unchanged.")
                continue
            name_box = box.shape_id
            pt = {True: size_of(pr_models(box)[1]), False: size_of(pr_models(box)[0])}
            by = {}
            for r in rows:
                by.setdefault(r["target"], []).append(r)
            lines = [x for t, rs in by.items() for x in [{"title": t}, *rs]]
            tall = lambda x: lines_needed(x.get("id", "") + ": " + x["title"], box.width - Inches(1), pt["id" in x]) * pt["id" in x] * 1.2 * 1.5 * 12700
            pages = split(lines, tall, H * BOTTOM - box.top)
            for i, pg in enumerate(pages):           # a heading never sits alone at the end, and is repeated on the next slide
                if "id" not in pg[-1] and i + 1 < len(pages):
                    pages[i + 1].insert(0, pg.pop())
                elif i and "id" in pg[0]:
                    pg.insert(0, {"title": pg[0]["target"]})
            made = spread(slides, [p for p in pages if p], lambda s, pg: fill_prs(s, next(x for x in s.shapes if x.shape_id == name_box), pg))
        elif data_table(first)[0] is not None:
            pages, h, model = table_pages(first, rows, H)
            made = spread(slides, pages, lambda s, pg: fill_table(s, pg, h, model))
        else:
            box = body_box(first, title)
            if kind == "metrics" or box is None:
                log.append(f"{name}: no table or text box I can write into, left unchanged.")
                continue
            lines = [r if isinstance(r, str) else " - ".join(x for x in (r.get("title"), r.get("status")) if x) for r in rows]
            sid = box.shape_id
            made = spread(slides, bullet_pages(first, box, lines),
                          lambda s, pg: fill_bullets(s, next(x for x in s.shapes if x.shape_id == sid), pg))
        if len(made) > 1:
            log.append(f"{name}: needs {len(made)} slides.")

    for k in NAMES:
        if sec[k] and not any((g[0] if isinstance(g, tuple) else g) == k for g in groups):
            log.append(f"{NAMES[k]}: the template has no slide for it, so it is not in the deck.")
    found = fill_labels(prs, cover["sprint"], cover["date"], cover["by"])
    for k, label in (("number", "Sprint Number:"), ("date", "Date:"), ("by", "Presented By:")):
        if k not in found:
            log.append(f"Cover: no text starting with '{label}' found, so it was not filled.")
    note = fill_team_name(prs, cover.get("team", ""))
    if note:
        log.append(note)
    # PowerPoint sections list slide ids; stale ids would trigger a repair prompt
    for ext in list(prs.part._element.iter(qn("p:ext"))):
        if any(c.tag.endswith("}sectionLst") for c in ext):
            ext.getparent().remove(ext)
    renumber(prs)
    buf = io.BytesIO()
    prs.save(buf)
    return log, buf.getvalue()
