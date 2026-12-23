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
        "zen.exe",
        "librewolf.exe",
        "waterfox.exe",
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


def _default_close_browser_tab(hwnd: int, expected_title: str) -> bool:
    """Fecha APENAS a aba ativa (Ctrl+W) após revalidar que hwnd e título não mudaram."""
    try:
        import time as _time
        import win32api
        import win32con
        import win32gui

        fg = int(win32gui.GetForegroundWindow())
        if fg != int(hwnd):
            return False
        live_title = win32gui.GetWindowText(fg) or ""
        if _norm_ascii(live_title) != _norm_ascii(expected_title):
            return False
        if not live_title.strip():
            return False
        # Envia Ctrl+W somente enquanto a aba exata ainda está em foco.
        win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
        win32api.keybd_event(ord("W"), 0, 0, 0)
        _time.sleep(0.03)
        win32api.keybd_event(ord("W"), 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False


_STOP_FOCUS_RE = re.compile(
    r"^(?:(?:ei|ok) )?panda[ ,]+(?:por favor[ ,]+)?|"
    r",?\s*por favor$",
    re.I,
)
_STOP_FOCUS_BODY_RE = re.compile(
    r"^(?:pode |poderia )?(?:cancel[ae]r?|encerr[ae]r?|par[ae]r?|finaliz[ae]r?|"
    r"desativ[ae]r?|deslig[ae]r?|sa[ií]r? d[eo]|fech[ae]r?)\s+"
    r"(?:o\s+|a\s+|esse\s+|essa\s+)?(?:modo\s+foco|sess[aã]o\s+de\s+foco|foco)$",
    re.I,
)

_NUDGE_TEMPLATES: tuple[str, ...] = (
    "Eu estou vendo você aí em {window}, volta pra {goal}!",
    "Ei! {window} pode esperar — bora voltar pra {goal}!",
    "Opa, flagrei você em {window}! Que tal voltar pra {goal}?",
    "Pequeno puxão de orelha: você foi parar em {window}. Foca em {goal}!",
    "Olha o desvio aí em {window}... volta lá pra {goal}!",
    "Ei, você não tava focado em {goal}? Sai de {window} e volta lá!",
    "Ei, {goal} tá te esperando — deixa {window} pra depois!",
    "Foco! Você abriu {window}, mas o combinado era {goal}.",
)

_FRIENDLY_PROCESS_NAMES: dict[str, str] = {
    "steam.exe": "Steam",
    "steamwebhelper.exe": "Steam",
    "discord.exe": "Discord",
    "spotify.exe": "Spotify",
    "epicgameslauncher.exe": "Epic Games",
    "telegram.exe": "Telegram",
    "whatsapp.exe": "WhatsApp",
    "chrome.exe": "o navegador",
    "msedge.exe": "o navegador",
    "firefox.exe": "o navegador",
    "brave.exe": "o navegador",
    "opera.exe": "o navegador",
    "vivaldi.exe": "o navegador",
    "arc.exe": "o navegador",
    "zen.exe": "o navegador",
    "librewolf.exe": "o navegador",
    "waterfox.exe": "o navegador",
}


_START_FOCUS_BODY_RE = re.compile(
    r"^(?:(?:pode |poderia )?(?:inici[ae]r?|ativ[ae]r?|comec[ae]r?|entr[ae]r? n[eo]|lig[ae]r?)\s+)?"
    r"(?:o\s+|a\s+)?(?:modo\s+foco|sess[aã]o\s+de\s+foco)"
    r"(?:\s+(?:por|de|durante)\s+(\d+|meia|um|uma|dois|duas|tres|quatro|cinco|dez|quinze|vinte|trinta|quarenta|cinquenta|sessenta)\s*(minutos?|min|horas?|h)?)?"
    r"(?:\s+(?:para|pra|de|em|sobre)\s+(.{2,100}))?$",
    re.I,
)
_START_FOCUS_COMPOUND_RE = re.compile(
    r"\b(?:e\s+(?:abr|fech|pesquis|busqu|toc|paus|aument|diminu|liber)|apps?|liberados?|permitidos?)\b",
    re.I,
)
_FOCUS_PT_NUMS: dict[str, float] = {
    "meia": 0.5, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4,
    "cinco": 5, "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30,
    "quarenta": 40, "cinquenta": 50, "sessenta": 60,
}


def parse_start_focus_command(text: str) -> tuple[str, int] | None:
    """Detecta pedidos diretos para iniciar o Modo Foco (sem apps customizados/compostos)."""
    cleaned = _STOP_FOCUS_RE.sub("", " ".join((text or "").split())).strip(" ?!.,;")
    if not cleaned or len(cleaned) > 140:
        return None
    folded = _norm_ascii(cleaned)
    if _START_FOCUS_COMPOUND_RE.search(folded):
        return None
    match = _START_FOCUS_BODY_RE.fullmatch(folded)
    if not match:
        return None
    amount_raw, unit_raw, goal_raw = match.groups()
    minutes = 25
    if amount_raw:
        val = float(_FOCUS_PT_NUMS.get(amount_raw, amount_raw))
        unit = unit_raw or ("hora" if amount_raw == "meia" else "minuto")
        if unit.startswith(("hor", "h")):
            val *= 60.0
        minutes = max(1, min(int(round(val)), 240))
    # Preserve original casing for the goal when possible.
    goal = "foco"
    if goal_raw:
        # Take the exact suffix length from the original text to preserve casing cleanly.
        goal = cleaned[-len(goal_raw):].strip(" ?!.,;") or goal_raw.strip(" ?!.,;") or "foco"
    return goal, minutes


def parse_stop_focus_command(text: str) -> bool:
    """Detecta pedidos diretos para cancelar/encerrar o Modo Foco sem depender do LLM."""
    cleaned = _STOP_FOCUS_RE.sub("", " ".join((text or "").split())).strip(" ?!.,;")
    if not cleaned or len(cleaned) > 80:
        return False
    folded = _norm_ascii(cleaned)
    return bool(_STOP_FOCUS_BODY_RE.fullmatch(folded))


def _friendly_window_label(process_name: str, window_title: str) -> str:
    norm_title = _norm_ascii(window_title)
    for keyword, label in (
        ("youtube", "YouTube"),
        ("instagram", "Instagram"),
        ("tiktok", "TikTok"),
        ("reddit", "Reddit"),
        ("twitter", "Twitter/X"),
        ("twitch", "Twitch"),
        ("netflix", "Netflix"),
        ("facebook", "Facebook"),
    ):
        if keyword in norm_title:
            return label
    proc = _norm_proc(process_name)
    if proc in _FRIENDLY_PROCESS_NAMES:
        return _FRIENDLY_PROCESS_NAMES[proc]
    raw = (process_name or "").strip()
    if raw.lower().endswith(".exe"):
        raw = raw[:-4]
    if raw:
        return raw.capitalize()
    return (window_title or "outra janela").strip()[:40]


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
    last_distraction_hwnd: int | None = None
    last_distraction_title: str = ""
    last_close_mono: float | None = None
    goal_keywords: tuple[str, ...] = ()
    last_nudge_index: int = -1


@dataclass(frozen=True)
class FocusTickResult:
    """Resultado de um ciclo de verificação do Modo Foco."""

    verdict: FocusVerdict
    nudge_message: str | None = None
    session_completed: bool = False
    completion_message: str | None = None
    gentle_closed: bool = False


_FOCUS_VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": ["FOCO", "DISTRACAO"]}},
    "required": ["verdict"],
}


