"""Builds the weekly report .docx from the office's own Word template.

The template is one of the office's existing reports. Its title, styles, page
setup and table layout are kept; only the dates, the table rows and the note
are replaced. To change the look of the report, replace report_template.docx
with any later report that has the same two tables.
"""
import copy
import io

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Emu, Inches

W14_NS = "{http://schemas.microsoft.com/office/word/2010/wordml}"


def _strip_word_ids(element):
    # Cloned rows would otherwise repeat Word's paragraph ids.
    for el in element.iter():
        for key in [k for k in el.attrib if k.startswith(W14_NS)]:
            del el.attrib[key]


def _first_rpr(p):
    for r in p.iter(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        if rpr is not None:
            return copy.deepcopy(rpr)
    return None


def _make_run(text, rpr):
    r = OxmlElement("w:r")
    if rpr is not None:
        r.append(copy.deepcopy(rpr))
    t = OxmlElement("w:t")
    t.text = text
    t.set(qn("xml:space"), "preserve")
    r.append(t)
    return r


def _reset_paragraph(p, runs):
    """Replace a paragraph's content with `runs` [(text, rPr)], keeping its pPr."""
    for child in list(p):
        if child.tag != qn("w:pPr"):
            p.remove(child)
    for text, rpr in runs:
        p.append(_make_run(text, rpr))


def _set_paragraph_text(paragraph, text):
    _reset_paragraph(paragraph._p, [(text, _first_rpr(paragraph._p))])


def _fill_cell(tc, lines):
    paragraphs = tc.findall(qn("w:p"))
    first = paragraphs[0]
    for extra in paragraphs[1:]:
        tc.remove(extra)
    rpr = _first_rpr(first)
    lines = lines or [""]
    _reset_paragraph(first, [(lines[0], rpr)])
    anchor = first
    for line in lines[1:]:
        p = copy.deepcopy(first)
        _reset_paragraph(p, [(line, rpr)])
        anchor.addnext(p)
        anchor = p


def _fill_table(table, rows):
    tbl = table._tbl
    trs = tbl.findall(qn("w:tr"))
    prototype = copy.deepcopy(trs[1])
    _strip_word_ids(prototype)
    for valign in list(prototype.iter(qn("w:vAlign"))):  # top-align every cell alike
        valign.getparent().remove(valign)
    for tr in trs[1:]:
        tbl.remove(tr)
    if not rows:
        rows = [[[""], ["No activities recorded."], [""], [""], [""], [""], [""]]]
    for row in rows:
        tr = copy.deepcopy(prototype)
        for tc, lines in zip(tr.findall(qn("w:tc")), row):
            _fill_cell(tc, lines)
        tbl.append(tr)


def _set_note(doc, note):
    note_p = next((p for p in doc.paragraphs if p.text.strip().startswith("Note:")), None)
    if note_p is None:
        if note:
            p = doc.add_paragraph()
            label = p.add_run("Note:")
            label.bold = True
            p.add_run(" " + note).bold = True
        return
    if not note:
        note_p._p.getparent().remove(note_p._p)
        return
    rpr = _first_rpr(note_p._p)
    _reset_paragraph(note_p._p, [("Note:", rpr), (" " + note, rpr)])


def template_layout(template_path):
    """Header labels (as lines) and relative column widths of the template's
    two tables, so the on-screen preview matches the Word document."""
    doc = Document(template_path)
    tables = []
    for table in doc.tables[:2]:
        widths = [int(c.get(qn("w:w"))) for c in table._tbl.tblGrid.findall(qn("w:gridCol"))]
        total = sum(widths) or 1
        header = []
        seen = set()
        for cell in table.rows[0].cells:
            if id(cell._tc) not in seen:
                seen.add(id(cell._tc))
                header.append([p.text.strip() for p in cell.paragraphs if p.text.strip()])
        tables.append({"header": header, "widths": [round(100 * w / total, 2) for w in widths]})
    return {"title": [p.text for p in doc.paragraphs if p.style.name == "DocTitle"],
            "status": tables[0], "plan": tables[1]}


LOGO_WIDTH_IN = 1.0
LOGO_TOP_IN = 0.2


def _add_logo(doc, logo_path):
    """Float the logo in the first page's top-left corner, its left edge in
    line with the left edge of the (centred) tables. It does not move text."""
    first = doc.paragraphs[0]
    run = first.add_run()
    run.add_picture(logo_path, width=Inches(LOGO_WIDTH_IN))
    inline = run._r.find(".//" + qn("wp:inline"))

    section = doc.sections[0]
    tbl_w = doc.tables[0]._tbl.tblPr.find(qn("w:tblW"))
    table_twips = int(tbl_w.get(qn("w:w"))) if tbl_w is not None else 0
    text_left = section.left_margin
    text_width = section.page_width - section.left_margin - section.right_margin
    table_width = Emu(table_twips * 635) if table_twips else text_width
    x = max(0, text_left + (text_width - table_width) // 2)

    anchor = parse_xml(
        f'<wp:anchor {nsdecls("wp")} distT="0" distB="0" distL="114300" distR="114300" '
        'simplePos="0" relativeHeight="251659264" behindDoc="0" locked="1" '
        'layoutInCell="1" allowOverlap="1">'
        '<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{int(Inches(LOGO_TOP_IN))}</wp:posOffset></wp:positionV>'
        '</wp:anchor>'
    )
    anchor.append(copy.deepcopy(inline.find(qn("wp:extent"))))
    anchor.append(parse_xml(f'<wp:effectExtent {nsdecls("wp")} l="0" t="0" r="0" b="0"/>'))
    anchor.append(parse_xml(f'<wp:wrapNone {nsdecls("wp")}/>'))
    doc_pr = copy.deepcopy(inline.find(qn("wp:docPr")))
    doc_pr.set("name", "Logo")
    doc_pr.set("descr", "Organisation logo")
    anchor.append(doc_pr)
    frame = inline.find(qn("wp:cNvGraphicFramePr"))
    anchor.append(copy.deepcopy(frame) if frame is not None
                  else parse_xml(f'<wp:cNvGraphicFramePr {nsdecls("wp")}/>'))
    anchor.append(copy.deepcopy(inline.find(qn("a:graphic"))))
    inline.getparent().replace(inline, anchor)


def build_report(template_path, ctx, author=None, logo_path=None):
    """Return the finished report as .docx bytes. `ctx` comes from
    models.report_context(); `logo_path` adds the logo top right."""
    doc = Document(template_path)

    subtitle = next(p for p in doc.paragraphs if "Reporting Week" in p.text)
    _set_paragraph_text(
        subtitle,
        f"Reporting Week: {ctx['reporting_range']}   |     Planning Week: {ctx['planning_range']}",
    )
    headings = [p for p in doc.paragraphs if p.style.name == "SectionHeading"]
    _set_paragraph_text(headings[0], f"1. Status Report for the Week Ending {ctx['reporting_end']}")
    _set_paragraph_text(headings[1], f"2. Planned Activities for {ctx['planning_range']}")

    _fill_table(doc.tables[0], ctx["status_rows"])
    _fill_table(doc.tables[1], ctx["plan_rows"])
    _set_note(doc, ctx["note"])
    if logo_path:
        _add_logo(doc, logo_path)

    props = doc.core_properties
    props.title = f"Weekly Status Report – week ending {ctx['reporting_end']}"
    if author:
        props.last_modified_by = author

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
