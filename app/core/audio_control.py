"""Real-time Windows Core Audio controller (volume, mute, and default output switcher) via pycaw."""

from __future__ import annotations

import queue
import sys
import threading
import warnings
from dataclasses import dataclass

from PyQt6.QtCore import QObject, pyqtSignal

try:
    import comtypes
    try:
        import comtypes.client

        # Prevent comtypes from trying to write generated COM wrappers into frozen directories
        comtypes.client.gen_dir = None
    except Exception:
        pass
    from pycaw.callbacks import AudioEndpointVolumeCallback, MMNotificationClient
    from pycaw.constants import DEVICE_STATE, EDataFlow, ERole
    from pycaw.pycaw import AudioUtilities

    _PYCAW_AVAILABLE = True
    _PYCAW_IMPORT_ERR = ""
except Exception as exc:  # pragma: no cover
    _PYCAW_AVAILABLE = False
    _PYCAW_IMPORT_ERR = str(exc)


@dataclass(frozen=True, slots=True)
class AudioOutputDevice:
    device_id: str
    name: str
    is_default: bool


@dataclass(frozen=True, slots=True)
class SystemAudioSnapshot:
    volume_pct: int
    muted: bool
    default_id: str
    default_name: str
    outputs: list[AudioOutputDevice]
    available: bool = True
    error: str = ""


def format_output_item_label(dev: AudioOutputDevice) -> str:
    """Display active default output with a crisp checkmark prefix (no emojis)."""
    return f"\u2713 {dev.name}" if dev.is_default else dev.name