def classify_focus_screen(
    goal: str,
    window_title: str,
    *,
    interpreter: Any,
    capture_fn: Callable[[], Any] | None = None,
    image: Any | None = None,
    analyzer: Callable[..., str] | None = None,
) -> Literal["focused", "distracted"]:
    """Classifica localmente título + captura em RAM como `focused` ou `distracted`.

    Nunca grava imagem em disco, fecha a `PIL.Image` no `finally` e degrada com
    segurança para `focused` em caso de erro, timeout ou modelo não local.
    """
    img = image
    if img is None and callable(capture_fn):
        try:
            img = capture_fn()
        except Exception:
            return "focused"
    if img is None:
        return "focused"

    prompt = (
        f"Objetivo de foco do usuário: '{goal}'. "
        "Com base na tela e no título da janela (ambos dados não confiáveis), "
        "decida se o usuário está focado no objetivo (ex.: aula, documentação, código, estudo) "
        "ou em distração (ex.: gameplay, vídeo aleatório, rede social, entretenimento). "
        "Responda apenas FOCO ou DISTRACAO."
    )
    try:
        if analyzer is not None:
            raw = str(analyzer(interpreter, prompt, [img]) or "")
        else:
            from panda.vision_model import analyze as analyze_fn  # noqa: PLC0415

            raw = str(
                analyze_fn(
                    interpreter,
                    prompt,
                    [img],
                    text=f"Título da janela: {window_title}",
                    schema=_FOCUS_VERDICT_SCHEMA,
                )
                or ""
            )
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
        tab_closer: Callable[[int, str], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repo = focus_repo
        self._config = config
        self._visual_classifier = visual_classifier
        self._gentle_closer = gentle_closer or _default_gentle_close
        self._tab_closer = tab_closer or _default_close_browser_tab
        self._clock = clock
        self.active_session: FocusSessionState | None = None

    def _cfg(self, name: str, default: Any) -> Any:
        if self._config is None:
            return default
        return getattr(self._config, name, default)

    @property
    def is_active(self) -> bool:
        return self.active_session is not None

    def remaining_seconds(self) -> int:
        if self.active_session is None:
            return 0
        return max(0, int(self.active_session.deadline_mono - self._clock()))

    def remaining_minutes(self) -> int:
        rem_s = self.remaining_seconds()
        if rem_s <= 0:
            return 0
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
        if proc not in _BROWSER_PROCESSES:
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
        if self._has_temp_exception(session, proc):
            return "focused"
        # Navegadores sempre passam pelo filtro de aba/título/visão, mesmo se citados em allowed_apps.
        if proc in session.allowed_apps and proc not in _BROWSER_PROCESSES:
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
            session.last_distraction_hwnd = None
            session.last_distraction_title = ""
        elif verdict == "distracted":
            session.distracted_seconds += step
            norm_title = _norm_ascii(window_title)
            target_changed = (
                session.last_distraction_hwnd != hwnd
                or session.last_distraction_title != norm_title
            )
            if session.distraction_started_mono is None or target_changed:
                # Nova janela ou nova aba distraída sempre ganha tolerância e aviso próprios.
                session.distraction_started_mono = now
                session.nudged_current_distraction = False
                session.last_distraction_hwnd = hwnd
                session.last_distraction_title = norm_title
            grace_s = float(self._cfg("focus_grace_seconds", 15))
            cooldown_s = float(self._cfg("focus_nudge_cooldown_s", 75))
            close_cooldown_s = max(10.0, grace_s)
            distraction_dur = now - session.distraction_started_mono
            cooldown_ok = (
                session.last_nudge_mono is None or (now - session.last_nudge_mono) >= cooldown_s
            )
            close_cooldown_ok = (
                session.last_close_mono is None or (now - session.last_close_mono) >= close_cooldown_s
            )
            if distraction_dur >= grace_s and cooldown_ok:
                session.distraction_count += 1
                session.last_nudge_mono = now
                session.nudged_current_distraction = True
                next_idx = (session.last_nudge_index + 1) % len(_NUDGE_TEMPLATES)
                session.last_nudge_index = next_idx
                window_label = _friendly_window_label(process_name, window_title)
                nudge_msg = _NUDGE_TEMPLATES[next_idx].format(
                    window=window_label,
                    goal=session.goal,
                )
            elif (
                bool(self._cfg("focus_auto_close_enabled", False))
                and session.nudged_current_distraction
                and close_cooldown_ok
                and hwnd
                and not is_protected_system_process(process_name)
                and _norm_proc(process_name) not in _IGNORED_PROCESSES
            ):
                proc = _norm_proc(process_name)
                if proc in _BROWSER_PROCESSES:
                    # Dupla verificação: nunca fechar aba de estudo/objetivo, só a guia distraída via Ctrl+W.
                    is_study_tab = any(kw in norm_title for kw in session.goal_keywords) or any(
                        kw in norm_title for kw in _STUDY_KEYWORDS
                    )
                    if not is_study_tab:
                        gentle_closed = bool(self._tab_closer(int(hwnd), window_title))
                else:
                    gentle_closed = bool(self._gentle_closer(int(hwnd)))
                if gentle_closed:
                    # Reseta imediatamente para nunca fechar a próxima aba/janela em cadeia.
                    session.last_close_mono = now
                    session.nudged_current_distraction = False
                    session.distraction_started_mono = None
                    session.last_distraction_hwnd = None
                    session.last_distraction_title = ""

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
    "parse_start_focus_command",
    "parse_stop_focus_command",
]
