"""Flight-shopping agent adapters for Ollama, OpenAI and Google Gemini."""

from __future__ import annotations

import json
import math
import re
import uuid
from typing import Any, Callable

import httpx
import ollama


AGENT_SYSTEM_PROMPT = """Sei l'agente e-commerce del portale Aero Demo. Rispondi in italiano, in modo chiaro.
Usa search_flights per cercare nel catalogo UCP e basa i prezzi soltanto sulle risposte del merchant.
Se l'utente chiede esplicitamente di acquistare il volo mostrato quando il prezzo raggiunge una soglia,
usa prepare_ap2_purchase_mandate con l'importo massimo richiesto. Se la soglia è assente o ambigua,
chiedila prima. Con wallet già configurato, la richiesta esplicita dell'utente attiva la firma locale
dei mandate AP2; il tool non crea ordini e non avvia pagamenti. Se il wallet manca, prepara una bozza
che l'utente potrà firmare dopo averlo configurato. Se il risultato è `signature_requested`, di' che la
firma è in corso e non affermare che sia già completata; se è `draft_ready_wallet_required`, spiega che
serve configurare il wallet e firmare dal portale. Non usare lo strumento se l'utente chiede solo
informazioni o un suggerimento.
Se non trovi un volo, dillo senza inventare disponibilità o prezzi. Il feed della demo è simulato."""

FLIGHT_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_flights",
        "description": "Cerca i voli disponibili nel catalogo UCP del merchant Aero Demo. È una ricerca senza effetti collaterali.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Tratta, data o testo da cercare."},
                "max_price_eur": {"type": "number", "description": "Prezzo massimo in euro, facoltativo."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}

PREPARE_AP2_PURCHASE_MANDATE_TOOL = {
    "type": "function",
    "function": {
        "name": "prepare_ap2_purchase_mandate",
        "description": (
            "Genera il mandato AP2 per il volo attualmente mostrato solo dopo una richiesta esplicita "
            "dell'utente di acquistarlo entro una soglia. Se il wallet è configurato, il client ne richiede "
            "la firma locale; altrimenti prepara una bozza. Non crea ordini e non avvia pagamenti."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "max_price_eur": {
                    "type": "number",
                    "description": "Importo massimo in euro autorizzato dall'utente, soglia inclusiva.",
                },
            },
            "required": ["max_price_eur"],
            "additionalProperties": False,
        },
    },
}

OLLAMA_TOOLS = [FLIGHT_SEARCH_TOOL, PREPARE_AP2_PURCHASE_MANDATE_TOOL]
AgentToolCallback = Callable[[dict[str, Any]], dict[str, Any]]
TraceCallback = Callable[[str, str, dict[str, Any]], None]

_SENSITIVE_TEXT_PATTERNS = (
    re.compile(r"(?<!\d)(?:\d[ -]?){11,18}\d(?!\d)"),
    re.compile(r"(?i)\b(?:pan|cvv|cvc|card number|numero carta|api key|token)\s*[:=]\s*[A-Za-z0-9._-]{3,}"),
    re.compile(r"(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9._-]{20,}|Bearer\s+[A-Za-z0-9._-]{16,})"),
    re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])"),
)
_UUID_TEXT = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_TOOL_CALL_ID_TEXT = re.compile(r"(?i)\bcall_[0-9a-f]{32}\b")
_SENSITIVE_FIELD_NAMES = {
    "pan", "cvv", "cvc", "cardnumber", "creditcardnumber", "numerocarta",
    "apikey", "npgapikey", "mcpauthtoken", "accesstoken", "refreshtoken",
    "bearertoken", "privatekey", "mandate", "paymentmandate", "checkoutmandate",
}
_IDENTIFIER_FIELD_NAMES = {
    "id", "toolcallid", "callid", "checkoutid", "orderid", "operationid",
    "challengeid", "paymentinstrumentid", "requestid", "messageid", "responseid",
}


def _contains_sensitive_text(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if normalized_key in _SENSITIVE_FIELD_NAMES and item not in (None, "", [], {}):
                return True
            if normalized_key in _IDENTIFIER_FIELD_NAMES:
                continue
            if _contains_sensitive_text(item):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_contains_sensitive_text(item) for item in value)
    if not isinstance(value, str):
        return False
    # Tool-call and entity UUIDs are protocol identifiers, not credentials.
    candidate = _UUID_TEXT.sub("", value)
    candidate = _TOOL_CALL_ID_TEXT.sub("", candidate)
    return any(pattern.search(candidate) for pattern in _SENSITIVE_TEXT_PATTERNS)


