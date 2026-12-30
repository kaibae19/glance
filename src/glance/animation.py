# SPDX-License-Identifier: GPL-3.0-or-later
"""Playing animated images (GIF, WebP, APNG, AVIF): a decoder thread and a clock on the GLib main loop.

The decoder stays a few frames ahead of what is shown, so a long animation never sits in memory whole; a short
one is kept once decoded, which makes looping and stepping back free. Nothing here needs a display.
"""

import threading
import time
from collections import deque, namedtuple

from gi.repository import GLib
from PIL import Image, ImageOps

from .imageio import normalize

AHEAD_FRAMES = 8  # decoded frames waiting, at most
AHEAD_BYTES = 64 * 1024 * 1024  # … and at most this much of them (but always at least two)
CACHE_BYTES = 128 * 1024 * 1024  # an animation that fits in this is kept whole
MIN_DURATION, DEFAULT_DURATION = 10, 100  # ms: browsers show frames marked ≤ 10 ms for 100 ms, and files rely on it

Frame = namedtuple("Frame", "index duration payload")


def play_count(fmt, loop):
    """How many times to play, 0 = forever, from Pillow's info["loop"] (None when the file doesn't say)."""
    if fmt == "GIF":  # no loop block: once; otherwise the number of *repeats*, as browsers read it
        return 1 if loop is None else 0 if loop == 0 else loop + 1
    return loop or 0


def frame_duration(ms):
    return DEFAULT_DURATION if not ms or ms <= MIN_DURATION else ms


class FrameReader:
    """Random access to a file's frames, upright and RGB/RGBA like imageio.load(). Use from one thread."""

    def __init__(self, path):
        self._src = Image.open(path)
        # An APNG can carry a still for viewers without animation support; it isn't part of the animation.
        self._first = 1 if self._src.info.get("default_image") else 0
        self.count = getattr(self._src, "n_frames", 1) - self._first
        self.plays = play_count(self._src.format, self._src.info.get("loop"))

    def read(self, index):
        """(image, duration in ms)"""
        self._src.seek(index + self._first)
        self._src.load()  # WebP only knows the duration once the frame is decoded
        duration = frame_duration(self._src.info.get("duration"))
        return normalize(ImageOps.exif_transpose(self._src)), duration

    def close(self):
        self._src.close()


