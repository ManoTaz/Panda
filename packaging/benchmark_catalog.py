"""Compare tool payloads offline, or add --model gemma4:12b for local inference.

Run with the project installed: python packaging/benchmark_catalog.py
Never dispatches actions. Check ordered names, argument schemas and key values.
"""

import argparse
import json
from pathlib import PureWindowsPath
from statistics import mean, median
from time import perf_counter
from timeit import repeat
from unittest.mock import Mock

import httpx

from panda.actions.registration import ActionDependencies, register_all_actions
from panda.ai.base import InterpretationContext
from panda.ai.ollama_client import OllamaInterpreter
from panda.ai.tool_catalog import select_tools
from panda.registry.registry import FunctionRegistry
from panda.registry.schema import RegistryError

CASES = [
    ("Toca Nirvana no Spotify", ["play_music"]),
    ("Abre o Discord", ["open_app"]),
    ("Quanta memória RAM está livre?", ["inspect_system"]),
    ("Tira um print da tela", ["take_screenshot"]),
    ("Abre o Chrome e toca uma música do Queen", ["open_app", "play_music"]),
    ("Que horas são?", ["get_datetime"]),
    ("Qual é a capital da França?", []),
    ("Lista os arquivos em C:/Exemplo", ["list_folder"]),
    ("Aumenta o volume em dez por cento", ["change_volume"]),
    ("Pesquise receitas de pão no Google", ["search_web"]),
    ("Minimize a janela atual", ["minimize_window"]),
    ("Localize o executável do Discord sem abrir", ["find_executable"]),
    ("Liste minhas rotinas", ["list_routines"]),
    ("Bloqueie o computador", ["lock_computer"]),
    ("Fecha o Discord", ["close_app"]),
    ("Pausa a música", ["media_control"]),
]


def matches_values(text, call):
    args = call.arguments
    if call.name == "play_music":
        target = "queen" if "Queen" in text else "nirvana"
        return (target in args["query"].casefold() and not args.get("playlist")
                and args.get("service") in (None, "spotify"))
    if call.name in ("close_app", "open_app"):
        target = "chrome" if "Chrome" in text else "discord"
        return target in args["app_name"].casefold() and not args.get("force")
    if call.name == "search_web":
        return "pão" in args["query"].casefold()
    if call.name == "list_folder":
        return PureWindowsPath(args["path"]) == PureWindowsPath("C:/Exemplo")
    return {
        "change_volume": args.get("delta") == 10,
        "media_control": args.get("command") == "pause",
        "inspect_system": args.get("section") == "memory",
        "find_executable": "discord" in str(args.get("name")).casefold(),
    }.get(call.name, True)


def infer(model, rounds, cases, registry, url):
    from panda.ai.tool_catalog_runtime import interpret_dynamic

    parsed = httpx.URL(url)
    if parsed.scheme != "http" or parsed.host != "127.0.0.1" or parsed.raw_path != b"/":
        raise ValueError("Expected http://127.0.0.1:PORT")
    times = {"full": [], "dynamic": []}
    hits = dict.fromkeys(times, 0)
    errors = dict.fromkeys(times, 0)
    with httpx.Client(trust_env=False, timeout=120) as client:
        info = client.post(url + "/api/show", json={"model": model})
        info.raise_for_status()
        if info.json().get("remote_model") or info.json().get("remote_host"):
            raise ValueError("Local models only")
        ai = OllamaInterpreter(base_url=url, model=model, client=client)
        warm = ai.interpret(InterpretationContext(user_text="Olá"), [])
        if warm.kind == "error":
            raise RuntimeError(warm.code)
        for r in range(rounds):
            for i, (text, expected, variants) in enumerate(cases):
                ctx = InterpretationContext(user_text=text, available_apps=["Discord", "Chrome"])
                for mode in (list(times)[::-1] if (i + r) % 2 else times):
                    start = perf_counter()
                    if mode == "dynamic":
                        result = interpret_dynamic(ai, ctx, variants["full"])
                    else:
                        result = ai.interpret(ctx, variants["full"])
                    elapsed = (perf_counter() - start) * 1000
                    if result.kind == "error":
                        errors[mode] += 1
                        print(mode, text, result.code, flush=True)
                        continue
                    times[mode].append(elapsed)
                    got = result.kind
                    if result.kind == "execute":
                        got = [c.name for c in result.calls]
                        try:
                            for c in result.calls:
                                registry.validate_call(c.name, c.arguments)
                        except RegistryError:
                            got = "invalid"
                    allowed = {t["function"]["name"] for t in variants["full"]}
                    ok = got == (expected or "reply") and set(expected) <= allowed
                    if ok and expected:
                        ok = all(matches_values(text, c) for c in result.calls)
                        if not ok:
                            print("unexpected arguments", [c.arguments for c in result.calls])
                    if ok and not expected:
                        ok = "paris" in result.message.casefold()
                    hits[mode] += int(ok)
                    print(mode, text, got, round(elapsed), "ms", ok, flush=True)
    for mode, values in times.items():
        print(mode, "hits", hits[mode], "/", len(cases) * rounds, "errors", errors[mode],
              "median_ms", round(median(values)) if values else None,
              "mean_ms", round(mean(values)) if values else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", metavar="LOCAL_MODEL")
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--limit", type=int, default=len(CASES))
    args = parser.parse_args()
    if min(args.limit, args.rounds) < 1:
        parser.error("limit and rounds must be positive")
    registry = FunctionRegistry()
    register_all_actions(registry, Mock(spec=ActionDependencies))
    full = registry.export_ollama_tools()
    cases = [(text, expected, {"full": full, "dynamic": select_tools(text, full)})
             for text, expected in CASES[:args.limit]]
    for mode in ("full", "dynamic"):
        sizes, counts = [], []
        covered = total = 0
        for text, expected, variants in cases:
            tools = variants[mode]
            missing = set(expected) - {t["function"]["name"] for t in tools}
            if missing:
                print(mode, text, "missing", sorted(missing))
            if expected:
                total += 1
                covered += int(not missing)
            sizes.append(len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode()))
            counts.append(len(tools))

        def prepare(dynamic=mode == "dynamic"):
            for text, _, _ in cases:
                tools = registry.export_ollama_tools()
                if dynamic:
                    tools = select_tools(text, tools)
                json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode()

        ms = median(repeat(prepare, repeat=5, number=5)) * 1000 / (5 * len(cases))
        print(mode, "coverage", covered, "/", total, "avg_tools", mean(counts),
              "avg_bytes", mean(sizes), "prepare_ms", round(ms, 3), flush=True)
    if args.model:
        infer(args.model, args.rounds, cases, registry, args.url.rstrip("/"))


if __name__ == "__main__":
    main()
