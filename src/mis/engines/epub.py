"""Lectura y escritura de libros EPUB para traducirlos conservando el formato.

Un EPUB es un ZIP con páginas XHTML, hojas de estilo, imágenes y un índice.
Aquí solo se toca el **texto**: cada párrafo, título, celda o elemento de lista
se extrae como una «unidad», se traduce y se vuelve a colocar en el mismo
sitio. Todo lo demás (estilos, imágenes, fuentes, estructura, enlaces) se copia
byte a byte.

El formato dentro de un párrafo (cursivas, negritas, enlaces, notas) se
representa con marcas ``⟦1⟧…⟦/1⟧`` (y ``⟦2/⟧`` para elementos vacíos como una
imagen o un salto de línea). Un modelo de lenguaje puede conservarlas al
traducir; si no lo hace, o con traductores que no las admiten, se recolocan
por posición (:func:`project_markers`).

Los libros con DRM no se pueden traducir (ni se intenta quitar la protección).
"""

from __future__ import annotations
from mis.i18n import tr

import html.entities
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

from mis.core.errors import MISError

XHTML = "http://www.w3.org/1999/xhtml"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
NCX = "http://www.daisy.org/z3986/2005/ncx/"
CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
ENC = "http://www.w3.org/2001/04/xmlenc#"

SKIP = {"script", "style", "code", "pre", "kbd", "samp", "var", "math", "svg", "head", "template", "noscript",
        "textarea", "audio", "video", "object"}
EMPTY = {"br", "img", "hr", "wbr", "input", "embed", "source", "col", "area"}
# Elementos de bloque «de verdad»: si un elemento contiene alguno, no es una unidad
STRUCTURAL = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "blockquote", "figcaption", "dt", "dd",
              "div", "caption", "section", "article", "aside", "header", "footer", "nav", "ol", "ul", "tr",
              "table", "figure", "dl", "pre", "hr", "address", "summary", "center", "body"}
FONT_OBFUSCATION = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")

MARK = re.compile(r"⟦(/?)(\d+)(/?)⟧")
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


def _local(el) -> str:
    tag = el.tag
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


@dataclass
class Unit:
    """Un párrafo (o título, celda…) traducible."""

    id: str  # «archivo#n»
    text: str  # con marcas ⟦n⟧ si hay formato en línea
    plain: str  # sin marcas
    kind: str = "p"

    @property
    def has_markup(self) -> bool:
        return self.text != self.plain


@dataclass
class _Doc:
    name: str  # ruta dentro del ZIP
    tree: object = None
    kind: str = "xhtml"  # xhtml | ncx | opf
    slots: dict = field(default_factory=dict)  # id de unidad -> (elemento, {n: elemento en línea original})


def strip_markers(text: str) -> str:
    return MARK.sub("", text)


def plain_text(text: str) -> str:
    """Texto para traducir sin marcas: un salto de línea o una imagen separan palabras."""
    return " ".join(MARK.sub(lambda m: " " if m.group(3) else "", text).split())


