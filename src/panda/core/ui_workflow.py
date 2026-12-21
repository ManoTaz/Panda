"""Fluxo de produção para ações semânticas em uma janela autorizada."""
import time
import json
import os
import re
import uuid

from panda.audio.wake_word import normalize_phrase
from panda.core.dynamic_planner import DynamicTaskPlanner
from panda.core.task_runner import StepResult, TaskPlan, TaskStep, VerificationStatus as V
from panda.registry.autonomy import AutonomyLevel, PermissionScope, detect_prompt_injection
from panda.services.demonstration import Demonstration, window_pid
from panda.services.procedures import ProcedureStep, ProceduresStore, build_procedure_plan, _slugify
from panda.services.ui_actions import UniversalUIActionService
from panda.services.ui_automation import _com_session, _get_foreground_window_info

ACTIONS = {"click_element": "invoke", "toggle_checkbox": "toggle",
           "select_tab": "select", "set_text_field": "set_value"}
LABEL = {"click_element": "Clicar", "toggle_checkbox": "Alternar",
         "select_tab": "Selecionar", "set_text_field": "Preencher"}
SENSITIVE = re.compile(r"senha|password|token|segredo|cartão|captcha|\bpin\b|credencial", re.I)
BUTTON = re.compile(
    r"(?:(?:pode|poderia) )?(?:clique|clica|clicar|aperte|aperta|apertar|pressione|pressiona|pressionar) "
    r"(?:(?:no|o|em|em o) )?botao (?P<label>.+?)(?P<calc> (?:na|da) calculadora(?: do windows)?)?"
)
DIGITS = dict(zip("zero um dois tres quatro cinco seis sete oito nove".split(), "0123456789"))


def button_request(text):
    phrase = normalize_phrase(text)
    phrase = re.sub(r"^(?:por favor )?(?:panda )?", "", phrase)
    phrase = phrase.removesuffix(" por favor")
    # Uma tecla sem referência à Calculadora continua sendo um atalho.
    phrase = re.sub(
        r"^(?:pressione|aperte|aperta|clique|clica) (?:no |a tecla )?(\w+) na calculadora$",
        r"clique no botao \1 na calculadora", phrase,
    )
    return BUTTON.fullmatch(phrase)


COMMAND = re.compile(
    r"^(?:automatiz[ae] |na janela ativa[, ]|clique (?:no|na|em) |clica (?:no|na|em) |"
    r"preench[ae] (?:o |a )?(?:formulário|formulario|campo)|"
    r"(?:selecione|seleciona) a aba |(?:marque|marca|desmarque|desmarca) a caixa )", re.I)


def failed(msg):
    return StepResult(V.FAILED, failed=True, message=msg)


def ask(msg):
    return StepResult(V.WAITING, message=msg, pause=True, pause_reason=msg)


def target():
    hwnd, _, app = _get_foreground_window_info()
    pid = window_pid(hwnd) if hwnd else 0
    if not app or not pid or pid == os.getpid():
        raise ValueError("Deixe o aplicativo de destino em foco e repita o pedido por voz.")
    return hwnd, pid, app


def safe(node):
    return (node.enabled and not node.is_password and not node.is_offscreen
            and (node.name or node.automation_id)
            and not SENSITIVE.search(node.name + " " + node.automation_id))


def matches(node, args):
    return (safe(node) and ACTIONS[args["action"]] in node.supported_actions
            and all(not args.get(k) or args[k].casefold() == getattr(node, k).casefold()
                    for k in ("role", "name", "automation_id")))


