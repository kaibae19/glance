# SPDX-License-Identifier: GPL-3.0-or-later
import time

import pytest
from gi.repository import GLib
from PIL import Image

from glance import animation, imageio
from glance.animation import FrameReader, Player, frame_duration, play_count

COLORS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]


def make(path, fmt="GIF", duration=30, **kw):
    frames = [Image.new("RGB", (8, 6), c) for c in COLORS]
    if fmt == "WEBP":
        kw["lossless"] = True
    frames[0].save(path, fmt, save_all=True, append_images=frames[1:], duration=duration, **kw)
    return str(path)


def run_until(cond, timeout=5.0):
    context, end = GLib.MainContext.default(), time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        context.iteration(False)
        time.sleep(0.001)


def run_for(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


class Shown:
    """A Player that records the colour of each frame it shows."""

    def __init__(self, path):
        self.colors, self.times = [], []
        self.player = Player(path, imageio.load(path)[1].n_frames, lambda img: img.convert("RGB").getpixel((0, 0)),
                             self._frame, lambda: None)

    def _frame(self, color):
        self.colors.append(color)
        self.times.append(time.monotonic())


@pytest.fixture
def shown():
    made = []

    def start(path):
        made.append(Shown(path))
        run_until(lambda: made[-1].colors)
        return made[-1]

    yield start
    for s in made:
        s.player.close()


def test_play_count():
    assert play_count("GIF", None) == 1
    assert play_count("GIF", 0) == 0
    assert play_count("GIF", 2) == 3  # two repeats after the first
    assert play_count("WEBP", 0) == play_count("PNG", None) == 0
    assert play_count("WEBP", 2) == 2


def test_frame_duration():
    assert [frame_duration(ms) for ms in (None, 0, 10, 20, 500)] == [100, 100, 100, 20, 500]


@pytest.mark.parametrize("fmt", ["GIF", "WEBP", "PNG"])
def test_reader_random_access(tmp_path, fmt):
    path = make(tmp_path / "a", fmt, duration=[30, 40, 50, 60], loop=0)
    assert imageio.load(path)[1].playable
    reader = FrameReader(path)
    assert (reader.count, reader.plays) == (4, 0)
    for i in (0, 1, 3, 2, 0):
        img, duration = reader.read(i)
        assert img.mode in ("RGB", "RGBA") and img.convert("RGB").getpixel((0, 0)) == COLORS[i]
        assert duration == 30 + 10 * i


def test_apng_still_is_not_a_frame(tmp_path):
    path = str(tmp_path / "a.png")
    frames = [Image.new("RGB", (8, 6), c) for c in COLORS]
    frames[0].save(path, save_all=True, append_images=frames[1:], default_image=True, duration=30)
    reader = FrameReader(path)
    assert reader.count == 3
    assert reader.read(0)[0].convert("RGB").getpixel((0, 0)) == COLORS[1]


def test_multipage_tiff_is_not_playable(tmp_path):
    frames = [Image.new("RGB", (8, 6), c) for c in COLORS]
    frames[0].save(tmp_path / "a.tiff", save_all=True, append_images=frames[1:])
    info = imageio.load(str(tmp_path / "a.tiff"))[1]
    assert info.animated and not info.playable


def test_opens_paused_on_the_first_frame(tmp_path, shown):
    s = shown(make(tmp_path / "a.gif", loop=0))
    run_for(0.1)
    assert s.colors == COLORS[:1] and not s.player.playing


def test_plays_in_order_and_loops_on_time(tmp_path, shown):
    s = shown(make(tmp_path / "a.gif", loop=0))
    s.player.play()
    start = time.monotonic()
    run_until(lambda: len(s.colors) >= 13)
    assert s.colors[:12] == COLORS * 3
    assert 0.33 < s.times[12] - start < 0.6  # 12 × 30 ms


@pytest.mark.parametrize("loop,plays", [(None, 1), (1, 2)])
def test_stops_on_the_last_frame_and_replays(tmp_path, shown, loop, plays):
    s = shown(make(tmp_path / "a.gif", **({} if loop is None else {"loop": loop})))
    s.player.play()
    run_until(lambda: not s.player.playing)
    assert s.colors == COLORS * plays and s.player.index == 3
    s.player.play()
    run_until(lambda: not s.player.playing)
    assert s.colors == COLORS * plays * 2


@pytest.mark.parametrize("cached", [True, False])
def test_seek_and_step(tmp_path, shown, monkeypatch, cached):
    if not cached:
        monkeypatch.setattr(animation, "CACHE_BYTES", 0)
    s = shown(make(tmp_path / "a.gif", loop=0))
    for action, want in [(lambda: s.player.seek(2), 2), (lambda: s.player.step(1), 3), (lambda: s.player.step(1), 0),
                         (lambda: s.player.step(-1), 3), (lambda: s.player.step(-1), 2)]:
        n = len(s.colors)
        action()
        run_until(lambda: len(s.colors) > n)
        assert s.player.index == want and s.colors[-1] == COLORS[want]


def test_quick_scrubbing_ends_where_the_slider_does(tmp_path, shown):
    s = shown(make(tmp_path / "a.gif", loop=0))
    for i in (1, 2, 3, 1, 2):
        s.player.seek(i)
    run_until(lambda: s.colors[-1] == COLORS[2])
    run_for(0.05)
    assert s.player.index == 2 and s.colors[-1] == COLORS[2]


def test_rewind_while_playing(tmp_path, shown):
    s = shown(make(tmp_path / "a.gif", loop=0))
    s.player.play()
    run_until(lambda: s.player.index == 2)
    s.player.rewind()
    assert s.player.index == 0 and not s.player.playing
    run_for(0.1)
    assert s.player.index == 0 and s.colors[-1] == COLORS[0]


def test_hold_stops_the_clock(tmp_path, shown):
    s = shown(make(tmp_path / "a.gif", loop=0))
    s.player.play()
    s.player.hold(True)
    n = len(s.colors)
    run_for(0.15)
    assert len(s.colors) == n and s.player.playing
    s.player.hold(False)
    run_until(lambda: len(s.colors) > n + 2)


def test_decoder_stays_only_a_few_frames_ahead(tmp_path, monkeypatch):
    monkeypatch.setattr(animation, "CACHE_BYTES", 0)
    path = str(tmp_path / "long.gif")
    frames = [Image.new("RGB", (8, 6), (i * 4, 0, 0)) for i in range(60)]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=30, loop=0)
    decoded = []
    decoder = animation.Decoder(path, 60, lambda img: decoded.append(1), lambda: None)
    time.sleep(0.3)
    decoder.close()
    assert len(decoded) == animation.AHEAD_FRAMES


def test_truncated_file_plays_what_there_is(tmp_path, shown, monkeypatch):
    real = FrameReader.read

    def read(self, index):
        if index >= 2:
            raise OSError("image file is truncated")
        return real(self, index)

    monkeypatch.setattr(FrameReader, "read", read)
    s = shown(make(tmp_path / "a.gif", loop=0))
    s.player.play()
    run_until(lambda: len(s.colors) >= 6)
    assert s.colors[:6] == COLORS[:2] * 3 and s.player.count == 2
