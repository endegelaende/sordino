"""
jive.ui.font — TrueType font loading and text rendering for the Jivelite
Python3 port.

Ported from ``jive_font.c`` and ``jive/ui/Font.lua`` in the original
jivelite project.

A Font wraps a ``pygame.freetype.Font`` and exposes the metrics and
rendering API that the C code provided to Lua: ``load``, ``width``,
``height``, ``ascend``, ``capheight``, ``offset``, and ``render``.

Fonts are cached by ``(name, size)`` — loading the same font twice returns
the same instance (with an increased reference count), matching the
behaviour of ``jive_font_load`` in the C original.

Colours are 32-bit RGBA integers (e.g. ``0xFF0000FF`` for opaque red),
consistent with the Surface API.

Copyright 2010 Logitech. All Rights Reserved. (original C implementation)
Python port: 2025
License: BSD-3-Clause
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

import pygame
import pygame.freetype

from jive.utils.log import logger

__all__ = ["Font"]

log = logger("jivelite.ui")

# ---------------------------------------------------------------------------
# Module-level font cache  (mirrors the C linked-list ``fonts``)
# ---------------------------------------------------------------------------

_font_cache: Dict[Tuple[str, int], Font] = {}

# ---------------------------------------------------------------------------
# Search-path helpers — shared with surface.py
# ---------------------------------------------------------------------------

_search_paths: list[Path] = []


def add_font_search_path(path: Union[str, Path]) -> None:
    """Append a directory to the font search path."""
    p = Path(path)
    if p not in _search_paths:
        _search_paths.append(p)


def _find_font_file(name: str) -> Optional[Path]:
    """
    Resolve *name* against the font search paths.

    Returns the first existing ``Path`` found, or ``None`` when the file
    cannot be located.
    """
    p = Path(name)
    if p.is_absolute() and p.exists():
        return p

    for base in _search_paths:
        candidate = base / name
        if candidate.exists():
            return candidate

    # Fall-back: maybe it's relative to CWD
    if p.exists():
        return p

    # Last resort: let pygame/SDL_ttf try its own lookup
    return None


# ---------------------------------------------------------------------------
# Colour helpers
# ---------------------------------------------------------------------------


def _rgba_to_tuple(color: int) -> Tuple[int, int, int, int]:
    """Convert a 32-bit ``0xRRGGBBAA`` integer to an ``(R, G, B, A)`` tuple."""
    return (
        (color >> 24) & 0xFF,
        (color >> 16) & 0xFF,
        (color >> 8) & 0xFF,
        color & 0xFF,
    )


# ---------------------------------------------------------------------------
# Font class
# ---------------------------------------------------------------------------



def _signed(value: Any) -> int:
    """Return a glyph metric as a signed int.

    Some pygame-ce builds return negative metrics (e.g. the min-y of
    descending glyphs such as 'g') as unsigned 32-bit values, e.g.
    4294967282 instead of -14.  That made font heights hugely negative
    and pushed text far off-screen.
    """
    v = int(value)
    if v >= 0x80000000:
        v -= 0x100000000
    return v

# ---------------------------------------------------------------------------
# Complex scripts: glyph fallback and right-to-left shaping
# ---------------------------------------------------------------------------

# Arabic, Syriac, Thaana, NKo, Hebrew and their presentation forms
_RTL_RE = re.compile(
    "[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]"
)

# Fonts with wide script coverage that are commonly installed on Debian,
# Raspberry Pi OS, macOS and Windows.  Tried in order after fontconfig.
_FALLBACK_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
)


@functools.lru_cache(maxsize=1)
def _fallback_font_path() -> Optional[str]:
    """Locate a font that can draw scripts the skin fonts lack (e.g. Arabic).

    Order: ``SORDINO_FALLBACK_FONT`` environment variable, fontconfig's
    best match for Arabic, then a list of common font files.
    """
    env = os.environ.get("SORDINO_FALLBACK_FONT")
    if env and os.path.isfile(env):
        return env
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            out = subprocess.run(
                [fc_match, "-f", "%{file}", ":lang=ar"],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            if out and os.path.isfile(out):
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    for cand in _FALLBACK_CANDIDATES:
        if os.path.isfile(cand):
            return cand
    log.warning("no fallback font found; text in scripts the skin font lacks will show as boxes")
    return None


_shaping_warned = False


@functools.lru_cache(maxsize=4096)
def _visual_text(text: str) -> str:
    """Return *text* ready to draw left-to-right.

    Arabic letters are joined into their contextual forms and right-to-left
    runs are reordered for display (``arabic-reshaper`` + ``python-bidi``).
    pygame.freetype does neither, so without this Arabic shows as separate
    letters in reverse order.  Text without RTL characters is unchanged.
    """
    global _shaping_warned
    if not _RTL_RE.search(text):
        return text
    try:
        import arabic_reshaper  # type: ignore[import-untyped,import-not-found,unused-ignore]
        from bidi.algorithm import get_display  # type: ignore[import-untyped,import-not-found,unused-ignore]
    except ImportError:
        if not _shaping_warned:
            _shaping_warned = True
            log.warning(
                "right-to-left text found but arabic-reshaper / python-bidi are not "
                "installed: pip install arabic-reshaper python-bidi"
            )
        return text
    try:
        return str(get_display(arabic_reshaper.reshape(text)))
    except Exception as exc:  # never let shaping break drawing
        log.debug("shaping failed for %r: %s", text[:30], exc)
        return text


class Font:
    """
    A TrueType font, backed by ``pygame.freetype.Font``.

    **Do not instantiate directly** — use the ``Font.load(name, size)``
    class method which caches fonts by ``(name, size)``.

    Mirrors the C API:

    * ``Font.load(name, size)`` — load / retrieve from cache
    * ``font.width(text)``      — pixel width of *text*
    * ``font.height()``         — line height (capheight − descent + 1)
    * ``font.ascend()``         — font ascent in pixels
    * ``font.capheight()``      — height of the capital letter *H*
    * ``font.offset()``         — ascend − capheight
    * ``font.render(text, color)`` — render text → ``pygame.Surface``
    """

    __slots__ = (
        "_pg_font",
        "_name",
        "_size",
        "_height",
        "_ascend",
        "_capheight",
        "_refcount",
        "_fallback",
        "_missing_cache",
    )

    def __init__(
        self,
        pg_font: pygame.freetype.Font,
        name: str,
        size: int,
        height: int,
        ascend: int,
        capheight: int,
    ) -> None:
        self._pg_font: pygame.freetype.Font = pg_font
        self._name: str = name
        self._size: int = size
        self._height: int = height
        self._ascend: int = ascend
        self._capheight: int = capheight
        self._refcount: int = 1
        # Lazily-loaded fallback font for glyphs the skin font lacks
        self._fallback: Optional[pygame.freetype.Font] = None
        self._missing_cache: Dict[str, bool] = {}

    # ------------------------------------------------------------------
    # Factory / cache
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, name: str, size: int) -> Font:
        """
        Load a font by *name* and *size* (in points).

        If the same ``(name, size)`` has been loaded before the cached
        instance is returned (with its reference count bumped).

        Raises ``FileNotFoundError`` if the font file cannot be located and
        ``RuntimeError`` if pygame.freetype fails to open it.
        """
        key = (name, size)
        if key in _font_cache:
            cached = _font_cache[key]
            cached._refcount += 1
            return cached

        # Ensure the freetype module is initialised
        if not pygame.freetype.get_init():
            pygame.freetype.init()

        resolved = _find_font_file(name)
        font_path: Union[str, Path]
        if resolved is not None:
            font_path = str(resolved)
        else:
            # Let pygame try — it may find system fonts
            font_path = name

        try:
            pg_font = pygame.freetype.Font(str(font_path), size)
        except Exception as exc:
            raise RuntimeError(f"Failed to load font '{name}' at size {size}: {exc}") from exc

        # Enable kerning to match SDL_ttf (used by JiveLite) which has
        # kerning ON by default.  pygame.freetype defaults to OFF.
        pg_font.kerning = True

        # --- Compute metrics (matches load_ttf_font in jive_font.c) ---

        # Ascent
        ascend = int(pg_font.get_sized_ascender(size))

        # Cap-height: max-y of the glyph 'H'
        try:
            metrics_h = pg_font.get_metrics("H", size)
            if metrics_h and metrics_h[0] is not None:
                # get_metrics returns list of (min_x, max_x, min_y, max_y,
                # horizontal_advance_x, horizontal_advance_y)
                capheight = _signed(metrics_h[0][3])  # max_y
            else:
                capheight = ascend
        except Exception:
            capheight = ascend

        # Descent: min-y of the glyph 'g'
        try:
            metrics_g = pg_font.get_metrics("g", size)
            if metrics_g and metrics_g[0] is not None:
                descent = _signed(metrics_g[0][2])  # min_y (negative)
            else:
                descent = int(pg_font.get_sized_descender(size))
        except Exception:
            descent = int(pg_font.get_sized_descender(size))

        # Height: capheight - descent + 1  (C original formula)
        height = capheight - descent + 1

        font = cls(pg_font, name, size, height, ascend, capheight)
        _font_cache[key] = font
        return font

    # ------------------------------------------------------------------
    # Reference counting (for parity with C; Python GC handles lifetime)
    # ------------------------------------------------------------------

    def ref(self) -> Font:
        """Increment the reference count and return self."""
        self._refcount += 1
        return self

    def free(self) -> None:
        """
        Decrement the reference count.  When it reaches zero the font is
        removed from the cache.
        """
        self._refcount -= 1
        if self._refcount <= 0:
            key = (self._name, self._size)
            _font_cache.pop(key, None)

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------

    def width(self, text: str) -> int:
        """
        Return the number of pixels needed to render *text*.

        Returns ``0`` for ``None`` or empty strings.
        """
        if not text:
            return 0
        pg_font, visual = self._font_for(text)
        rect = pg_font.get_rect(visual, size=self._size)
        return int(rect.width)

    def nwidth(self, text: str, n: int) -> int:
        """
        Return the pixel width of the first *n* characters of *text*.
        """
        if n <= 0 or not text:
            return 0
        return self.width(text[:n])

    def height(self) -> int:
        """
        Return the font height in pixels.

        This is ``capheight - descent + 1``, matching the C original.
        """
        return self._height

    def ascend(self) -> int:
        """Return the font ascent in pixels."""
        return self._ascend

    def capheight(self) -> int:
        """
        Return the cap-height (max-y of the glyph 'H') in pixels.
        """
        return self._capheight

    def offset(self) -> int:
        """
        Return ``ascend - capheight``.

        This is the gap between the top of the em-square and the top of
        capital letters, used for vertical alignment.
        """
        return self._ascend - self._capheight

    # ------------------------------------------------------------------
    # Glyph metrics (for individual characters)
    # ------------------------------------------------------------------

    def miny_char(self, ch: str) -> int:
        """Return the min-y metric for character *ch*."""
        metrics = self._pg_font.get_metrics(ch, size=self._size)
        if metrics and metrics[0] is not None:
            return _signed(metrics[0][2])  # min_y
        return 0

    def maxy_char(self, ch: str) -> int:
        """Return the max-y metric for character *ch*."""
        metrics = self._pg_font.get_metrics(ch, size=self._size)
        if metrics and metrics[0] is not None:
            return _signed(metrics[0][3])  # max_y
        return 0

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, text: str, color: int) -> Optional[pygame.Surface]:
        """
        Render *text* with the given *color* (32-bit RGBA) and return a
        ``pygame.Surface`` containing the rendered text.

        Returns ``None`` for empty strings (matching the C behaviour which
        avoids calling ``TTF_RenderUTF8_Blended`` on empty input).
        """
        if not text:
            return None

        col = _rgba_to_tuple(color)
        pg_font, visual = self._font_for(text)
        # pygame.freetype renders with alpha-blending by default
        try:
            surface, rect = pg_font.render(
                visual,
                fgcolor=col,
                size=self._size,
            )
            return surface
        except Exception as exc:
            log.error("render returned error: %s", exc)
            return None

    def render_to(
        self,
        dest: pygame.Surface,
        dest_pos: Tuple[int, int],
        text: str,
        color: int,
    ) -> Optional[pygame.Rect]:
        """
        Render *text* directly onto *dest* at *dest_pos*.

        Returns the bounding ``pygame.Rect`` of the rendered text, or
        ``None`` on failure.
        """
        if not text:
            return None

        col = _rgba_to_tuple(color)
        pg_font, visual = self._font_for(text)
        try:
            rect = pg_font.render_to(
                dest,
                dest_pos,
                visual,
                fgcolor=col,
                size=self._size,
            )
            return rect
        except Exception as exc:
            log.error("render_to returned error: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Script support
    # ------------------------------------------------------------------

    def _lacks_glyphs(self, text: str) -> bool:
        """True if the skin font has no glyph for some character of *text*."""
        for ch in text:
            if ch.isspace():
                continue
            missing = self._missing_cache.get(ch)
            if missing is None:
                try:
                    metrics = self._pg_font.get_metrics(ch, size=self._size)
                    missing = not metrics or metrics[0] is None
                except Exception:
                    missing = False
                self._missing_cache[ch] = missing
            if missing:
                return True
        return False

    def _font_for(self, text: str) -> Tuple[pygame.freetype.Font, str]:
        """Return the font to draw *text* with and the text in display order.

        The skin font is used unless it lacks glyphs for the (shaped) text,
        e.g. Arabic lyrics with FreeSans; then a system fallback font that
        covers the script is used for the whole string.
        """
        visual = _visual_text(text)
        if not self._lacks_glyphs(visual):
            return self._pg_font, visual
        if self._fallback is None:
            path = _fallback_font_path()
            if path is None:
                return self._pg_font, visual
            try:
                fb = pygame.freetype.Font(path, self._size)
                fb.antialiased = self._pg_font.antialiased
                fb.kerning = self._pg_font.kerning
                fb.pad = self._pg_font.pad
                fb.origin = self._pg_font.origin
                self._fallback = fb
            except Exception as exc:
                log.warning("cannot load fallback font %s: %s", path, exc)
                return self._pg_font, visual
        return self._fallback, visual

    def glyph_top(self, text: str) -> int:
        """Distance from the baseline to the top of *text*'s rendered box.

        Used to place pygame.freetype output (cropped to the glyphs) where
        the C original's SDL_ttf output (drawn from the ascent line) went.
        """
        if not text:
            return self._ascend
        pg_font, visual = self._font_for(text)
        try:
            return int(pg_font.get_rect(visual, size=self._size).y)
        except Exception:
            return self._ascend

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        """The font file name (as passed to ``load``)."""
        return self._name

    @property
    def size(self) -> int:
        """The font size in points."""
        return self._size

    @property
    def pg_font(self) -> pygame.freetype.Font:
        """The underlying ``pygame.freetype.Font`` object."""
        return self._pg_font

    # ------------------------------------------------------------------
    # Cache management
    # ------------------------------------------------------------------

    @classmethod
    def clear_cache(cls) -> None:
        """
        Clear the font cache.  Useful for testing and when changing
        search paths.
        """
        _font_cache.clear()

    @classmethod
    def cache_size(cls) -> int:
        """Return the number of fonts currently cached."""
        return len(_font_cache)

    # ------------------------------------------------------------------
    # Representation
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return (
            f"Font(name={self._name!r}, size={self._size}, "
            f"height={self._height}, ascend={self._ascend}, "
            f"capheight={self._capheight}, refs={self._refcount})"
        )
