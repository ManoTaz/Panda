import socket
from unittest.mock import Mock

import httpx
import pytest

from panda import pages, research


@pytest.mark.parametrize("text", [
    "Panda, pesquise a fundo sobre astronomia",
    "Pesquise e compare as fontes sobre astronomia",
    "Faça uma pesquisa aprofundada sobre astronomia.",
    "Compare fontes sobre astronomia",
])
def test_deep_intent(text):
    assert research.parse_query(text) == research.SearchRequest("astronomia", False, True)


@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "10.0.0.1", "169.254.169.254", "100.64.0.1",
                                "fe80::1", "224.0.0.1", "::ffff:127.0.0.1"])
def test_no_private_targets(ip, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [(0, 0, 0, "", (ip, 0))])
    with pytest.raises(ValueError):
        pages._public_target(httpx.URL("https://example.com"))


def fake_server(monkeypatch, handler):
    def resolve(host, *args, **kwargs):
        return [(0, 0, 0, "", ("127.0.0.1" if host == "internal.test" else "1.1.1.1", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


def test_redirect_revalidates_and_pins_host(monkeypatch):
    def redirect(request):
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == "example.org"
        assert request.extensions["sni_hostname"] == "example.org"
        return httpx.Response(302, headers={"location": "http://internal.test/"})
    handler = Mock(side_effect=redirect)
    fake_server(monkeypatch, handler)
    page = pages.read_page("https://example.org/abc")
    assert not page.text and not page.blocked
    handler.assert_called_once()


def test_html_article_extraction(monkeypatch):
    html = "<nav>LOGIN XYZ</nav><article><p>" + "Este conteúdo é o artigo principal. " * 10
    html += "</p><p>Termina com uma conclusão.</p></article><script>alert(123)</script>"
    fake_server(monkeypatch, lambda req: httpx.Response(200, text=html, headers={"content-type": "text/html"}))
    page = pages.read_page("https://example.org/article")
    assert "conclusão" in page.text and "LOGIN" not in page.text and "alert" not in page.text


def test_chunking_and_source_alignment(monkeypatch):
    first = "A" * 12000 + "FINAL DO DOCUMENTO"
    reader = Mock(side_effect=lambda link: pages.Page(link, first if "one" in link else "Other"))
    monkeypatch.setattr(pages, "read_page", reader)
    analyze = Mock(side_effect=["Início", "Conclusão", "Diferentes [1] [2]"])
    monkeypatch.setattr(pages, "analyze", analyze)
    rows = [(host, "https://" + host, "") for host in ("one.net", "one.net", "two.net", "three.net")]
    answer, sources, _ = pages.compare(rows, "assunto", None, lambda: False)
    assert reader.call_count == 4
    assert analyze.call_args_list[1].args[3].endswith("FINAL DO DOCUMENTO")
    assert "Conclusão" in analyze.call_args.args[3]
    assert sources == [("one.net", "https://one.net"), ("two.net", "https://two.net")]
    assert "Diferentes" in answer


def test_retry_invalid_reference_and_replace_blocked_page(monkeypatch):
    rows = [(host, "https://" + host, "") for host in ("a.net", "b.net", "c.net", "d.net")]
    monkeypatch.setattr(pages, "read_page", lambda link:
                        pages.Page(link, blocked=True) if link.endswith("a.net") else pages.Page(link, link))
    analyze = Mock(side_effect=["Incorreto [4]", "Consenso [1, 2, 3]"])
    monkeypatch.setattr(pages, "analyze", analyze)
    answer, sources, blocked = pages.compare(rows, "assunto", None, lambda: False)
    assert answer.startswith("Consenso") and not blocked
    assert len(sources) == 3 and sources[-1][0] == "d.net"
