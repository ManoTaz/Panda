import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from panda.documents import Draft, save_document


def test_recipe_in_vault(tmp_path):
    recipe = Draft(title="Pão", summary="Receita rápida.", ingredients=["1 ovo", "Sal"],
                   steps=["Misture.", "Asse."], notes=["Sirva quente."])
    path = save_document(tmp_path, recipe, [("Site", "https://example.org/pao")], recipe=True)
    assert path.parent == tmp_path / "Documentos"
    assert path.suffix == ".md"
    content = path.read_text(encoding="utf-8")
    assert content.startswith("# Pão\n\n## Resumo\n\nReceita rápida.")
    assert "## Ingredientes\n\n- 1 ovo\n- Sal" in content
    assert "## Modo de preparo\n\n1. Misture.\n2. Asse." in content
    assert "## Observações\n\n- Sirva quente." in content
    assert "## Fontes\n\n1. Site — <https://example.org/pao>" in content


@pytest.mark.parametrize("fields", [
    {"title": " "}, {"summary": "NEED_REGION"}, {"summary": " \n "},
    {"notes": [""]}, {"steps": ["a"] * 61}, {"ingredients": ["x" * 1201]},
    {"title": "x" * 161}, {"summary": "x" * 6001}, {"filename": "C:/bad"},
    {"summary": "a\u202eb"},
])
def test_invalid_draft(fields):
    with pytest.raises(ValidationError):
        Draft.model_validate({"title": "Título", "summary": "Resumo"} | fields)


@pytest.mark.parametrize("fields", [{}, {"ingredients": ["Sal"]}, {"steps": ["Misture."]}])
def test_incomplete_recipe(tmp_path, fields):
    with pytest.raises(ValueError):
        save_document(tmp_path, Draft(title="A", summary="B", **fields), [], recipe=True)
    assert not list(tmp_path.iterdir())


def test_escape_untrusted_prose_and_preserve_files(tmp_path):
    draft = Draft(title="../../CON", summary='<img src="x">\n# Título\n![foo](https://evil.org)',
                  notes=["[a](javascript:foo)", "www.example.org"])
    path = save_document(tmp_path, draft, [("X\n<script>", "https://example.org/")])
    assert path.parent == tmp_path / "Documentos"
    text = path.read_text(encoding="utf-8")
    for raw in ("<img", "\n# Título", "![", "](", "javascript:", "https://evil.org",
                "www.example.org", "<script>"):
        assert raw not in text
    other = save_document(tmp_path, draft, [])
    assert other != path
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "file:///C:/windows", "https://me:pwd@example.org",
    "https://example.org/>\n<img>", "https://example.org/a b", "https://",
])
def test_invalid_sources(tmp_path, url):
    with pytest.raises(ValueError):
        save_document(tmp_path, Draft(title="A", summary="B"), [("Fonte", url)])
    assert not list(tmp_path.iterdir())


def test_refuses_linked_documents(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    try:
        (vault / "Documentos").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Usuário sem permissão para links simbólicos")
    with pytest.raises(ValueError):
        save_document(vault, Draft(title="A", summary="B"), [])
    assert not list(outside.iterdir())


def test_reject_windows_reparse_point(tmp_path, monkeypatch):
    original = Path.lstat

    def attributes(path):
        if path.name == "Documentos":
            return SimpleNamespace(st_mode=stat.S_IFDIR,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return original(path)

    monkeypatch.setattr(Path, "lstat", attributes)
    with pytest.raises(ValueError, match="junções"):
        save_document(tmp_path, Draft(title="A", summary="B"), [])
    assert not list((tmp_path / "Documentos").iterdir())
