"""Serviço do Modo Foco (Fase 4.1).

Monitoramento acontece exclusivamente enquanto houver sessão ativa (`active_session`).
Nunca salva screenshots em disco e respeita processos críticos do sistema.
"""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from panda.registry.security import is_protected_system_process
from panda.storage.models import FocusSessionRecord
from panda.storage.repositories import FocusRepo

FocusVerdict = Literal["focused", "distracted", "ignored"]

_IGNORED_PROCESSES: frozenset[str] = frozenset(
    {
        "panda",
        "panda.exe",
        "explorer.exe",
        "searchhost.exe",
        "lockapp.exe",
        "shellexperiencehost.exe",
        "startmenuexperiencehost.exe",
        "dwm.exe",
    }
)

_BROWSER_PROCESSES: frozenset[str] = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "arc.exe",
    }
)

_STUDY_KEYWORDS: tuple[str, ...] = (
    "aula",
    "curso",
    "tutorial",
    "documentacao",
    "docs",
    "github",
    "stackoverflow",
    "stack overflow",
    "mdn",
)

_DISTRACTION_KEYWORDS: tuple[str, ...] = (
    "twitter",
    "instagram",
    "tiktok",
    "reddit",
    "twitch",
    "netflix",
    "shorts",
    "reels",
    "facebook",
)

_GENERIC_BROWSER_TITLES: frozenset[str] = frozenset(
    {
        "youtube",
        "nova guia",
        "new tab",
        "google chrome",
        "microsoft edge",
        "mozilla firefox",
        "brave",
        "opera",
    }
)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "para",
        "sobre",
        "com",
        "uma",
        "mais",
        "como",
        "fazer",
        "estudar",
        "trabalhar",
        "projeto",
        "meu",
        "minha",
        "isso",
    }
)


def _norm_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().strip()


def _norm_proc(name: str) -> str:
    clean = (name or "").strip().casefold()
    if not clean:
        return ""
    return clean if clean.endswith(".exe") else f"{clean}.exe"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_goal_keywords(goal: str) -> tuple[str, ...]:
    tokens = re.findall(r"[a-z0-9]+", _norm_ascii(goal))
    return tuple(dict.fromkeys(t for t in tokens if len(t) >= 3 and t not in _STOPWORDS))


def _default_gentle_close(hwnd: int) -> bool:
    try:
        import win32con
        import win32gui

        win32gui.PostMessage(int(hwnd), win32con.WM_CLOSE, 0, 0)
        return True
    except Exception:
        return False


@dataclass
class FocusSessionState:
    """Estado em memória da sessão ativa do Modo Foco."""

    goal: str
    planned_minutes: int
    allowed_apps: set[str]
    started_at_iso: str
    started_mono: float
    deadline_mono: float
    focused_seconds: float = 0.0
    distracted_seconds: float = 0.0
    distraction_count: int = 0
    temp_exceptions: dict[str, float] = field(default_factory=dict)
    visual_cache: dict[tuple[str, str], Literal["focused", "distracted"]] = field(default_factory=dict)
    distraction_started_mono: float | None = None
    last_nudge_mono: float | None = None
    nudged_current_distraction: bool = False
    goal_keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class FocusTickResult:
    """Resultado de um ciclo de verificação do Modo Foco."""

    verdict: FocusVerdict
    nudge_message: str | None = None
    session_completed: bool = False
    completion_message: str | None = None
    gentle_closed: bool = False