class Book:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            self.zip = zipfile.ZipFile(self.path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise MISError(tr("El archivo no es un EPUB válido."), detail=str(exc)) from exc
        names = set(self.zip.namelist())
        if "META-INF/container.xml" not in names:
            raise MISError(tr("El archivo no es un EPUB válido (falta su índice interno)."))
        self._check_drm(names)
        cont = etree.fromstring(self.zip.read("META-INF/container.xml"))
        root = cont.find(f".//{{{CONTAINER}}}rootfile")
        if root is None or not root.get("full-path"):
            raise MISError(tr("El EPUB no indica dónde está su contenido."))
        self.opf_name = root.get("full-path")
        self.opf = etree.fromstring(self.zip.read(self.opf_name))
        self.base = posixpath.dirname(self.opf_name)
        self.docs: list[_Doc] = []
        self.units: list[Unit] = []
        self._load()

    # ------------------------------------------------------------------
    def _check_drm(self, names: set[str]) -> None:
        if "META-INF/rights.xml" in names:
            raise MISError(tr("Este libro está protegido con DRM y no se puede traducir."),
                           hint=tr("La aplicación no quita protecciones. Usa una edición sin DRM."))
        if "META-INF/encryption.xml" in names:
            try:
                enc = etree.fromstring(self.zip.read("META-INF/encryption.xml"))
            except etree.XMLSyntaxError:
                enc = None
            methods = [m.get("Algorithm", "") for m in enc.iter(f"{{{ENC}}}EncryptionMethod")] if enc is not None else ["?"]
            if any(not a.startswith(FONT_OBFUSCATION) for a in methods):
                raise MISError(tr("Este libro está protegido con DRM y no se puede traducir."),
                               hint=tr("La aplicación no quita protecciones. Usa una edición sin DRM."))

    def _href(self, href: str) -> str:
        return posixpath.normpath(posixpath.join(self.base, unquote(href.split("#")[0])))

    @property
    def title(self) -> str:
        el = self.opf.find(f".//{{{DC}}}title")
        return (el.text or "").strip() if el is not None else self.path.stem

    @property
    def language(self) -> str | None:
        el = self.opf.find(f".//{{{DC}}}language")
        code = (el.text or "").strip().lower() if el is not None else ""
        return code.split("-")[0] or None

    @property
    def author(self) -> str:
        el = self.opf.find(f".//{{{DC}}}creator")
        return (el.text or "").strip() if el is not None else ""

    def cover_bytes(self) -> tuple[bytes, str] | None:
        """Imagen de portada (bytes, extensión), si el libro la declara."""
        items = {i.get("id"): i for i in self.opf.iter(f"{{{OPF}}}item")}
        cover = next((i for i in items.values() if "cover-image" in (i.get("properties") or "").split()), None)
        if cover is None:
            meta = next((m for m in self.opf.iter(f"{{{OPF}}}meta") if m.get("name") == "cover"), None)
            cover = items.get(meta.get("content")) if meta is not None else None
        if cover is None or not (cover.get("media-type") or "").startswith("image/"):
            return None
        try:
            name = self._href(cover.get("href"))
            return self.zip.read(name), posixpath.splitext(name)[1].lower() or ".jpg"
        except KeyError:
            return None

    # ------------------------------------------------------------------
    def _load(self) -> None:
        names = set(self.zip.namelist())
        items = list(self.opf.iter(f"{{{OPF}}}item"))
        by_id = {i.get("id"): i for i in items}
        order: list[str] = []
        for ref in self.opf.iter(f"{{{OPF}}}itemref"):
            it = by_id.get(ref.get("idref"))
            if it is not None:
                order.append(it.get("id"))
        rest = [i.get("id") for i in items if i.get("id") not in order]
        for iid in order + rest:
            it = by_id[iid]
            mt = (it.get("media-type") or "").lower()
            name = self._href(it.get("href") or "")
            if name not in names:
                continue
            if mt in ("application/xhtml+xml", "text/html"):
                self._load_xhtml(name)
            elif mt == "application/x-dtbncx+xml":
                self._load_ncx(name)
        # Título del libro (metadatos)
        doc = _Doc(self.opf_name, self.opf, "opf")
        el = self.opf.find(f".//{{{DC}}}title")
        if el is not None and (el.text or "").strip():
            uid = f"{self.opf_name}#title"
            doc.slots[uid] = (el, {})
            self.units.append(Unit(uid, el.text.strip(), el.text.strip(), "title"))
        self.docs.append(doc)

    @staticmethod
    def _parse(data: bytes):
        text = data.decode("utf-8-sig", "replace")

        def ent(m):
            name = m.group(1)
            if name in ("amp", "lt", "gt", "quot", "apos"):
                return m.group(0)
            cp = html.entities.name2codepoint.get(name)
            return f"&#{cp};" if cp else m.group(0)

        text = re.sub(r"&([A-Za-z][A-Za-z0-9]*);", ent, text)
        parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True)
        return etree.fromstring(text.encode("utf-8"), parser).getroottree()

    def _load_ncx(self, name: str) -> None:
        try:
            tree = self._parse(self.zip.read(name))
        except etree.XMLSyntaxError:
            return
        doc = _Doc(name, tree, "ncx")
        n = 0
        for el in tree.getroot().iter(f"{{{NCX}}}text"):
            t = (el.text or "").strip()
            if t and _LETTER.search(t):
                n += 1
                uid = f"{name}#{n}"
                doc.slots[uid] = (el, {})
                self.units.append(Unit(uid, t, t, "toc"))
        self.docs.append(doc)

    def _load_xhtml(self, name: str) -> None:
        try:
            tree = self._parse(self.zip.read(name))
        except etree.XMLSyntaxError:
            return
        root = tree.getroot()
        if root is None:
            return
        doc = _Doc(name, tree)
        counter = [0]

        def is_unit(el) -> bool:
            """Tiene texto propio y ningún descendiente estructural."""
            for d in el.iterdescendants():
                if _local(d) in STRUCTURAL:
                    return False
            return True

        def has_text(el) -> bool:
            return bool(_LETTER.search("".join(el.itertext())))

        def walk(el) -> None:
            tag = _local(el)
            if not tag or tag in SKIP or el.get("translate") == "no":
                if tag == "head":
                    for t in el:
                        if _local(t) == "title" and (t.text or "").strip():
                            add(t)
                return
            if tag in STRUCTURAL or tag == "html":
                if tag != "html" and tag != "body" and is_unit(el):
                    if has_text(el):
                        add(el)
                    return
                # Bloque con hijos estructurales: su texto suelto se trata aparte
                if tag not in ("html",) and _direct_text(el):
                    wrap_loose_text(el)
                for child in list(el):
                    walk(child)
            else:  # elemento en línea suelto directamente bajo un contenedor
                if has_text(el) and is_unit(el):
                    add(el)
                else:
                    for child in list(el):
                        walk(child)

        def wrap_loose_text(el) -> None:
            """Texto directo de un contenedor mixto (p. ej. <div>Texto<p>…</p></div>)."""
            if el.text and _LETTER.search(el.text):
                add_text(el, None)
            for child in el:
                if child.tail and _LETTER.search(child.tail):
                    add_text(el, child)

        def add_text(parent, after) -> None:
            counter[0] += 1
            uid = f"{name}#{counter[0]}"
            raw = parent.text if after is None else after.tail
            doc.slots[uid] = (("text", parent, after), {})
            self.units.append(Unit(uid, _norm(raw), _norm(raw), "text"))

        def add(el) -> None:
            counter[0] += 1
            uid = f"{name}#{counter[0]}"
            text, inl = _to_markers(el)
            doc.slots[uid] = (el, inl)
            self.units.append(Unit(uid, text, plain_text(text), _local(el)))

        walk(root)
        self.docs.append(doc)

    # ------------------------------------------------------------------
    def apply(self, translations: dict[str, str]) -> int:
        """Coloca las traducciones (id → texto, con o sin marcas). Devuelve cuántas se aplicaron."""
        n = 0
        for doc in self.docs:
            for uid, (slot, inl) in doc.slots.items():
                t = translations.get(uid)
                if t is None or not t.strip():
                    continue
                if isinstance(slot, tuple):
                    _kind, parent, after = slot
                    old = parent.text if after is None else after.tail
                    new = _keep_space(old, strip_markers(t))
                    if after is None:
                        parent.text = new
                    else:
                        after.tail = new
                else:
                    _from_markers(slot, t, inl)
                n += 1
        return n

    def set_language(self, lang: str) -> None:
        for el in self.opf.iter(f"{{{DC}}}language"):
            el.text = lang
            break
        for doc in self.docs:
            if doc.kind == "xhtml":
                root = doc.tree.getroot()
                for attr in ("lang", "{http://www.w3.org/XML/1998/namespace}lang"):
                    if root.get(attr):
                        root.set(attr, lang)

    def save(self, dest: Path) -> Path:
        changed = {}
        for doc in self.docs:
            if doc.kind == "opf":
                changed[doc.name] = etree.tostring(doc.tree, xml_declaration=True, encoding="utf-8")
            else:
                changed[doc.name] = etree.tostring(doc.tree, xml_declaration=True, encoding="utf-8",
                                                   doctype=doc.tree.docinfo.doctype or None)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        with zipfile.ZipFile(tmp, "w") as out:
            infos = self.zip.infolist()
            if "mimetype" in self.zip.namelist():  # debe ir primero y sin comprimir
                out.writestr(zipfile.ZipInfo("mimetype"), self.zip.read("mimetype"), zipfile.ZIP_STORED)
            for info in infos:
                if info.filename == "mimetype":
                    continue
                data = changed.get(info.filename)
                if data is None:
                    data = self.zip.read(info.filename)
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.external_attr = info.external_attr
                out.writestr(zi, data, zipfile.ZIP_DEFLATED if info.compress_type != zipfile.ZIP_STORED
                             else zipfile.ZIP_STORED)
        from mis.core.config import replace_with_retry

        replace_with_retry(tmp, dest)
        return dest

    def close(self) -> None:
        self.zip.close()