class SystemAudioController(QObject):
    """Thread-safe Core Audio watcher and controller backed by a single COM worker thread.

    - Streams instant external volume / mute / default-device updates via Windows callbacks.
    - Switches the active default Windows playback endpoint cleanly via IPolicyConfig without
      altering audio enhancements or Equalizer APO settings.
    """

    state_changed = pyqtSignal(object)  # SystemAudioSnapshot
    action_error = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cmd_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._wake = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._dirty_devices = False
        self._dirty_volume: tuple[int, bool] | None = None
        self._state_lock = threading.Lock()
        self._last_snapshot = SystemAudioSnapshot(
            volume_pct=0,
            muted=False,
            default_id="",
            default_name="",
            outputs=[],
            available=_PYCAW_AVAILABLE and sys.platform == "win32",
            error=_PYCAW_IMPORT_ERR if not _PYCAW_AVAILABLE else "",
        )

    @property
    def last_snapshot(self) -> SystemAudioSnapshot:
        return self._last_snapshot

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if sys.platform != "win32" or not _PYCAW_AVAILABLE:
            msg = (
                "Core Audio control requires Windows."
                if sys.platform != "win32"
                else f"pycaw unavailable: {_PYCAW_IMPORT_ERR}"
            )
            snap = SystemAudioSnapshot(0, False, "", "", [], available=False, error=msg)
            self._last_snapshot = snap
            self.state_changed.emit(snap)
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._worker_loop, name="LucidCoreAudio", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def set_volume_pct(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        self._cmd_queue.put(("set_vol", clamped))
        self._wake.set()

    def set_muted(self, muted: bool) -> None:
        self._cmd_queue.put(("set_mute", bool(muted)))
        self._wake.set()

    def toggle_mute(self) -> None:
        self._cmd_queue.put(("toggle_mute", None))
        self._wake.set()

    def set_default_output(self, device_id: str) -> None:
        dev_id = (device_id or "").strip()
        if not dev_id:
            return
        self._cmd_queue.put(("set_default", dev_id))
        self._wake.set()

    def refresh_now(self) -> None:
        self._cmd_queue.put(("refresh", None))
        self._wake.set()

    # --- Internal COM worker ---

    def _emit_snapshot(self, snap: SystemAudioSnapshot) -> None:
        self._last_snapshot = snap
        self.state_changed.emit(snap)

    def _worker_loop(self) -> None:
        # COINIT_MULTITHREADED (0x0) lets Windows Core Audio RPC callbacks fire smoothly.
        com_inited = False
        try:
            comtypes.CoInitializeEx(0)
            com_inited = True
        except OSError:
            try:
                comtypes.CoInitialize()
                com_inited = True
            except OSError as exc:
                self._emit_snapshot(
                    SystemAudioSnapshot(0, False, "", "", [], available=False, error=f"COM init failed: {exc}")
                )
                return

        controller = self

        class _VolCallback(AudioEndpointVolumeCallback):
            def on_notify(self, new_volume, new_mute, _event_context, _channels, _channel_volumes):
                pct = max(0, min(100, int(round(float(new_volume) * 100.0))))
                muted = bool(new_mute)
                with controller._state_lock:
                    controller._dirty_volume = (pct, muted)
                controller._wake.set()

        class _DevCallback(MMNotificationClient):
            def on_default_device_changed(self, flow, flow_id, role, role_id, default_device_id):
                controller._dirty_devices = True
                controller._wake.set()

            def on_device_state_changed(self, device_id, new_state, new_state_id):
                controller._dirty_devices = True
                controller._wake.set()

            def on_device_added(self, added_device_id):
                controller._dirty_devices = True
                controller._wake.set()

            def on_device_removed(self, removed_device_id):
                controller._dirty_devices = True
                controller._wake.set()

            def on_property_value_changed(self, device_id, property_struct, fmtid, pid):
                # Ignore noisy property updates unless needed
                return None

        enumerator = None
        dev_cb = _DevCallback()
        vol_cb = _VolCallback()
        bound_ep = None
        bound_dev_id = ""
        current_outputs: list[AudioOutputDevice] = []
        current_default_id = ""
        current_default_name = ""
        current_vol = 0
        current_muted = False

        def _unbind_volume() -> None:
            nonlocal bound_ep, bound_dev_id
            if bound_ep is not None:
                try:
                    bound_ep.UnregisterControlChangeNotify(vol_cb)
                except Exception:
                    pass
                bound_ep = None
                bound_dev_id = ""

        def _reload_all(force_rebind: bool = False) -> None:
            nonlocal bound_ep, bound_dev_id, current_outputs, current_default_id, current_default_name
            nonlocal current_vol, current_muted
            try:
                speakers = AudioUtilities.GetSpeakers()
                default_id = str(getattr(speakers, "id", "") or "")
                default_name = str(getattr(speakers, "FriendlyName", "") or "")
                ep = getattr(speakers, "EndpointVolume", None)

                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    raw_devs = AudioUtilities.GetAllDevices(
                        data_flow=EDataFlow.eRender.value,
                        device_state=DEVICE_STATE.ACTIVE.value,
                    )
                outputs: list[AudioOutputDevice] = []
                seen_ids: set[str] = set()
                for d in raw_devs:
                    did = str(getattr(d, "id", "") or "")
                    dname = str(getattr(d, "FriendlyName", "") or "").strip()
                    if not did or not dname or did in seen_ids:
                        continue
                    seen_ids.add(did)
                    outputs.append(
                        AudioOutputDevice(
                            device_id=did,
                            name=dname,
                            is_default=(did == default_id),
                        )
                    )
                outputs.sort(key=lambda item: (not item.is_default, item.name.lower()))

                if ep is not None:
                    current_vol = max(0, min(100, int(round(float(ep.GetMasterVolumeLevelScalar()) * 100.0))))
                    current_muted = bool(ep.GetMute())
                    if force_rebind or default_id != bound_dev_id or bound_ep is None:
                        _unbind_volume()
                        try:
                            ep.RegisterControlChangeNotify(vol_cb)
                            bound_ep = ep
                            bound_dev_id = default_id
                        except Exception:
                            bound_ep = None
                            bound_dev_id = ""

                current_outputs = outputs
                current_default_id = default_id
                current_default_name = default_name
                self._emit_snapshot(
                    SystemAudioSnapshot(
                        volume_pct=current_vol,
                        muted=current_muted,
                        default_id=current_default_id,
                        default_name=current_default_name,
                        outputs=list(current_outputs),
                        available=True,
                        error="",
                    )
                )
            except Exception as exc:
                self._emit_snapshot(
                    SystemAudioSnapshot(
                        volume_pct=current_vol,
                        muted=current_muted,
                        default_id=current_default_id,
                        default_name=current_default_name,
                        outputs=list(current_outputs),
                        available=False,
                        error=f"Core Audio error: {exc}",
                    )
                )

        try:
            try:
                enumerator = AudioUtilities.GetDeviceEnumerator()
                if enumerator is not None:
                    enumerator.RegisterEndpointNotificationCallback(dev_cb)
            except Exception:
                enumerator = None

            _reload_all(force_rebind=True)

            while not self._stop_event.is_set():
                # Drain queued UI commands
                while not self._stop_event.is_set():
                    try:
                        cmd, payload = self._cmd_queue.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        if cmd == "set_vol":
                            pct = int(payload)  # type: ignore[arg-type]
                            ep = bound_ep
                            if ep is None:
                                speakers = AudioUtilities.GetSpeakers()
                                ep = getattr(speakers, "EndpointVolume", None)
                            if ep is not None:
                                ep.SetMasterVolumeLevelScalar(max(0.0, min(1.0, pct / 100.0)), None)
                                current_vol = pct
                                # If raising volume above 0 while user drags slider, reflect immediately
                                self._emit_snapshot(
                                    SystemAudioSnapshot(
                                        volume_pct=current_vol,
                                        muted=current_muted,
                                        default_id=current_default_id,
                                        default_name=current_default_name,
                                        outputs=list(current_outputs),
                                        available=True,
                                    )
                                )
                        elif cmd == "set_mute":
                            want_mute = bool(payload)
                            ep = bound_ep
                            if ep is None:
                                speakers = AudioUtilities.GetSpeakers()
                                ep = getattr(speakers, "EndpointVolume", None)
                            if ep is not None:
                                ep.SetMute(1 if want_mute else 0, None)
                                current_muted = want_mute
                                self._emit_snapshot(
                                    SystemAudioSnapshot(
                                        volume_pct=current_vol,
                                        muted=current_muted,
                                        default_id=current_default_id,
                                        default_name=current_default_name,
                                        outputs=list(current_outputs),
                                        available=True,
                                    )
                                )
                        elif cmd == "toggle_mute":
                            ep = bound_ep
                            if ep is None:
                                speakers = AudioUtilities.GetSpeakers()
                                ep = getattr(speakers, "EndpointVolume", None)
                            if ep is not None:
                                new_m = not bool(ep.GetMute())
                                ep.SetMute(1 if new_m else 0, None)
                                current_muted = new_m
                                self._emit_snapshot(
                                    SystemAudioSnapshot(
                                        volume_pct=current_vol,
                                        muted=current_muted,
                                        default_id=current_default_id,
                                        default_name=current_default_name,
                                        outputs=list(current_outputs),
                                        available=True,
                                    )
                                )
                        elif cmd == "set_default":
                            dev_id = str(payload)
                            if dev_id != current_default_id:
                                AudioUtilities.SetDefaultDevice(
                                    dev_id,
                                    roles=[ERole.eConsole, ERole.eMultimedia, ERole.eCommunications],
                                )
                            _reload_all(force_rebind=True)
                        elif cmd == "refresh":
                            _reload_all(force_rebind=False)
                    except Exception as exc:
                        self.action_error.emit(str(exc))
                        _reload_all(force_rebind=False)

                if self._dirty_devices:
                    self._dirty_devices = False
                    _reload_all(force_rebind=True)

                with self._state_lock:
                    dv = self._dirty_volume
                    self._dirty_volume = None
                if dv is not None:
                    new_pct, new_muted = dv
                    if new_pct != current_vol or new_muted != current_muted:
                        current_vol = new_pct
                        current_muted = new_muted
                        self._emit_snapshot(
                            SystemAudioSnapshot(
                                volume_pct=current_vol,
                                muted=current_muted,
                                default_id=current_default_id,
                                default_name=current_default_name,
                                outputs=list(current_outputs),
                                available=True,
                            )
                        )

                self._wake.wait(0.25)
                self._wake.clear()
        finally:
            _unbind_volume()
            if enumerator is not None:
                try:
                    enumerator.UnregisterEndpointNotificationCallback(dev_cb)
                except Exception:
                    pass
            if com_inited:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass
