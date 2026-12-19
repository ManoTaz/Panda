"""Windows audio control backends (Pycaw + native ctypes Core Audio COM + SendInput)."""

from __future__ import annotations

import ctypes
import importlib
import importlib.util
import logging
import sys
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any, Iterator, Literal, Sequence

import psutil

from panda.storage.repositories import normalize_text

logger = logging.getLogger("panda.services.audio_backend")

MediaKey = Literal["play", "pause", "play_pause", "next", "previous", "stop"]

# Virtual-Key codes for Windows media control
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

_MEDIA_KEY_MAP: dict[str, int] = {
    "play": VK_MEDIA_PLAY_PAUSE,
    "pause": VK_MEDIA_PLAY_PAUSE,
    "play_pause": VK_MEDIA_PLAY_PAUSE,
    "next": VK_MEDIA_NEXT_TRACK,
    "previous": VK_MEDIA_PREV_TRACK,
    "stop": VK_MEDIA_STOP,
}

# COM / Core Audio constants
_CLSCTX_ALL = 23
_E_RENDER = 0
_E_MULTIMEDIA = 1
_COINIT_APARTMENTTHREADED = 0x2
_S_OK = 0
_S_FALSE = 1
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106 as signed 32-bit int


class AudioBackendError(RuntimeError):
    """Base error raised by Windows audio control backends."""


class AudioSessionNotFoundError(AudioBackendError):
    """Raised when no active audio session matches the requested application."""


def _clamp_level(level: int) -> int:
    return max(0, min(100, int(level)))


def _match_process_name(
    process_name: str,
    target_candidates: Sequence[str],
) -> bool:
    """Return True if a process name matches any normalized app name or stem candidate."""
    if not process_name:
        return False
    proc_norm = normalize_text(process_name)
    proc_stem = normalize_text(Path(process_name).stem)

    normalized_targets = [normalize_text(item) for item in target_candidates if item and item.strip()]
    if not normalized_targets:
        return False

    for target in normalized_targets:
        target_stem = normalize_text(Path(target).stem) if "." in target else target
        if proc_norm == target or proc_stem == target or proc_stem == target_stem:
            return True

    for target in normalized_targets:
        target_stem = normalize_text(Path(target).stem) if "." in target else target
        if len(target_stem) >= 3 and (target_stem in proc_stem or proc_stem in target_stem):
            return True

    return False


# ---------------------------------------------------------------------------
# Win32 SendInput structures for media keys
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    _ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]


def send_windows_media_key(command: MediaKey) -> None:
    """Send a hardware media key event via Win32 ``user32.SendInput``."""
    vk = _MEDIA_KEY_MAP.get(command)
    if vk is None:
        raise ValueError(f"Comando de mídia desconhecido: '{command}'.")

    if sys.platform != "win32":
        raise AudioBackendError("Teclas de mídia via SendInput estão disponíveis apenas no Windows.")

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    input_keyboard = 1
    keyeventf_extendedkey = 0x0001
    keyeventf_keyup = 0x0002

    down = _INPUT(
        type=input_keyboard,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=keyeventf_extendedkey, time=0, dwExtraInfo=0)
        ),
    )
    up = _INPUT(
        type=input_keyboard,
        union=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=vk,
                wScan=0,
                dwFlags=keyeventf_extendedkey | keyeventf_keyup,
                time=0,
                dwExtraInfo=0,
            )
        ),
    )

    events = (_INPUT * 2)(down, up)
    sent = user32.SendInput(2, events, ctypes.sizeof(_INPUT))
    if sent != 2:
        err = ctypes.get_last_error()
        raise AudioBackendError(f"Falha ao enviar tecla de mídia ({command}): erro Win32 {err}.")


# ---------------------------------------------------------------------------
# Abstract Base Class
# ---------------------------------------------------------------------------