class UIWorkflow:
    def __init__(self, owner):
        self.owner = owner
        self.runner = owner.task_runner
        self.service = UniversalUIActionService()
        self.demo = None
        self.selected_window = None
        self.runner.register_handler("semantic_ui_step", self.execute)
        self.runner.register_handler("procedure_control", self.control)

    @property
    def store(self):
        return ProceduresStore(self.owner.config.data_dir)

    def stop(self):
        self.selected_window = None
        demo, self.demo = self.demo, None
        if demo:
            demo.stop()

    def observe(self, identity):
        if target() != identity:
            raise ValueError("Volte à janela autorizada e diga continuar.")
        result = self.service.perception.observe(force_refresh=True, allow_ocr=False,
                                                 allowed_processes={identity[2]})
        snap = result.session_snapshot
        if not snap or snap.hwnd != identity[0] or snap.has_modal_dialog or target() != identity:
            raise ValueError("Confira a janela e feche diálogos inesperados antes de continuar.")
        return snap

    def plan(self, goal, identity, remaining=""):
        model = self.owner.interpreter
        if not hasattr(model, "plan_ui") or not model.is_local():
            raise ValueError("Use o Ollama local para planejar ações na janela.")
        with _com_session():
            snap = self.observe(identity)
            controls = [{"role": e.node.role, "name": e.node.name[:160],
                         "automation_id": e.node.automation_id[:120],
                         "actions": [a for a, cap in ACTIONS.items() if cap in e.node.supported_actions]}
                        for e in snap.elements if safe(e.node) and
                        set(ACTIONS.values()).intersection(e.node.supported_actions)]
            self.service.perception.invalidate()
        if not controls or detect_prompt_injection(json.dumps(controls, ensure_ascii=False)):
            raise ValueError("Não encontrei controles seguros nessa janela.")
        constraints = ("Em arguments use role, name e automation_id do controle. Para set_text_field "
                       "inclua value literal pedido pelo usuário. Para toggle_checkbox use desired_state "
                       "booleano. Não invente valores ou ações. " + remaining,)
        plan = DynamicTaskPlanner(model.plan_ui).build_plan(
            goal, observation={"controls": controls}, constraints=constraints,
            allowed_actions=tuple(ACTIONS), authorized_apps=(identity[2],))
        if not plan.steps or plan.shared_data.get("rejected_actions") or plan.shared_data.get("injection_signals"):
            raise ValueError("O plano não contém apenas ações permitidas.")
        for step in plan.steps:
            action = step.params["action_name"].casefold()
            args = dict(step.params["arguments"])
            value = args.pop("value", None)
            if value is not None and (not isinstance(value, str) or value not in goal):
                raise ValueError("Diga explicitamente o texto a inserir.")
            if set(args) - {"role", "name", "automation_id", "desired_state"}:
                raise ValueError("O plano contém parâmetros não reconhecidos.")
            spec = ProcedureStep(action=action, value_template=value, **args)
            step.kind = "semantic_ui_step"
            step.params = dict(action=action, role=spec.role, name=spec.name,
                               automation_id=spec.automation_id, value=value, desired_state=spec.desired_state)
            step.description = f"{LABEL[action]} em {spec.name or spec.automation_id}"
        plan.shared_data["dynamic"] = True
        return plan

    def start(self, plan, identity=None):
        if self.owner._cancelled():
            return "Pedido cancelado."
        plan.shared_data["identity"] = identity
        plan.shared_data["ui_workflow"] = True
        if identity:
            plan.shared_data["target_app"] = identity[2]
        if not plan.steps or len(plan.steps) > plan.limits.max_steps:
            return "Quantidade de etapas inválida."
        return self.runner.start(plan)

    def review(self, op, prompt, data, identity=None):
        step = TaskStep("review", "procedure_control", prompt, {"op": op, "data": data})
        return self.start(TaskPlan(uuid.uuid4().hex, "Procedimentos", [step]), identity)

    def control(self, plan, step):
        if "step:review" not in plan.granted_permissions:
            return ask(step.description)
        if self.owner._cancelled() or self.runner.active_task is not plan:
            return failed("Pedido cancelado.")
        op, data = step.params["op"], step.params["data"]
        if op == "record":
            if target() != plan.shared_data["identity"]:
                plan.granted_permissions.clear()
                return ask("Volte à janela escolhida. Posso iniciar a demonstração?")
            hwnd, _, app = plan.shared_data["identity"]
            demo = Demonstration(hwnd, app, data)
            self.demo = demo
            try:
                demo.start()
            except Exception:
                self.stop()
                return failed("Não consegui iniciar a demonstração.")
            if self.owner._cancelled() or self.runner.active_task is not plan:
                demo.stop()
                return failed("Demonstração cancelada.")
            return StepResult(message="Gravando por até cinco minutos. Diga terminar demonstração.")
        if op == "delete":
            if not self.store.delete(data.application, data.name):
                return failed("Procedimento não encontrado.")
            return StepResult(message="Procedimento excluído.")
        self.store.save(data, user_confirmed=True)
        return StepResult(message="Procedimento salvo no cofre.")

    def route(self, text):
        text = text.strip().rstrip(".!?")
        selection, self.selected_window = self.selected_window, None
        if selection and target() != selection:
            return "A janela selecionada perdeu o foco. Repita o pedido."
        if self.demo:
            if re.fullmatch(r"(?:cancelar?|descarte|descartar)(?: demonstração)?", text, re.I):
                self.stop()
                return "Demonstração descartada."
            if not re.fullmatch(r"(?:terminar?|encerrar?|finalizar?|parar?) (?:a )?demonstra[cç][aã]o", text, re.I):
                return "Diga terminar demonstração ou cancelar."
            recorder = self.demo.recorder
            self.stop()
            if not recorder.steps:
                return "Não recebi eventos compatíveis. Nada foi salvo."
            proc = recorder.build_procedure()
            overwrite = self.store.load(proc.application, proc.name)
            return self.review("save", recorder.summarize() + (
                "\nSubstituir o procedimento existente?" if overwrite else "\nSalvar no cofre?"), proc)
        demo = re.fullmatch(r"(?:iniciar?|começar?|gravar?) (?:a )?demonstra[cç][aã]o (?:chamada )?(.{1,120})", text, re.I)
        if demo:
            identity = target()
            return self.review("record", f"Registrar controles de {identity[2]} em {demo[1]}?", demo[1], identity)
        if text.casefold() in {"listar procedimentos", "liste os procedimentos", "meus procedimentos"}:
            return "\n".join(f"{p.name} ({p.application})" for p in self.store.list_procedures()) or "Nenhum procedimento."
        match = re.fullmatch(r"(executar?|execute|rodar?|excluir?|apagar?|revisar?|editar?) (?:o )?procedimento (.+)", text, re.I)
        if match:
            name, _, variables = match[2].partition(" com ")
            found = [p for p in self.store.list_procedures() if _slugify(p.name) == _slugify(name)]
            if len(found) > 1:
                app = target()[2]
                found = [p for p in found if p.application == app]
            if len(found) != 1:
                return "Não encontrei um procedimento único com esse nome."
            proc = found[0]
            if match[1].lower().startswith(("excl", "apag")):
                return self.review("delete", f"Excluir {proc.name} de {proc.application}?", proc)
            if match[1].lower().startswith(("revis", "edit")):
                if variables.startswith("remover etapa "):
                    idx = int(variables.split()[-1])
                    if not 1 <= idx <= len(proc.steps) or len(proc.steps) == 1:
                        return "Etapa inválida."
                    proc.steps.pop(idx - 1)
                    return self.review("save", f"Remover etapa {idx} de {proc.name}?", proc)
                return "\n".join(f"{i}. {s.action} {s.name or s.automation_id}" for i, s in enumerate(proc.steps, 1))
            identity = target()
            if proc.application.casefold().removesuffix(".exe") != identity[2].casefold().removesuffix(".exe"):
                return f"Coloque {proc.application} em foco e repita o pedido."
            params = dict(item.strip().split("=", 1) for item in variables.split(",") if "=" in item)
            if set(proc.parameters) - params.keys():
                return "Informe os parâmetros com nome=valor."
            if not proc.steps or len(proc.steps) > 12:
                return "Procedimento vazio ou longo demais."
            plan = build_procedure_plan(proc, params=params)
            plan.steps = plan.steps[1:]  # Janela já escolhida. Nunca abrir outro app implicitamente.
            return self.start(plan, identity)
        if re.fullmatch(r"(?:terminar|cancelar) demonstração", text, re.I):
            return "Nenhuma demonstração ativa."
        button = button_request(text)
        if button or COMMAND.match(text):
            if self.owner.config.autonomy_level == 0:
                return "Modo Observadora não permite modificar janelas."
            if SENSITIVE.search(text):
                return "Não automatizo campos de credenciais ou dados protegidos."
            identity = target()
            if button and not re.search(r"\b(?:e depois|depois|em seguida|e (?:clique|aperte|pressione|clica))\b", button["label"]):
                label = button["label"]
                step = TaskStep("button", "semantic_ui_step", "Clicar em " + label,
                                {"action": "click_element", "role": "button", "name": label})
                plan = TaskPlan(uuid.uuid4().hex, text, [step], authorized_apps=(identity[2],),
                                shared_data={"direct_button": True, "calculator": bool(button["calc"])})
                return self.start(plan, identity)
            return self.start(self.plan(text, identity), identity)
        return None

    def execute(self, plan, step):
        try:
            with _com_session():
                try:
                    return self._act(plan, step)
                finally:
                    self.service.perception.invalidate()
        except ValueError as exc:
            return ask(str(exc))

    def _act(self, plan, step):
        identity = plan.shared_data["identity"]
        args = step.params
        action = args["action"]
        level = AutonomyLevel(self.owner.config.autonomy_level)
        if not level:
            return failed("Modo Observadora não permite alterar a janela.")
        if action == "set_text_field" and args.get("role") != "textbox":
            return failed("A escrita exige um campo de texto.")
        if not (args.get("name") or args.get("automation_id")):
            return failed("Controle sem identificador seguro.")
        if action == "set_text_field" and (not args.get("value") or re.search(r"{[^}]+}", args["value"])):
            return failed("Informe o texto ou parâmetro que falta.")
        snap = self.observe(identity)
        if plan.shared_data.get("direct_button"):
            label = args["name"]
            digit = DIGITS.get(label, label)
            calc = any(e.node.automation_id == "CalculatorResults" for e in snap.elements)
            if plan.shared_data["calculator"] and not calc:
                return failed("Não identifiquei a Calculadora. Coloque-a em foco e repita o pedido.")
            candidates = [
                e for e in snap.elements if safe(e.node) and e.node.role == "button"
                and "invoke" in e.node.supported_actions
                and (normalize_phrase(e.node.name) in {label, digit}
                     or (calc and digit in DIGITS.values() and e.node.automation_id == f"num{digit}Button"))
            ]
        else:
            candidates = [e for e in snap.elements if matches(e.node, args)]
        key = "step:" + step.step_id
        approved = key in plan.granted_permissions
        plan.granted_permissions.discard(key)
        if len(candidates) != 1:
            step.output = None
            if not candidates and plan.shared_data.get("dynamic") and not plan.shared_data.get("replanned"):
                plan.shared_data["replanned"] = True
                done = [s.params for s in plan.steps[:plan.current_index]]
                new = self.plan(plan.goal, identity, "Não repita etapas cumpridas: " + json.dumps(done, ensure_ascii=False))
                if any(s.params in done for s in new.steps):
                    return failed("Replanejamento repetiu uma etapa concluída.")
                if self.owner._cancelled() or self.runner.active_task is not plan:
                    return failed("Replanejamento interrompido.")
                if len(new.steps) + plan.current_index > plan.limits.max_steps:
                    return failed("O plano atualizado excede o limite de etapas.")
                plan.metrics.inference_count += 1
                plan.metrics.planning_ms += new.metrics.planning_ms
                plan.revise_future_steps(new.steps)
                return ask("Refiz o plano. Posso revisar as próximas ações com você?")
            return ask("Controle ausente ou ambíguo. Deixe apenas o alvo visível e diga continuar ou cancelar.")
        entry = candidates[0]
        node = entry.node
        label = node.name or node.automation_id
        fingerprint = (node.role, node.automation_id, node.name, dict(node.states))
        # Só uma aba nomeada explicitamente é uma navegação de baixo risco.
        named_tab = (action == "select_tab" and node.role == "tabitem" and node.name
                     and node.name.casefold() in plan.goal.casefold())
        if not (named_tab and level >= AutonomyLevel.SUPERVISED) and (not approved or step.output != fingerprint):
            suffix = f" com {args['value']}" if action == "set_text_field" else ""
            if action == "toggle_checkbox" and args.get("desired_state") is not None:
                suffix = " (marcar)" if args["desired_state"] else " (desmarcar)"
            destination = ("na Calculadora" if any(e.node.automation_id == "CalculatorResults"
                                                   for e in snap.elements) else f"no {identity[2]}")
            msg = f"{LABEL[action]} em {label}{suffix} {destination}?"
            return StepResult(V.WAITING, output=fingerprint, message=msg, pause=True, pause_reason=msg)
        scope = PermissionScope(goal=plan.goal, authorized_apps=frozenset([identity[2]]),
                                granted_permissions={action}, autonomy_level=level)
        kwargs = {"scope": scope, "window_id": snap.window_id}
        if action == "set_text_field":
            kwargs["value"] = args["value"]
        if action == "toggle_checkbox":
            kwargs["desired_state"] = args.get("desired_state")
        if self.owner._cancelled() or self.runner.active_task is not plan or target() != identity:
            return failed("Operação interrompida antes de alterar a janela.")
        result = getattr(self.service, action)(entry.element_id, **kwargs)
        if not result.verified:
            return StepResult(result.status, message=result.message, failed=True)
        try:
            for delay in (0, .08, .18, .32):
                if delay:
                    time.sleep(delay)
                if self.owner._cancelled() or self.runner.active_task is not plan:
                    return failed("Verificação interrompida.")
                after = self.observe(identity)
                updated = [e.node for e in after.elements if matches(e.node, args)]
                current = updated[0] if len(updated) == 1 else None
                if action == "click_element" and any(e.node.automation_id == "CalculatorResults" for e in snap.elements):
                    def display(view):
                        return next((e.node.name for e in view.elements if e.node.automation_id == "CalculatorResults"), None)
                    verified = display(after) is not None and display(after) != display(snap)
                elif action == "click_element":
                    def layout(view):
                        return [(e.node.role, e.node.name, e.node.enabled, e.node.states)
                                for e in view.elements if not e.node.is_password]
                    verified = layout(snap) != layout(after)
                elif action == "set_text_field":
                    verified = current and current.value == args["value"]
                elif action == "select_tab":
                    verified = current and current.states.get("selected") is True
                else:
                    desired = args.get("desired_state")
                    if desired is None and isinstance(node.states.get("checked"), bool):
                        desired = not node.states["checked"]
                    verified = current and desired is not None and current.states.get("checked") == desired
                if verified:
                    break
        except Exception:
            verified = False
        if not verified:
            return StepResult(V.INCONCLUSIVE, failed=True,
                              message="Ação enviada, mas não confirmei a mudança. Não vou repetir.")
        return StepResult(message=result.message)

