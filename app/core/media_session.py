"""Background Windows SMTC (GlobalSystemMediaTransportControls) watcher & multi-session controller."""

from __future__ import annotations

import asyncio
import io
import queue
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from PyQt6.QtCore import QObject, pyqtSignal

try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as _SMTCManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as _PlaybackStatus,
    )

    _SMTC_AVAILABLE = True
    _SMTC_IMPORT_ERR = ""
except Exception as exc:  # pragma: no cover
    _SMTCManager = None  # type: ignore[assignment]
    _PlaybackStatus = None  # type: ignore[assignment]
    _SMTC_AVAILABLE = False
    _SMTC_IMPORT_ERR = str(exc)


def detect_source_app_kind(source_app: str, title: str = "", artist: str = "", subtitle: str = "") -> str:
    """Classify the media source into canonical vector icon kinds (supporting browser YouTube tabs)."""
    s = (source_app or "").strip().lower()
    meta = f"{title} {artist} {subtitle}".lower()
    if "spotify" in s:
        return "spotify"
    if "youtube" in s or "youtu.be" in s:
        return "youtube"
    browsers = ("chrome", "msedge", "edge", "firefox", "brave", "opera", "vivaldi", "arc")
    if any(b in s for b in browsers):
        if "youtube" in meta or "youtu.be" in meta:
            return "youtube"
        if "chrome" in s:
            return "chrome"
        if "edge" in s:
            return "edge"
        if "firefox" in s:
            return "firefox"
        if "brave" in s:
            return "chrome"
    if "vlc" in s:
        return "vlc"
    if "applemusic" in s or "itunes" in s:
        return "apple_music"
    if "youtube" in meta:
        return "youtube"
    return "media"


def friendly_app_label(source_app: str, title: str = "", artist: str = "", subtitle: str = "") -> str:
    """Return a clean human-readable app name from an SMTC AUMID or metadata."""
    kind = detect_source_app_kind(source_app, title=title, artist=artist, subtitle=subtitle)
    if kind == "youtube":
        return "YouTube"
    if kind == "spotify":
        return "Spotify"
    if kind == "vlc":
        return "VLC"
    if kind == "chrome":
        return "Chrome"
    if kind == "edge":
        return "Edge"
    if kind == "firefox":
        return "Firefox"
    if kind == "apple_music":
        return "Apple Music"
    s = (source_app or "").strip()
    if not s:
        return "Media"
    low = s.lower()
    if "foobar" in low:
        return "foobar2000"
    if "zunemusic" in low or "microsoft.media" in low:
        return "Media Player"
    if "tidal" in low:
        return "TIDAL"
    if "!" in s:
        s = s.split("!")[-1]
    if "\\" in s or "/" in s:
        s = s.replace("\\", "/").split("/")[-1]
    if s.lower().endswith(".exe"):
        s = s[:-4]
    return s or "Media"


def _make_demo_cover(c1: tuple[int, int, int], c2: tuple[int, int, int], accent: tuple[int, int, int]) -> bytes:
    """Generate a crisp minimal geometric album art PNG in memory for demo mode."""
    try:
        from PIL import Image, ImageDraw

        size = 160
        img = Image.new("RGB", (size, size), c1)
        draw = ImageDraw.Draw(img)
        for y in range(size):
            t = y / max(1, size - 1)
            r = int(c1[0] * (1.0 - t) + c2[0] * t)
            g = int(c1[1] * (1.0 - t) + c2[1] * t)
            b = int(c1[2] * (1.0 - t) + c2[2] * t)
            draw.line([(0, y), (size, y)], fill=(r, g, b))
        draw.ellipse([28, 28, 132, 132], outline=accent, width=4)
        draw.ellipse([54, 54, 106, 106], fill=accent)
        draw.ellipse([72, 72, 88, 88], fill=c1)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return b""