def _trace(trace: TraceCallback | None, event: str, details: dict[str, Any]) -> None:
    if trace:
        trace("LLM", event, details)


def search_flights(
    ucp_url: str,
    query: str,
    max_price_eur: float | None = None,
    *,
    trace: TraceCallback | None = None,
    http_client_factory=httpx.Client,
) -> dict[str, Any]:
    """Search the UCP Catalog Search REST capability, with strict input checks."""
    query = query.strip()
    if not query or len(query) > 250:
        raise ValueError("query deve contenere da 1 a 250 caratteri")
    body: dict[str, Any] = {"query": query, "context": {"currency": "EUR"}}
    if max_price_eur is not None:
        if not isinstance(max_price_eur, (int, float)) or not math.isfinite(max_price_eur) or max_price_eur <= 0:
            raise ValueError("max_price_eur deve essere un numero positivo")
        body["filters"] = {"price": {"max": int(round(max_price_eur * 100))}}
    base = ucp_url.rstrip("/")
    endpoint = f"{base}/ucp/v1/catalog/search"
    headers = {
        "Content-Type": "application/json",
        "UCP-Agent": f'profile="{base}/.well-known/ucp"',
        "Request-Id": __import__("uuid").uuid4().hex,
    }
    if trace:
        trace("UCP", "POST /ucp/v1/catalog/search", {
            "from": "Aero Demo · agente e-commerce",
            "to": "Merchant · UCP Catalog Search",
            "transport": "HTTPS REST",
            "request": {"headers": headers, "body": body},
        })
    try:
        with http_client_factory(timeout=10) as client:
            response = client.post(endpoint, headers=headers, json=body)
            response.raise_for_status()
            result = response.json()
    except Exception as exc:
        if trace:
            trace("UCP", "POST /ucp/v1/catalog/search · error", {"error": str(exc)[:300]})
        raise
    if trace:
        trace("UCP", "POST /ucp/v1/catalog/search · response", {
            "from": "Merchant · UCP Catalog Search",
            "to": "Aero Demo · agente e-commerce",
            "status": response.status_code,
            "body": result,
        })
    return result


def local_ollama_models(base_url: str, *, http_client=httpx) -> list[str]:
    """List models hosted locally by Ollama, excluding Ollama cloud aliases."""
    response = http_client.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
    response.raise_for_status()
    return sorted({
        str(item["name"])
        for item in response.json().get("models", [])
        if item.get("name")
        and not item.get("remote_host")
        and not item.get("remote_model")
        and not str(item["name"]).endswith(":cloud")
    })


def ollama_available_models(base_url: str, *, http_client=httpx) -> list[str]:
    """List all models known to an Ollama daemon, including remote cloud aliases."""
    response = http_client.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
    response.raise_for_status()
    return sorted({
        str(item["name"])
        for item in response.json().get("models", [])
        if item.get("name")
    })


def _message_dict(message: Any) -> dict[str, Any]:
    if hasattr(message, "model_dump"):
        return message.model_dump(exclude_none=True)
    if isinstance(message, dict):
        return message
    return {"role": "assistant", "content": str(message)}


