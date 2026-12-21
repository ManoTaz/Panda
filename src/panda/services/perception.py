"""Camada híbrida de percepção em 3 níveis: UIA -> OCR espacial -> Visão multimodal.

Prioriza sempre mecanismos determinísticos e rápidos (UI Automation), recorrendo a
OCR espacial apenas quando a árvore de acessibilidade for limitada/insuficiente e à
visão multimodal somente quando os níveis anteriores não bastarem.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from panda.services.ui_automation import (
    UIWindowElementsResult,
    UIWindowSnapshot,
    inspect_window_elements,
)
from panda.services.ui_session import UISessionRegistry, UISessionSnapshot
from panda.vision_ocr import OCRLayout, extract_layout

PerceptionLevel = Literal["uia", "ocr", "vision"]


@dataclass(frozen=True)
class CaptureFrame:
    """Imagem capturada em memória acompanhada da origem global e escala DPI."""

    image: Any
    origin_x: int = 0
    origin_y: int = 0
    dpi_scale: float = 1.0


@dataclass(frozen=True)
class PerceptionMetrics:
    """Métricas leves de observação para acompanhar desempenho."""

    level_used: PerceptionLevel
    elapsed_ms: float
    element_count: int = 0
    cache_hit: bool = False
    uia_coverage: str = "none"
    ocr_readable: bool | None = None


@dataclass(frozen=True)
class PerceptionResult:
    """Resultado unificado da observação híbrida."""

    level: PerceptionLevel
    window_snapshot: UIWindowSnapshot
    session_snapshot: UISessionSnapshot | None = None
    ocr_layout: OCRLayout | None = None
    vision_summary: str | None = None
    requires_disambiguation: bool = False
    notes: str | None = None
    metrics: PerceptionMetrics = field(
        default_factory=lambda: PerceptionMetrics(level_used="uia", elapsed_ms=0.0)
    )

    def to_model_dict(self) -> dict[str, Any]:
        if self.session_snapshot is not None:
            data = self.session_snapshot.to_model_dict()
        else:
            data = {
                "window": {
                    "title": self.window_snapshot.title,
                    "application": self.window_snapshot.process_name,
                    "coverage": self.window_snapshot.coverage,
                },
                "elements": [],
            }
        data["perception_level"] = self.level
        if self.ocr_layout is not None:
            data["ocr"] = self.ocr_layout.to_compact_dict()
        if self.vision_summary:
            data["vision_summary"] = self.vision_summary
        if self.requires_disambiguation:
            data["requires_disambiguation"] = True
        return data


class HybridPerceptionService:
    """Coordena observação UIA -> OCR espacial -> visão multimodal com cache invalidável."""

    def __init__(
        self,
        *,
        uia_inspector: Callable[..., UIWindowElementsResult] = inspect_window_elements,
        session_registry: UISessionRegistry | None = None,
        ocr_extractor: Callable[..., OCRLayout] = extract_layout,
        capture_provider: Callable[[int | None], CaptureFrame | None] | None = None,
        vision_analyzer: Callable[[Any, str], str] | None = None,
        cache_ttl_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._uia_inspector = uia_inspector
        self.sessions = session_registry or UISessionRegistry(clock=clock)
        self._ocr_extractor = ocr_extractor
        self._capture_provider = capture_provider
        self._vision_analyzer = vision_analyzer
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self._clock = clock
        self._cache: dict[int, tuple[float, PerceptionResult]] = {}

    def invalidate(self, hwnd: int | None = None) -> None:
        """Limpa o cache local e invalida IDs temporários no `UISessionRegistry`."""
        if hwnd is None:
            self._cache.clear()
        else:
            self._cache.pop(hwnd, None)
        self.sessions.invalidate(hwnd=hwnd)

    def observe(
        self,
        hwnd: int | None = None,
        *,
        goal: str = "",
        allow_ocr: bool = True,
        allow_vision: bool = False,
        force_ocr: bool = False,
        force_refresh: bool = False,
        allowed_processes: set[str] | frozenset[str] | None = None,
    ) -> PerceptionResult:
        """Observa a janela alvo seguindo a prioridade UIA -> OCR -> Visão multimodal."""
        started = self._clock()
        cache_key = int(hwnd or 0)
        if not force_refresh and not force_ocr and cache_key in self._cache and self.cache_ttl_s > 0:
            cached_at, cached_result = self._cache[cache_key]
            if (started - cached_at) <= self.cache_ttl_s and self.sessions.active_snapshot is not None:
                if (not allow_ocr or cached_result.level != "uia" or cached_result.window_snapshot.coverage in {"full", "partial"}):
                    elapsed = (self._clock() - started) * 1000.0
                    return PerceptionResult(
                        level=cached_result.level,
                        window_snapshot=cached_result.window_snapshot,
                        session_snapshot=cached_result.session_snapshot,
                        ocr_layout=cached_result.ocr_layout,
                        vision_summary=cached_result.vision_summary,
                        requires_disambiguation=cached_result.requires_disambiguation,
                        notes=cached_result.notes,
                        metrics=PerceptionMetrics(
                            level_used=cached_result.level,
                            elapsed_ms=elapsed,
                            element_count=len(cached_result.session_snapshot.elements)
                            if cached_result.session_snapshot
                            else 0,
                            cache_hit=True,
                            uia_coverage=cached_result.window_snapshot.coverage,
                            ocr_readable=cached_result.ocr_layout.readable
                            if cached_result.ocr_layout
                            else None,
                        ),
                    )

        # Nível 1 — Windows UI Automation
        uia_result = self._uia_inspector(hwnd)
        snapshot = uia_result.snapshot
        session_snap = self.sessions.store(
            snapshot,
            uia_result.elements,
            uia_result.raw_elements,
            allowed_processes=allowed_processes,
        )

        uia_sufficient = (not force_ocr) and (
            snapshot.coverage == "full"
            or (snapshot.coverage == "partial" and bool(uia_result.elements))
        )
        if uia_sufficient or (not allow_ocr and not allow_vision):
            elapsed = (self._clock() - started) * 1000.0
            result = PerceptionResult(
                level="uia",
                window_snapshot=snapshot,
                session_snapshot=session_snap,
                notes=snapshot.notes,
                metrics=PerceptionMetrics(
                    level_used="uia",
                    elapsed_ms=elapsed,
                    element_count=len(session_snap.elements),
                    cache_hit=False,
                    uia_coverage=snapshot.coverage,
                ),
            )
            self._cache[snapshot.hwnd or cache_key] = (self._clock(), result)
            return result

        # Captura única em memória compartilhada por OCR e visão (se disponíveis).
        frame: CaptureFrame | None = None
        if callable(self._capture_provider):
            try:
                frame = self._capture_provider(snapshot.hwnd or hwnd)
            except Exception:
                frame = None

        # Nível 2 — OCR espacial
        ocr_layout: OCRLayout | None = None
        if allow_ocr and frame is not None and frame.image is not None:
            ocr_layout = self._ocr_extractor(
                frame.image,
                origin_x=frame.origin_x,
                origin_y=frame.origin_y,
                dpi_scale=frame.dpi_scale,
            )
            if ocr_layout.readable and not allow_vision:
                elapsed = (self._clock() - started) * 1000.0
                result = PerceptionResult(
                    level="ocr",
                    window_snapshot=snapshot,
                    session_snapshot=session_snap,
                    ocr_layout=ocr_layout,
                    notes="UIA limitada; texto e coordenadas obtidos via OCR espacial.",
                    metrics=PerceptionMetrics(
                        level_used="ocr",
                        elapsed_ms=elapsed,
                        element_count=len(ocr_layout.lines),
                        cache_hit=False,
                        uia_coverage=snapshot.coverage,
                        ocr_readable=True,
                    ),
                )
                self._cache[snapshot.hwnd or cache_key] = (self._clock(), result)
                return result
            if ocr_layout.readable and ocr_layout.lines:
                elapsed = (self._clock() - started) * 1000.0
                result = PerceptionResult(
                    level="ocr",
                    window_snapshot=snapshot,
                    session_snapshot=session_snap,
                    ocr_layout=ocr_layout,
                    notes="UIA limitada; texto e coordenadas obtidos via OCR espacial.",
                    metrics=PerceptionMetrics(
                        level_used="ocr",
                        elapsed_ms=elapsed,
                        element_count=len(ocr_layout.lines),
                        cache_hit=False,
                        uia_coverage=snapshot.coverage,
                        ocr_readable=True,
                    ),
                )
                self._cache[snapshot.hwnd or cache_key] = (self._clock(), result)
                return result

        # Nível 3 — Visão multimodal (fallback conservador: nunca vira clique automático)
        if allow_vision and frame is not None and frame.image is not None and callable(self._vision_analyzer):
            vision_summary = str(self._vision_analyzer(frame.image, goal) or "").strip()
            elapsed = (self._clock() - started) * 1000.0
            result = PerceptionResult(
                level="vision",
                window_snapshot=snapshot,
                session_snapshot=session_snap,
                ocr_layout=ocr_layout,
                vision_summary=vision_summary or None,
                requires_disambiguation=True,
                notes="Análise visual multimodal: confirme a região antes de interagir.",
                metrics=PerceptionMetrics(
                    level_used="vision",
                    elapsed_ms=elapsed,
                    element_count=len(session_snap.elements),
                    cache_hit=False,
                    uia_coverage=snapshot.coverage,
                    ocr_readable=ocr_layout.readable if ocr_layout else None,
                ),
            )
            self._cache[snapshot.hwnd or cache_key] = (self._clock(), result)
            return result

        elapsed = (self._clock() - started) * 1000.0
        level: PerceptionLevel = "ocr" if ocr_layout is not None else "uia"
        return PerceptionResult(
            level=level,
            window_snapshot=snapshot,
            session_snapshot=session_snap,
            ocr_layout=ocr_layout,
            requires_disambiguation=(snapshot.coverage in {"limited", "none"} and not (ocr_layout and ocr_layout.readable)),
            notes=snapshot.notes,
            metrics=PerceptionMetrics(
                level_used=level,
                elapsed_ms=elapsed,
                element_count=len(session_snap.elements),
                cache_hit=False,
                uia_coverage=snapshot.coverage,
                ocr_readable=ocr_layout.readable if ocr_layout else None,
            ),
        )


__all__ = [
    "CaptureFrame",
    "HybridPerceptionService",
    "PerceptionLevel",
    "PerceptionMetrics",
    "PerceptionResult",
]
