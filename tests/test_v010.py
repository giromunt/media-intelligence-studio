"""v0.10: risas (YAMNet) y resúmenes (Ollama) de los episodios de podcast."""

from __future__ import annotations

import json

from mis.engines import laughs
from mis.podcasts import feeds, indexer, summary
from mis.podcasts.library import INDEXED, Library
from test_v09 import FEED


def _laugh_data(seconds=1200, bursts=((300, 12), (310, 6), (900, 8)), music=((0, 30),)):
    hop = 0.48
    n = int(seconds / hop)
    laugh = [0.01] * n
    mus = [0.0] * n
    for t, dur in bursts:
        for i in range(int(t / hop), int((t + dur) / hop)):
            laugh[i] = 0.8
    for t, dur in music:
        for i in range(int(t / hop), int((t + dur) / hop)):
            mus[i], laugh[i] = 0.9, 0.5  # sintonía: el modelo duda entre música y risa
    return {"hop": hop, "laugh": laugh, "applause": [0.0] * n, "music": mus}


def test_analyze_finds_peaks_and_ignores_music():
    res = laughs.analyze(_laugh_data())
    starts = [m["start"] for m in res["moments"]]
    assert len(starts) == 2  # 300 y 310 están a menos de 90 s: un solo momento
    assert 295 <= starts[0] <= 312 and 895 <= starts[1] <= 910
    assert all(not (0 <= s <= 30) for s in starts)  # la sintonía no cuenta
    assert len(res["curve"]) == 20 and res["curve"][5] > res["curve"][0]
    assert 0 < res["share"] < 0.05
    assert laughs.analyze({"hop": 0.48, "laugh": []})["moments"] == []
    assert res["moments"][0]["score"] <= 1.0 and max(m["score"] for m in res["moments"]) == 1.0
    # se puede reanalizar con los marcos guardados, sin volver a descargar el audio
    again = laughs.reanalyze(res)
    assert [m["start"] for m in again["moments"]] == starts


def test_analyze_finds_laughter_under_speech():
    """Calibración de la CI: risa bajo la voz = 0,02–0,13 por marco. La voz sola < 0,01."""
    hop, n = 0.48, 4000
    laugh = [0.006] * n  # voz
    for t in (400, 1500):  # dos risas de 4 s por debajo de la voz, ~0,08
        for i in range(int(t / hop), int((t + 4) / hop)):
            laugh[i] = 0.08
    res = laughs.analyze({"hop": hop, "laugh": laugh})
    assert [round(m["start"] / 60) for m in res["moments"]] == [7, 25]
    flat = laughs.analyze({"hop": hop, "laugh": [0.009] * n})
    assert flat["moments"] == []  # solo voz: ningún momento


class FakeLLM:
    model = "gemma3:4b"

    def __init__(self):
        self.calls = []

    def chat_json(self, system, user, schema=None, temperature=0.2, images=None):
        self.calls.append(user)
        if "Notas por bloques" in user:
            return {"participantes": [{"nombre": "Ángel Codón", "papel": "Presentador"},
                                      {"nombre": "Paco Fox", "papel": "invitado"},
                                      {"nombre": "Nokia", "papel": "Mencionado"}],
                    "mencionados": ["Dario Argento", "Mario Bava"],
                    "resumen_breve": "Hablan de cine de terror italiano.",
                    "resumen_extenso": "Primero presentan.\nLuego el giallo.",
                    "temas": [{"minuto": "00:00:00", "tema": "Presentación"},
                              {"minuto": "00:11:00", "tema": "El giallo"}, {"minuto": "sin hora", "tema": "x"}]}
        minute = user.split("Minuto ")[1][:8]
        return {"resumen": "Se habla de cine.", "temas": [f"Tema {minute}", "cine"], "nombres": ["Angel Cobon"]}


def _segments(minutes=25):
    return [{"start": m * 60.0, "end": m * 60.0 + 50, "text": f"minuto {m} hablamos de giallo con Ángel Codón"}
            for m in range(minutes)]


