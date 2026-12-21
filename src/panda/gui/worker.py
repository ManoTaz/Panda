"""Worker em QThread para executar o pipeline do Panda sem bloquear a UI."""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, QThread, Signal, Slot

from panda.core.orchestrator import AssistantState, PandaOrchestrator

logger = logging.getLogger("panda.gui.worker")


class PipelineWorker(QObject):
    """Executa operações do `PandaOrchestrator` fora da thread principal da GUI."""

    state_changed = Signal(str)
    result_ready = Signal(object)
    error_occurred = Signal(str)
    busy_changed = Signal(bool)
    writing_preview = Signal(str)

    _execute_text_sig = Signal(str, str, bool)
    _execute_voice_sig = Signal(bool, bool, object)
    _execute_confirm_sig = Signal(str, bool, bool)

    def __init__(self, orchestrator: PandaOrchestrator, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._orchestrator = orchestrator
        self._busy_lock = threading.Lock()
        self._busy = False

        self._thread = QThread()
        self.moveToThread(self._thread)

        self._execute_text_sig.connect(self._on_run_text)
        self._execute_voice_sig.connect(self._on_run_voice)
        self._execute_confirm_sig.connect(self._on_run_confirm)

        self._orchestrator.set_state_listener(self._forward_state)
        self._orchestrator.on_writing_preview = self.writing_preview.emit

    def start(self) -> None:
        """Inicia a thread dedicada do worker se ainda não estiver ativa."""
        if not self._thread.isRunning():
            self._thread.start()

    def is_running(self) -> bool:
        return self._thread.isRunning()

    def is_busy(self) -> bool:
        with self._busy_lock:
            return self._busy

    def _forward_state(self, state: AssistantState) -> None:
        self.state_changed.emit(state.value)

    def _try_acquire_busy(self) -> bool:
        with self._busy_lock:
            if self._busy:
                return False
            self._busy = True
            self._generation = self._orchestrator._generation
        self.busy_changed.emit(True)
        return True

    def _release_busy(self) -> None:
        with self._busy_lock:
            self._busy = False
        self.busy_changed.emit(False)

    def submit_text(self, text: str, source: str = "text", speak: bool = True) -> bool:
        """Enfileira execução de comando textual na thread do worker."""
        self.start()
        if not self._try_acquire_busy():
            return False
        self._execute_text_sig.emit(text, source, speak)
        return True

    def submit_voice(self, speak: bool = True, *, conversation: bool = False,
                     followup: threading.Event | None = None) -> bool:
        """Enfileira captura de voz e processamento na thread do worker."""
        self.start()
        if not self._try_acquire_busy():
            return False
        self._execute_voice_sig.emit(speak, conversation, followup)
        return True

    def submit_confirm(self, token: str, approved: bool, speak: bool = True) -> bool:
        """Enfileira aprovação ou rejeição de confirmação pendente na thread do worker."""
        self.start()
        if not self._try_acquire_busy():
            return False
        self._execute_confirm_sig.emit(token, approved, speak)
        return True

    @Slot(str, str, bool)
    def _on_run_text(self, text: str, source: str, speak: bool) -> None:
        try:
            if self._generation != self._orchestrator._generation:
                return
            result = self._orchestrator.process_text(text, source=source, speak=speak)
            if self._generation == self._orchestrator._generation:
                self.result_ready.emit(result)
        except Exception as exc:
            logger.exception("Erro ao processar comando de texto no worker")
            self.error_occurred.emit(str(exc))
            self.state_changed.emit(AssistantState.IDLE.value)
        finally:
            self._release_busy()

    @Slot(bool, bool, object)
    def _on_run_voice(self, speak: bool, conversation: bool, followup: threading.Event | None) -> None:
        try:
            if self._generation != self._orchestrator._generation:
                return
            if conversation and not self._orchestrator.conversation_active:
                return
            if followup is None:
                result = self._orchestrator.process_voice_once(speak=speak)
            else:
                result = self._orchestrator.process_voice_once(speak=speak, followup=followup)
            if self._generation == self._orchestrator._generation:
                self.result_ready.emit(result)
        except Exception as exc:
            logger.exception("Erro ao processar comando de voz no worker")
            self.error_occurred.emit(str(exc))
            self.state_changed.emit(AssistantState.IDLE.value)
        finally:
            self._release_busy()

    @Slot(str, bool, bool)
    def _on_run_confirm(self, token: str, approved: bool, speak: bool) -> None:
        try:
            if self._generation != self._orchestrator._generation:
                return
            result = self._orchestrator.confirm_pending(token, approved, speak=speak)
            if self._generation == self._orchestrator._generation:
                self.result_ready.emit(result)
        except Exception as exc:
            logger.exception("Erro ao resolver confirmação pendente no worker")
            self.error_occurred.emit(str(exc))
            self.state_changed.emit(AssistantState.IDLE.value)
        finally:
            self._release_busy()

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """Encerra o worker e aguarda a finalização segura da QThread."""
        try:
            self._orchestrator.on_writing_preview = None
            self._orchestrator.set_state_listener(None)
        except Exception:
            pass
        if self._thread.isRunning():
            self._thread.quit()
            if not self._thread.wait(timeout_ms):
                logger.warning("QThread do PipelineWorker demorou para encerrar; tentando aguardar novamente.")
                self._thread.terminate()
                self._thread.wait(1000)


__all__ = ["PipelineWorker"]