# ---------------------------------------------------------------------------
# Texto ↔ marcas
# ---------------------------------------------------------------------------


def _norm(text: str | None) -> str:
    return " ".join((text or "").split())


def _direct_text(el) -> bool:
    if el.text and _LETTER.search(el.text):
        return True
    return any(c.tail and _LETTER.search(c.tail) for c in el)


def _keep_space(old: str | None, new: str) -> str:
    old = old or ""
    lead = old[: len(old) - len(old.lstrip())]
    trail = old[len(old.rstrip()):]
    return (" " if lead else "") + new + (" " if trail else "")


def _to_markers(el) -> tuple[str, dict]:
    """Texto del elemento con marcas para sus hijos en línea, y los elementos originales."""
    inl: dict[int, object] = {}
    counter = [0]

    def rec(node) -> str:
        out = [node.text or ""]
        for child in node:
            tag = _local(child)
            if not tag:  # comentario o instrucción: se conserva su posición aproximada (se omite)
                out.append(child.tail or "")
                continue
            counter[0] += 1
            n = counter[0]
            inl[n] = child
            if tag in EMPTY or tag in SKIP or (len(child) == 0 and not (child.text or "").strip()):
                out.append(f"⟦{n}/⟧")
            else:
                out.append(f"⟦{n}⟧{rec(child)}⟦/{n}⟧")
            out.append(child.tail or "")
        return "".join(out)

    return _norm(rec(el)), inl


