"""Utilitário de diagnóstico rápido da camada UI Automation (somente leitura).

Exemplo:
    python packaging/probe_uia.py --delay 3
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from panda.services.ui_automation import inspect_active_window  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspeciona a janela ativa via Windows UI Automation (somente leitura)."
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=3.0,
        help="Segundos para aguardar antes de capturar a janela focada (padrão: 3).",
    )
    args = parser.parse_args()

    delay = max(0.0, float(args.delay))
    if delay > 0:
        print(f"Foque a janela desejada em até {delay:g}s...")
        time.sleep(delay)

    snap = inspect_active_window()
    print("=== Diagnóstico UI Automation (Panda Fase 2.1) ===")
    print(f"hwnd:             {snap.hwnd}")
    print(f"process_name:     {snap.process_name or '(desconhecido)'}")
    print(f"title:            {snap.title or '(sem título)'}")
    print(f"coverage:         {snap.coverage}")
    print(f"has_modal_dialog: {snap.has_modal_dialog}")

    el = snap.focused_element
    if el is None:
        print("focused_element:  (nenhum)")
    else:
        print("focused_element:")
        print(f"  control_type:   {el.control_type or '(desconhecido)'}")
        print(f"  name:           {el.name!r}")
        print(f"  automation_id:  {el.automation_id!r}")
        print(f"  class_name:     {el.class_name!r}")
        print(f"  is_enabled:     {el.is_enabled}")
        print(f"  is_password:    {el.is_password}")
        print(f"  is_editable:    {el.is_editable}")
        print(f"  has_focus:      {el.has_focus}")
        print(f"  leu_texto:      {el.value_preview is not None}")
        print(f"  leu_selecao:    {el.selected_text is not None}")
        if el.value_preview is not None:
            preview = el.value_preview[:160].replace("\n", "\\n")
            print(f"  value_preview:  {preview!r} ({len(el.value_preview)} chars)")
        if el.selected_text is not None:
            sel = el.selected_text[:160].replace("\n", "\\n")
            print(f"  selected_text:  {sel!r} ({len(el.selected_text)} chars)")

    if snap.visible_buttons:
        print(f"visible_buttons ({len(snap.visible_buttons)}): {', '.join(snap.visible_buttons)}")
    else:
        print("visible_buttons:  (nenhum)")

    if snap.notes:
        print(f"notes:            {snap.notes}")

    return 0 if snap.coverage != "none" else 1


if __name__ == "__main__":
    raise SystemExit(main())