class AudioControlBackend(ABC):
    """Abstract contract for Windows master volume, per-app volume, and media keys."""

    @abstractmethod
    def get_master_volume(self) -> int:
        """Return master output volume in the range 0..100."""

    @abstractmethod
    def set_master_volume(self, level: int) -> int:
        """Set master output volume (0..100) and return the applied level."""

    def change_master_volume(self, delta: int) -> int:
        """Adjust master output volume by `delta` (-100..100) and return new level."""
        current = self.get_master_volume()
        target = _clamp_level(current + int(delta))
        return self.set_master_volume(target)

    @abstractmethod
    def set_master_mute(self, mute: bool) -> bool:
        """Mute or unmute the master output endpoint and return applied mute state."""

    @abstractmethod
    def set_app_volume(
        self,
        app_name: str,
        level: int,
        *,
        aliases: Sequence[str] = (),
    ) -> int:
        """Set volume (0..100) for active audio sessions matching `app_name`."""

    @abstractmethod
    def set_app_mute(
        self,
        app_name: str,
        mute: bool,
        *,
        aliases: Sequence[str] = (),
    ) -> bool:
        """Mute or unmute active audio sessions matching `app_name`."""

    def send_media_key(self, command: MediaKey) -> None:
        """Trigger a system media key (`play`, `pause`, `play_pause`, `next`, `previous`, `stop`)."""
        send_windows_media_key(command)


# ---------------------------------------------------------------------------
# Pycaw Backend (lazy import with graceful fallback)
# ---------------------------------------------------------------------------


