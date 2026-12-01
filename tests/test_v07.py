"""v0.7: traducción de libros EPUB conservando el formato."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from conftest import make_epub
from mis.engines import booktrans, epub, nmt
from mis.jobs.model import JobOptions, SourceKind, Stage
from mis.jobs.pipeline import Pipeline
from mis.jobs.store import JobStore, classify_path


def read(path, name="OEBPS/ch1.xhtml") -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(name).decode("utf-8")


# --- EPUB -------------------------------------------------------------------------------


def test_units_and_markers(sample_epub):
    book = epub.Book(sample_epub)
    texts = {u.id.split("/")[-1]: u.text for u in book.units}
    assert texts["ch1.xhtml#3"] == "It was a ⟦1⟧very⟦/1⟧ cold morning in ⟦2⟧London⟦/2⟧."
    assert texts["ch1.xhtml#4"] == "She opened the door.⟦1/⟧Nobody was there."
    assert texts["ch1.xhtml#6"] == "Inner paragraph with ⟦1⟧bold ⟦2⟧nested⟦/2⟧⟦/1⟧ words."
    assert texts["ch1.xhtml#5"] == "Loose text here"
    plain = " ".join(u.plain for u in book.units)
    assert "do not translate" not in plain and "Keep me" not in plain and "1984" not in plain
    assert book.title == "The Cold Morning" and book.language == "en" and book.author == "A. Writer"
    assert texts["toc.ncx#2"] == "Chapter One" and texts["nav.xhtml#3"] == "⟦1⟧Chapter One⟦/1⟧"
    book.close()


def test_roundtrip_keeps_everything_but_text(sample_epub, tmp_path):
    book = epub.Book(sample_epub)
    tr = {u.id: u.text.replace("cold morning", "matí fred").replace("very", "molt") for u in book.units}
    book.apply(tr)
    book.set_language("ca")
    out = book.save(tmp_path / "out.epub")
    book.close()
    with zipfile.ZipFile(out) as z, zipfile.ZipFile(sample_epub) as orig:
        assert z.namelist()[0] == "mimetype" and z.infolist()[0].compress_type == zipfile.ZIP_STORED
        assert sorted(z.namelist()) == sorted(orig.namelist())
        for name in ("OEBPS/style.css", "OEBPS/img.png", "META-INF/container.xml"):
            assert z.read(name) == orig.read(name)  # byte a byte
    html = read(out)
    assert '<p class="first">It was a <i>molt</i> matí fred in <a href="ch2.xhtml#x">London</a>.</p>' in html
    assert "<br/>" in html and '<img src="img.png" alt="map"/>' in html
    assert '<pre>print("do not translate")</pre>' in html and '<h1 class="chap" id="c1">' in html
    assert "<b>bold <i>nested</i></b>" in html
    assert 'xml:lang="ca"' in html and "<!DOCTYPE html>" in html and "html:" not in html
    assert "<dc:language>ca</dc:language>" in read(out, "OEBPS/content.opf")
    again = epub.Book(out)  # sigue siendo un EPUB legible con las mismas unidades
    assert len(again.units) == len(tr)
    again.close()


def test_marker_validation_and_projection():
    src = "It was a ⟦1⟧very⟦/1⟧ cold morning in ⟦2⟧London⟦/2⟧."
    assert epub.valid_markers(src, "Era un matí ⟦1⟧molt⟦/1⟧ fred a ⟦2⟧Londres⟦/2⟧.")
    assert not epub.valid_markers(src, "Era un matí ⟦1⟧molt fred a ⟦2⟧Londres⟦/2⟧.")
    assert not epub.valid_markers(src, "Era un matí molt fred a Londres.")
    assert not epub.valid_markers(src, "Era ⟦1⟧un ⟦2⟧matí⟦/1⟧ molt⟦/2⟧ fred.")
    # Con la traducción del tramo: se coloca exactamente
    out = epub.project_markers(src, "Era un matí molt fred a Londres.", {"very": "molt", "London": "Londres"})
    assert out == "Era un matí ⟦1⟧molt⟦/1⟧ fred a ⟦2⟧Londres⟦/2⟧."
    # Sin ella: nombres y cifras se encuentran tal cual; el resto, por posición y en palabras enteras
    out = epub.project_markers(src, "Era un matí molt fred a London.")
    assert epub.valid_markers(src, out) and "⟦2⟧London⟦/2⟧" in out
    assert epub.strip_markers(out) == "Era un matí molt fred a London."
    br = epub.project_markers("She opened the door.⟦1/⟧Nobody was there.", "Va obrir la porta. No hi havia ningú.")
    assert br.count("⟦1/⟧") == 1 and epub.strip_markers(br) == "Va obrir la porta. No hi havia ningú."
    assert epub.top_level_spans("a ⟦1⟧bold ⟦2⟧nested⟦/2⟧⟦/1⟧ b ⟦3/⟧") == ["bold nested"]


def test_drm_is_refused(tmp_path):
    enc = ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
           'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
           '<enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
           "</enc:EncryptedData></encryption>")
    p = make_epub(tmp_path / "drm.epub", {"META-INF/encryption.xml": enc})
    with pytest.raises(Exception, match="DRM"):
        epub.Book(p)
    # Las fuentes ofuscadas no son DRM
    font = enc.replace("http://www.w3.org/2001/04/xmlenc#aes128-cbc", "http://www.idpf.org/2008/embedding")
    epub.Book(make_epub(tmp_path / "fonts.epub", {"META-INF/encryption.xml": font})).close()
    bad = tmp_path / "no.epub"
    bad.write_bytes(b"esto no es un zip")
    with pytest.raises(Exception, match="no es un EPUB"):
        epub.Book(bad)


def test_split_sentences():
    s = booktrans.split_sentences('He said "Go." Then he left. Mr. Smith stayed! ¿Really? Yes.')
    assert s[0] == 'He said "Go."' and s[-1] == "Yes." and len(s) >= 4
    long = ", ".join(["word"] * 200) + "."
    assert all(len(x) <= 451 for x in booktrans.split_sentences(long))


# --- Traducción ---------------------------------------------------------------------------


def test_translate_book_with_llm_resumes(settings, sample_epub, fake_ollama, tmp_path):
    dest = tmp_path / "out.es.epub"
    work = tmp_path / "work"
    stats = booktrans.translate_book(settings, sample_epub, dest, "es", work)
    html = read(dest)
    assert '<p class="first">[ES] It was a <i>very</i> cold morning in <a href="ch2.xhtml#x">London</a>.</p>' in html
    assert "<title>[ES] Chapter One</title>" in html and "<li>[ES] First item</li>" in html
    assert "[ES] The Cold Morning" in read(dest, "OEBPS/content.opf")
    assert "[ES] Chapter One" in read(dest, "OEBPS/toc.ncx")
    assert stats["failed"] == 0 and stats["markup_projected"] == 0
    system = fake_ollama.book_requests[0]["messages"][0]["content"]
    assert "into Spanish" in system and "The Cold Morning" in system and "⟦1⟧" in system
    # «Chapter One» aparece 4 veces en el libro y se traduce una sola
    sent = [it["text"] for r in fake_ollama.book_requests for it in json.loads(r["messages"][1]["content"])["items"]]
    assert sent.count("Chapter One") == 1
    # Reanudar: nada que traducir de nuevo
    n = len(fake_ollama.book_requests)
    stats = booktrans.translate_book(settings, sample_epub, dest, "es", work)
    assert len(fake_ollama.book_requests) == n and stats["reused"] == stats["units"]
    # Un corte a medias (última línea incompleta) no estropea la reanudación
    f = work / "progress.es.jsonl"
    lines = f.read_text(encoding="utf-8").splitlines()
    f.write_text("\n".join(lines[:-2]) + '\n{"sig": "x", "k": ', encoding="utf-8")
    booktrans.translate_book(settings, sample_epub, dest, "es", work)
    assert 0 < len(fake_ollama.book_requests) - n <= 2


def test_llm_that_loses_marks_or_fails(settings, sample_epub, fake_ollama, tmp_path):
    fake_ollama.book_drop_markers = True
    fake_ollama.book_fail = {"Second item"}
    logs = []
    stats = booktrans.translate_book(settings, sample_epub, tmp_path / "o.epub", "es", tmp_path / "w", log=logs.append)
    html = read(tmp_path / "o.epub")
    assert stats["markup_projected"] == 3 and stats["failed"] == 1
    assert '<i>very</i>' in html and '<a href="ch2.xhtml#x">London</a>' in html and "<br/>" in html
    assert "<b>bold nested</b>" in html  # al recolocar se conserva el formato exterior (no el anidado)
    assert "<li>Second item</li>" in html  # se deja en el original y se avisa
    assert any("no se ha podido traducir" in x for x in logs)


def test_same_language_is_rejected(settings, sample_epub, tmp_path):
    with pytest.raises(Exception, match="ya está en"):
        booktrans.translate_book(settings, sample_epub, tmp_path / "o.epub", "en", tmp_path / "w")


def test_translate_book_with_aina(settings, sample_epub, tmp_path, monkeypatch, fake_ollama):
    from test_v06 import FakeSP, FakeTranslator

    tr = FakeTranslator()
    monkeypatch.setattr(nmt, "_load", lambda m, threads=0: (tr, FakeSP()))
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    stats = booktrans.translate_book(settings, sample_epub, tmp_path / "o.epub", "ca", tmp_path / "w")
    html = read(tmp_path / "o.epub")
    assert stats["engine"].startswith("Aina") and not fake_ollama.book_requests
    assert '<p class="first">IT WAS A <i>VERY</i> COLD MORNING IN <a href="ch2.xhtml#x">LONDON</a>.</p>' in html
    assert "SHE OPENED THE DOOR." in html and "<br/>" in html
    # frase a frase
    assert "She opened the door." in tr.batches[0] and "Nobody was there." in tr.batches[0]


# --- Trabajo completo ----------------------------------------------------------------------


def test_book_job_end_to_end(settings, sample_epub, fake_ollama):
    assert classify_path(sample_epub) == SourceKind.BOOK
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.BOOK, str(sample_epub), JobOptions(target_languages=["es"], glossary="door = portón"))
    assert Pipeline(job, settings).run(), job.error
    job = store.load(job.id)
    assert job.title == "The Cold Morning — A. Writer"
    assert [s.value for s in job.visible_stages()] == ["acquire", "translate"]
    out = [o for o in job.outputs if o.variant == "book"]
    assert len(out) == 1 and out[0].kind == "epub" and job.path(out[0].path).name == "The Cold Morning.es.epub"
    assert "door => portón" in fake_ollama.book_requests[0]["messages"][0]["content"]
    assert job.source_info["words"] > 20 and (job.work_dir / "thumb.jpg").exists()
    assert sample_epub.exists()  # el original no se toca
    # Volver a ejecutar no traduce nada; añadir un idioma solo traduce el nuevo
    n = len(fake_ollama.book_requests)
    assert Pipeline(store.load(job.id), settings).run() and len(fake_ollama.book_requests) == n
    job = store.load(job.id)
    job.options.target_languages = ["es", "ca"]
    job.save()
    assert Pipeline(job, settings).run()
    new = fake_ollama.book_requests[n:]
    assert new and all("into Catalan" in r["messages"][0]["content"] for r in new)
    assert len([o for o in store.load(job.id).outputs if o.variant == "book"]) == 2


def test_book_job_without_target_or_with_drm(settings, sample_epub, tmp_path, fake_ollama):
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.BOOK, str(sample_epub), JobOptions())
    assert not Pipeline(job, settings).run()
    assert "idioma" in store.load(job.id).error["message"]
    drm = make_epub(tmp_path / "drm.epub", {"META-INF/rights.xml": "<rights/>"})
    job = store.create(SourceKind.BOOK, str(drm), JobOptions(target_languages=["es"]))
    assert not Pipeline(job, settings).run()
    err = store.load(job.id).error
    assert "DRM" in err["message"] and err["stage"] == Stage.ACQUIRE.value


# --- Interfaz ----------------------------------------------------------------------------------


def test_book_dialog(qtbot, settings, sample_epub, tmp_path, monkeypatch):
    from mis.ui import book_dialog as bd

    bad = tmp_path / "roto.epub"
    bad.write_bytes(b"x")
    dlg = bd.BookDialog(settings, [str(sample_epub), str(bad)])
    qtbot.addWidget(dlg)
    assert dlg.valid_books() == [str(sample_epub)]
    assert not dlg.ok_btn.isEnabled()
    dlg.targets["es"].setChecked(True)
    assert dlg.ok_btn.isEnabled() and "lento en CPU" in dlg.hint.text()
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    dlg.targets["ca"].setChecked(True)
    assert "Aina" in dlg.hint.text() and "minutos" in dlg.hint.text()
    dlg.glossary.setPlainText("door = porta")
    dlg._accept()
    o = dlg.result_options
    assert o.target_languages == ["es", "ca"] and o.glossary == "door = porta" and o.source_language is None
    # No se puede traducir al mismo idioma del libro
    dlg2 = bd.BookDialog(settings, [str(sample_epub)])
    qtbot.addWidget(dlg2)
    dlg2.targets["en"].setChecked(True)
    shown = []
    monkeypatch.setattr(bd.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    dlg2._accept()
    assert dlg2.result_options is None and "ya está en" in shown[0]


def test_main_window_routes_epub_and_shows_book(qtbot, settings, sample_epub, fake_ollama, monkeypatch):
    from mis.jobs.queue import JobQueue
    from mis.ui import book_dialog as bd
    from mis.ui.main_window import MainWindow

    store = JobStore(settings.resolved_workspace())
    q = JobQueue(store, lambda: settings)
    w = MainWindow(settings, store, q, run_diagnostics=False)
    qtbot.addWidget(w)
    try:
        def fake_exec(self):
            self.targets["es"].setChecked(True)
            self._accept()
            return bd.BookDialog.DialogCode.Accepted

        monkeypatch.setattr(bd.BookDialog, "exec", fake_exec)
        with qtbot.waitSignal(q.finished, timeout=60000):
            w.new_job([str(sample_epub)])
        w.reload_jobs()
        job = next(iter(w.jobs.values()))
        assert job.is_book and job.status == "completed", job.error
        w.view.set_job(job)
        assert not w.view.tabs.isTabVisible(w.view.tabs.indexOf(w.view.editor))
        assert w.view.tabs.tabText(w.view.tabs.currentIndex()) == "Archivos"
    finally:
        q.shutdown()


def test_restore_dialogue_quotes():
    r = booktrans.restore_quotes
    assert r('"What a silly man!', "Quin home més ximple!", "ca") == '"Quin home més ximple!'
    assert r('But it is too late now."', "Però ja és massa tard.", "ca") == 'Però ja és massa tard."'
    assert r('"Blessed be thy God!" she said.', "¡Beneït sigui el teu Déu!, va dir.", "ca").startswith('"Beneït')
    assert r('He said "no".', "Va dir que no.", "ca") == "Va dir que no."  # cita interior: no se inventa
    assert r("Plain.", "Pla.", "ca") == "Pla." and r('"Hi."', '"Hola."', "es") == '"Hola."'


# --- OPUS-MT inglés → castellano -----------------------------------------------------------


def test_opus_model_download_converts_locally(monkeypatch, tmp_path):
    import io
    import sys
    import types

    from mis.core import download as dl

    m = nmt.find("en", "es")
    assert m.family == "OPUS-MT" and m.kind == "opus-zip" and "pouta.csc.fi" in m.url
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in (("decoder.yml", "models: [m.npz]\nvocabs: [v.yml, v.yml]\n"), ("m.npz", "pesos"),
                           ("v.yml", "a: 0\n"), ("source.spm", "s"), ("target.spm", "t"), ("README.md", "x"),
                           ("../fuera.spm", "malo")):
            z.writestr(name, data)
    payload = buf.getvalue()

    class R(io.BytesIO):
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(dl.urllib.request, "urlopen", lambda req, timeout=0, **kw: R(payload))
    seen = {}

    class FakeConverter:
        def __init__(self, model_dir):
            seen["files"] = sorted(p.name for p in __import__("pathlib").Path(model_dir).iterdir())
            self.dir = model_dir

        def convert(self, out, quantization=None, force=False):
            seen["quant"] = quantization
            o = __import__("pathlib").Path(out)
            o.mkdir(parents=True)
            for f in ("model.bin", "config.json", "shared_vocabulary.json"):
                (o / f).write_text("{}")

    fake = types.ModuleType("ctranslate2.converters")
    fake.OpusMTConverter = FakeConverter
    monkeypatch.setitem(sys.modules, "ctranslate2.converters", fake)
    import dataclasses
    import hashlib

    from mis.core.errors import MISError

    with pytest.raises(MISError):  # el paquete no coincide con la suma fijada: se descarta
        nmt.download_model(m)
    assert not nmt.model_ready(m)
    m = dataclasses.replace(m, sha256=hashlib.sha256(payload).hexdigest())
    d = nmt.download_model(m)
    assert nmt.model_ready(m) and (d / "source.spm").read_text() == "s"
    assert seen["quant"] == "int8" and "README.md" not in seen["files"] and "fuera.spm" in seen["files"]
    assert not (nmt.models_root() / "fuera.spm").exists()  # nada fuera de la carpeta temporal
    assert len(nmt.info(m)["archive_sha256"]) == 64
    assert not list(nmt.models_root().glob("*.descargando"))  # sin restos (ni el zip ni el original)


def test_spanish_uses_opus_when_downloaded(settings, monkeypatch):
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    monkeypatch.setattr(nmt, "model_ready", lambda m: m.tgt == "es")
    assert nmt.choose(settings, "en", "es")[0] == "nmt"
    assert nmt.choose(settings, "fr", "es") == ("ollama", None)  # solo hay inglés → castellano
    settings.translation_engines = {"es": "ollama"}
    assert nmt.choose(settings, "en", "es") == ("ollama", None)


def test_two_tokenizers(settings, monkeypatch):
    """OPUS-MT usa un tokenizador para el original y otro para la traducción."""
    from test_v06 import FakeSP, FakeTranslator

    class Out(FakeSP):
        def decode(self, pieces):
            return "ES:" + " ".join(pieces)

    monkeypatch.setattr(nmt, "_load", lambda m, threads=0: (FakeTranslator(), FakeSP(), Out()))
    out = nmt.NMTTranslator(settings, nmt.find("en", "es")).translate_texts(["hello there"])
    assert out == ["ES:HELLO THERE"]


def test_restore_quotes_drops_dialogue_dash_and_unknown_mark():
    from mis.engines.booktrans import restore_quotes

    out = restore_quotes('"What dost thou mean by this?" she inquired.', "—¿Qué quieres decir con esto? preguntó ella.", "es")
    assert out.startswith('"¿Qué') and "—" not in out
    assert restore_quotes("He left.", "Se fue.", "es") == "Se fue."


def test_https_context_uses_system_trust():
    import ssl

    from mis.core import net

    ctx = net.ssl_context()
    assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED
    assert net.ssl_context() is ctx


def test_opus_model_is_pinned():
    from mis.engines import nmt

    m = nmt.CATALOG[("en", "es")]
    assert len(m.sha256) == 64 and m.approx_mb > 800


def test_dialogue_segments_and_join():
    seg, join = booktrans.dialogue_segments, booktrans.join_dialogue
    t = "“You shouldn’t have come,” said the keeper. “Nobody climbs these stairs.”"
    assert seg(t) == [("“", "You shouldn’t have come,", "”"), ("", "said the keeper.", ""),
                      ("“", "Nobody climbs these stairs.", "”")]
    assert seg("“What took you so long?”") == [("“", "What took you so long?", "”")]
    assert seg("“It goes on in the next paragraph.") == [("“", "It goes on in the next paragraph.", "")]
    assert seg("No quotes here.") is None and seg('one " stray') is None and seg("closes only.”") is None
    out = join([("“", "No deberías haber venido,", "”"), ("", "dijo el farero.", ""),
                ("“", "Nadie sube estas escaleras.", "”")], "es")
    assert out == "“No deberías haber venido”, dijo el farero. “Nadie sube estas escaleras”."
    assert join([("“", "Why so long?", "”"), ("", ", she shouted.", "")], "en") == "“Why so long?”, she shouted."
    assert booktrans._fit_fragment("said the keeper,", "Dijo el portero.") == "dijo el portero,"
    assert booktrans._fit_fragment("Martha said", "Martha dijo.") == "Martha dijo"
    assert booktrans.tidy("No lo he hecho dijo el señor Hale , y no", "es") == "No lo he hecho dijo el señor Hale, y no"
    assert booktrans.tidy("Qui est là ?", "fr") == "Qui est là ?"


def test_book_dialogue_keeps_inner_quotes(monkeypatch, tmp_path, settings):
    """El traductor especializado pierde las comillas interiores: se reponen por tramos."""
    class Lossy:
        def __init__(self, *a, **k):
            pass

        def check_ready(self):
            pass

        def translate_texts(self, texts, cancel=None, progress=None, batch=16):
            # como el traductor real: sin comillas, con mayúscula y punto final propios
            return ["T" + t.strip("“”\"").rstrip(",")[1:] + ("" if t.rstrip()[-1] in ".?!" else ".") for t in texts]

    monkeypatch.setattr(nmt, "NMTTranslator", Lossy)
    monkeypatch.setattr(nmt, "model_ready", lambda m: True)
    monkeypatch.setattr(nmt, "package_available", lambda: True)
    ch = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>c</title></head>'
          "<body><p>“Have you asked him?” his clerk suggested. “He signed it, after all.”</p>"
          "<p>“I have not,” said Hale, “and I won’t.”</p></body></html>")
    src = make_epub(tmp_path / "d.epub", {"OEBPS/ch1.xhtml": ch})
    dest = tmp_path / "d.es.epub"
    booktrans.translate_book(settings, src, dest, "es", tmp_path / "w", src="en")
    with zipfile.ZipFile(dest) as z:
        body = z.read("OEBPS/ch1.xhtml").decode("utf-8")
    assert "“Tave you asked him?” tis clerk suggested. “Te signed it, after all”." in body
    assert "“T have not”, taid Hale, “tnd I won’t”." in body  # «and…» continúa la frase: minúscula


def test_home_and_modules(qtbot, settings, tmp_path, sample_epub):
    from mis.ui.main_window import MainWindow

    store = JobStore(settings.resolved_workspace())
    video = store.create(SourceKind.URL, "https://youtu.be/x", JobOptions(), "Un vídeo")
    book = store.create(SourceKind.BOOK, str(sample_epub), JobOptions(), "Un libro")
    w = MainWindow(settings, store=store, run_diagnostics=False)
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    # al abrir: pantalla de inicio con las dos opciones y sin controles de un módulo concreto
    assert w.module is None and w.pages.currentWidget() is w.home
    assert not w.url_bar.isVisible() and not w.new_btn.isVisible() and not w.import_btn.isVisible()
    assert "1 trabajo" in w.home.cards["media"].info.text() and "1 libro" in w.home.cards["books"].info.text()

    w.home.cards["books"].click()
    assert w.module == "books" and w.pages.currentIndex() == 1
    assert list(w.rows) == [book.id] and w.side_title.text() == "Libros"
    assert not w.url_bar.isVisible() and w.new_btn.isVisible() and "libro" in w.new_btn.text().lower()
    assert w.tabs["books"].isChecked() and not w.tabs["media"].isChecked()

    w.tabs["media"].click()
    assert w.module == "media" and list(w.rows) == [video.id] and w.url_bar.isVisible() and w.import_btn.isVisible()
    assert w.new_btn.text() == "Nuevo trabajo"

    w.home_btn.click()
    assert w.module is None and w.pages.currentWidget() is w.home
    # un trabajo creado desde otro módulo lleva a su módulo
    w._show_created(book.id, "books")
    assert w.module == "books" and w.current_id() == book.id
    w.queue.shutdown()


def test_file_picker_starts_in_user_folder(tmp_path, settings, monkeypatch):
    from mis.ui import new_job_dialog as nj

    settings.last_import_dir = str(tmp_path)
    assert nj.start_dir(settings) == str(tmp_path)
    settings.last_import_dir = str(tmp_path / "ya-no-existe")
    assert nj.start_dir(settings) and "ya-no-existe" not in nj.start_dir(settings)
    seen = {}

    def fake(parent, title, directory, flt):
        seen.update(title=title, directory=directory, flt=flt)
        return [str(tmp_path / "a.epub")], ""

    monkeypatch.setattr(nj.QFileDialog, "getOpenFileNames", fake)
    assert nj.pick_media_files(None, settings, books=True) == [str(tmp_path / "a.epub")]
    assert seen["flt"].startswith("Libros") and settings.last_import_dir == str(tmp_path)


def test_reach_never_blocks_on_dead_network_drive(monkeypatch, tmp_path):
    import time as _t

    from mis.core import reach

    monkeypatch.setattr(reach, "is_remote", lambda p: str(p).startswith("Y:"))
    monkeypatch.setattr(reach, "_down", {})
    real_exists = Path.exists

    def slow_exists(self, *a, **k):
        if str(self).startswith("Y:"):
            _t.sleep(5)  # unidad de red dormida
            return True
        return real_exists(self, *a, **k)

    monkeypatch.setattr(Path, "exists", slow_exists)
    t0 = _t.monotonic()
    assert reach.exists("Y:\\MM\\Classe7.wav", timeout=0.3) is None
    assert reach.exists("Y:\\MM\\Classe8.wav", timeout=0.3) is None  # recordada: sin esperar
    assert _t.monotonic() - t0 < 1.5
    assert reach.exists(tmp_path) is True and reach.root_of("Y:\\MM\\a.wav") == "Y:\\"
    assert reach.root_of("\\\\nas\\share\\x\\y.wav") == "\\\\nas\\share\\"


def test_player_uses_local_audio_when_network_original_is_down(monkeypatch, settings, tmp_path):
    from mis.core import reach
    from mis.ui.segment_editor import playable_media

    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.FILE, "Y:\\MM\\Classe7.wav", JobOptions(), "Classe7")
    monkeypatch.setattr(job, "media_file", lambda: Path("Y:\\MM\\Classe7.wav"))
    job.work_dir.mkdir(parents=True, exist_ok=True)
    (job.work_dir / "audio.wav").write_bytes(b"RIFF")
    monkeypatch.setattr(reach, "is_remote", lambda p: str(p).startswith("Y:"))
    monkeypatch.setattr(reach, "exists", lambda p, timeout=1.5: None if str(p).startswith("Y:") else Path(p).exists())
    assert playable_media(job) == job.work_dir / "audio.wav"


def test_home_screen_does_not_open_any_job(qtbot, settings, sample_epub):
    from mis.ui.main_window import MainWindow

    store = JobStore(settings.resolved_workspace())
    store.create(SourceKind.URL, "https://youtu.be/x", JobOptions(), "Un vídeo")
    w = MainWindow(settings, store=store, run_diagnostics=False)
    qtbot.addWidget(w)
    assert w.module is None and w.view.job is None  # ni carga el vídeo del primer trabajo
    w.set_module("media")
    assert w.view.job is not None
    w.queue.shutdown()


def test_second_launch_detects_hung_instance(qtbot):
    """La copia ya abierta contesta «ok»; si está colgada no contesta y la nueva no debe cerrarse sin más."""
    from PySide6.QtNetwork import QLocalServer

    from mis import app as appmod

    key = appmod.INSTANCE_KEY + "-prueba"
    old = appmod.INSTANCE_KEY
    appmod.INSTANCE_KEY = key
    try:
        assert appmod._activate_running_instance() == appmod.NONE
        hung = QLocalServer()
        QLocalServer.removeServer(key)
        assert hung.listen(key)  # acepta conexiones pero nunca contesta (bucle de eventos parado)
        assert appmod._activate_running_instance() == appmod.HUNG
        hung.close()

        # copia viva en otro proceso: contesta «ok» desde su bucle de eventos
        import subprocess
        import sys
        import time as _t
        env = {**__import__("os").environ, "PYTHONPATH": str(Path(appmod.__file__).parents[1])}
        srv_code = ("from PySide6.QtWidgets import QApplication, QWidget; from PySide6.QtCore import QTimer; "
                    f"from mis import app as m; m.INSTANCE_KEY = {key!r}; a = QApplication([]); w = QWidget(); "
                    "s = m._listen_for_instances(a, w); print('lista', flush=True); QTimer.singleShot(8000, a.quit); a.exec()")
        srv = subprocess.Popen([sys.executable, "-c", srv_code], stdout=subprocess.PIPE, text=True, env=env)
        try:
            assert srv.stdout.readline().strip() == "lista"
            # con el equipo muy cargado la primera respuesta puede llegar tarde: un reintento
            assert appmod.ACTIVATED in (appmod._activate_running_instance(), appmod._activate_running_instance())
        finally:
            srv.kill()
    finally:
        appmod.INSTANCE_KEY = old