def test_summarize_in_blocks_and_snaps_topics():
    llm = FakeLLM()
    res = summary.summarize(llm, "TDC", "11 - Fantaterror italiano, con Paco Fox y Domingo Dark Vinyl", "",
                            _segments(), "es", author="angelcodon")
    assert len(llm.calls) == 4  # 3 bloques de 10 min + resultado final
    assert "Minuto 00:10:00" in llm.calls[1] and "con Paco Fox" in llm.calls[-1] and "angelcodon" in llm.calls[-1]
    # un tema por bloque, con el minuto en que empieza el bloque: cubre todo el episodio
    assert res["topics"] == [{"start": 0.0, "title": "Tema 00:00:00"}, {"start": 600.0, "title": "Tema 00:10:00"},
                             {"start": 1200.0, "title": "Tema 00:20:00"}]
    # invitados del título primero, el presentador solo si su nombre sale en la transcripción, sin «mencionados»
    assert res["participants"] == [{"name": "Paco Fox", "role": "invitado"},
                                   {"name": "Domingo Dark Vinyl", "role": "invitado"},
                                   {"name": "Ángel Codón", "role": "presentador"}]
    assert res["mentioned"] == ["Dario Argento", "Mario Bava"]
    assert res["short"].startswith("Hablan") and res["model"] == "gemma3:4b"
    assert "Paco Fox (invitado)" in summary.summary_text(res)
    assert summary.parse_clock("1:02:03") == 3723 and summary.parse_clock("12:30") == 750


def _setup(tmp_path, settings):
    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    lib = Library(indexer.library_path(settings))
    pid, _ = lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    return lib, lib.episodes(pid)[0]


def _factory(monkeypatch, calls):
    from mis.engines import ffmpeg as ff
    from mis.subtitles.model import Segment, SubtitleDocument

    def fake_download(url, dest, **kw):
        calls.append("download")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"mp3")
        return dest

    monkeypatch.setattr(indexer.dl, "download", fake_download)
    monkeypatch.setattr(ff, "probe", lambda t, p: {"duration": 1e6})  # audio completo
    monkeypatch.setattr(ff, "extract_audio",
                        lambda t, a, w, d, **kw: w.parent.mkdir(parents=True, exist_ok=True) or w.write_bytes(b"w") or w)
    monkeypatch.setattr(indexer, "needs_model_download", lambda s: False)
    monkeypatch.setattr(laughs, "available", lambda: True)

    class T:
        def transcribe(self, req, cancel=None, progress=None):
            calls.append("whisper")
            return SubtitleDocument([Segment(s["start"], s["end"], s["text"]) for s in _segments()], "es", {})

    class F:
        llm_obj = FakeLLM()

        def ffmpeg(self):
            return object()

        def transcriber(self):
            return T()

        def laughs(self, wav, out, cancel=None, progress=None):
            calls.append("laughs")
            assert wav.is_file()  # se analiza el mismo WAV, antes de borrarlo
            return _laugh_data(1500, bursts=((300, 10),), music=())

        def llm(self):
            calls.append("llm")
            return self.llm_obj

    return F()


def test_index_episode_with_laughs_and_summary(tmp_path, settings, monkeypatch):
    lib, ep = _setup(tmp_path, settings)
    calls: list[str] = []
    f = _factory(monkeypatch, calls)
    assert indexer.index_episode(lib, settings, ep, "es", factory=f) > 0
    assert calls == ["download", "whisper", "laughs", "llm"]
    row = lib.episode(ep.id)
    assert row.status == INDEXED and row.has_summary and row.has_laughs and row.local_audio == ""
    assert lib.laughs(ep.id)["moments"][0]["start"] < 310
    assert lib.summary(ep.id)["participants"][0]["name"] == "Ángel Codón"
    assert not list((tmp_path / "ws" / "podcasts").rglob("*.mp3")) and not list((tmp_path / "ws").rglob("*.wav"))
    txt = indexer.txt_path(settings, "Los Aristócratas", row).read_text(encoding="utf-8-sig")
    for head in ("Participantes: Ángel Codón (presentador)",
                 "Se habla de: Dario Argento, Mario Bava", "RESUMEN\n",
                 "RESUMEN EXTENSO", "MOMENTOS CON MÁS RISAS\n[00:05:", "TEMAS\n[00:00:00] Tema 00:00:00",
                 "TRANSCRIPCIÓN"):
        assert head in txt, head
    # el resumen también se encuentra en el buscador
    hits = lib.search("argento")
    assert hits and hits[0].start == -1 and hits[0].episode_id == ep.id
    lib.close()


def test_completing_indexed_episode_reuses_transcript(tmp_path, settings, monkeypatch):
    lib, ep = _setup(tmp_path, settings)
    calls: list[str] = []
    f = _factory(monkeypatch, calls)
    settings.podcast_summaries = settings.podcast_laughs = False
    indexer.index_episode(lib, settings, ep, "es", factory=f)
    assert calls == ["download", "whisper"] and not lib.episode(ep.id).has_summary
    calls.clear()
    settings.podcast_summaries = True  # solo falta el resumen: ni descarga ni Whisper
    indexer.index_episode(lib, settings, lib.episode(ep.id), "es", factory=f)
    assert calls == ["llm"] and lib.episode(ep.id).has_summary
    calls.clear()
    settings.podcast_laughs = True  # las risas necesitan el audio otra vez, pero no Whisper
    indexer.index_episode(lib, settings, lib.episode(ep.id), "es", factory=f)
    assert calls == ["download", "laughs"] and lib.episode(ep.id).has_laughs
    lib.close()


