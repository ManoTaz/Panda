"""Explicit SearXNG searches. No browser cookies, page execution or model tools."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus

import httpx

from panda.actions.internet import SEARCH_ENGINE_TEMPLATES
from panda.ai.ollama_client import OllamaInterpreter
from panda.vision_model import analyze
from panda.documents import Draft

DEFAULT_URL = "http://127.0.0.1:18081"
BROWSER_ACTION = "abrir_pesquisa_no_navegador"
READ_ACTION = "ler_resultados_da_pesquisa"


def accepted_recipe(user: str, question: str, answer: str) -> SearchRequest | None:
    """Only send dish names from the user's words, never model-generated terms."""
    if not re.search(r"\b(?:procure|pesquise|busque|buscar|procurar|pesquisar)\b.{0,35}\breceita\b", question):
        return None
    dish = re.search(r"\b(?:fazer|preparar|receita de|ingredientes (?:do|da|de)) ([a-z ]{2,50})$", user)
    choice = re.fullmatch(r"sim(?: por favor|(?: uma)? de ([a-z ]{2,30}))?", answer)
    if not dish or not choice:
        return None
    topic = dish[1]
    if choice[1]:
        topic = topic.split(" de ")[0] + " de " + choice[1]
    return SearchRequest(topic, False, deep=True, document="recipe")


class SearchFailure(RuntimeError):
    """Short displayable failure without private request details."""


@dataclass(frozen=True)
class SearchResult:
    answer: str
    sources: list[tuple[str, str]]
    blocked: str | None = None
    draft: Draft | None = None


@dataclass(frozen=True)
class SearchRequest:
    query: str
    browser: bool
    deep: bool = False
    links: tuple[str, ...] = ()
    document: str = ""


def parse_query(text: str) -> SearchRequest | None:
    text = " ".join(text.split())
    text = re.sub(r"^(?:(?:ei |ok )?panda[,\s]+)?(?:por favor[,\s]+)?", "", text, flags=re.I)
    # Only a literal user instruction may request a write. Never inspect model output here.
    save = re.search(
        r"(?:[,;.]|\s+(?:e|o|depois)\s+)\s*(?:depois\s+)?(?:salv[ae]|guard[ae]|anot[ae])"
        r"(?:\s+(?:(?:a|o|essa|esse|esta|este|os|as|um|uma)\s+)?"
        r"(?:receita|resultado[s]?|resumo|pesquisa|informações|informacoes|isso|tudo|conteúdo|conteudo))?"
        r"(?:\s+(?:em|num|numa|no|como|na)\s+(?:(?:um|uma)\s+)?"
        r"(?:(?:documento|arquivo|nota)(?:\s+(?:em\s+)?)?)?(?:\.?md|markdown|texto|cofre|pasta segura)?)?"
        r"(?:\s+no cofre)?(?:,? por favor)?[.!?]*$", text, re.I)
    if save:
        request = parse_query(text[:save.start()].strip())
        if request and not request.browser:
            from dataclasses import replace
            kind = "recipe" if re.search(r"\breceita\b", text, re.I) else "notes"
            return replace(request, document=kind, deep=True)
    links = tuple(dict.fromkeys(u.rstrip(".,;!") for u in re.findall(r"https?://[^\s<>]+", text, re.I)))
    if links and re.match(r"^(?:leia|ler|resuma|resumir|analise|compare|comparar|pesquis\w*)\b", text, re.I):
        question = re.sub(r"https?://[^\s<>]+", "", text, flags=re.I).strip()
        return SearchRequest(question or "Resuma a página", False, True, links)
    deep = re.match(
        r"^(?:(?:(?:fa[çc]a|faz) (?:uma )?)?p?esquisa (?:aprofundada|profunda|detalhada)|"
        r"p?esquis(?:ar|a|e) (?:a fundo|em profundidade|profundamente|detalhadamente|e compare(?: as fontes)?)|"
        r"compar[ae] (?:as )?fontes)\b(?: sobre| por)?[,: ]*(.*)$",
        text, re.I)
    if deep:
        topic = deep[1].strip(" .?!")
        if re.search(r"\bno (?:meu )?navegador\b", topic, re.I):
            return parse_query("Pesquise " + topic)
        return SearchRequest(topic, False, True)
    match = re.match(
        r"^(?:(?:pode |poderia )?(?:p?esquis(?:ar|a|e)|(?:procure|busque|busca) na (?:internet|web))|"
        r"(?:fa[çc]a|faz) uma pesquisa)\b(.*)$", text, re.I)
    if not match:
        return None
    query = match[1].strip(" ,:?!")
    query = re.sub(r"^(?:pra|para) mim\b[ ,:]*", "", query, flags=re.I)
    target = r"no (?:meu |seu )?navegador(?: padr[aã]o)?"
    browser = bool(re.search(rf"(?:^{target}\b|\b{target}(?:,? por favor)?[.!?]*$)", query, re.I))
    if browser:
        query = re.sub(rf"(?:^{target}\b|\b{target}(?:,? por favor)?[.!?]*$)", "", query,
                       flags=re.I).strip(" ,:")
    if re.search(
        r"\b(?:spotify|youtube|na minha pasta|"
        r"no meu (?:computador|pc)|nessa pasta|meus arquivos|minhas playlists?|"
        r"na (?:minha )?tela|nesse print|essa imagem|essa selecao|essa seleção)\b",
        query, re.I,
    ):
        return None
    query = re.sub(r"^(?:na internet|na web|no searxng|no google|no bing|no duckduckgo)\b[ ,:]*",
                   "", query, flags=re.I)
    query = re.sub(r"^(?:sobre|por|pra mim|para mim)\b[ ,:]*", "", query, flags=re.I)
    query = re.sub(r"\s+(?:pra mim|para mim|por favor|no google|no bing|no duckduckgo)[.?!]*$",
                   "", query, flags=re.I)
    return SearchRequest(query.strip(" ,:?!."), browser)


