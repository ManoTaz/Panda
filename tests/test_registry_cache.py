from unittest.mock import patch

from pydantic import BaseModel

from panda.registry.schema import ActionResult


class TextArgs(BaseModel):
    text: str


class CountArgs(BaseModel):
    count: int


def handle(args):
    return ActionResult(success=True, message="ok")


def test_schema_cache_isolated_and_invalidated(registry):
    registry.register("note", "Note", TextArgs, handle)
    with patch.object(TextArgs, "model_json_schema", wraps=TextArgs.model_json_schema) as generate:
        tools = registry.export_ollama_tools()
        tools[0]["function"]["parameters"]["properties"]["text"]["type"] = "integer"
        tools.clear()
        params = registry.export_ollama_tools()[0]["function"]["parameters"]
        assert params["properties"]["text"]["type"] == "string"
        assert generate.call_count == 1
        registry.register("note", "Updated", TextArgs, handle, overwrite=True)
        assert registry.export_ollama_tools()[0]["function"]["description"] == "Updated"
        assert generate.call_count == 2
        registry.clear()
        assert registry.export_ollama_tools() == []
        registry.register("note", "Note", TextArgs, handle)
        registry.export_ollama_tools()
        assert generate.call_count == 3


def test_schema_cache_tracks_mutable_spec_and_new_actions(registry):
    spec = registry.register("note", "Note", TextArgs, handle)
    registry.export_ollama_tools()
    spec.args_model = CountArgs
    spec.description = "Count"
    registry.register("other", "Other", TextArgs, handle)
    first, second = registry.export_ollama_tools()
    assert first["function"]["description"] == "Count"
    assert "count" in first["function"]["parameters"]["properties"]
    assert "text" in second["function"]["parameters"]["properties"]