def test_summary_failure_keeps_episode_indexed(tmp_path, settings, monkeypatch):
    from mis.core.errors import DependencyError

    lib, ep = _setup(tmp_path, settings)
    calls: list[str] = []
    f = _factory(monkeypatch, calls)
    settings.podcast_laughs = False

    def no_ollama():
        raise DependencyError("Ollama no responde.", hint="Ábrelo.")

    f.llm = no_ollama
    indexer.index_episode(lib, settings, ep, "es", factory=f)
    row = lib.episode(ep.id)
    assert row.status == INDEXED and not row.has_summary and "Ollama no responde" in row.summary_error
    lib.close()


def test_queue_restores_indexed_on_error(qtbot, tmp_path, settings, monkeypatch):
    from mis.core.errors import MISError
    from mis.podcasts.queue import PodcastQueue

    lib, ep = _setup(tmp_path, settings)
    lib.store_transcript(ep.id, _segments(2), "small", "es")

    def boom(*a, **kw):
        raise MISError("No se ha podido descargar el episodio.")

    monkeypatch.setattr(indexer, "index_episode", boom)
    q = PodcastQueue(lib, lambda: settings)
    with qtbot.waitSignal(q.idle, timeout=5000):
        q.enqueue([ep.id])
    row = lib.episode(ep.id)
    assert row.status == INDEXED and "descargar" in row.error  # sigue buscable
    q.shutdown()
    lib.close()


def test_details_panel(qtbot, tmp_path, settings, monkeypatch):
    from mis.ui.podcasts_page import PodcastsPage

    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    monkeypatch.setattr(laughs, "available", lambda: True)
    page = PodcastsPage(lambda: settings)
    qtbot.addWidget(page)
    page.resize(1200, 800)
    page.show()
    pid, _ = page.lib.upsert_channel(feeds.parse_feed(FEED, "https://feeds.ivoox.com/f.xml"))
    with page.lib._lock, page.lib.db:  # que la duración del RSS cuadre con las transcripciones de prueba
        page.lib.db.execute("UPDATE episodes SET duration=150")
    a, b = page.lib.episodes(pid)
    page.lib.store_transcript(a.id, _segments(), "small", "es")
    data = summary.summarize(FakeLLM(), "Los Aristócratas", a.title, "", _segments())
    page.lib.set_summary(a.id, data, summary.summary_text(data))
    page.lib.set_laughs(a.id, laughs.analyze(_laugh_data(1500, bursts=((300, 10),), music=())))
    page.lib.store_transcript(b.id, _segments(3), "small", "es")
    page._reload_channels(select=pid)
    assert "resumen" in page._items[a.id].text(3) and "risas" in page._items[a.id].text(3)
    assert page._items[b.id].data(0, 10) is not None  # checkable: le faltan resumen y risas
    page._check_missing()
    assert [e.id for e in page._checked()] == [b.id]
    assert "resumen" in page.estimate.text()
    page.episodes.setCurrentItem(page._items[a.id])
    html = page.details.toPlainText()
    assert "Ángel Codón" in html and "Dario Argento" in html and "Tema 00:10:00" in html and "Momentos con más risas" in html
    assert not page.curve.isHidden() and len(page.curve.curve) == 25
    played = []
    page.player.open = lambda ep, t: played.append((ep.id, t))
    page.curve.seek.emit(305.0)
    page._details_link(__import__("PySide6.QtCore", fromlist=["QUrl"]).QUrl("play:600.0"))
    assert played == [(a.id, 305.0), (a.id, 600.0)]
    page.query.setText("argento")
    page.run_search()
    child = page.results.topLevelItem(0).child(0)
    assert child.text(0) == "Resumen"
    page._play_hit(child)
    assert page.tabs.currentIndex() == 1 and page.episodes.currentItem() is page._items[a.id]
    page.shutdown()


def test_late_signals_after_shutdown_are_ignored(qtbot, tmp_path, settings):
    from mis.ui.podcasts_page import PodcastsPage

    settings.workspace_dir = str(tmp_path / "ws")
    settings.podcast_export_dir = str(tmp_path / "Podcasts")
    page = PodcastsPage(lambda: settings)
    qtbot.addWidget(page)
    page.shutdown()
    page._on_changed(1)  # antes: «Cannot operate on a closed database» al cerrar la app
    page._on_progress(1, 0.5, "x")
    page._refresh_all()


def test_old_laughs_analysis_is_redone(tmp_path, settings):
    lib, ep = _setup(tmp_path, settings)
    lib.set_laughs(ep.id, {"model": "yamnet-1", "curve": [0.0], "moments": []})  # versión sin calibrar
    assert not lib.episode(ep.id).has_laughs
    lib.set_laughs(ep.id, laughs.analyze(_laugh_data(300, bursts=((100, 5),), music=())))
    assert lib.episode(ep.id).has_laughs
    lib.close()


def test_old_summary_is_redone(tmp_path, settings):
    lib, ep = _setup(tmp_path, settings)
    lib.set_summary(ep.id, {"participants": [], "short": "viejo"}, "viejo")  # sin versión: indicaciones antiguas
    assert not lib.episode(ep.id).has_summary
    data = summary.summarize(FakeLLM(), "TDC", "x", "", _segments(3))
    lib.set_summary(ep.id, data, summary.summary_text(data))
    assert lib.episode(ep.id).has_summary
    lib.close()


def test_guests_from_title_and_participant_check():
    assert summary.guests_from_title("TDC Podcast - 9 - Stand up comedy, con Denny Horror, Vera Montessori y Juan Pérez") \
        == ["Denny Horror", "Vera Montessori", "Juan Pérez"]
    assert summary.guests_from_title("Los Aristócratas - 113 - Charla del maratón Vincent Finch") == []
    segs = [{"text": "Ceballos dice que sí, Ceballos insiste y Ceballos ríe. Bogart sale una vez."}]
    people = summary.merge_participants(
        [{"nombre": "Noel Ceballos", "papel": "Presentador"}, {"nombre": "Frank Rivera", "papel": "invitado"},
         {"nombre": "Humphry Bogart", "papel": "Mención"}], ["Noel Ceballos"], segs)
    assert people == [{"name": "Noel Ceballos", "role": "invitado"}]  # «Mención» con acento también fuera


def test_job_view_header_fixed_and_files_menu(qtbot, tmp_path, settings, monkeypatch):
    """Con un editor alto, los botones y el acceso a los archivos generados siguen a la vista."""
    from mis.jobs.model import JobOptions, OutputFile, SourceKind
    from mis.jobs.store import JobStore
    from mis.ui import job_view as jv
    from mis.ui.main_window import MainWindow

    settings.workspace_dir = str(tmp_path / "ws")
    store = JobStore(settings.resolved_workspace())
    job = store.create(SourceKind.URL, "https://example.com/v", JobOptions(), title="Podcast")
    w = MainWindow(settings, store=store, run_diagnostics=False)
    qtbot.addWidget(w)
    w.resize(1400, 760)
    w.show()
    w.view.set_job(job)
    assert not w.view.files_btn.isEnabled()  # sin resultados todavía
    # el reproductor se queda sin medio mientras no hay descarga
    assert w.view.editor.player.message.text()
    # termina la descarga y se generan dos documentos
    media = job.dir / "source" / "audio.m4a"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"x")
    job.media_path = "source/audio.m4a"
    (job.outputs_dir).mkdir(parents=True, exist_ok=True)
    for name, label in (("a.transcripcion.docx", "Transcripción (Word)"), ("a.resumen.docx", "Resumen (Word)")):
        (job.outputs_dir / name).write_bytes(b"d")
        job.outputs.append(OutputFile("docx", f"outputs/{name}", "es", "doc-summary", label))
    loaded = []
    monkeypatch.setattr(w.view.editor.player, "load", lambda p: loaded.append(p))
    w.view.set_job(job)
    assert loaded and loaded[-1].name == "audio.m4a"  # mismo trabajo: se recarga al aparecer el audio
    assert w.view.files_btn.isEnabled() and "(2)" in w.view.files_btn.text()
    opened = []
    monkeypatch.setattr(jv, "open_path", lambda p: opened.append(p))
    w.view._fill_files_menu()
    acts = [a for a in w.view.files_menu.actions() if a.text()]
    assert [a.text() for a in acts] == ["Transcripción (Word)", "Resumen (Word)", "Abrir carpeta"]
    acts[1].trigger()
    assert opened[-1].name == "a.resumen.docx"
    # la cabecera no está dentro del área que se desplaza
    assert not w.view.detail_scroll.isAncestorOf(w.view.files_btn)
    assert w.view.detail_scroll.isAncestorOf(w.view.tabs)
