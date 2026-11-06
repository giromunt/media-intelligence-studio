import pytest

from conftest import needs_ffmpeg
from mis.core.cancel import CancelToken
from mis.core.errors import CancelledError
from mis.engines import ffmpeg as ff
from mis.engines import scenes


@needs_ffmpeg
def test_detects_slides_dedupes_and_keeps_complete_build(slideshow, settings, tmp_path):
    t = ff.FFmpegTools.from_settings(settings)
    caps = scenes.detect(t, slideshow, 23.0, tmp_path / "caps", scenes.DetectParams())
    # A, B y C (versión completa). La repetición de A y el fundido a negro no generan capturas.
    assert len(caps) == 3, [(c.t, c.start, c.end) for c in caps]
    a, b, c = caps
    assert a.t < 5 and 5 <= b.t < 10 and c.t >= 17
    assert a.repeats and 10 <= a.repeats[0] < 14
    assert c.t >= 19  # la captura de C es posterior a que aparezca la segunda línea
    for cap in caps:
        img = tmp_path / "caps" / cap.file
        assert img.exists() and img.stat().st_size > 2000


@needs_ffmpeg
def test_sensitivity_changes_result(slideshow, settings):
    t = ff.FFmpegTools.from_settings(settings)
    frames = list(scenes.sample_frames(t, slideshow, 23.0, 1.0))
    many = scenes.find_candidates(frames, scenes.DetectParams(sensitivity=1.0, dedupe_distance=0))
    few = scenes.find_candidates(frames, scenes.DetectParams(sensitivity=0.0))
    assert len(many) >= len(few)


@needs_ffmpeg
def test_detection_can_be_cancelled(slideshow, settings, tmp_path):
    t = ff.FFmpegTools.from_settings(settings)
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        scenes.detect(t, slideshow, 23.0, tmp_path / "c", scenes.DetectParams(), cancel=token)


def test_capture_set_selection_roundtrip(tmp_path):
    cs = scenes.CaptureSet([scenes.Capture("c000001000", 1, 0, 2, "c000001000.jpg"),
                            scenes.Capture("m000005000", 5, 5, 5, "m000005000.jpg", manual=True)], {"sensitivity": 0.5})
    cs.excluded = ["c000001000"]
    cs.save_detected(tmp_path)
    cs.save_selection(tmp_path)
    again = scenes.CaptureSet.load(tmp_path)
    assert [c.id for c in again.captures] == ["c000001000", "m000005000"]
    assert not again.is_selected(again.captures[0])
    assert again.is_selected(again.captures[1], relevant=False)  # las manuales siempre cuentan


def test_dhash_hamming():
    import numpy as np

    a = np.zeros((90, 160), dtype=np.uint8)
    a[:, 80:] = 255
    b = a.copy()
    b[:5, :5] = 10
    assert scenes.hamming(scenes.dhash(a), scenes.dhash(b)) <= 2
    assert scenes.hamming(scenes.dhash(a), scenes.dhash(255 - a)) > 5
