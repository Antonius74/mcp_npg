from __future__ import annotations

from types import SimpleNamespace

import pytest

from examples.flight_booking.ecommerce_agent import local_ollama_models, run_agent_turn, search_flights


class FakeResponse:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self.body


class FakeHttpClient:
    requests = []

    def __init__(self, **_kwargs):
        self.__class__.requests = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def post(self, url, *, headers, json):
        self.requests.append((url, headers, json))
        return FakeResponse({
            "ucp": {"version": "2026-08-25"},
            "products": [{
                "id": "AZ100",
                "title": "Volo Roma → Londra",
                "price_range": {"min": {"amount": 19800, "currency": "EUR"}},
            }],
        })


class FakeOllamaTagsHttp:
    @staticmethod
    def get(url, *, timeout):
        assert url == "http://localhost:11434/api/tags"
        assert timeout == 3
        return FakeResponse({"models": [
            {"name": "qwen3:8b", "size": 500},
            {"name": "minimax-m3:cloud", "remote_host": "https://ollama.com", "remote_model": "minimax-m3"},
            {"name": "remote:cloud"},
        ]})


class FakeRemoteProviderHttp:
    queued = []
    requests = []

    def __init__(self, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def post(self, url, *, headers, json):
        self.requests.append((url, headers, json))
        if url.endswith("/ucp/v1/catalog/search"):
            return FakeResponse({"products": [{"id": "AZ100", "title": "Volo Roma Londra"}]})
        return self.queued.pop(0)


def test_model_picker_lists_only_models_installed_locally():
    assert local_ollama_models("http://localhost:11434/", http_client=FakeOllamaTagsHttp) == ["qwen3:8b"]


def test_search_flights_uses_ucp_catalog_and_price_filter():
    traces = []
    result = search_flights(
        "http://merchant.local",
        "Roma Londra",
        210.0,
        http_client_factory=FakeHttpClient,
        trace=lambda *event: traces.append(event),
    )

    url, headers, body = FakeHttpClient.requests[0]
    assert url == "http://merchant.local/ucp/v1/catalog/search"
    assert headers["UCP-Agent"] == 'profile="http://merchant.local/.well-known/ucp"'
    assert body["query"] == "Roma Londra"
    assert body["context"]["currency"] == "EUR"
    assert body["filters"]["price"]["max"] == 21000
    assert result["products"][0]["id"] == "AZ100"
    assert [event[0] for event in traces] == ["UCP", "UCP"]


@pytest.mark.parametrize("query,max_price", [("", None), ("x" * 251, None), ("Rome", 0), ("Rome", float("nan"))])
def test_search_flights_rejects_invalid_arguments(query, max_price):
    with pytest.raises(ValueError):
        search_flights("http://merchant.local", query, max_price, http_client_factory=FakeHttpClient)


class FakeOllamaClient:
    def __init__(self, **_kwargs):
        self.responses = [
            SimpleNamespace(message={
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "function": {
                        "name": "search_flights",
                        "arguments": {"query": "Roma Londra", "max_price_eur": 220},
                    }
                }],
            }),
            SimpleNamespace(message={"role": "assistant", "content": "Ho trovato AZ100 a € 198,00."}),
        ]
        self.calls = []

    def chat(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def test_agent_calls_only_read_only_ucp_search_then_replies():
    fake_llm = FakeOllamaClient()
    history, answer = run_agent_turn(
        [],
        "Cerca Roma Londra sotto 220 euro",
        model="local-model",
        ollama_url="http://localhost:11434",
        ucp_url="http://merchant.local",
        ollama_client_factory=lambda **kwargs: fake_llm,
        http_client_factory=FakeHttpClient,
    )

    assert answer == "Ho trovato AZ100 a € 198,00."
    assert history[0]["role"] == "system"
    assert any(item.get("role") == "tool" and item.get("tool_name") == "search_flights" for item in history)
    assert all(call["tools"][0]["function"]["name"] == "search_flights" for call in fake_llm.calls)
    assert FakeHttpClient.requests[0][2]["filters"]["price"]["max"] == 22000


def test_agent_rejects_unapproved_tool_calls_without_http_request():
    FakeHttpClient.requests = []
    fake_llm = FakeOllamaClient()
    fake_llm.responses = [
        SimpleNamespace(message={
            "role": "assistant",
            "tool_calls": [{"function": {"name": "npg_ap2_s2s_pay", "arguments": {"authorization_id": "x"}}}],
        }),
        SimpleNamespace(message={"role": "assistant", "content": "Non posso eseguire il pagamento dalla chat."}),
    ]
    history, answer = run_agent_turn(
        [],
        "Paga ora",
        model="local-model",
        ollama_url="http://localhost:11434",
        ucp_url="http://merchant.local",
        ollama_client_factory=lambda **kwargs: fake_llm,
        http_client_factory=FakeHttpClient,
    )

    assert "Non posso" in answer
    tool_result = next(item for item in history if item.get("role") == "tool")
    assert "non consentito" in tool_result["content"]
    assert FakeHttpClient.requests == []


@pytest.mark.parametrize("sensitive_prompt", [
    "Carta 4111 1111 1111 1111",
    "CVV: 123",
    "token: abcdefghijklmnopqrstuvwxyz0123456789",
    "sk-abcdefghijklmnopqrstuvwxyz0123456789",
])
def test_agent_rejects_card_or_credential_data_before_provider_call(sensitive_prompt):
    fake_llm = FakeOllamaClient()
    with pytest.raises(ValueError, match="non accetta dati carta o credenziali"):
        run_agent_turn(
            [],
            sensitive_prompt,
            model="local-model",
            ollama_url="http://localhost:11434",
            ucp_url="http://merchant.local",
            ollama_client_factory=lambda **kwargs: fake_llm,
            http_client_factory=FakeHttpClient,
        )
    assert fake_llm.calls == []


@pytest.mark.parametrize("provider", ["openai", "gemini"])
def test_remote_provider_tool_call_is_traced_and_never_receives_payment_tools(provider):
    if provider == "openai":
        FakeRemoteProviderHttp.queued = [
            FakeResponse({"choices": [{"message": {
                "role": "assistant",
                "tool_calls": [{"id": "call-test", "type": "function", "function": {
                    "name": "search_flights",
                    "arguments": '{"query":"Roma Londra","max_price_eur":220}',
                }}],
            }}]}),
            FakeResponse({"choices": [{"message": {"role": "assistant", "content": "Trovato AZ100."}}]}),
        ]
    else:
        FakeRemoteProviderHttp.queued = [
            FakeResponse({"candidates": [{"content": {"parts": [{"functionCall": {
                "name": "search_flights",
                "args": {"query": "Roma Londra", "max_price_eur": 220},
            }}]}}]}),
            FakeResponse({"candidates": [{"content": {"parts": [{"text": "Trovato AZ100."}]}}]}),
        ]
    FakeRemoteProviderHttp.requests = []
    FakeHttpClient.requests = []
    traces = []
    history, answer = run_agent_turn(
        [],
        "Cerca Roma Londra sotto 220 euro",
        model="test-model",
        provider=provider,
        api_key="secret-provider-key",
        ucp_url="http://merchant.local",
        trace=lambda *event: traces.append(event),
        http_client_factory=FakeRemoteProviderHttp,
    )

    assert answer == "Trovato AZ100."
    llm_requests = [request for request in FakeRemoteProviderHttp.requests if "/ucp/" not in request[0]]
    assert len(llm_requests) == 2
    assert all("secret-provider-key" not in repr(request[2]) for request in llm_requests)
    assert "secret-provider-key" not in repr(traces)
    expected_header = "Authorization" if provider == "openai" else "x-goog-api-key"
    expected_value = "Bearer secret-provider-key" if provider == "openai" else "secret-provider-key"
    assert llm_requests[0][1][expected_header] == expected_value
    assert "search_flights" in repr(llm_requests[0][2])
    assert "npg_ap2_s2s_pay" not in repr(llm_requests[0][2])
    assert any(request[0].endswith("/ucp/v1/catalog/search") for request in FakeRemoteProviderHttp.requests)
    assert any(event[0] == "LLM" and "Tool call" in event[1] for event in traces)
    assert any(item.get("role") == "tool" for item in history)
