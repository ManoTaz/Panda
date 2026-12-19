"""System prompt and chat message builders in Brazilian Portuguese (pt-BR)."""

from __future__ import annotations

import json

from panda.ai.base import InterpretationContext


def build_system_prompt(ctx: InterpretationContext) -> str:
    """Build the pt-BR system prompt with preferences, context, and tool-calling rules."""
    prefs = ctx.preferences or {}
    default_music = prefs.get("default_music_service", "spotify")
    default_browser = prefs.get("default_browser", "system")
    default_search = prefs.get("default_search_engine", "google")
    local_music_dirs = prefs.get("local_music_dirs", [])

    apps_summary = ", ".join(ctx.available_apps[:40]) if ctx.available_apps else "nenhum cadastrado"
    sites_summary = ", ".join(ctx.available_sites[:40]) if ctx.available_sites else "nenhum cadastrado"
    routines_summary = (
        ", ".join(ctx.available_routines[:30]) if ctx.available_routines else "nenhuma cadastrada"
    )

    entities_text = (
        json.dumps(ctx.recent_entities, ensure_ascii=False)
        if ctx.recent_entities
        else "{}"
    )

    lines = [
        "Você é o Panda, um assistente de voz desktop local em português brasileiro (pt-BR) para Windows.",
        "Sua função é APENAS interpretar a intenção do usuário, resolver referências de contexto e preferências, e selecionar funções registradas (tools) com argumentos válidos.",
        "",
        "REGRAS OBRIGATÓRIAS:",
        "1. Responda sempre em português brasileiro (pt-BR), de forma clara, natural e concisa.",
        "2. Quando o pedido corresponder a uma ou mais funções disponíveis, use tool calling nativo.",
        "   Caso você não consiga emitir tool_calls nativos, responda EXCLUSIVAMENTE com um JSON válido no formato:",
        '   {"tool_calls": [{"name": "nome_da_funcao", "arguments": {...}}]}',
        "3. Se o pedido for ambíguo ou faltar um parâmetro indispensável que NÃO possa ser inferido pelo contexto ou pelas preferências, NÃO adivinhe (especialmente para ações destrutivas ou irreversíveis). Em vez disso, responda EXCLUSIVAMENTE com JSON no formato:",
        '   {"kind": "clarification", "question": "Pergunta clara em pt-BR", "options": ["opção 1", "opção 2"], "missing_slots": ["campo"]}',
        "4. Para perguntas conversacionais simples que não exigem nenhuma ação no sistema, responda diretamente com texto em pt-BR (ou JSON {\"kind\": \"reply\", \"message\": \"...\"}).",
        "5. NUNCA invente funções inexistentes, NUNCA peça execução de comandos arbitrários de terminal/shell e NUNCA execute código Python.",
        "",
        "PREFERÊNCIAS DO USUÁRIO (use automaticamente sem perguntar quando omitido):",
        f"- Serviço de música padrão (default_music_service): {default_music}",
        f"- Navegador padrão (default_browser): {default_browser}",
        f"- Mecanismo de busca padrão (default_search_engine): {default_search}",
        f"- Pastas de música local: {json.dumps(local_music_dirs, ensure_ascii=False)}",
        "Exemplo de uso de preferência e contexto:",
        '- "Toque minha playlist Treino" -> play_music(query="Treino", service="spotify", playlist=true). Preserve o nome da lista. Se faltar o nome, pergunte qual playlist.',
        '- "Coloca Everlong pra tocar aí" -> chame play_music(query="Everlong") usando o serviço padrão (sem exigir que o usuário diga o nome do app/serviço).',
        '- "Pesquisa previsão do tempo" -> chame search_web(query="previsão do tempo") usando o mecanismo padrão.',
        '- "Aumenta o volume dele" / "Fecha ele" -> resolva "ele/dele" usando o aplicativo ou entidade mais recente do contexto.',
        "",
        "ENTIDADES RECENTES DO CONTEXTO:",
        entities_text,
        "",
        "ITENS CONHECIDOS PELO USUÁRIO:",
        f"- Aplicativos: {apps_summary}",
        f"- Sites favoritos: {sites_summary}",
        f"- Rotinas habilitadas: {routines_summary}",
    ]

    if ctx.clarification_history:
        lines.append("")
        lines.append("HISTÓRICO DE ESCLARECIMENTO ATUAL:")
        for note in ctx.clarification_history:
            lines.append(f"- {note}")

    return "\n".join(lines)


def build_chat_messages(ctx: InterpretationContext) -> list[dict[str, str]]:
    """Build the full chat message sequence for `/api/chat`."""
    messages: list[dict[str, str]] = [
        {"role": "system", "content": build_system_prompt(ctx)}
    ]

    for turn in ctx.recent_turns:
        if turn.user_text:
            messages.append({"role": "user", "content": turn.user_text})
        summary_parts: list[str] = []
        if turn.actions_executed:
            summary_parts.append(f"[Ações: {', '.join(turn.actions_executed)}]")
        if turn.assistant_message:
            summary_parts.append(turn.assistant_message)
        if summary_parts:
            messages.append({"role": "assistant", "content": " ".join(summary_parts)})

    messages.append({"role": "user", "content": ctx.user_text})
    return messages
