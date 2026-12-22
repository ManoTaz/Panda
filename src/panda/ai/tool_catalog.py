"""Conservative, local routing of already permitted Ollama tools."""

from __future__ import annotations

import re
import unicodedata


def _domain(pattern: str, names: str) -> tuple[re.Pattern[str], frozenset[str]]:
    return re.compile(rf"\b(?:{pattern})\b"), frozenset(names.split())


_DOMAINS = (
    _domain(
        r"toc(?:a|ar)|toque|reproduz\w*|playlist\w*|musicas?|faixas?|spotify|"
        r"play|paus\w*|pula\w*|proxima|anterior|midia|cancao",
        "play_music media_control",
    ),
    _domain(
        r"volume|som|audio|mut\w*|desmut\w*|silenci\w*|mudo|mais alto|mais baixo",
        "set_volume change_volume mute_volume set_app_volume mute_app",
    ),
    _domain(
        r"abr\w*|fech\w*|inici\w*|execut\w*|encerr\w*|apps?|aplicativos?|"
        r"programas?|instalados?|cadastr\w*|registr\w*",
        "open_app close_app register_app list_installed_apps open_and_write_task",
    ),
    _domain(
        r"abr\w*|sites?|paginas?|favorit\w*|internet|web|google|youtube|"
        r"navegador|browser|"
        r"pesquis\w*|busc\w*|procur\w*|https?|www|\w+\.(?:com|org|net|br)",
        "open_website search_web add_favorite_site research_and_write_task lookup_web",
    ),
    _domain(
        r"quem|qual|quais|quando|onde|banda|cantor|artista|musica|album|"
        r"filme|serie|jogo|preco|noticia|hoje|atual|significado|letra|"
        r"autor|criador|versao|erro|\?",
        "lookup_web",
    ),
    _domain(
        r"janelas?|minimiz\w*|maximiz\w*|restaur\w*|foc\w*|monitores?|monitor|"
        r"telas?|primeiro plano|abert[oa]s?",
        "minimize_window maximize_window restore_window focus_window "
        "list_open_windows move_window_to_monitor set_primary_monitor",
    ),
    _domain(
        r"o que tem em|arquivos?|pastas?|diretorios?|downloads?|documentos?|caminho|"
        r"recentes?|subpastas?|[a-z]:[\\/]|abr\w*",
        "list_folder find_recent_files open_path",
    ),
    _domain(
        r"executaveis|executavel|exe|localiz\w*|encontr\w*|onde|caminho|instalad\w*",
        "find_executable",
    ),
    _domain(
        r"vram|placa de video|gpu|libera\w* memoria|liberar memoria|modo leve|modo jogo",
        "free_vram",
    ),
    _domain(
        r"cpu|gpu|v?ram|memoria|discos?|hd|ssd|espaco|processos?|uptime|ip|bateria|"
        r"diagnostico|sistema|hardware|processador|placa de video|pc|computador|maquina",
        "inspect_system get_system_info",
    ),
    _domain(
        r"bloque\w*|suspend\w*|hibern\w*|deslig\w*|reinici\w*|repouso|dormir",
        "lock_computer sleep_computer shutdown_computer restart_computer",
    ),
    _domain(
        r"sai da frente|avatar|canto|fica parada|fique parada|fica quietinha|"
        r"para de mexer|pode mexer|voltar a mexer",
        "move_avatar pause_avatar_motion resume_avatar_motion",
    ),
    _domain(
        r"janela|mostrar na tela|exibir texto|pra copiar|para copiar|cartao",
        "show_text_window",
    ),
    _domain(
        r"alarme|despertador|temporizador|timer|lembrete|me lembra|me lembre|"
        r"me avisa|me avise|daqui a|adiar",
        "set_timer set_alarm_or_reminder list_reminders cancel_reminder",
    ),
    _domain(
        r"modo foco|foco|focar|concentr\w*|estudar|estudo|distrac\w*|excecao|pomodoro|minutos no",
        "start_focus_mode stop_focus_mode focus_temp_exception focus_status",
    ),
    _domain(
        r"lembra|lembrar|memoriz\w*|esquec\w*|memoria|minhas preferencias|guarda que|salva que",
        "remember_info recall_memories forget_memory",
    ),
    _domain(
        r"receita|anotei|salvei|meus arquivos|base de conhecimento|documento|nota",
        "search_knowledge_base",
    ),
    _domain(
        r"pdf|word|docx|markdown|documento|arquivo|pagina|comparar|versao|trecho",
        "read_document search_in_document compare_documents",
    ),
    _domain(
        r"bota[oa]s?|checkbox|caixa de selecao|aba|abas|campo|campos|elemento|elementos|"
        r"interface|clic(?:a|ar|que)|marcar|desmarcar|rolar|scroll|inspecion\w* janela|"
        r"localiz\w* texto|aguard\w* elemento|verific\w* interface",
        "inspect_window find_element get_focused_element get_element_state locate_text "
        "click_element toggle_checkbox select_tab set_text_field scroll_ui "
        "wait_for_element verify_ui_result",
    ),
    _domain(r"rotinas?", "run_routine list_routines"),
    _domain(r"prints?|screenshot\w*|captur\w*|foto da tela", "take_screenshot"),
    _domain(r"horas?|horario|data|que dia|dia da semana", "get_datetime"),
    _domain(r"sobre o panda|quem (?:e voce|voce e)|seu nome|assistente|sua versao", "get_assistant_info"),
)
_KNOWN = frozenset().union(*(names for _, names in _DOMAINS))
_CHAT = re.compile(r"(?:oi|ola|bom dia|boa tarde|boa noite|tudo bem|como voce esta|obrigad[oa])")
_SEPARATOR = re.compile(r"\s+(?:e|depois|em seguida|também|tambem)\s+|[;\n]+|,\s+")


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def select_tools(text: str, tools: list[dict]) -> list[dict]:
    """Prioritize matching domains and keep ambiguous requests small."""
    text = re.sub(r"^panda\b[ ,!]+", "", text.casefold().strip(" .,!?\t\r\n"))
    if _CHAT.fullmatch(_normalize(text)):
        return []
    available = {tool["function"]["name"] for tool in tools}
    selected = set()
    # Split before accent removal so the verb "é" isn't a conjunction.
    for raw in _SEPARATOR.split(text):
        clause = _normalize(raw)
        matches = set()
        for pattern, names in _DOMAINS:
            if pattern.search(clause):
                matches.update(names)
        if re.search(r"\bem foco\b|\bfoc(?:ar|a|e) (?:o |a )?(?!modo\b)\w+", clause) and "modo foco" not in clause:
            matches.difference_update({"start_focus_mode", "stop_focus_mode", "focus_temp_exception", "focus_status"})
        if re.search(r"\bvolume (?:do|da|de) (?!sistema\b|pc\b|computador\b|windows\b|som\b|audio\b)\w+", clause):
            matches.difference_update({"set_volume", "change_volume", "mute_volume"})
        selected.update(matches)
    if not selected.intersection(available):
        selected.update({"open_app", "focus_window", "play_music", "media_control", "get_datetime",
                         "lookup_web", "run_routine", "inspect_system"})
    primary = [t for t in tools if t["function"]["name"] in selected]
    extensions = [t for t in tools if t["function"]["name"] not in _KNOWN]
    return (primary + extensions)[:18]