def valid_markers(source: str, translated: str) -> bool:
    """La traducción conserva exactamente las mismas marcas y bien anidadas."""
    def seq(t):
        return sorted(m.group(0) for m in MARK.finditer(t))

    if seq(source) != seq(translated):
        return False
    stack = []
    for m in MARK.finditer(translated):
        close, n, selfc = m.group(1), m.group(2), m.group(3)
        if selfc:
            continue
        if close:
            if not stack or stack.pop() != n:
                return False
        else:
            stack.append(n)
    return not stack


def _from_markers(el, text: str, inl: dict) -> None:
    """Reconstruye el contenido de ``el`` a partir del texto traducido con marcas."""
    import copy

    lead = " " if (el.text or "")[:1].isspace() else ""
    for child in list(el):
        el.remove(child)
    el.text = None
    stack: list[list] = [[el, None]]  # [elemento, último hijo añadido] por nivel

    def put(s: str) -> None:
        if not s:
            return
        cur, last = stack[-1]
        if last is None:
            cur.text = (cur.text or "") + s
        else:
            last.tail = (last.tail or "") + s

    pos = 0
    for m in MARK.finditer(text):
        put(text[pos:m.start()])
        pos = m.end()
        close, n, selfc = m.group(1), int(m.group(2)), m.group(3)
        orig = inl.get(n)
        if orig is None:
            continue
        if selfc:
            new = copy.deepcopy(orig)
            new.tail = None
            stack[-1][0].append(new)
            stack[-1][1] = new
        elif not close:
            new = etree.SubElement(stack[-1][0], orig.tag, attrib=dict(orig.attrib))
            stack[-1][1] = new
            stack.append([new, None])
        elif len(stack) > 1:
            stack.pop()
    put(text[pos:])
    if lead and el.text:
        el.text = lead + el.text


