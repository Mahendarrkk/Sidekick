"""Deterministic document builder: real .docx (title, headings, bullets, header, footer, page numbers) with no GUI clicking."""
import os, re, io, zipfile, time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
import tools_sys as ts

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
PAPER = {"a4": (11906, 16838), "letter": (12240, 15840)}

def _runs(text, base=""):
    """**bold** and *italic* inline markup -> w:r runs."""
    out = []
    for part in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", text):
        if not part: continue
        rpr = base
        if part.startswith("**") and part.endswith("**") and len(part) > 4: part, rpr = part[2:-2], base + "<w:b/>"
        elif part.startswith("*") and part.endswith("*") and len(part) > 2: part, rpr = part[1:-1], base + "<w:i/>"
        out.append(f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    return "".join(out)

def _p(text, style=None, jc=None, extra=""):
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra + (f'<w:jc w:val="{jc}"/>' if jc else "")
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{_runs(text)}</w:p>'

def _with_page_field(text, style, jc):
    parts = text.split("{page}")
    runs = ""
    for i, seg in enumerate(parts):
        if seg: runs += _runs(seg)
        if i < len(parts) - 1: runs += '<w:fldSimple w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple>'
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/><w:jc w:val="{jc}"/></w:pPr>{runs}</w:p>'

def _body_xml(title, body):
    xml = []
    if title: xml.append(_p(title, "Title"))
    for block in re.split(r"\n\s*\n", body.strip()):
        lines = [l.rstrip() for l in block.strip().splitlines() if l.strip()]
        if not lines: continue
        if len(lines) == 1 and lines[0].startswith("## "): xml.append(_p(lines[0][3:], "Heading2"))
        elif len(lines) == 1 and lines[0].startswith("# "): xml.append(_p(lines[0][2:], "Heading1"))
        elif all(re.match(r"^\s*[-*•]\s+", l) for l in lines):
            for l in lines: xml.append(_p("• " + re.sub(r"^\s*[-*•]\s+", "", l), None, None, '<w:ind w:left="540" w:hanging="270"/>'))
        else: xml.append(_p(" ".join(l.strip() for l in lines)))
    return "".join(xml)

STYLES = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles {W}>
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/><w:sz w:val="24"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="160" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/><w:spacing w:after="320"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="280" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Header"><w:name w:val="header"/><w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/><w:rPr><w:sz w:val="20"/></w:rPr></w:style>
</w:styles>'''

def build_docx(title="", body="", header="", footer="", paper="a4"):
    pw, ph = PAPER.get(str(paper).lower(), PAPER["a4"])
    hdr = _with_page_field(header or " ", "Header", "center")
    ftr = _with_page_field(footer or "", "Footer", "center")
    refs = ('<w:headerReference w:type="default" r:id="rIdH"/>' if header else "") + ('<w:footerReference w:type="default" r:id="rIdF"/>' if footer else "")
    doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{_body_xml(title, body)}'
           f'<w:sectPr>{refs}<w:pgSz w:w="{pw}" w:h="{ph}"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdS" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            + ('<Relationship Id="rIdH" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>' if header else "")
            + ('<Relationship Id="rIdF" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>' if footer else "") + '</Relationships>')
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
          + ('<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>' if header else "")
          + ('<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>' if footer else "") + '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    parts = {"[Content_Types].xml": ct, "_rels/.rels": root_rels, "word/document.xml": doc, "word/styles.xml": STYLES, "word/_rels/document.xml.rels": rels}
    if header: parts["word/header1.xml"] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:hdr {W}>{hdr}</w:hdr>'
    if footer: parts["word/footer1.xml"] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {W}>{ftr}</w:ftr>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items(): z.writestr(name, data)
    return buf.getvalue()

def make_document(path, title="", body="", header="", footer="", paper="a4"):
    p = ts.expand(path)
    if not ts.in_home(p): return "REFUSED: only inside your home folder."
    body, title = str(body or ""), str(title or "")
    if not body.strip() and not title.strip(): return "ERROR: empty document (give body text)."
    ext = os.path.splitext(p)[1].lower()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p): ts._backup(p)
        if ext == ".docx":
            data = build_docx(title, body, header, footer, paper)
            tmp = p + ".sk_tmp"
            open(tmp, "wb").write(data); os.replace(tmp, p)
            with zipfile.ZipFile(p) as z:                       # verify: valid zip + every XML part parses
                bad = z.testzip()
                for n in z.namelist():
                    if n.endswith((".xml", ".rels")): ET.fromstring(z.read(n))
                if bad: return f"ERROR: corrupt zip member {bad}"
        elif ext in (".txt", ".md"):
            ts._atomic_write(p, (f"{title}\n\n" if title else "") + body + "\n")
        else:
            return "ERROR: use a .docx (opens in LibreOffice Writer), .txt or .md path."
    except (OSError, zipfile.BadZipFile, ET.ParseError) as e:
        return f"ERROR: could not build document: {e}"
    words = len(re.findall(r"\w+", body))
    return (f"created {p} ({ext[1:]}, {words} words" + (f", header '{header}'" if header else "") + (f", footer '{footer}'" if footer else "")
            + "), verified: file re-opened and structure is valid. Next: open_app it.")
