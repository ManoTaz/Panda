import httpx

from panda.ai.base import InterpretationContext
from panda.ai.ollama_client import OllamaInterpreter


class RecordingTransport(httpx.MockTransport):
    def __init__(self):
        super().__init__(self.respond)
        self.requests = []
        self.closes = 0

    def respond(self, request):
        self.requests.append(request)
        return httpx.Response(200, json={"message": {"content": "Oi"}})

    def close(self):
        self.closes += 1
        super().close()


def test_transport_stays_open_across_requests_until_close():
    transport = RecordingTransport()
    interpreter = OllamaInterpreter(transport=transport, timeout_s=12)
    ctx = InterpretationContext(user_text="Oi")
    for timeout in (12, 7):
        interpreter.timeout_s = timeout
        assert interpreter.interpret(ctx, []).kind == "reply"
        assert transport.requests[-1].extensions["timeout"]["read"] == timeout
    assert len(transport.requests) == 2
    assert transport.requests[0].extensions["timeout"]["read"] == 12
    assert transport.closes == 0
    interpreter.close()
    interpreter.close()
    assert transport.closes == 1


def test_injected_client_belongs_to_caller():
    transport = RecordingTransport()
    with httpx.Client(transport=transport) as client:
        interpreter = OllamaInterpreter(client=client)
        assert interpreter.interpret(InterpretationContext(user_text="Oi"), []).kind == "reply"
        interpreter.close()
        assert not client.is_closed
        assert transport.closes == 0
    assert transport.closes == 1