class Decoder:
    """Decodes frames in order on its own thread, from wherever seek() last pointed, wrapping at the end."""

    def __init__(self, path, count, convert, on_ready):
        """convert(image) → what take() hands out; on_ready() runs on the decoder thread after each frame."""
        self.count = count  # corrected once the file is open, and if it turns out to be cut short
        self.plays = 0
        self.failed = False
        self._path, self._convert, self._on_ready = path, convert, on_ready
        self._cond = threading.Condition()
        self._buffer = deque()
        self._next = 0
        self._generation = 0
        self._limit = AHEAD_FRAMES
        self._cache = None
        self._closed = False
        threading.Thread(target=self._run, daemon=True).start()

    def seek(self, index):
        with self._cond:
            self._generation += 1
            self._buffer.clear()
            self._next = index
            self._cond.notify()

    def peek(self):
        with self._cond:
            return self._buffer[0] if self._buffer else None

    def take(self):
        with self._cond:
            if not self._buffer:
                return None
            self._cond.notify()
            return self._buffer.popleft()

    def close(self):
        with self._cond:
            self._closed = True
            self._buffer.clear()
            self._cond.notify()

    def _run(self):
        reader = None
        try:
            reader = FrameReader(self._path)
            self.count, self.plays = reader.count, reader.plays
            self._decode(reader)
        except Exception:  # Pillow raises many types for bad files
            self.failed = True
            self._on_ready()
        finally:
            if reader:
                reader.close()

    def _decode(self, reader):
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._closed or len(self._buffer) < self._limit)
                if self._closed:
                    return
                index, generation = self._next % self.count, self._generation
            frame = self._cache.get(index) if self._cache else None
            if frame is None:
                try:
                    img, duration = reader.read(index)
                except Exception:
                    if index == 0:
                        raise
                    self.count = index  # a truncated file: play what there is
                    with self._cond:
                        if generation == self._generation:
                            self._next = 0
                    continue
                size = img.width * img.height * len(img.mode)
                if self._cache is None:
                    self._cache = {}
                    self._limit = max(2, min(AHEAD_FRAMES, AHEAD_BYTES // size))
                frame = Frame(index, duration, self._convert(img))
                if size * self.count <= CACHE_BYTES:
                    self._cache[index] = frame
            with self._cond:
                if self._closed:
                    return
                if generation != self._generation:
                    continue  # a seek came in meanwhile
                self._buffer.append(frame)
                self._next = index + 1
            self._on_ready()


class Player:
    """Play, pause, seek and step. Callbacks run on the main loop: on_frame(payload) when a frame is due,
    on_change() when index, count or playing changed."""

    def __init__(self, path, count, convert, on_frame, on_change):
        self.index = 0
        self.playing = False
        self._on_frame, self._on_change = on_frame, on_change
        self._duration = DEFAULT_DURATION
        self._waiting = True  # show the next frame as soon as it is decoded (after a seek, or running late)
        self._seeking = True
        self._queued = None  # where the slider went while a seek was still being decoded
        self._loops = 0
        self._finished = False
        self._held = False
        self._timer = 0
        self._due = 0.0
        self._closed = False
        self._decoder = Decoder(path, count, convert, lambda: GLib.idle_add(self._on_ready))

    @property
    def count(self):
        return self._decoder.count

    def play(self):
        if self.playing or self._closed or self._decoder.failed:
            return
        self.playing = True
        self._loops = 0
        self._due = 0.0
        if self._finished:
            self._finished = False
            self._loops = -1  # the step from the last frame to the first starts this play, it doesn't end one
            self._tick()
        else:
            self._schedule()
        self._on_change()

    def pause(self):
        if self.playing:
            self.playing = False
            self._cancel()
            self._waiting = self._seeking
            self._on_change()

    def toggle(self):
        self.pause() if self.playing else self.play()

    def seek(self, index):
        index = max(0, min(index, self.count - 1))
        if self._seeking:
            self._queued = index  # let the one in progress show first, so dragging the slider keeps moving
        elif index != self.index:
            self._seek(index)

    def step(self, delta):
        """Pause and move one frame, wrapping around."""
        self.pause()
        if self._seeking:
            return
        target = (self.index + delta) % self.count
        frame = self._decoder.peek()
        if frame and frame.index == target:
            self._finished = False
            self._show(self._decoder.take())
        else:
            self._seek(target)

    def rewind(self):
        """Stop at the first frame."""
        self.pause()
        self._queued = None
        if self.index or self._seeking:
            self._seek(0)
            self.index = 0
            self._on_change()

    def hold(self, held):
        """Stop the clock while nobody can see the window, without changing playing."""
        self._held = held
        self._due = 0.0
        if held:
            self._cancel()
        else:
            self._schedule()

    def close(self):
        self._closed = True
        self.playing = False
        self._cancel()
        self._decoder.close()

    def _seek(self, index):
        self._cancel()
        self._finished = False
        self._seeking = self._waiting = True
        self._decoder.seek(index)

    def _cancel(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _schedule(self):
        self._cancel()
        if not self.playing or self._held or self._waiting:
            return
        now = time.monotonic()
        # Count from when this frame was due, not from when it was drawn, so small delays don't add up.
        start = self._due if now - self._due < 0.1 else now
        self._due = start + self._duration / 1000
        self._timer = GLib.timeout_add(max(0, round((self._due - now) * 1000)), self._tick)

    def _tick(self):
        self._timer = 0
        frame = self._decoder.peek()
        if frame is None:
            self._waiting = True
        else:
            self._advance(frame)
        return False

    def _advance(self, frame):
        """Show frame, the next one in the buffer, unless it would start a play too many."""
        if frame.index <= self.index and not self._seeking:
            self._loops += 1
            if self.count == 1 or (self._decoder.plays and self._loops >= self._decoder.plays):
                self._waiting = False
                self._finished = True
                self.pause()
                return
        self._show(self._decoder.take())

    def _on_ready(self):
        if self._closed:
            return False
        if self._decoder.failed:
            self.pause()
        elif self._waiting:
            frame = self._decoder.peek()
            if frame:
                self._advance(frame)
        return False

    def _show(self, frame):
        self._waiting = self._seeking = False
        self.index, self._duration = frame.index, frame.duration
        self._on_frame(frame.payload)
        queued, self._queued = self._queued, None
        if queued is not None and queued != self.index:
            self._seek(queued)
        else:
            self._schedule()
        self._on_change()