def project_markers(source: str, translated_plain: str, spans: dict[str, str] | None = None) -> str:
    """Recoloca en ``translated_plain`` las marcas de ``source`` (solo las del primer nivel).

    Para cada tramo con formato se busca su propia traducción (``spans``: texto
    original del tramo → traducción) dentro de la frase traducida; si no aparece,
    se coloca en la misma posición relativa, ajustada a límites de palabra.
    """
    plain_src = strip_markers(source)
    if not MARK.search(source) or not translated_plain.strip():
        return translated_plain
    # Tramos de primer nivel: (n, inicio, fin en el texto sin marcas, vacío)
    regions = []
    depth, off, last_end = 0, 0, 0
    open_at: dict[str, int] = {}
    top = None
    for m in MARK.finditer(source):
        off += m.start() - last_end
        last_end = m.end()
        close, n, selfc = m.group(1), m.group(2), m.group(3)
        if selfc:
            if depth == 0:
                regions.append((n, off, off, True))
        elif not close:
            if depth == 0:
                top = n
                open_at[n] = off
            depth += 1
        else:
            depth -= 1
            if depth == 0 and top == n:
                regions.append((n, open_at[n], off, False))
    total = max(1, len(plain_src))
    T = translated_plain
    bounds = [0] + [m.end() for m in re.finditer(r"\s+", T)] + [len(T)]
    word_starts = sorted(set([0] + [m.end() for m in re.finditer(r"\s+", T)]))
    word_ends = sorted(set([m.start() for m in re.finditer(r"\s+", T)] + [len(T)]))

    def snap(pos: float, cands: list[int]) -> int:
        return min(cands, key=lambda c: abs(c - pos))

    inserts: list[tuple[int, int, str]] = []  # (posición, orden, marca)
    used_until = 0
    for order, (n, a, b, empty) in enumerate(regions):
        if empty:
            p = snap(len(T) * a / total, bounds)
            inserts.append((p, order * 2, f"⟦{n}/⟧"))
            continue
        src_span = plain_src[a:b].strip()
        start = end = None
        cand = (spans or {}).get(src_span)
        for needle in filter(None, (cand, src_span)):  # su traducción, o el texto tal cual (nombres, cifras)
            i = T.lower().find(needle.strip().lower(), used_until)
            if i >= 0 and needle.strip():
                start, end = i, i + len(needle.strip())
                break
        if start is None:
            start = snap(len(T) * a / total, word_starts)
            end = snap(len(T) * b / total, [e for e in word_ends if e > start] or [len(T)])
            start = max(start, snap(used_until, [w for w in word_starts if w >= used_until] or [used_until]))
            if end <= start:
                end = next((e for e in word_ends if e > start), len(T))
        used_until = end
        inserts.append((start, order * 2, f"⟦{n}⟧"))
        inserts.append((end, order * 2 + 1, f"⟦/{n}⟧"))
    out, pos = [], 0
    for p, _o, mark in sorted(inserts, key=lambda x: (x[0], x[1])):
        out.append(T[pos:p])
        out.append(mark)
        pos = p
    out.append(T[pos:])
    return "".join(out)


_PEEL = re.compile(r"^((?:⟦\d+⟧)+)(.*?)((?:⟦/\d+⟧)+)$", re.S)


def peel(text: str) -> tuple[str, str, str]:
    """Separa las marcas que envuelven todo el texto («⟦1⟧Título⟦/1⟧» → «Título»).

    Así el traductor recibe texto limpio y las marcas se vuelven a poner alrededor.
    """
    m = _PEEL.match(text)
    if not m:
        return "", text, ""
    opens = re.findall(r"\d+", m.group(1))
    closes = re.findall(r"\d+", m.group(3))
    core = m.group(2)
    n = 0
    while n < len(opens) and n < len(closes) and opens[len(opens) - 1 - n] == closes[n]:
        n += 1  # pares que casan desde dentro hacia fuera
    if n == 0 or n != len(opens) or n != len(closes):
        return "", text, ""
    # El interior no debe cerrar ninguna de las marcas exteriores
    if any(f"⟦/{o}⟧" in core or f"⟦{o}⟧" in core for o in opens):
        return "", text, ""
    return m.group(1), core.strip(), m.group(3)


def top_level_spans(source: str) -> list[str]:
    """Textos (sin marcas) de los tramos con formato de primer nivel."""
    out, depth, start, top = [], 0, 0, None
    for m in MARK.finditer(source):
        close, n, selfc = m.group(1), m.group(2), m.group(3)
        if selfc:
            continue
        if not close:
            if depth == 0:
                top, start = n, m.end()
            depth += 1
        else:
            depth -= 1
            if depth == 0 and top == n:
                t = strip_markers(source[start:m.start()]).strip()
                if t:
                    out.append(t)
    return out