def classify_focus_screen(
    goal: str,
    window_title: str,
    *,
    interpreter: Any,
    capture_fn: Callable[[], Any] | None = None,
    image: Any | None = None,
    analyzer: Callable[..., str] | None = None,
) -> Literal["focused", "distracted"]:
    """Classifica localmente uma captura em RAM como `focused` ou `distracted`.

    Nunca grava imagem em disco, fecha a `PIL.Image` no `finally` e degrada com
    segurança para `focused` em caso de erro, timeout ou modelo não local.
    """
    del window_title
    img = image
    if img is None and callable(capture_fn):
        try:
            img = capture_fn()
        except Exception:
            return "focused"
    if img is None:
        return "focused"

    prompt = (
        f"O usuário está em sessão de foco para '{goal}'. "
        "Esta tela é relacionada ao objetivo (ex.: videoaula, documentação, código, estudo)? "
        "Responda apenas FOCO ou DISTRACAO."
    )
    try:
        analyze_fn = analyzer
        if analyze_fn is None:
            from panda.vision_model import analyze as analyze_fn  # noqa: PLC0415

        raw = str(analyze_fn(interpreter, prompt, [img]) or "")
        norm = _norm_ascii(raw).upper()
        if "DISTRACAO" in norm:
            return "distracted"
        if "FOCO" in norm:
            return "focused"
        return "focused"
    except Exception:
        return "focused"
    finally:
        close_fn = getattr(img, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


class FocusModeService:
    """Gerencia sessões de foco, exceções temporárias e classificação híbrida título/visão."""

    def __init__(
        self,
        *,
        focus_repo: FocusRepo | None = None,
        config: Any | None = None,
        visual_classifier: Callable[[str, str], Literal["focused", "distracted"]] | None = None,
        gentle_closer: Callable[[int], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repo = focus_repo
        self._config = config
        self._visual_classifier = visual_classifier
        self._gentle_closer = gentle_closer or _default_gentle_close
        self._clock = clock
        self.active_session: FocusSessionState | None = None

    def _cfg(self, name: str, default: Any) -> Any:
        if self._config is None:
            return default
        return getattr(self._config, name, default)

    @property
    def is_active(self) -> bool:
        return self.active_session is not None

    def remaining_minutes(self) -> int:
        if self.active_session is None:
            return 0
        rem_s = max(0.0, self.active_session.deadline_mono - self._clock())
        return max(0, int((rem_s + 59) // 60))

    def start_session(
        self,
        goal: str,
        duration_minutes: int = 25,
        allowed_apps: list[str] | None = None,
    ) -> FocusSessionState:
        clean_goal = " ".join((goal or "").split()).strip() or "foco"
        minutes = max(1, min(int(duration_minutes), 240))
        base_apps = allowed_apps if allowed_apps is not None else list(
            self._cfg("focus_allowed_apps", ["code.exe", "ruby.exe", "notepad.exe", "obsidian.exe"])
        )
        normalized_apps = {_norm_proc(a) for a in base_apps if str(a).strip()}
        now = self._clock()
        self.active_session = FocusSessionState(
            goal=clean_goal,
            planned_minutes=minutes,
            allowed_apps=normalized_apps,
            started_at_iso=_utc_now_iso(),
            started_mono=now,
            deadline_mono=now + (minutes * 60.0),
            goal_keywords=_extract_goal_keywords(clean_goal),
        )
        return self.active_session

    def stop_session(self, *, completed: bool = False) -> FocusSessionRecord | None:
        session = self.active_session
        if session is None:
            return None
        self.active_session = None
        record = FocusSessionRecord(
            goal=session.goal,
            planned_minutes=session.planned_minutes,
            started_at=session.started_at_iso,
            ended_at=_utc_now_iso(),
            focused_seconds=round(session.focused_seconds, 1),
            distracted_seconds=round(session.distracted_seconds, 1),
            distraction_count=session.distraction_count,
            completed=completed,
        )
        if self._repo is not None:
            try:
                record.id = self._repo.record_session(record)
            except Exception:
                pass
        return record

    def add_temp_exception(self, app_name: str, minutes: int = 5) -> str:
        session = self.active_session
        if session is None:
            raise RuntimeError("Nenhuma sessão de foco ativa no momento.")
        proc = _norm_proc(app_name)
        if not proc:
            raise ValueError("Informe o aplicativo para a exceção temporária.")
        dur_min = max(1, min(int(minutes), 60))
        session.temp_exceptions[proc] = self._clock() + (dur_min * 60.0)
        return proc

    def _has_temp_exception(self, session: FocusSessionState, proc: str) -> bool:
        now = self._clock()
        # Limpa exceções expiradas.
        expired = [k for k, exp in session.temp_exceptions.items() if exp <= now]
        for k in expired:
            session.temp_exceptions.pop(k, None)
        return session.temp_exceptions.get(proc, 0.0) > now

    def needs_visual_check(self, process_name: str, window_title: str) -> bool:
        """Indica se o título atual é ambíguo e ainda não está no cache visual da sessão."""
        session = self.active_session
        if session is None or not bool(self._cfg("focus_visual_check_enabled", True)):
            return False
        raw_proc = (process_name or "").strip().casefold()
        norm_title = _norm_ascii(window_title)
        if raw_proc in _IGNORED_PROCESSES or raw_proc.startswith("panda"):
            return False
        proc = _norm_proc(raw_proc)
        if proc not in _BROWSER_PROCESSES or proc in session.allowed_apps:
            return False
        if self._has_temp_exception(session, proc):
            return False
        if any(kw in norm_title for kw in session.goal_keywords) or any(
            kw in norm_title for kw in _STUDY_KEYWORDS
        ):
            return False
        if any(kw in norm_title for kw in _DISTRACTION_KEYWORDS):
            return False
        return (proc, norm_title) not in session.visual_cache

    def cache_visual_verdict(
        self,
        process_name: str,
        window_title: str,
        verdict: Literal["focused", "distracted"],
    ) -> None:
        """Armazena no cache da sessão ativa o veredito visual de uma aba ambígua."""
        session = self.active_session
        if session is None:
            return
        proc = _norm_proc(process_name)
        norm_title = _norm_ascii(window_title)
        session.visual_cache[(proc, norm_title)] = (
            "distracted" if verdict == "distracted" else "focused"
        )

    def evaluate_window(self, process_name: str, window_title: str) -> FocusVerdict:
        session = self.active_session
        if session is None:
            return "ignored"

        raw_proc = (process_name or "").strip().casefold()
        norm_title = _norm_ascii(window_title)
        if raw_proc in _IGNORED_PROCESSES or raw_proc.startswith("panda"):
            return "ignored"
        if "panda" in norm_title and raw_proc in {"python.exe", "pythonw.exe"}:
            return "ignored"

        proc = _norm_proc(raw_proc)
        if proc in session.allowed_apps or self._has_temp_exception(session, proc):
            return "focused"

        if proc in _BROWSER_PROCESSES:
            # 1. Objetivo da sessão ou palavras claras de estudo/trabalho.
            if any(kw in norm_title for kw in session.goal_keywords) or any(
                kw in norm_title for kw in _STUDY_KEYWORDS
            ):
                return "focused"
            # 2. Sites claros de distração.
            if any(kw in norm_title for kw in _DISTRACTION_KEYWORDS):
                return "distracted"
            # 3. Título ambíguo -> fallback visual local (1x por título na sessão).
            visual_enabled = bool(self._cfg("focus_visual_check_enabled", True))
            if visual_enabled and self._visual_classifier is not None:
                cache_key = (proc, norm_title)
                if cache_key in session.visual_cache:
                    return session.visual_cache[cache_key]
                verdict = self._visual_classifier(session.goal, window_title)
                safe_verdict: Literal["focused", "distracted"] = (
                    "focused" if verdict == "focused" else "distracted"
                )
                session.visual_cache[cache_key] = safe_verdict
                return safe_verdict
            # Sem visão disponível, título genérico conta como distração conservadora.
            if norm_title in _GENERIC_BROWSER_TITLES or not norm_title:
                return "distracted"
            return "distracted"

        return "distracted"

    def tick(
        self,
        process_name: str,
        window_title: str,
        *,
        elapsed_s: float = 4.0,
        hwnd: int | None = None,
    ) -> FocusTickResult:
        session = self.active_session
        if session is None:
            return FocusTickResult(verdict="ignored")

        now = self._clock()
        step = max(0.0, float(elapsed_s))
        verdict = self.evaluate_window(process_name, window_title)

        nudge_msg: str | None = None
        gentle_closed = False

        if verdict == "focused":
            session.focused_seconds += step
            session.distraction_started_mono = None
            session.nudged_current_distraction = False
        elif verdict == "distracted":
            session.distracted_seconds += step
            if session.distraction_started_mono is None:
                session.distraction_started_mono = now
                session.nudged_current_distraction = False
            grace_s = float(self._cfg("focus_grace_seconds", 15))
            cooldown_s = float(self._cfg("focus_nudge_cooldown_s", 75))
            distraction_dur = now - session.distraction_started_mono
            cooldown_ok = (
                session.last_nudge_mono is None or (now - session.last_nudge_mono) >= cooldown_s
            )
            if distraction_dur >= grace_s and cooldown_ok:
                session.distraction_count += 1
                session.last_nudge_mono = now
                session.nudged_current_distraction = True
                nudge_msg = f"Ei, você não tava focado em '{session.goal}'? Volta lá!"
            elif (
                bool(self._cfg("focus_auto_close_enabled", False))
                and session.nudged_current_distraction
                and hwnd
                and not is_protected_system_process(process_name)
                and _norm_proc(process_name) not in _IGNORED_PROCESSES
            ):
                # Apenas fechamento gentil (WM_CLOSE), nunca force=True.
                gentle_closed = bool(self._gentle_closer(int(hwnd)))

        if now >= session.deadline_mono:
            rec = self.stop_session(completed=True)
            focused_min = round((rec.focused_seconds if rec else 0.0) / 60.0, 1)
            return FocusTickResult(
                verdict=verdict,
                nudge_message=nudge_msg,
                session_completed=True,
                completion_message=(
                    f"Boa! Sessão de foco em '{session.goal}' concluída "
                    f"({focused_min} min focado)."
                ),
                gentle_closed=gentle_closed,
            )

        return FocusTickResult(
            verdict=verdict,
            nudge_message=nudge_msg,
            gentle_closed=gentle_closed,
        )

    def status_summary(self, *, include_weekly_stats: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {"active": self.active_session is not None}
        if self.active_session is not None:
            data.update(
                {
                    "goal": self.active_session.goal,
                    "planned_minutes": self.active_session.planned_minutes,
                    "remaining_minutes": self.remaining_minutes(),
                    "focused_seconds": round(self.active_session.focused_seconds, 1),
                    "distracted_seconds": round(self.active_session.distracted_seconds, 1),
                    "distraction_count": self.active_session.distraction_count,
                }
            )
        if include_weekly_stats and self._repo is not None:
            data["weekly_stats"] = self._repo.get_summary(days=7)
        return data


__all__ = [
    "FocusModeService",
    "FocusSessionState",
    "FocusTickResult",
    "FocusVerdict",
    "classify_focus_screen",
]