def sensitive(query: str) -> bool:
    return bool(re.search(
        r"(?:\b[a-z]:[\\/]|\\\\|[\w.+-]+@[\w.-]+|https?://\S+\?|"
        r"\b(?:senha|password|api[_ -]?key|token|cpf|bearer|chave privada)\b|"
        r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b|[a-z0-9_-]{36,})", query, re.I))


def validate_endpoint(value: str) -> str:
    try:
        url = httpx.URL(value.strip().rstrip("/"))
    except (httpx.InvalidURL, ValueError):
        raise ValueError("Endereço SearXNG inválido.") from None
    if (not url.host or url.userinfo or url.query or url.fragment
            or not (url.scheme == "https" or (
                url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}))):
        raise ValueError("Use HTTPS ou um endereço HTTP local, sem credenciais ou parâmetros.")
    return str(url).rstrip("/")


def browser_search(query: str, engine: str) -> tuple[str, str]:
    if engine not in {"google", "bing", "duckduckgo"}:
        engine = "google"
    name, pattern = SEARCH_ENGINE_TEMPLATES[engine]
    return name, pattern.format(query=quote_plus(query))


def _start_local() -> bool:
    if os.name != "nt":
        return False
    base = Path(os.environ["LOCALAPPDATA"]) / "Panda" / "SearXNG"
    python = base / "env/Scripts/python.exe"
    settings = base / "settings.yml"
    repo = base / "searxng"
    if not (python.is_file() and settings.is_file() and (repo / "searx/webapp.py").is_file()):
        return False
    env = dict(os.environ, SEARXNG_SECRET=secrets.token_hex(32),
               SEARXNG_SETTINGS_PATH=str(settings), PYTHONUTF8="1")
    for key in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    child = subprocess.Popen(
        [str(python), "-m", "waitress", "--listen=127.0.0.1:18081", "searx.webapp:app"],
        cwd=repo, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    with httpx.Client(trust_env=False, timeout=.5) as client:
        for _ in range(30):
            if child.poll() is not None:
                break
            time.sleep(.2)
            try:
                return client.get(DEFAULT_URL + "/healthz").is_success
            except httpx.HTTPError:
                continue
    return False


def _results(query: str, endpoint: str, client: httpx.Client) -> list[tuple[str, str, str]]:
    params = {"q": query, "format": "json", "language": "pt-BR"}
    if re.search(r"\bnot[ií]cias?\b", query, re.I):
        params["categories"] = "news"
    try:
        response = client.post(endpoint + "/search", data=params)
    except httpx.ConnectError:
        if endpoint != DEFAULT_URL or not _start_local():
            raise
        response = client.post(endpoint + "/search", data=params)
    if response.status_code in (401, 403, 429) or response.is_redirect:
        raise SearchFailure("O SearXNG recusou a consulta ou limitou o acesso.")
    response.raise_for_status()
    if "json" not in response.headers.get("content-type", "").lower():
        raise SearchFailure("A busca retornou uma página de verificação ou uma resposta sem JSON.")
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise SearchFailure("A resposta do SearXNG não contém resultados válidos.")
    rows = []
    seen = set()
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        link = item.get("url")
        if not isinstance(link, str) or len(link) > 1024 or re.search(r"[\s\\]", link):
            continue
        try:
            url = httpx.URL(link)
        except (ValueError, httpx.InvalidURL):
            continue
        if not url.host or url.userinfo or url.scheme not in {"http", "https"} or link in seen:
            continue
        title = " ".join(str(item.get("title") or url.host).split())[:140]
        snippet = " ".join(str(item.get("content") or "").split())[:600]
        if re.fullmatch(r"(?i)(?:captcha|access denied|just a moment\.*|verify you are human|"
                        r"acesso negado|robot check|403 forbidden)", title):
            continue
        seen.add(link)
        date = str(item.get("publishedDate") or "")[:19]
        rows.append((title, link, f"{date} {snippet}".strip()))
        if len(rows) == 5:
            break
    if not rows:
        if data.get("unresponsive_engines"):
            raise SearchFailure("Os buscadores falharam ou pediram verificação.")
        raise SearchFailure("Não encontrei resultados para essa consulta.")
    return rows


def draft_from_text(interpreter, query, text, kind):
    task = ("Extraia uma receita completa de uma única fonte. Mantenha ingredientes, quantidades, "
            "unidades e modo de preparo em ordem. Não invente medidas. Se faltar a receita, "
            "deixe ingredients e steps vazios." if kind == "recipe" else
            "Organize as informações relevantes em notas e, quando aplicável, passos práticos. "
            "Não invente fatos. Se faltar informação, deixe notes e steps vazios.")
    raw = analyze(interpreter, task + " Escreva em pt-BR, sem links ou marcação. O campo summary "
                  "será lido em voz alta e deve ter no máximo duas frases. Pedido: " + query,
                  [], text, research=True, schema=Draft.model_json_schema())
    return Draft.model_validate_json(raw)


def _document(rows, query, kind, interpreter, cancelled):
    from panda.pages import candidates, read_page
    from concurrent.futures import ThreadPoolExecutor

    chosen = candidates(rows)[:3]
    evidence, sources = [], []
    blocked = None
    with ThreadPoolExecutor(max_workers=3) as pool:
        for (title, link, _), page in zip(chosen, pool.map(read_page, [r[1] for r in chosen])):
            if cancelled():
                return SearchResult("Cancelado.", [])
            if page.blocked and not blocked:
                blocked = page.url
            if not page.text:
                continue
            if kind == "recipe":
                if not re.search(r"ingredientes?", page.text, re.I):
                    continue
                try:
                    draft = draft_from_text(interpreter, query, page.text, kind)
                except ValueError:
                    continue
                if draft.ingredients and draft.steps:
                    return SearchResult(draft.summary, [(title, page.url)], draft=draft)
            else:
                sources.append((title, page.url))
                evidence.append(title + "\n" + page.text[:5500])
    if evidence and not cancelled():
        try:
            draft = draft_from_text(interpreter, query, "\n\n".join(evidence), kind)
            if draft.notes or draft.steps:
                return SearchResult(draft.summary, sources, draft=draft)
        except ValueError:
            pass
    return SearchResult("Não encontrei conteúdo suficiente para salvar o documento.", [], blocked)


def search(query: str, endpoint: str, interpreter, cancelled, *, deep=False, links=(), document="") -> SearchResult:
    try:
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            terms = "receita " + query if document == "recipe" and "receita" not in query.lower() else query
            rows = ([(httpx.URL(link).host, link, "") for link in links] if links
                    else _results(terms, validate_endpoint(endpoint), client))
    except (httpx.HTTPError, ValueError, OSError, httpx.InvalidURL):
        if links:
            return SearchResult("Não consegui validar os endereços informados.", [])
        raise SearchFailure("Não consegui consultar o SearXNG.") from None
    sources = [(title, link) for title, link, _ in rows]
    if deep:
        from panda.pages import compare
        if not isinstance(interpreter, OllamaInterpreter) or not interpreter.is_local():
            return SearchResult("Selecione um modelo local do Ollama para comparar páginas.", [])
        try:
            if document:
                return _document(rows, query, document, interpreter, cancelled)
            answer, used, blocked = compare(rows, query, interpreter, cancelled)
        except RuntimeError as exc:
            return SearchResult(str(exc), [])
        if answer or blocked:
            return SearchResult(answer, used, blocked)
        if links:
            return SearchResult("Não consegui ler essas páginas públicas. Tente selecionar o texto pelo Modo Visão.", [])
    evidence = "\n".join(
        f"[{i}] {httpx.URL(link).host} — {title} — {snippet}"
        for i, (title, link, snippet) in enumerate(rows, 1)
    )
    if isinstance(interpreter, OllamaInterpreter) and interpreter.is_local() and not cancelled():
        try:
            answer = analyze(interpreter, "Responda primeiro com a conclusão útil em uma ou duas frases curtas, depois detalhe o que for relevante. Cite apenas "
                             "os números das fontes, sem URLs. Avise se os dados forem parciais. "
                             f"Busca: {query}", [], evidence)
            from panda.pages import references_valid
            if references_valid(answer, len(sources)):
                prefix = "Não consegui ler as páginas. Usei somente os trechos da busca. " if deep else ""
                return SearchResult(prefix + answer, sources)
        except RuntimeError:
            pass
    return SearchResult("Encontrei resultados, mas não consegui gerar um resumo local.", sources)
