"""
Now Playing extra pages: Music Information and Lyrics.

Tapping the Now Playing screen cycles through the enabled Now Playing
styles; after the last one these two pages follow:

    Now Playing -> Music Information -> Lyrics (large text) -> Now Playing

Both pages are ordinary windows pushed on top of the Now Playing window.
A short tap (without a swipe) moves to the next page; swiping scrolls
long text; the title-bar Back button returns to Now Playing.

Data comes from the music server:

* Music Information: ``status - 1 tags:...`` for the current track, which
  also works for tracks streamed from services such as Deezer.
* Lyrics: ``musicartistinfo lyrics`` from the "Music & Artist
  Information" plugin (embedded, cached or online lyrics), falling back
  to lyrics embedded in the file (``status`` tag ``w``) when the plugin
  is not installed.

Not part of the original JiveLite.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from jive.utils.log import logger

log = logger("applet.NowPlaying")

PAGE_INFO = "info"
PAGE_LYRICS = "lyrics"

# Tags for the Music Information page (see LMS Slim/Control/Queries.pm)
_INFO_TAGS = "aAlyKgdortTIHiqkxNcuR"

# A touch that moves less than this (pixels) counts as a tap, not a swipe
_TAP_SLOP = 20

INFO_STYLE = "np_info_text"
LYRICS_STYLE = "np_lyrics_text"


def _fmt_duration(value: Any) -> Optional[str]:
    try:
        secs = int(float(value))
    except (TypeError, ValueError):
        return None
    if secs <= 0:
        return None
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def format_track_info(track: Dict[str, Any]) -> str:
    """Turn a ``status`` playlist entry into the Music Information text."""
    lines: List[str] = []

    title = track.get("title") or track.get("remote_title")
    if title:
        lines.append(str(title))
    artist = track.get("artist") or track.get("trackartist") or track.get("albumartist")
    if artist:
        lines.append(str(artist))
    album = track.get("album")
    year = track.get("year")
    if album:
        lines.append(f"{album} ({year})" if year and str(year) != "0" else str(album))
    elif year and str(year) != "0":
        lines.append(str(year))

    details: List[str] = []

    def add(label: str, value: Any) -> None:
        if value not in (None, "", 0, "0"):
            details.append(f"{label}: {value}")

    add("Album artist", track.get("albumartist") if track.get("albumartist") != artist else None)
    add("Composer", track.get("composer"))
    add("Conductor", track.get("conductor"))
    add("Band", track.get("band"))
    add("Genre", track.get("genre"))

    tracknum = track.get("tracknum")
    if tracknum:
        disc, disccount = track.get("disc"), track.get("disccount")
        if disc and disccount and str(disccount) not in ("1", "0"):
            add("Track", f"{tracknum} (disc {disc} of {disccount})")
        else:
            add("Track", tracknum)

    add("Duration", _fmt_duration(track.get("duration")))

    fmt: List[str] = []
    if track.get("type"):
        fmt.append(str(track["type"]).upper())
    if track.get("bitrate"):
        fmt.append(str(track["bitrate"]))
    try:
        if track.get("samplerate"):
            fmt.append(f"{int(track['samplerate']) / 1000:g} kHz")
    except (TypeError, ValueError):
        pass
    if track.get("samplesize"):
        fmt.append(f"{track['samplesize']} bit")
    if track.get("channels") and str(track["channels"]) not in ("2",):
        fmt.append(f"{track['channels']} channels")
    add("Format", ", ".join(fmt) if fmt else None)

    if str(track.get("remote", "")) == "1":
        url = str(track.get("url") or "")
        source = url.split(":", 1)[0] if ":" in url else ""
        add("Source", source.capitalize() if source and source not in ("http", "https") else "Stream")

    add("Comment", track.get("comment"))

    if details:
        lines.append("")
        lines.extend(details)

    return "\n".join(lines) if lines else ""


def ensure_styles() -> None:
    """Add the two text styles to the current skin if it lacks them.

    Derived from the skin's own ``text`` style, with fonts sized from the
    screen height, so every skin gets readable large text.  Re-run each
    time a page opens, because a skin change replaces the style table.
    """
    try:
        from jive.ui.framework import framework
        from jive.ui.style import skin
    except ImportError:
        return

    data = skin.data
    if INFO_STYLE in data and LYRICS_STYLE in data:
        return

    base = dict(data.get("text") or {})
    font = base.get("font") if isinstance(base.get("font"), dict) else None
    font_path = (font or {}).get("path", "fonts/FreeSansBold.ttf")
    regular_path = str(font_path).replace("Bold.ttf", ".ttf")

    screen_h = int(getattr(framework, "_screen_h", 480) or 480)
    info_size = max(16, screen_h // 22)
    lyrics_size = max(20, screen_h // 16)

    def font_ref(path: str, size: int) -> Dict[str, Any]:
        return {"__type__": "font", "path": path, "size": size}

    common = {
        "w": base.get("w", 0) or None,
        "h": base.get("h"),
        "padding": base.get("padding", [16, 8, 16, 8]),
        "fg": base.get("fg", [0xE7, 0xE7, 0xE7]),
        "sh": base.get("sh", [0x37, 0x37, 0x37]),
    }
    common = {k: v for k, v in common.items() if v is not None}

    styles = {
        INFO_STYLE: dict(
            common,
            font=font_ref(str(font_path), info_size),
            lineHeight=int(info_size * 1.35),
            align="top-left",
        ),
        LYRICS_STYLE: dict(
            common,
            font=font_ref(regular_path, lyrics_size),
            lineHeight=int(lyrics_size * 1.3),
            align="top",  # Textarea centres each line horizontally
        ),
    }
    missing = {k: v for k, v in styles.items() if k not in data}
    if missing:
        skin.update(missing)


def _tap_textarea_class() -> Any:
    """Textarea that reports short taps (not swipes) to a callback."""
    from jive.ui.constants import (
        EVENT_MOUSE_DOWN,
        EVENT_MOUSE_DRAG,
        EVENT_MOUSE_PRESS,
    )
    from jive.ui.textarea import Textarea

    class TapTextarea(Textarea):
        def __init__(self, style: str, text: str, on_tap: Callable[[], Any]) -> None:
            super().__init__(style, text)
            self._on_tap = on_tap
            self._down: Optional[tuple[int, int]] = None
            self._moved = False

        def _event_handler(self, event: Any) -> int:
            etype = event.get_type()
            if etype == EVENT_MOUSE_DOWN:
                self._down = tuple(event.get_mouse()[:2])
                self._moved = False
            elif etype == EVENT_MOUSE_DRAG and self._down is not None:
                x, y = event.get_mouse()[:2]
                if abs(x - self._down[0]) > _TAP_SLOP or abs(y - self._down[1]) > _TAP_SLOP:
                    self._moved = True
            elif etype == EVENT_MOUSE_PRESS:
                tapped = not self._moved
                self._down = None
                self._moved = False
                if tapped:
                    self._on_tap()
                    from jive.ui.constants import EVENT_CONSUME

                    return int(EVENT_CONSUME)
            return int(super()._event_handler(event))

    return TapTextarea


class NowPlayingPages:
    """Manages the Music Information and Lyrics windows."""

    def __init__(self, applet: Any) -> None:
        self.applet = applet
        self.page: Optional[str] = None
        self.window: Any = None
        self.textarea: Any = None
        self._request_seq = 0

    # ---------------------------------------------------------------
    # Navigation
    # ---------------------------------------------------------------

    def is_showing(self) -> bool:
        return self.page is not None and self.window is not None

    def show(self, page: str) -> None:
        """Show *page*, replacing the other page if one is visible."""
        ensure_styles()
        old = self.window if self.is_showing() else None

        title = "Music Information" if page == PAGE_INFO else "Lyrics"
        style = INFO_STYLE if page == PAGE_INFO else LYRICS_STYLE
        loading = "Loading..."

        from jive.ui.window import Window

        window = Window("text_list", title)
        TapTextarea = _tap_textarea_class()
        textarea = TapTextarea(style, loading, self.next_page)
        window.add_widget(textarea)

        # Back (title bar or remote) closes the pages
        def _close(*_a: Any, **_k: Any) -> int:
            self.close()
            from jive.ui.constants import EVENT_CONSUME

            return int(EVENT_CONSUME)

        window.add_action_listener("back", self, _close)
        window.add_action_listener("go_now_playing", self, _close)

        def _on_hide(*_a: Any) -> int:
            if self.window is window:
                self.page = None
                self.window = None
                self.textarea = None
            from jive.ui.constants import EVENT_UNUSED

            return int(EVENT_UNUSED)

        try:
            from jive.ui.constants import EVENT_WINDOW_POP

            window.add_listener(int(EVENT_WINDOW_POP), _on_hide)
        except ImportError:
            pass

        self.page = page
        self.window = window
        self.textarea = textarea

        if old is not None and hasattr(window, "replace"):
            from jive.ui.window import transition_fade_in

            window.replace(old, transition_fade_in)
        else:
            window.show()

        self.refresh()

    def next_page(self) -> None:
        """Tap on a page: Info -> Lyrics -> back to Now Playing."""
        if self.page == PAGE_INFO:
            self.show(PAGE_LYRICS)
        else:
            self.close(wrap_style=True)

    def close(self, wrap_style: bool = False) -> None:
        window = self.window
        self.page = None
        self.window = None
        self.textarea = None
        if wrap_style:
            # Continue the tap cycle at the first Now Playing style
            try:
                self.applet.select_first_np_style()
            except Exception as exc:
                log.debug("select_first_np_style: %s", exc)
        if window is not None and hasattr(window, "hide"):
            window.hide()

    # ---------------------------------------------------------------
    # Content
    # ---------------------------------------------------------------

    def refresh(self) -> None:
        """(Re)load the content for the visible page, e.g. on track change."""
        if not self.is_showing():
            return
        player = getattr(self.applet, "player", None)
        server = self.applet._player_server() if player is not None else None
        player_id = self.applet._player_id() if player is not None else None
        if server is None or player_id is None or not hasattr(server, "userRequest"):
            self._set_text("Not connected to a music server.")
            return

        self._request_seq += 1
        seq = self._request_seq
        page = self.page

        def current(cb: Callable[[Dict[str, Any]], None]) -> Callable[..., None]:
            # Ignore replies for a page or track that is no longer shown
            def _sink(chunk: Any, err: Any = None) -> None:
                if seq != self._request_seq or page != self.page:
                    return
                data = chunk.get("data", chunk) if isinstance(chunk, dict) else None
                if err or not isinstance(data, dict):
                    data = {}
                cb(data)

            return _sink

        if page == PAGE_INFO:

            def _info(data: Dict[str, Any]) -> None:
                loop = data.get("playlist_loop") or []
                track = loop[0] if loop and isinstance(loop[0], dict) else {}
                text = format_track_info(track)
                self._set_text(text or "No track information available.")

            server.userRequest(current(_info), player_id, ["status", "-", 1, f"tags:{_INFO_TAGS}"])

        else:

            def _embedded(data: Dict[str, Any]) -> None:
                loop = data.get("playlist_loop") or []
                track = loop[0] if loop and isinstance(loop[0], dict) else {}
                lyrics = str(track.get("lyrics") or "").strip()
                self._set_text(_clean_lyrics(lyrics) if lyrics else _NO_LYRICS)

            def _plugin(data: Dict[str, Any]) -> None:
                lyrics = str(data.get("lyrics") or "").strip()
                if lyrics:
                    self._set_text(_clean_lyrics(lyrics))
                    return
                # Plugin missing or found nothing: try lyrics in the file tags
                server.userRequest(current(_embedded), player_id, ["status", "-", 1, "tags:w"])

            server.userRequest(current(_plugin), player_id, ["musicartistinfo", "lyrics"])

    def _set_text(self, text: str) -> None:
        if self.textarea is not None:
            self.textarea.setValue(text)
            if hasattr(self.textarea, "re_draw"):
                self.textarea.re_draw()


_NO_LYRICS = (
    "No lyrics found for this track.\n\n"
    "Lyrics come from the file's tags or from the "
    '"Music & Artist Information" plugin on your music server.'
)


def _clean_lyrics(text: str) -> str:
    text = text.replace("\\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text
