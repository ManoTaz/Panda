"""Assinatura UIA temporária. Somente eventos semânticos do processo autorizado."""
import ctypes
import re
import threading

from panda.services.procedures import DemonstrationRecorder
from panda.services.ui_automation import _com_session, _create_default_automation, _control_type_label


def window_pid(hwnd):
    pid = ctypes.c_ulong()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


class Demonstration:
    def __init__(self, hwnd, app, name):
        self.hwnd = hwnd
        self.pid = window_pid(hwnd)
        self.recorder = DemonstrationRecorder(app, name)
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.failed = False

    def start(self):
        self.recorder.start(user_authorized=True)
        threading.Thread(target=self._listen, daemon=True).start()
        if not self.ready.wait(4) or self.failed:
            self.stop()
            raise RuntimeError("Não consegui assinar eventos da janela.")

    def stop(self):
        self.stop_event.set()
        with self.lock:
            self.recorder.stop()

    def _record(self, sender, action, state=None):
        if self.stop_event.is_set() or ctypes.windll.user32.GetForegroundWindow() != self.hwnd:
            return
        if sender.CurrentProcessId != self.pid or sender.CurrentIsPassword:
            return
        # Nunca ler Value, TextPattern, teclas ou área de transferência.
        role = _control_type_label(sender.CurrentControlType)
        if role.casefold() not in {"button", "tabitem", "checkbox", "radiobutton", "menuitem"}:
            return
        name, aid = sender.CurrentName or "", sender.CurrentAutomationId or ""
        if re.search(r"senha|password|token|credencial|captcha|cartão|segredo", name + " " + aid, re.I):
            return
        if not (name or aid) or len(name) > 160 or len(aid) > 120:
            return
        with self.lock:
            if not self.recorder.active or len(self.recorder.steps) >= 11:
                return
            self.recorder.record_step(source_app=self.recorder.target_app, action=action,
                                      role=role.casefold(), name=name, automation_id=aid, desired_state=state)

    def _listen(self):
        try:
            with _com_session() as com:
                ui, mod = _create_default_automation()
                root = ui.ElementFromHandle(self.hwnd)
                owner = self

                class Handler(com.COMObject):
                    _com_interfaces_ = [mod.IUIAutomationEventHandler]

                    def HandleAutomationEvent(self, sender, eventId):
                        try:
                            owner._record(sender, "click_element" if eventId == mod.UIA_Invoke_InvokedEventId
                                          else "select_tab")
                        except Exception:
                            return 0  # Controle já destruído pela aplicação.
                        return 0

                class Toggle(com.COMObject):
                    _com_interfaces_ = [mod.IUIAutomationPropertyChangedEventHandler]

                    def HandlePropertyChangedEvent(self, sender, propertyId, newValue):
                        try:
                            value = getattr(newValue, "value", newValue)
                            if value in (0, 1):
                                owner._record(sender, "toggle_checkbox", bool(value))
                        except Exception:
                            return 0
                        return 0

                handler, toggle = Handler(), Toggle()
                try:
                    for event in (mod.UIA_Invoke_InvokedEventId, mod.UIA_SelectionItem_ElementSelectedEventId):
                        ui.AddAutomationEventHandler(event, root, mod.TreeScope_Subtree, None, handler)
                    ids = (ctypes.c_int * 1)(mod.UIA_ToggleToggleStatePropertyId)
                    ui.AddPropertyChangedEventHandlerNativeArray(root, mod.TreeScope_Subtree, None, toggle, ids, 1)
                    self.ready.set()
                    import time
                    from comtypes.client import PumpEvents
                    until = time.monotonic() + 300
                    while not self.stop_event.is_set() and time.monotonic() < until:
                        PumpEvents(0.1)
                finally:
                    self.stop()
                    ui.RemoveAllEventHandlers()
        except Exception:
            self.failed = True
            self.ready.set()