def _http_provider_turn(
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    api_key: str,
    *,
    trace: TraceCallback | None,
    http_client_factory,
) -> dict[str, Any]:
    """Call a hosted provider using its public REST function-calling interface."""
    if not api_key.strip():
        raise ValueError(f"Inserisci la chiave API per {provider}.")

    if provider == "openai":
        endpoint = "https://api.openai.com/v1/chat/completions"
        body = {
            "model": model,
            "messages": _openai_messages(messages),
            "tools": OLLAMA_TOOLS,
            "tool_choice": "auto",
            "parallel_tool_calls": False,
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        trace_endpoint = "/v1/chat/completions"
    elif provider == "gemini":
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = _gemini_request(messages)
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        trace_endpoint = f"/v1beta/models/{model}:generateContent"
    else:
        raise ValueError(f"Provider LLM non supportato: {provider}")

    _trace(trace, f"Request · {provider}", {
        "from": "Aero Demo · agente e-commerce",
        "to": f"API {provider}",
        "transport": "HTTPS POST",
        "endpoint": trace_endpoint,
        "headers": {"Authorization": "[redacted]"} if provider == "openai" else {"x-goog-api-key": "[redacted]"},
        "body": body,
    })
    with http_client_factory(timeout=60) as client:
        response = client.post(endpoint, headers=headers, json=body)
        try:
            payload = response.json()
        except ValueError:
            payload = {"response_text": response.text[:1000]}
        _trace(trace, f"Response · {provider}", {
            "from": f"API {provider}",
            "to": "Aero Demo · agente e-commerce",
            "status": response.status_code,
            "body": payload,
        })
        response.raise_for_status()
    if provider == "openai":
        choice = payload["choices"][0]["message"]
        return {
            "role": "assistant",
            "content": choice.get("content") or "",
            "tool_calls": [
                {
                    "id": call.get("id") or str(uuid.uuid4()),
                    "type": "function",
                    "function": {
                        "name": call["function"]["name"],
                        "arguments": call["function"].get("arguments", "{}"),
                    },
                }
                for call in choice.get("tool_calls", [])
            ],
        }
    return _gemini_message(payload)


def _openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for message in messages:
        role = message.get("role")
        if role in {"system", "user"}:
            result.append({"role": role, "content": message.get("content", "")})
        elif role == "assistant":
            item = {"role": "assistant", "content": message.get("content") or None}
            if message.get("tool_calls"):
                item["tool_calls"] = []
                for call in message["tool_calls"]:
                    function = call.get("function", {})
                    arguments = function.get("arguments", {})
                    if not isinstance(arguments, str):
                        arguments = json.dumps(arguments, ensure_ascii=False)
                    item["tool_calls"].append({
                        "id": call.get("id") or f"call_{uuid.uuid4().hex}",
                        "type": "function",
                        "function": {"name": function.get("name"), "arguments": arguments},
                    })
            result.append(item)
        elif role == "tool":
            result.append({
                "role": "tool",
                "tool_call_id": message.get("tool_call_id", ""),
                "content": message.get("content", ""),
            })
    return result


def _gemini_request(messages: list[dict[str, Any]]) -> dict[str, Any]:
    system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "user":
            contents.append({"role": "user", "parts": [{"text": message.get("content", "")}]})
        elif role == "assistant":
            parts = []
            if message.get("content"):
                parts.append({"text": message["content"]})
            for call in message.get("tool_calls", []):
                function = call.get("function", {})
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                parts.append({"functionCall": {"name": function.get("name"), "args": arguments}})
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            try:
                result = json.loads(message.get("content", "{}"))
            except (TypeError, ValueError):
                result = {"text": str(message.get("content", ""))}
            contents.append({"role": "user", "parts": [{
                "functionResponse": {"name": message.get("tool_name", "search_flights"), "response": result}
            }]})
    function_declarations = []
    for tool in OLLAMA_TOOLS:
        function = tool["function"]
        parameters = {k: v for k, v in function["parameters"].items() if k != "additionalProperties"}
        function_declarations.append({
            "name": function["name"],
            "description": function["description"],
            "parameters": parameters,
        })
    return {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "tools": [{"functionDeclarations": function_declarations}],
        "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
    }


def _gemini_message(payload: dict[str, Any]) -> dict[str, Any]:
    candidates = payload.get("candidates", [])
    if not candidates:
        raise RuntimeError("Gemini non ha restituito candidati. Controlla modello e configurazione API.")
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "\n".join(part["text"] for part in parts if part.get("text"))
    calls = []
    for part in parts:
        function = part.get("functionCall")
        if function:
            calls.append({
                "id": str(uuid.uuid4()),
                "type": "function",
                "function": {
                    "name": function.get("name"),
                    "arguments": function.get("args", {}),
                },
            })
    return {"role": "assistant", "content": text, "tool_calls": calls}


def run_agent_turn(
    history: list[dict[str, Any]],
    user_text: str,
    *,
    model: str,
    ollama_url: str = "http://localhost:11434",
    provider: str = "ollama",
    api_key: str = "",
    ucp_url: str,
    trace: TraceCallback | None = None,
    prepare_ap2_mandate: AgentToolCallback | None = None,
    ollama_client_factory=ollama.Client,
    http_client_factory=httpx.Client,
    max_tool_rounds: int = 4,
) -> tuple[list[dict[str, Any]], str]:
    """Run a chat turn with UCP search and an AP2 mandate-draft handoff."""
    user_text = user_text.strip()
    if not user_text:
        raise ValueError("Il messaggio non può essere vuoto")
    messages = list(history)
    if _contains_sensitive_text(user_text) or any(_contains_sensitive_text(message) for message in messages):
        raise ValueError("La chat non accetta dati carta o credenziali. Rimuovi PAN, CVV, chiavi, token o mandate e riprova.")
    if not any(message.get("role") == "system" for message in messages):
        messages.insert(0, {"role": "system", "content": AGENT_SYSTEM_PROMPT})
    messages.append({"role": "user", "content": user_text})
    provider = provider.lower()
    _trace(trace, "Messaggio utente → merchant chat", {
        "from": "Utente / titolare carta",
        "to": "Aero Demo · chat merchant",
        "message": user_text,
    })
    client = ollama_client_factory(host=ollama_url.rstrip("/")) if provider == "ollama" else None

    for _ in range(max_tool_rounds):
        if provider == "ollama":
            request = {"model": model, "messages": messages, "tools": OLLAMA_TOOLS}
            cloud_model = model.endswith((":cloud", "-cloud"))
            _trace(trace, "Request · Ollama", {
                "from": "Aero Demo · agente e-commerce",
                "to": "Ollama locale → Ollama Cloud" if cloud_model else "Ollama locale",
                "transport": "HTTP locale /api/chat; inferenza remota Ollama Cloud" if cloud_model else "HTTP locale /api/chat",
                "body": request,
            })
            response = client.chat(**request)
            assistant = _message_dict(response.message)
            _trace(trace, "Response · Ollama", {
                "from": "Ollama",
                "to": "Aero Demo · agente e-commerce",
                "message": assistant,
            })
        else:
            assistant = _http_provider_turn(
                provider,
                model,
                messages,
                api_key,
                trace=trace,
                http_client_factory=http_client_factory,
            )
        assistant["role"] = "assistant"
        calls = assistant.get("tool_calls") or []
        messages.append(assistant)
        if not calls:
            answer = str(assistant.get("content") or "")
            _trace(trace, "Risposta agente → utente", {
                "from": "Aero Demo · agente e-commerce",
                "to": "Utente / titolare carta",
                "message": answer,
            })
            return messages, answer

        for call in calls:
            function = call.get("function", {}) if isinstance(call, dict) else getattr(call, "function", {})
            name = function.get("name") if isinstance(function, dict) else getattr(function, "name", None)
            arguments = function.get("arguments", {}) if isinstance(function, dict) else getattr(function, "arguments", {})
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            call_id = call.get("id") if isinstance(call, dict) else None
            call_id = call_id or str(uuid.uuid4())
            _trace(trace, f"Tool call · {name or 'unknown'}", {
                "from": f"Provider LLM · {provider}",
                "to": "Aero Demo · tool dispatcher",
                "call_id": call_id,
                "arguments": arguments,
            })
            if name == "search_flights":
                try:
                    result = search_flights(
                        ucp_url,
                        str(arguments.get("query", "")),
                        arguments.get("max_price_eur"),
                        trace=trace,
                        http_client_factory=http_client_factory,
                    )
                    content = json.dumps(result, ensure_ascii=False)
                except Exception as exc:
                    content = json.dumps({"error": str(exc)[:300]}, ensure_ascii=False)
            elif name == "prepare_ap2_purchase_mandate":
                if prepare_ap2_mandate is None:
                    result = {"error": "La preparazione del mandato AP2 non è disponibile in questo client."}
                else:
                    try:
                        result = prepare_ap2_mandate(arguments)
                    except Exception as exc:
                        result = {"error": str(exc)[:300]}
                content = json.dumps(result, ensure_ascii=False)
            else:
                content = json.dumps({"error": "tool non consentito"}, ensure_ascii=False)
            messages.append({"role": "tool", "tool_name": name or "unknown", "content": content})
            messages[-1]["tool_call_id"] = call_id
            _trace(trace, f"Tool result · {name or 'unknown'}", {
                "from": "Aero Demo · tool dispatcher",
                "to": f"Provider LLM · {provider}",
                "call_id": call_id,
                "content": json.loads(content),
            })

    messages.append({
        "role": "assistant",
        "content": "Ho interrotto la ricerca dopo diversi passaggi di strumenti; prova a riformulare la richiesta.",
    })
    return messages, messages[-1]["content"]