class PycawAudioBackend(AudioControlBackend):
    """Audio backend powered by `pycaw` + `comtypes` (optional dependency)."""

    @staticmethod
    def is_available() -> bool:
        if sys.platform != "win32":
            return False
        return (
            importlib.util.find_spec("pycaw") is not None
            and importlib.util.find_spec("comtypes") is not None
        )

    @staticmethod
    def _import_pycaw() -> tuple[Any, Any, Any, Any]:
        try:
            comtypes = importlib.import_module("comtypes")
            pycaw_mod = importlib.import_module("pycaw.pycaw")
        except ImportError as exc:
            raise AudioBackendError(
                "Dependências opcionais 'pycaw'/'comtypes' não estão instaladas."
            ) from exc
        return (
            comtypes,
            pycaw_mod.AudioUtilities,
            pycaw_mod.IAudioEndpointVolume,
            pycaw_mod.ISimpleAudioVolume,
        )

    @contextmanager
    def _com_scope(self) -> Iterator[None]:
        comtypes, _, _, _ = self._import_pycaw()
        initialized = False
        try:
            comtypes.CoInitialize()
            initialized = True
        except Exception:
            # May already be initialized on this thread in another apartment mode.
            initialized = False
        try:
            yield
        finally:
            if initialized:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def _get_endpoint_volume(self) -> Any:
        comtypes, AudioUtilities, IAudioEndpointVolume, _ = self._import_pycaw()
        speakers = AudioUtilities.GetSpeakers()
        if speakers is None:
            raise AudioBackendError("Nenhum dispositivo de saída de áudio padrão encontrado.")
        endpoint_prop = getattr(speakers, "EndpointVolume", None)
        if endpoint_prop is not None:
            return endpoint_prop
        interface = speakers.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        return ctypes.cast(interface, ctypes.POINTER(IAudioEndpointVolume))

    def get_master_volume(self) -> int:
        with self._com_scope():
            try:
                endpoint = self._get_endpoint_volume()
                scalar = float(endpoint.GetMasterVolumeLevelScalar())
                return _clamp_level(round(scalar * 100.0))
            except AudioBackendError:
                raise
            except Exception as exc:
                raise AudioBackendError(f"Erro ao obter volume mestre via pycaw: {exc}") from exc

    def set_master_volume(self, level: int) -> int:
        clamped = _clamp_level(level)
        with self._com_scope():
            try:
                endpoint = self._get_endpoint_volume()
                endpoint.SetMasterVolumeLevelScalar(clamped / 100.0, None)
                return clamped
            except AudioBackendError:
                raise
            except Exception as exc:
                raise AudioBackendError(f"Erro ao definir volume mestre via pycaw: {exc}") from exc

    def set_master_mute(self, mute: bool) -> bool:
        target = bool(mute)
        with self._com_scope():
            try:
                endpoint = self._get_endpoint_volume()
                endpoint.SetMute(1 if target else 0, None)
                return target
            except AudioBackendError:
                raise
            except Exception as exc:
                raise AudioBackendError(f"Erro ao definir mudo mestre via pycaw: {exc}") from exc

    def _find_matching_volumes(self, app_name: str, aliases: Sequence[str]) -> list[Any]:
        _, AudioUtilities, _, ISimpleAudioVolume = self._import_pycaw()
        candidates = [app_name, *aliases]
        sessions = AudioUtilities.GetAllSessions()
        matched: list[Any] = []
        for session in sessions:
            proc = getattr(session, "Process", None)
            if proc is None:
                continue
            try:
                proc_name = proc.name()
            except Exception:
                continue
            if _match_process_name(proc_name, candidates):
                volume = session._ctl.QueryInterface(ISimpleAudioVolume)
                matched.append(volume)
        return matched

    def set_app_volume(
        self,
        app_name: str,
        level: int,
        *,
        aliases: Sequence[str] = (),
    ) -> int:
        clamped = _clamp_level(level)
        with self._com_scope():
            try:
                volumes = self._find_matching_volumes(app_name, aliases)
                if not volumes:
                    raise AudioSessionNotFoundError(
                        f"Nenhuma sessão de áudio ativa encontrada para '{app_name}'."
                    )
                for vol in volumes:
                    vol.SetMasterVolume(clamped / 100.0, None)
                return clamped
            except AudioBackendError:
                raise
            except Exception as exc:
                raise AudioBackendError(
                    f"Erro ao ajustar volume do aplicativo '{app_name}' via pycaw: {exc}"
                ) from exc

    def set_app_mute(
        self,
        app_name: str,
        mute: bool,
        *,
        aliases: Sequence[str] = (),
    ) -> bool:
        target = bool(mute)
        with self._com_scope():
            try:
                volumes = self._find_matching_volumes(app_name, aliases)
                if not volumes:
                    raise AudioSessionNotFoundError(
                        f"Nenhuma sessão de áudio ativa encontrada para '{app_name}'."
                    )
                for vol in volumes:
                    vol.SetMute(1 if target else 0, None)
                return target
            except AudioBackendError:
                raise
            except Exception as exc:
                raise AudioBackendError(
                    f"Erro ao silenciar aplicativo '{app_name}' via pycaw: {exc}"
                ) from exc


# ---------------------------------------------------------------------------
# Native ctypes Core Audio COM Backend (no pycaw/comtypes required)
# ---------------------------------------------------------------------------


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, value: str) -> _GUID:
        parsed = uuid.UUID(value)
        d4 = (ctypes.c_ubyte * 8)(*parsed.bytes[8:])
        return cls(
            Data1=parsed.time_low,
            Data2=parsed.time_mid,
            Data3=parsed.time_hi_version,
            Data4=d4,
        )


_CLSID_MM_DEVICE_ENUMERATOR = _GUID.from_uuid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMM_DEVICE_ENUMERATOR = _GUID.from_uuid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAUDIO_ENDPOINT_VOLUME = _GUID.from_uuid("{5CDF2C82-841E-4546-9722-0CF74078229A}")
_IID_IAUDIO_SESSION_MANAGER2 = _GUID.from_uuid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
_IID_IAUDIO_SESSION_CONTROL2 = _GUID.from_uuid("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
_IID_ISIMPLE_AUDIO_VOLUME = _GUID.from_uuid("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")


def _com_vtable_fn(
    ptr: ctypes.c_void_p,
    slot: int,
    restype: Any,
    *argtypes: Any,
) -> Any:
    """Resolve a COM vtable slot function bound to `ptr`."""
    if not ptr or not ptr.value:
        raise AudioBackendError("Ponteiro COM nulo.")
    vtable_ptr = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_addr = vtable_ptr[slot]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)


