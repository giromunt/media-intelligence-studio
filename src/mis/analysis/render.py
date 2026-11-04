"""Entregables del informe: Word (.docx editable) y PDF.

- Las marcas de tiempo visibles son opcionales (por defecto, sin ellas). Siempre
  se conservan internamente en ``*.report.json`` y en las propiedades del Word.
- Se distingue visualmente cita, observación en pantalla, interpretación y
  paráfrasis, y se incluye un apartado final de verificación.
"""

from __future__ import annotations

import html
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mis.analysis.summary import MODES, Point, Report
from mis.analysis.vision import KIND_LABELS
from mis.subtitles.formats import format_clock


@dataclass
class RenderOptions:
    include_timestamps: bool = False
    source_title: str = ""
    duration: float = 0.0
    job_id: str = ""
    external: bool = False


POINT_PREFIX = {
    "observación": "En pantalla: ",
    "inferencia": "Interpretación: ",
    "paráfrasis": "",
    "cita": "",
}


def _unquote(text: str) -> str:
    return text.strip("«»\"“” ")


def _ts(t: float | None, opts: RenderOptions) -> str:
    return f" ({format_clock(t)})" if (opts.include_timestamps and t is not None) else ""


def _meta_line(report: Report, opts: RenderOptions) -> str:
    bits = [MODES.get(report.mode, report.mode)]
    if opts.source_title:
        bits.append(f"Fuente: {opts.source_title}")
    if opts.duration:
        bits.append(f"Duración {format_clock(opts.duration)}")
    bits.append(f"Generado el {datetime.now().strftime('%d/%m/%Y')} con {report.engine}"
                + (" (proveedor externo)" if opts.external else " (local)"))
    return " · ".join(bits)


def _figures(report: Report) -> dict[str, int]:
    order = []
    for s in report.sections:
        for cid in s.captures + [st.capture for st in s.steps if st.capture]:
            if cid and cid not in order and cid in report.captures:
                order.append(cid)
    return {cid: i + 1 for i, cid in enumerate(order)}


def _verification_lines(report: Report) -> list[str]:
    v = report.verification
    lines = [
        "Las citas literales se han comprobado contra la transcripción; las que no aparecen se presentan como paráfrasis "
        f"({v.get('quotes_converted_to_paraphrase', 0)} en este informe).",
        "Cada cifra se ha buscado en la transcripción y en el texto visible de las capturas.",
    ]
    un = v.get("unverified_numbers") or []
    if un:
        lines.append(f"Cifras no encontradas en las fuentes ({len(un)}): revísalas antes de usar el informe.")
        for u in un[:15]:
            lines.append(f"• {', '.join(u['numbers'])} — en «{u['section']}»")
    else:
        lines.append("No se han encontrado cifras sin respaldo en las fuentes.")
    illegible = [c for c in report.captures.values() if (c.get("analysis") or {}).get("legibility") == "poor"]
    if illegible:
        lines.append(f"{len(illegible)} captura(s) con texto poco legible: su contenido puede estar incompleto.")
    return lines


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------


def write_docx(report: Report, captures_dir: Path, dest: Path, opts: RenderOptions) -> Path:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor

    INK = RGBColor(0x1B, 0x23, 0x30)
    MUTED = RGBColor(0x5E, 0x68, 0x76)
    WARN = RGBColor(0xA8, 0x32, 0x2D)
    BLUE = RGBColor(0x24, 0x52, 0x7A)

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(11)
    for name, size in (("Title", 24), ("Heading 1", 15), ("Heading 2", 12)):
        doc.styles[name].font.color.rgb = BLUE if name != "Title" else INK
        doc.styles[name].font.size = Pt(size)
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Cm(2.2)
    width = sec.page_width - sec.left_margin - sec.right_margin

    doc.add_heading(report.title, level=0)
    meta = doc.add_paragraph()
    r = meta.add_run(_meta_line(report, opts))
    r.font.size, r.font.color.rgb = Pt(9), MUTED

    if report.executive_summary:
        doc.add_heading("Resumen ejecutivo", level=1)
        for para in report.executive_summary:
            doc.add_paragraph(para)

    figs = _figures(report)
    placed: set[str] = set()

    def add_capture(cid: str) -> None:
        cap = report.captures.get(cid)
        if not cap or cid in placed:
            return
        img = captures_dir / cap["file"]
        if not img.exists():
            return
        placed.add(cid)
        doc.add_picture(str(img), width=int(width))
        doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        a = cap.get("analysis") or {}
        cap_p = doc.add_paragraph()
        cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        label = a.get("title") or KIND_LABELS.get(a.get("kind", ""), "Captura")
        run = cap_p.add_run(f"Figura {figs.get(cid, len(placed))}. {label}{_ts(cap.get('t'), opts)}")
        run.italic, run.font.size, run.font.color.rgb = True, Pt(9), MUTED
        if a.get("legibility") == "poor":
            w = cap_p.add_run("  · texto poco legible")
            w.font.size, w.font.color.rgb = Pt(9), WARN

    def add_point(p: Point) -> None:
        para = doc.add_paragraph(style="List Bullet")
        prefix = POINT_PREFIX.get(p.type, "")
        if prefix:
            pr = para.add_run(prefix)
            pr.bold = True
            pr.font.color.rgb = MUTED if p.type == "inferencia" else INK
        if p.type == "cita":
            run = para.add_run(f"«{_unquote(p.text)}»")
            run.italic = True
        else:
            run = para.add_run(p.text)
            if p.type == "inferencia":
                run.font.color.rgb = MUTED
        if p.time is not None and opts.include_timestamps:
            t = para.add_run(_ts(p.time, opts))
            t.font.size, t.font.color.rgb = Pt(9), MUTED
        for f in p.flags:
            w = para.add_run(f"  ⚠ {f}")
            w.font.size, w.font.color.rgb = Pt(9), WARN

    for s in report.sections:
        doc.add_heading(s.heading + (f" ({format_clock(s.start)}–{format_clock(s.end)})" if opts.include_timestamps else ""), level=1)
        if s.summary:
            doc.add_paragraph(s.summary)
        step_caps = {st.capture for st in s.steps if st.capture}
        if report.mode == "multimodal":
            for cid in s.captures:
                add_capture(cid)
        for p in s.points:
            add_point(p)
        if s.steps:
            doc.add_heading("Pasos", level=2)
            for st in s.steps:
                para = doc.add_paragraph(style="List Number")
                para.add_run(st.text)
                if opts.include_timestamps and st.time is not None:
                    t = para.add_run(_ts(st.time, opts))
                    t.font.size, t.font.color.rgb = Pt(9), MUTED
                for f in st.flags:
                    w = para.add_run(f"  ⚠ {f}")
                    w.font.size, w.font.color.rgb = Pt(9), WARN
                if st.capture:
                    add_capture(st.capture)
        if report.mode == "guide":
            for cid in s.captures:
                if cid not in step_caps:
                    add_capture(cid)
        if s.warnings:
            wp = doc.add_paragraph()
            wr = wp.add_run("A verificar: " + " ".join(s.warnings))
            wr.font.size, wr.font.color.rgb = Pt(9), WARN

    doc.add_heading("Notas de verificación", level=1)
    for line in _verification_lines(report):
        p = doc.add_paragraph(line)
        p.runs[0].font.size = Pt(9)
    legend = doc.add_paragraph()
    lr = legend.add_run("Leyenda: «cursiva entre comillas» = cita literal del audio; «En pantalla» = observado en una "
                        "captura; «Interpretación» = deducción del modelo, a contrastar.")
    lr.font.size, lr.font.color.rgb = Pt(9), MUTED

    cp = doc.core_properties
    cp.title = report.title
    cp.subject = MODES.get(report.mode, report.mode)
    cp.author = "Media Intelligence Studio"
    cp.comments = json.dumps({"job": opts.job_id, "engine": report.engine,
                              "trazabilidad": "marcas de tiempo internas en el archivo .report.json"}, ensure_ascii=False)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial.docx")
    doc.save(str(tmp))
    os.replace(tmp, dest)
    return dest


# ---------------------------------------------------------------------------
# PDF (Qt: sin dependencias adicionales)
# ---------------------------------------------------------------------------


def report_html(report: Report, captures_dir: Path, opts: RenderOptions, image_url) -> str:
    e = html.escape
    figs = _figures(report)
    placed: set[str] = set()
    out = [
        "<html><body style='font-family:Calibri,Arial,sans-serif; color:#1B2330;'>",
        f"<h1 style='font-size:22pt; margin-bottom:2pt'>{e(report.title)}</h1>",
        f"<p style='color:#5E6876; font-size:8.5pt'>{e(_meta_line(report, opts))}</p>",
    ]

    def cap_html(cid: str) -> str:
        cap = report.captures.get(cid)
        if not cap or cid in placed or not (captures_dir / cap["file"]).exists():
            return ""
        placed.add(cid)
        a = cap.get("analysis") or {}
        label = a.get("title") or KIND_LABELS.get(a.get("kind", ""), "Captura")
        return (f"<p align='center'><img src='{image_url(cid, captures_dir / cap['file'])}' width='560'></p>"
                f"<p align='center' style='color:#5E6876; font-size:8.5pt'><i>Figura {figs.get(cid, len(placed))}. "
                f"{e(label)}{e(_ts(cap.get('t'), opts))}</i></p>")

    def point_html(p: Point) -> str:
        flags = "".join(f" <span style='color:#A8322D; font-size:8.5pt'>⚠ {e(f)}</span>" for f in p.flags)
        ts = f" <span style='color:#5E6876; font-size:8.5pt'>{e(_ts(p.time, opts))}</span>" if opts.include_timestamps else ""
        if p.type == "cita":
            body = f"<i>«{e(_unquote(p.text))}»</i>"
        elif p.type == "observación":
            body = f"<b>En pantalla:</b> {e(p.text)}"
        elif p.type == "inferencia":
            body = f"<b style='color:#5E6876'>Interpretación:</b> <span style='color:#5E6876'>{e(p.text)}</span>"
        else:
            body = e(p.text)
        return f"<li>{body}{ts}{flags}</li>"

    if report.executive_summary:
        out.append("<h2 style='color:#24527A'>Resumen ejecutivo</h2>")
        out += [f"<p>{e(x)}</p>" for x in report.executive_summary]
    for s in report.sections:
        head = s.heading + (f" ({format_clock(s.start)}–{format_clock(s.end)})" if opts.include_timestamps else "")
        out.append(f"<h2 style='color:#24527A'>{e(head)}</h2>")
        if s.summary:
            out.append(f"<p>{e(s.summary)}</p>")
        if report.mode == "multimodal":
            out += [cap_html(c) for c in s.captures]
        if s.points:
            out.append("<ul>" + "".join(point_html(p) for p in s.points) + "</ul>")
        if s.steps:
            out.append("<h3>Pasos</h3><ol>")
            for st in s.steps:
                flags = "".join(f" <span style='color:#A8322D; font-size:8.5pt'>⚠ {e(f)}</span>" for f in st.flags)
                out.append(f"<li>{e(st.text)}{e(_ts(st.time, opts))}{flags}{cap_html(st.capture) if st.capture else ''}</li>")
            out.append("</ol>")
        if report.mode == "guide":
            out += [cap_html(c) for c in s.captures]
        if s.warnings:
            out.append(f"<p style='color:#A8322D; font-size:8.5pt'>A verificar: {e(' '.join(s.warnings))}</p>")
    out.append("<h2 style='color:#24527A'>Notas de verificación</h2>")
    out += [f"<p style='font-size:8.5pt'>{e(x)}</p>" for x in _verification_lines(report)]
    out.append("</body></html>")
    return "\n".join(out)


def write_pdf(report: Report, captures_dir: Path, dest: Path, opts: RenderOptions) -> Path:
    from PySide6.QtCore import QMarginsF, QSizeF, QUrl
    from PySide6.QtGui import QGuiApplication, QImage, QPageLayout, QPageSize, QPdfWriter, QTextDocument

    if QGuiApplication.instance() is None:  # uso desde la línea de órdenes
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QGuiApplication([])  # noqa: F841
    doc = QTextDocument()

    def image_url(cid: str, path: Path) -> str:
        img = QImage(str(path))
        if img.width() > 1600:
            img = img.scaledToWidth(1600)
        doc.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(f"cap://{cid}"), img)
        return f"cap://{cid}"

    doc.setHtml(report_html(report, captures_dir, opts, image_url))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".partial.pdf")
    writer = QPdfWriter(str(tmp))
    writer.setResolution(120)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                                     QMarginsF(18, 18, 18, 18), QPageLayout.Unit.Millimeter))
    writer.setTitle(report.title)
    writer.setCreator("Media Intelligence Studio")
    rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(rect.width(), rect.height()))
    doc.print_(writer)
    del writer
    os.replace(tmp, dest)
    return dest