@dataclass(frozen=True, slots=True)
class MediaSessionSnapshot:
    active: bool
    is_playing: bool
    title: str
    artist: str
    source_app: str = ""
    position_sec: float = 0.0
    duration_sec: float = 0.0
    can_seek: bool = False
    updated_mono: float = 0.0
    cover_bytes: bytes = b""
    available: bool = True
    error: str = ""
    session_id: str = ""
    session_count: int = 0
    session_index: int = 0
    active_session_label: str = ""
    next_session_label: str = ""
    subtitle: str = ""
    app_kind: str = "media"
    is_shuffle_active: bool = False
    can_shuffle: bool = False

    def track_key(self) -> tuple[str, str, str, int, str]:
        return (
            self.session_id,
            self.title,
            self.artist,
            int(round(max(0.0, self.duration_sec))),
            self.source_app,
        )

    def current_position_sec(self) -> float:
        if self.duration_sec <= 0.0:
            return max(0.0, self.position_sec)
        if not self.is_playing or self.updated_mono <= 0.0:
            return max(0.0, min(self.duration_sec, self.position_sec))
        elapsed = max(0.0, time.monotonic() - self.updated_mono)
        return max(0.0, min(self.duration_sec, self.position_sec + elapsed))


class MediaSessionController(QObject):
    """Non-blocking background WinRT SMTC watcher, multi-session switcher, and Play/Pause/Seek controller."""

    session_changed = pyqtSignal(object)  # MediaSessionSnapshot

    def __init__(self, demo_mode: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._cmd_queue: queue.Queue[tuple[str, float]] = queue.Queue()
        self._running = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake_async: asyncio.Event | None = None
        self._demo_mode = bool(demo_mode)
        self._selected_session_id = ""
        self._manual_pin_session_id = ""
        self._prev_playing_by_sid: dict[str, bool] = {}
        self._played_session_ids: set[str] = set()
        self._session_count = 0
        self._active_session_label = ""
        self._demo_idx = 0
        self._demo_sessions: list[dict] = self._build_demo_sessions()
        self._last_snapshot = MediaSessionSnapshot(
            active=False,
            is_playing=False,
            title="",
            artist="",
            available=(_SMTC_AVAILABLE and sys.platform == "win32") or self._demo_mode,
            error="" if (self._demo_mode or _SMTC_AVAILABLE) else _SMTC_IMPORT_ERR,
        )

    @staticmethod
    def _build_demo_sessions() -> list[dict]:
        return [
            {
                "id": "demo:spotify",
                "source_app": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
                "label": "Spotify",
                "title": "Time",
                "artist": "Pink Floyd",
                "is_playing": True,
                "position_sec": 74.0,
                "duration_sec": 413.0,
                "can_seek": True,
                "is_shuffle_active": False,
                "can_shuffle": True,
                "updated_mono": time.monotonic(),
                "cover_bytes": _make_demo_cover((16, 42, 34), (11, 16, 22), (34, 197, 94)),
            },
            {
                "id": "demo:chrome",
                "source_app": "chrome.exe",
                "label": "YouTube",
                "title": "YouTube Demo Track",
                "subtitle": "YouTube",
                "artist": "Lucid Audio Lab",
                "is_playing": False,
                "position_sec": 32.0,
                "duration_sec": 195.0,
                "can_seek": True,
                "is_shuffle_active": False,
                "can_shuffle": False,
                "updated_mono": time.monotonic(),
                "cover_bytes": _make_demo_cover((46, 18, 26), (16, 16, 22), (239, 68, 68)),
            },
        ]

    @property
    def last_snapshot(self) -> MediaSessionSnapshot:
        return self._last_snapshot

    @property
    def session_count(self) -> int:
        return self._session_count

    @property
    def active_session_label(self) -> str:
        return self._active_session_label

    @property
    def selected_session_id(self) -> str:
        return self._selected_session_id

    def set_demo_mode(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._demo_mode:
            return
        self.stop()
        self._demo_mode = enabled
        if enabled:
            self._demo_sessions = self._build_demo_sessions()
            self._demo_idx = 0
        self.start()

    def start(self) -> None:
        if self._demo_mode:
            self._running = True
            self._emit_demo_snapshot(force=True)
            return
        if self._thread is not None and self._thread.is_alive():
            return
        if sys.platform != "win32" or not _SMTC_AVAILABLE:
            snap = MediaSessionSnapshot(
                active=False,
                is_playing=False,
                title="",
                artist="",
                available=False,
                error="SMTC requires Windows" if sys.platform != "win32" else _SMTC_IMPORT_ERR,
            )
            self._session_count = 0
            self._active_session_label = ""
            self._last_snapshot = snap
            self.session_changed.emit(snap)
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_thread, name="LucidSMTC", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        loop = self._loop
        ev = self._wake_async
        if loop is not None and ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def toggle_play_pause(self) -> None:
        if self._demo_mode:
            s = self._demo_sessions[self._demo_idx]
            if s["is_playing"]:
                elapsed = max(0.0, time.monotonic() - float(s["updated_mono"]))
                s["position_sec"] = min(float(s["duration_sec"]), float(s["position_sec"]) + elapsed)
                s["is_playing"] = False
            else:
                s["is_playing"] = True
            s["updated_mono"] = time.monotonic()
            self._emit_demo_snapshot(force=True)
            return
        self._enqueue("play_pause", 0.0)

    def next_track(self) -> None:
        if self._demo_mode:
            s = self._demo_sessions[self._demo_idx]
            s["position_sec"] = 0.0
            s["updated_mono"] = time.monotonic()
            self._emit_demo_snapshot(force=True)
            return
        self._enqueue("next", 0.0)

    def previous_track(self) -> None:
        if self._demo_mode:
            s = self._demo_sessions[self._demo_idx]
            s["position_sec"] = 0.0
            s["updated_mono"] = time.monotonic()
            self._emit_demo_snapshot(force=True)
            return
        self._enqueue("prev", 0.0)

    def seek_to_seconds(self, seconds: float) -> None:
        sec = max(0.0, float(seconds))
        if self._demo_mode:
            s = self._demo_sessions[self._demo_idx]
            s["position_sec"] = min(float(s["duration_sec"]), sec)
            s["updated_mono"] = time.monotonic()
            self._emit_demo_snapshot(force=True)
            return
        self._enqueue("seek", sec)

    def toggle_shuffle(self) -> None:
        if self._demo_mode:
            s = self._demo_sessions[self._demo_idx]
            if s.get("can_shuffle", False):
                s["is_shuffle_active"] = not bool(s.get("is_shuffle_active", False))
                self._emit_demo_snapshot(force=True)
            return
        self._enqueue("toggle_shuffle", 0.0)

    def cycle_next_session(self) -> None:
        if self._demo_mode:
            if len(self._demo_sessions) > 1:
                cur = self._demo_sessions[self._demo_idx]
                if cur["is_playing"]:
                    elapsed = max(0.0, time.monotonic() - float(cur["updated_mono"]))
                    cur["position_sec"] = min(float(cur["duration_sec"]), float(cur["position_sec"]) + elapsed)
                    cur["updated_mono"] = time.monotonic()
                self._demo_idx = (self._demo_idx + 1) % len(self._demo_sessions)
                self._demo_sessions[self._demo_idx]["updated_mono"] = time.monotonic()
                self._emit_demo_snapshot(force=True)
            return
        self._enqueue("cycle_next", 0.0)

    def refresh_now(self) -> None:
        if self._demo_mode:
            self._emit_demo_snapshot(force=True)
            return
        self._enqueue("refresh", 0.0)

    def _emit_demo_snapshot(self, force: bool = False) -> None:
        count = len(self._demo_sessions)
        idx = self._demo_idx % max(1, count)
        s = self._demo_sessions[idx]
        nxt = self._demo_sessions[(idx + 1) % count] if count > 1 else s
        self._selected_session_id = str(s["id"])
        self._session_count = count
        self._active_session_label = str(s["label"])
        sub = str(s.get("subtitle", ""))
        title = str(s["title"])
        artist = str(s["artist"])
        src = str(s["source_app"])
        kind = detect_source_app_kind(src, title=title, artist=artist, subtitle=sub)
        snap = MediaSessionSnapshot(
            active=True,
            is_playing=bool(s["is_playing"]),
            title=title,
            artist=artist,
            source_app=src,
            position_sec=float(s["position_sec"]),
            duration_sec=float(s["duration_sec"]),
            can_seek=bool(s["can_seek"]),
            updated_mono=float(s["updated_mono"]),
            cover_bytes=bytes(s["cover_bytes"]),
            available=True,
            session_id=str(s["id"]),
            session_count=count,
            session_index=idx,
            active_session_label=str(s["label"]),
            next_session_label=str(nxt["label"]) if count > 1 else "",
            subtitle=sub,
            app_kind=kind,
            is_shuffle_active=bool(s.get("is_shuffle_active", False)),
            can_shuffle=bool(s.get("can_shuffle", False)),
        )
        self._emit_if_changed(snap, force=force)

    def _enqueue(self, cmd: str, val: float) -> None:
        self._cmd_queue.put((cmd, val))
        loop = self._loop
        ev = self._wake_async
        if loop is not None and ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                pass

    def _emit_if_changed(self, snap: MediaSessionSnapshot, force: bool = False) -> None:
        self._session_count = snap.session_count
        self._active_session_label = snap.active_session_label
        prev = self._last_snapshot
        same_core = (
            prev.active == snap.active
            and prev.is_playing == snap.is_playing
            and prev.title == snap.title
            and prev.artist == snap.artist
            and prev.source_app == snap.source_app
            and abs(prev.duration_sec - snap.duration_sec) < 0.4
            and abs(prev.position_sec - snap.position_sec) < 0.8
            and prev.can_seek == snap.can_seek
            and (prev.cover_bytes == snap.cover_bytes)
            and prev.available == snap.available
            and prev.error == snap.error
            and prev.session_id == snap.session_id
            and prev.session_count == snap.session_count
            and prev.session_index == snap.session_index
            and prev.active_session_label == snap.active_session_label
            and prev.next_session_label == snap.next_session_label
            and prev.subtitle == snap.subtitle
            and prev.app_kind == snap.app_kind
            and prev.is_shuffle_active == snap.is_shuffle_active
            and prev.can_shuffle == snap.can_shuffle
        )
        if force or not same_core:
            self._last_snapshot = snap
            self.session_changed.emit(snap)

    def _run_thread(self) -> None:
        try:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._async_main())
        except Exception as exc:
            self._emit_if_changed(
                MediaSessionSnapshot(
                    active=False,
                    is_playing=False,
                    title="",
                    artist="",
                    available=False,
                    error=str(exc) or exc.__class__.__name__,
                ),
                force=True,
            )
        finally:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.close()
            self._loop = None

    @staticmethod
    def _is_session_closed(sess) -> bool:
        try:
            pb = sess.get_playback_info()
            closed_val = int(_PlaybackStatus.CLOSED) if _PlaybackStatus is not None else 0
            return int(pb.playback_status) == closed_val
        except Exception:
            return False

    @staticmethod
    def _build_session_list(mgr) -> list[tuple[str, object, str]]:
        raw = []
        had_raw = False
        try:
            fetched = list(mgr.get_sessions() or [])
            if fetched:
                raw = fetched
                had_raw = True
        except Exception:
            raw = []
        if not had_raw:
            try:
                cur = mgr.get_current_session()
                if cur is not None:
                    raw = [cur]
            except Exception:
                raw = []
        seen: dict[str, int] = {}
        out: list[tuple[str, object, str]] = []
        for sess in raw:
            if sess is None or MediaSessionController._is_session_closed(sess):
                continue
            try:
                aumid = str(sess.source_app_user_model_id or "").strip() or "unknown"
            except Exception:
                aumid = "unknown"
            n = seen.get(aumid, 0) + 1
            seen[aumid] = n
            sid = aumid if n == 1 else f"{aumid}#{n}"
            out.append((sid, sess, friendly_app_label(aumid)))
        return out

    @staticmethod
    def _is_session_playing(sess) -> bool:
        try:
            pb = sess.get_playback_info()
            playing_val = int(_PlaybackStatus.PLAYING) if _PlaybackStatus is not None else 4
            return int(pb.playback_status) == playing_val
        except Exception:
            return False

    def _resolve_target_session(
        self,
        entries: list[tuple[str, object, str]],
        mgr,
        *,
        allow_auto_focus: bool = True,
    ) -> tuple[int, str, object | None, str]:
        if not entries:
            self._selected_session_id = ""
            self._manual_pin_session_id = ""
            self._prev_playing_by_sid.clear()
            self._played_session_ids.clear()
            return 0, "", None, ""

        by_sid = {sid: (idx, sess, lbl) for idx, (sid, sess, lbl) in enumerate(entries)}
        playing_map = {sid: self._is_session_playing(sess) for sid, sess, _lbl in entries}
        newly_playing = [
            sid
            for sid, is_p in playing_map.items()
            if is_p and not self._prev_playing_by_sid.get(sid, False)
        ]
        # Prune closed sessions & save updated playing state
        self._prev_playing_by_sid = playing_map
        self._played_session_ids = {sid for sid in self._played_session_ids if sid in by_sid}
        for sid, is_p in playing_map.items():
            if is_p:
                self._played_session_ids.add(sid)
        if self._manual_pin_session_id and self._manual_pin_session_id not in by_sid:
            self._manual_pin_session_id = ""

        if allow_auto_focus:
            # 1. If any session newly transitioned into Playing state, immediately focus it
            if newly_playing:
                pick = newly_playing[0]
                self._manual_pin_session_id = ""
                self._selected_session_id = pick
                idx, sess, lbl = by_sid[pick]
                return idx, pick, sess, lbl

            # 2. If user manually cycled via [>], hold that selection until another starts playing
            if self._manual_pin_session_id and self._manual_pin_session_id in by_sid:
                pick = self._manual_pin_session_id
                self._selected_session_id = pick
                idx, sess, lbl = by_sid[pick]
                return idx, pick, sess, lbl

            # 3. Auto-focus whichever session is currently Playing instead of staying stuck on paused
            if not playing_map.get(self._selected_session_id, False):
                for sid, is_p in playing_map.items():
                    if is_p:
                        self._selected_session_id = sid
                        idx, sess, lbl = by_sid[sid]
                        return idx, sid, sess, lbl

        if self._selected_session_id and self._selected_session_id in by_sid:
            idx, sess, lbl = by_sid[self._selected_session_id]
            return idx, self._selected_session_id, sess, lbl

        # Selected session closed or not yet chosen -> prefer another previously-played session first
        for sid in self._played_session_ids:
            if sid in by_sid:
                self._selected_session_id = sid
                idx, sess, lbl = by_sid[sid]
                return idx, sid, sess, lbl

        # Next prefer Windows current session if present
        try:
            cur = mgr.get_current_session()
        except Exception:
            cur = None
        if cur is not None:
            try:
                cur_aumid = str(cur.source_app_user_model_id or "").strip()
            except Exception:
                cur_aumid = ""
            for idx, (sid, sess, lbl) in enumerate(entries):
                if sess is cur or (cur_aumid and sid.startswith(cur_aumid)):
                    self._selected_session_id = sid
                    return idx, sid, sess, lbl
        idx, (sid, sess, lbl) = 0, entries[0]
        self._selected_session_id = sid
        return idx, sid, sess, lbl

    async def _async_main(self) -> None:
        self._wake_async = asyncio.Event()
        try:
            mgr = await _SMTCManager.request_async()
        except Exception as exc:
            self._emit_if_changed(
                MediaSessionSnapshot(
                    active=False,
                    is_playing=False,
                    title="",
                    artist="",
                    available=False,
                    error=f"SMTC unavailable: {exc}",
                ),
                force=True,
            )
            return

        dirty = True
        force_emit = False
        bound_session = None
        bound_pb_tok = None
        bound_mp_tok = None
        bound_tl_tok = None
        mgr_cur_tok = None
        mgr_ses_tok = None
        all_pb_toks: dict[str, tuple[object, object]] = {}
        cover_cache_key: tuple[str, str, str, int, str] | None = None
        cover_cache_bytes: bytes = b""

        def _mark_dirty(*_args) -> None:
            nonlocal dirty
            dirty = True
            loop = self._loop
            ev = self._wake_async
            if loop is not None and ev is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(ev.set)
                except RuntimeError:
                    pass

        try:
            mgr_cur_tok = mgr.add_current_session_changed(_mark_dirty)
        except Exception:
            mgr_cur_tok = None
        try:
            mgr_ses_tok = mgr.add_sessions_changed(_mark_dirty)
        except Exception:
            mgr_ses_tok = None

        def _unbind_session() -> None:
            nonlocal bound_session, bound_pb_tok, bound_mp_tok, bound_tl_tok
            if bound_session is not None:
                for tok, fn_name in (
                    (bound_pb_tok, "remove_playback_info_changed"),
                    (bound_mp_tok, "remove_media_properties_changed"),
                    (bound_tl_tok, "remove_timeline_properties_changed"),
                ):
                    if tok is not None:
                        try:
                            getattr(bound_session, fn_name)(tok)
                        except Exception:
                            pass
            bound_session = None
            bound_pb_tok = None
            bound_mp_tok = None
            bound_tl_tok = None

        def _sync_pb_listeners(entries: list[tuple[str, object, str]]) -> None:
            live_sids = {sid for sid, _s, _l in entries}
            for stale_sid in list(all_pb_toks.keys()):
                if stale_sid not in live_sids:
                    s_obj, tok = all_pb_toks.pop(stale_sid)
                    try:
                        s_obj.remove_playback_info_changed(tok)
                    except Exception:
                        pass
            for sid, sess_obj, _lbl in entries:
                if sid not in all_pb_toks:
                    try:
                        tok = sess_obj.add_playback_info_changed(_mark_dirty)
                        all_pb_toks[sid] = (sess_obj, tok)
                    except Exception:
                        pass

        async def _read_current(force: bool = False) -> None:
            nonlocal bound_session, bound_pb_tok, bound_mp_tok, bound_tl_tok
            nonlocal cover_cache_key, cover_cache_bytes
            entries = self._build_session_list(mgr)
            _sync_pb_listeners(entries)
            if not entries:
                _unbind_session()
                self._selected_session_id = ""
                self._manual_pin_session_id = ""
                self._prev_playing_by_sid.clear()
                self._played_session_ids.clear()
                cover_cache_key = None
                cover_cache_bytes = b""
                self._emit_if_changed(
                    MediaSessionSnapshot(False, False, "", "", "", available=True),
                    force=force or self._last_snapshot.active,
                )
                return

            idx, sid, sess, active_lbl = self._resolve_target_session(entries, mgr, allow_auto_focus=True)
            if sess is None:
                _unbind_session()
                cover_cache_key = None
                cover_cache_bytes = b""
                self._emit_if_changed(
                    MediaSessionSnapshot(False, False, "", "", "", available=True),
                    force=force or self._last_snapshot.active,
                )
                return

            count = len(entries)
            next_lbl = entries[(idx + 1) % count][2] if count > 1 else ""

            if bound_session is not sess:
                _unbind_session()
                bound_session = sess
                for attr, setter_name in (
                    ("pb", "add_playback_info_changed"),
                    ("mp", "add_media_properties_changed"),
                    ("tl", "add_timeline_properties_changed"),
                ):
                    try:
                        tok = getattr(sess, setter_name)(_mark_dirty)
                    except Exception:
                        tok = None
                    if attr == "pb":
                        bound_pb_tok = tok
                    elif attr == "mp":
                        bound_mp_tok = tok
                    else:
                        bound_tl_tok = tok

            is_playing = False
            can_seek = False
            is_shuffle = False
            can_shuffle = False
            try:
                pb = sess.get_playback_info()
                is_playing = int(pb.playback_status) == int(_PlaybackStatus.PLAYING)
                can_seek = bool(pb.controls.is_playback_position_enabled)
                can_shuffle = bool(getattr(pb.controls, "is_shuffle_enabled", False))
                shuf_val = getattr(pb, "is_shuffle_active", None)
                is_shuffle = bool(shuf_val) if shuf_val is not None else False
            except Exception:
                pass

            pos_sec = 0.0
            dur_sec = 0.0
            try:
                tl = sess.get_timeline_properties()
                start_s = tl.start_time.total_seconds()
                end_s = tl.end_time.total_seconds()
                raw_pos_s = tl.position.total_seconds()
                dur_sec = max(0.0, end_s - start_s)
                if dur_sec > 0.0:
                    pos_sec = max(0.0, min(dur_sec, raw_pos_s - start_s))
                    if is_playing and tl.last_updated_time is not None:
                        upd = tl.last_updated_time
                        if upd.year >= 2000:
                            age = max(0.0, (datetime.now(timezone.utc) - upd).total_seconds())
                            if age < 3600.0:
                                pos_sec = min(dur_sec, pos_sec + age)
                else:
                    pos_sec = max(0.0, raw_pos_s - start_s) if is_playing else 0.0
            except Exception:
                pass

            title = ""
            artist = ""
            subtitle = ""
            thumb_ref = None
            try:
                props = await sess.try_get_media_properties_async()
                if props is not None:
                    title = str(props.title or "").strip()
                    artist = str(props.artist or "").strip()
                    subtitle = str(getattr(props, "subtitle", "") or "").strip()
                    thumb_ref = getattr(props, "thumbnail", None)
            except Exception:
                pass

            src = ""
            try:
                src = str(sess.source_app_user_model_id or "").strip()
            except Exception:
                pass

            kind = detect_source_app_kind(src, title=title, artist=artist, subtitle=subtitle)
            resolved_lbl = friendly_app_label(src, title=title, artist=artist, subtitle=subtitle)
            if resolved_lbl:
                active_lbl = resolved_lbl
                self._active_session_label = active_lbl

            ckey = (sid, title, artist, int(round(max(0.0, dur_sec))), src)
            need_cover_fetch = (ckey != cover_cache_key) or (not cover_cache_bytes and thumb_ref is not None)
            if ckey != cover_cache_key:
                cover_cache_key = ckey
                # Clear previous track's cover immediately so a new song never inherits old artwork
                cover_cache_bytes = b""
            if need_cover_fetch and thumb_ref is not None:
                stream = None
                reader = None
                try:
                    from winrt.windows.storage.streams import DataReader

                    stream = await thumb_ref.open_read_async()
                    sz = int(getattr(stream, "size", 0) or 0)
                    if 0 < sz <= 4 * 1024 * 1024:
                        inp = stream.get_input_stream_at(0)
                        reader = DataReader(inp)
                        loaded = await reader.load_async(sz)
                        if loaded > 0:
                            buf = bytearray(loaded)
                            reader.read_bytes(buf)
                            # Verify active session & track didn't change mid-async read (e.g., Spotify Connect late thumb)
                            still_valid = True
                            try:
                                chk = await sess.try_get_media_properties_async()
                                if chk is not None:
                                    chk_t = str(chk.title or "").strip()
                                    chk_a = str(chk.artist or "").strip()
                                    if (chk_t and chk_t != title) or (chk_a and chk_a != artist):
                                        still_valid = False
                            except Exception:
                                pass
                            if still_valid and cover_cache_key == ckey:
                                cover_cache_bytes = bytes(buf)
                except Exception:
                    pass
                finally:
                    if reader is not None:
                        try:
                            reader.close()
                        except Exception:
                            pass
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass

            self._emit_if_changed(
                MediaSessionSnapshot(
                    active=bool(title or artist or is_playing or count > 0),
                    is_playing=is_playing,
                    title=title or active_lbl,
                    artist=artist,
                    source_app=src,
                    position_sec=pos_sec,
                    duration_sec=dur_sec,
                    can_seek=can_seek and dur_sec > 1.0,
                    updated_mono=time.monotonic(),
                    cover_bytes=cover_cache_bytes,
                    available=True,
                    session_id=sid,
                    session_count=count,
                    session_index=idx,
                    active_session_label=active_lbl,
                    next_session_label=next_lbl,
                    subtitle=subtitle,
                    app_kind=kind,
                    is_shuffle_active=is_shuffle,
                    can_shuffle=can_shuffle,
                ),
                force=force,
            )

        try:
            while self._running:
                while not self._cmd_queue.empty():
                    cmd, val = self._cmd_queue.get_nowait()
                    if cmd == "refresh":
                        dirty = True
                        continue
                    entries = self._build_session_list(mgr)
                    if cmd == "cycle_next":
                        if len(entries) > 1:
                            idx, _sid, _s, _lbl = self._resolve_target_session(entries, mgr, allow_auto_focus=False)
                            nxt_idx = (idx + 1) % len(entries)
                            picked_sid = entries[nxt_idx][0]
                            self._selected_session_id = picked_sid
                            self._manual_pin_session_id = picked_sid
                            dirty = True
                            force_emit = True
                        continue
                    try:
                        _idx, _sid, sess, _lbl = self._resolve_target_session(entries, mgr)
                        if sess is not None:
                            if cmd == "play_pause":
                                await sess.try_toggle_play_pause_async()
                            elif cmd == "next":
                                await sess.try_skip_next_async()
                            elif cmd == "prev":
                                await sess.try_skip_previous_async()
                            elif cmd == "seek":
                                ticks = int(round(max(0.0, val) * 10_000_000))
                                await sess.try_change_playback_position_async(ticks)
                                force_emit = True
                            elif cmd == "toggle_shuffle":
                                try:
                                    pb_now = sess.get_playback_info()
                                    can_sh = bool(getattr(pb_now.controls, "is_shuffle_enabled", False))
                                    cur_sh = bool(getattr(pb_now, "is_shuffle_active", False))
                                    if can_sh:
                                        await sess.try_change_shuffle_active_async(not cur_sh)
                                        force_emit = True
                                except Exception:
                                    pass
                            dirty = True
                    except Exception:
                        pass

                if dirty:
                    dirty = False
                    await _read_current(force=force_emit)
                    force_emit = False

                try:
                    await asyncio.wait_for(self._wake_async.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    dirty = True
                self._wake_async.clear()
        finally:
            _unbind_session()
            for s_obj, tok in all_pb_toks.values():
                try:
                    s_obj.remove_playback_info_changed(tok)
                except Exception:
                    pass
            all_pb_toks.clear()
            if mgr_cur_tok is not None:
                try:
                    mgr.remove_current_session_changed(mgr_cur_tok)
                except Exception:
                    pass
            if mgr_ses_tok is not None:
                try:
                    mgr.remove_sessions_changed(mgr_ses_tok)
                except Exception:
                    pass