def _com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr is not None and ptr.value:
        try:
            release_fn = _com_vtable_fn(ptr, 2, wintypes.ULONG)
            release_fn(ptr)
        except Exception:
            pass


def _com_query_interface(ptr: ctypes.c_void_p, iid: _GUID) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    qi_fn = _com_vtable_fn(
        ptr,
        0,
        ctypes.c_long,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )
    hr = qi_fn(ptr, ctypes.byref(iid), ctypes.byref(out))
    if hr < 0 or not out.value:
        raise AudioBackendError(f"QueryInterface falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X}).")
    return out


class CtypesCoreAudioBackend(AudioControlBackend):
    """Pure-ctypes Windows Core Audio COM backend without external `pycaw`/`comtypes`."""

    @staticmethod
    def _ensure_windows() -> None:
        if sys.platform != "win32":
            raise AudioBackendError(
                "CtypesCoreAudioBackend só é suportado no sistema operacional Windows."
            )

    @contextmanager
    def _com_scope(self) -> Iterator[Any]:
        self._ensure_windows()
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        hr = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        should_uninit = hr in (_S_OK, _S_FALSE)
        if hr < 0 and hr != _RPC_E_CHANGED_MODE:
            raise AudioBackendError(
                f"CoInitializeEx falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
            )
        try:
            yield ole32
        finally:
            if should_uninit:
                ole32.CoUninitialize()

    @staticmethod
    def _get_default_endpoint(ole32: Any) -> ctypes.c_void_p:
        enumerator = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MM_DEVICE_ENUMERATOR),
            None,
            _CLSCTX_ALL,
            ctypes.byref(_IID_IMM_DEVICE_ENUMERATOR),
            ctypes.byref(enumerator),
        )
        if hr < 0 or not enumerator.value:
            raise AudioBackendError(
                f"Falha ao criar IMMDeviceEnumerator (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
            )

        device = ctypes.c_void_p()
        try:
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint (slot 4)
            get_default = _com_vtable_fn(
                enumerator,
                4,
                ctypes.c_long,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = get_default(enumerator, _E_RENDER, _E_MULTIMEDIA, ctypes.byref(device))
            if hr < 0 or not device.value:
                raise AudioBackendError(
                    f"Nenhum dispositivo de áudio padrão encontrado (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                )
            return device
        finally:
            _com_release(enumerator)

    @staticmethod
    def _activate_interface(device: ctypes.c_void_p, iid: _GUID) -> ctypes.c_void_p:
        iface = ctypes.c_void_p()
        # IMMDevice::Activate (slot 3)
        activate = _com_vtable_fn(
            device,
            3,
            ctypes.c_long,
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        hr = activate(device, ctypes.byref(iid), _CLSCTX_ALL, None, ctypes.byref(iface))
        if hr < 0 or not iface.value:
            code = hr & 0xFFFFFFFF
            if code == 0x80070005:
                raise AudioBackendError(
                    "Acesso negado pelo Windows ao acessar sessões/dispositivo de áudio (HRESULT=0x80070005)."
                )
            raise AudioBackendError(
                f"IMMDevice::Activate falhou (HRESULT=0x{code:08X})."
            )
        return iface

    def get_master_volume(self) -> int:
        with self._com_scope() as ole32:
            device = self._get_default_endpoint(ole32)
            endpoint_vol: ctypes.c_void_p | None = None
            try:
                endpoint_vol = self._activate_interface(device, _IID_IAUDIO_ENDPOINT_VOLUME)
                level = ctypes.c_float()
                # IAudioEndpointVolume::GetMasterVolumeLevelScalar (slot 9)
                get_scalar = _com_vtable_fn(
                    endpoint_vol, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float)
                )
                hr = get_scalar(endpoint_vol, ctypes.byref(level))
                if hr < 0:
                    raise AudioBackendError(
                        f"GetMasterVolumeLevelScalar falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                    )
                return _clamp_level(round(float(level.value) * 100.0))
            finally:
                _com_release(endpoint_vol)
                _com_release(device)

    def set_master_volume(self, level: int) -> int:
        clamped = _clamp_level(level)
        with self._com_scope() as ole32:
            device = self._get_default_endpoint(ole32)
            endpoint_vol: ctypes.c_void_p | None = None
            try:
                endpoint_vol = self._activate_interface(device, _IID_IAUDIO_ENDPOINT_VOLUME)
                # IAudioEndpointVolume::SetMasterVolumeLevelScalar (slot 7)
                set_scalar = _com_vtable_fn(
                    endpoint_vol,
                    7,
                    ctypes.c_long,
                    ctypes.c_float,
                    ctypes.c_void_p,
                )
                hr = set_scalar(endpoint_vol, ctypes.c_float(clamped / 100.0), None)
                if hr < 0:
                    raise AudioBackendError(
                        f"SetMasterVolumeLevelScalar falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                    )
                return clamped
            finally:
                _com_release(endpoint_vol)
                _com_release(device)

    def set_master_mute(self, mute: bool) -> bool:
        target = bool(mute)
        with self._com_scope() as ole32:
            device = self._get_default_endpoint(ole32)
            endpoint_vol: ctypes.c_void_p | None = None
            try:
                endpoint_vol = self._activate_interface(device, _IID_IAUDIO_ENDPOINT_VOLUME)
                # IAudioEndpointVolume::SetMute (slot 14)
                set_mute = _com_vtable_fn(
                    endpoint_vol,
                    14,
                    ctypes.c_long,
                    wintypes.BOOL,
                    ctypes.c_void_p,
                )
                hr = set_mute(endpoint_vol, 1 if target else 0, None)
                if hr < 0:
                    raise AudioBackendError(
                        f"SetMute falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                    )
                return target
            finally:
                _com_release(endpoint_vol)
                _com_release(device)

    def _for_each_matching_session(
        self,
        app_name: str,
        aliases: Sequence[str],
        action: Any,
    ) -> int:
        candidates = [app_name, *aliases]
        matches = 0
        with self._com_scope() as ole32:
            device = self._get_default_endpoint(ole32)
            session_mgr: ctypes.c_void_p | None = None
            enumerator: ctypes.c_void_p | None = None
            try:
                session_mgr = self._activate_interface(device, _IID_IAUDIO_SESSION_MANAGER2)
                enumerator = ctypes.c_void_p()
                # IAudioSessionManager2::GetSessionEnumerator (slot 5)
                get_enum = _com_vtable_fn(
                    session_mgr,
                    5,
                    ctypes.c_long,
                    ctypes.POINTER(ctypes.c_void_p),
                )
                hr = get_enum(session_mgr, ctypes.byref(enumerator))
                if hr < 0 or not enumerator.value:
                    raise AudioBackendError(
                        f"GetSessionEnumerator falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                    )

                count = ctypes.c_int()
                # IAudioSessionEnumerator::GetCount (slot 3)
                get_count = _com_vtable_fn(
                    enumerator, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int)
                )
                hr = get_count(enumerator, ctypes.byref(count))
                if hr < 0:
                    raise AudioBackendError(
                        f"GetCount falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                    )

                # IAudioSessionEnumerator::GetSession (slot 4)
                get_session = _com_vtable_fn(
                    enumerator,
                    4,
                    ctypes.c_long,
                    ctypes.c_int,
                    ctypes.POINTER(ctypes.c_void_p),
                )

                for idx in range(count.value):
                    ctrl = ctypes.c_void_p()
                    hr = get_session(enumerator, idx, ctypes.byref(ctrl))
                    if hr < 0 or not ctrl.value:
                        continue
                    ctrl2: ctypes.c_void_p | None = None
                    simple_vol: ctypes.c_void_p | None = None
                    try:
                        ctrl2 = _com_query_interface(ctrl, _IID_IAUDIO_SESSION_CONTROL2)
                        pid = wintypes.DWORD()
                        # IAudioSessionControl2::GetProcessId (slot 14)
                        get_pid = _com_vtable_fn(
                            ctrl2, 14, ctypes.c_long, ctypes.POINTER(wintypes.DWORD)
                        )
                        hr_pid = get_pid(ctrl2, ctypes.byref(pid))
                        if hr_pid < 0 or pid.value == 0:
                            continue
                        try:
                            proc_name = psutil.Process(int(pid.value)).name()
                        except psutil.Error:
                            continue
                        if not _match_process_name(proc_name, candidates):
                            continue
                        simple_vol = _com_query_interface(ctrl, _IID_ISIMPLE_AUDIO_VOLUME)
                        action(simple_vol)
                        matches += 1
                    finally:
                        _com_release(simple_vol)
                        _com_release(ctrl2)
                        _com_release(ctrl)
            finally:
                _com_release(enumerator)
                _com_release(session_mgr)
                _com_release(device)
        return matches

    def set_app_volume(
        self,
        app_name: str,
        level: int,
        *,
        aliases: Sequence[str] = (),
    ) -> int:
        clamped = _clamp_level(level)

        def _apply(simple_vol: ctypes.c_void_p) -> None:
            # ISimpleAudioVolume::SetMasterVolume (slot 3)
            set_vol = _com_vtable_fn(
                simple_vol, 3, ctypes.c_long, ctypes.c_float, ctypes.c_void_p
            )
            hr = set_vol(simple_vol, ctypes.c_float(clamped / 100.0), None)
            if hr < 0:
                raise AudioBackendError(
                    f"ISimpleAudioVolume::SetMasterVolume falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                )

        matches = self._for_each_matching_session(app_name, aliases, _apply)
        if matches == 0:
            raise AudioSessionNotFoundError(
                f"Nenhuma sessão de áudio ativa encontrada para '{app_name}'."
            )
        return clamped

    def set_app_mute(
        self,
        app_name: str,
        mute: bool,
        *,
        aliases: Sequence[str] = (),
    ) -> bool:
        target = bool(mute)

        def _apply(simple_vol: ctypes.c_void_p) -> None:
            # ISimpleAudioVolume::SetMute (slot 5)
            set_mute = _com_vtable_fn(
                simple_vol, 5, ctypes.c_long, wintypes.BOOL, ctypes.c_void_p
            )
            hr = set_mute(simple_vol, 1 if target else 0, None)
            if hr < 0:
                raise AudioBackendError(
                    f"ISimpleAudioVolume::SetMute falhou (HRESULT=0x{hr & 0xFFFFFFFF:08X})."
                )

        matches = self._for_each_matching_session(app_name, aliases, _apply)
        if matches == 0:
            raise AudioSessionNotFoundError(
                f"Nenhuma sessão de áudio ativa encontrada para '{app_name}'."
            )
        return target


def create_audio_backend() -> AudioControlBackend:
    """Create the best available Windows audio backend (`PycawAudioBackend` or `CtypesCoreAudioBackend`)."""
    if PycawAudioBackend.is_available():
        logger.debug("Selecionado PycawAudioBackend para controle de áudio.")
        return PycawAudioBackend()
    logger.debug("pycaw/comtypes indisponível; usando CtypesCoreAudioBackend nativo.")
    return CtypesCoreAudioBackend()


__all__ = [
    "AudioBackendError",
    "AudioControlBackend",
    "AudioSessionNotFoundError",
    "CtypesCoreAudioBackend",
    "MediaKey",
    "PycawAudioBackend",
    "create_audio_backend",
    "send_windows_media_key",
]
