"""Local screenshots. The model cannot select a file path or receive pixels."""

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from panda.registry.registry import FunctionRegistry
from panda.registry.schema import ActionDependencies, ActionResult, SafetyLevel


class ScreenshotArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def save_screenshot(vault: Path) -> Path:
    from PIL import ImageGrab

    root = vault.resolve(strict=True)
    folder = root / "Capturas"
    folder.mkdir(exist_ok=True)
    if folder.resolve(strict=True) != folder:
        raise ValueError("A pasta Capturas não pode ser um link ou junção.")
    filename = f"Panda-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.png"
    target = folder / filename
    with ImageGrab.grab(all_screens=True) as image:
        with target.open("xb") as out:
            try:
                image.save(out, format="PNG")
            except Exception:
                out.close()
                target.unlink(missing_ok=True)
                raise
    return target


def register_screenshot(registry: FunctionRegistry, deps: ActionDependencies) -> None:
    def capture(_: ScreenshotArgs) -> ActionResult:
        try:
            path = save_screenshot(deps.config.data_dir)
            from PIL import Image
            with Image.open(path) as saved:
                saved.verify()
        except (OSError, ValueError, ImportError, RuntimeError):
            return ActionResult(success=False, error_code="capture_failed",
                                message="Não consegui capturar a tela. Verifique o acesso ao cofre.")
        return ActionResult(success=True, verified=True, message="Print salvo na pasta Capturas do cofre.",
                            data={"file": path.name})

    registry.register("take_screenshot", "Tira um print de todos os monitores e salva no cofre do Panda.",
                      ScreenshotArgs, capture, category="system", safety_level=SafetyLevel.MODERATE,
                      requires_confirmation=True)
