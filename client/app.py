"""Local merchant console: Ollama proposes NPG tools; the client invokes MCP."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os

import httpx
import ollama
import streamlit as st

from mcp_runtime import (
    NEVER_EXPOSE_TO_LLM,
    ClientCredentials,
    call_mcp_tool,
    is_read_only,
    list_mcp_tools,
    result_text,
)


DEFAULT_PROMPT = (
    "Crea un ordine Hosted Payment Page di test per EUR 1,00, order ID DEMO001. "
    "Descrizione: Ordine demo. Usa notification URL https://merchant.example/npg/notify, "
    "return URL https://merchant.example/npg/return e cancel URL "
    "https://merchant.example/npg/cancel."
)
REST_MODE = "REST · Nexi API Key"
LEGACY_MODE = "Legacy · terminali esistenti"


@st.cache_data(ttl=15, show_spinner=False)
def ollama_models(base_url: str) -> tuple[list[str], str]:
    """Return models reachable from this client and an optional connection error."""
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
        response.raise_for_status()
        names = [item["name"] for item in response.json().get("models", [])]
        return names, ""
    except Exception as exc:
        return [], str(exc)


def visible_tools(credentials: ClientCredentials, mode: str) -> list[dict]:
    """Load only the credential family selected by the merchant."""
    catalog = asyncio.run(list_mcp_tools(credentials))
    result = []
    for tool in catalog.tools:
        name = tool.name
        if name in NEVER_EXPOSE_TO_LLM:
            continue
        if mode == REST_MODE and name.startswith("npg_legacy_"):
            continue
        if mode == LEGACY_MODE and not name.startswith("npg_legacy_"):
            continue
        result.append({
            "type": "function",
            "function": {
                "name": name,
                "description": tool.description or "Operazione gateway NPG",
                "parameters": tool.inputSchema,
            },
        })
    return result


def approval_fingerprint(credentials: ClientCredentials, mode: str) -> str:
    """Bind an approval to the endpoint, environment, credential mode and headers."""
    payload = {
        "url": credentials.mcp_url,
        "environment": credentials.environment,
        "mode": mode,
        "headers": credentials.headers(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def run_model(credentials: ClientCredentials, model: str, ollama_url: str, mode: str) -> None:
    """Run Ollama until it answers or proposes a mutating call for approval."""
    client = ollama.Client(host=ollama_url)
    for _ in range(8):
        response = client.chat(
            model=model,
            messages=st.session_state.messages,
            tools=st.session_state.tools,
        )
        message = response.message
        calls = message.tool_calls or []
        stored = message.model_dump(exclude_none=True)
        if calls:
            # Execute one proposal at a time so each write has its own approval.
            stored["tool_calls"] = [calls[0].model_dump(exclude_none=True)]
        st.session_state.messages.append(stored)
        if not calls:
            return

        call = calls[0]
        name = call.function.name
        arguments = dict(call.function.arguments or {})
        if name in NEVER_EXPOSE_TO_LLM:
            st.session_state.messages.append({
                "role": "tool",
                "tool_name": name,
                "content": "Questo strumento è escluso dall'interfaccia LLM.",
            })
            continue
        if not is_read_only(name, arguments):
            st.session_state.pending = {
                "name": name,
                "arguments": arguments,
                "fingerprint": approval_fingerprint(credentials, mode),
            }
            return

        result = asyncio.run(call_mcp_tool(credentials, name, arguments))
        st.session_state.messages.append({
            "role": "tool",
            "tool_name": name,
            "content": result_text(result, credentials),
        })
    st.session_state.messages.append({
        "role": "assistant",
        "content": "Interrotto dopo 8 passaggi di strumenti.",
    })


st.set_page_config(page_title="mcp_npg · console merchant", page_icon="💳", layout="wide")
st.markdown(
    """
    <style>
    .block-container {max-width: 1120px; padding-top: 2rem;}
    .eyebrow {font-size: .74rem; letter-spacing: .16em; font-weight: 700; color: #456784;}
    .subtle {color: #687887; font-size: .9rem;}
    </style>
    """,
    unsafe_allow_html=True,
)
st.markdown('<div class="eyebrow">CLIENT MCP · CONSOLE LOCALE</div>', unsafe_allow_html=True)
title_col, badge_col = st.columns([5, 1])
with title_col:
    st.title("NPG MCP Client")
    st.caption("La console usa Ollama e invoca gli strumenti esposti dal server MCP.")
with badge_col:
    badge = "TEST FIRST" if st.session_state.get("environment", "Collaudo") == "Collaudo" else "AMBIENTE LIVE"
    badge_color = "#e6f3ed" if badge == "TEST FIRST" else "#fff1e8"
    text_color = "#24654a" if badge == "TEST FIRST" else "#a14620"
    st.markdown(
        f"<div style='display:inline-block;margin-top:1.3rem;padding:.45rem .8rem;"
        f"border-radius:999px;background:{badge_color};color:{text_color};font-size:.75rem;"
        f"font-weight:700;letter-spacing:.04em'>{badge}</div>",
        unsafe_allow_html=True,
    )

if "messages" not in st.session_state:
    st.session_state.messages = []
if "tools" not in st.session_state:
    st.session_state.tools = []
if "tool_mode" not in st.session_state:
    st.session_state.tool_mode = ""
if "pending" not in st.session_state:
    st.session_state.pending = None
if "notice" not in st.session_state:
    st.session_state.notice = "Pronto. Usa le credenziali e l'ambiente di test del merchant."

with st.container(border=True):
    st.subheader("Client → Server MCP")
    st.markdown(
        "<span class='subtle'>Il server MCP inoltra le chiamate a Nexi. "
        "Questa console mantiene le credenziali e la connessione Ollama nel client.</span>",
        unsafe_allow_html=True,
    )

    top_left, top_right = st.columns([1.2, 1])
    with top_left:
        environment_label = st.selectbox("Ambiente", ["Collaudo", "Produzione"], key="environment")
        environment = "test" if environment_label == "Collaudo" else "production"
    with top_right:
        mode = st.selectbox("Modalità credenziali", [REST_MODE, LEGACY_MODE], key="credential_mode")

    mcp_url = st.text_input(
        "Server MCP · endpoint",
        value=os.getenv("NPG_MCP_URL", "http://127.0.0.1:8082/mcp"),
        help="URL del server NPG, incluso il percorso /mcp.",
    )
    mcp_token = st.text_input("Token servizio MCP", type="password")
    st.caption(
        "Il bearer token autentica il client verso questo server MCP; non è una credenziale Nexi. "
        "Per le API Nexi correnti la credenziale gateway è la chiave X-Api-Key."
    )

    if mode == REST_MODE:
        api_key = st.text_input("Chiave API Nexi (X-Api-Key)", type="password", help="Inserita nel client e inviata al server MCP solo nell'header della chiamata.")
        terminal = alias = mac_key = ""
    else:
        st.warning(
            "Compatibilità con specifiche legacy per terminali già attivi. Nexi marca le specifiche precedenti come deprecate e non attiva nuovi terminali con queste specifiche."
        )
        st.markdown("[Specifiche Nexi precedenti](https://developer.nexi.it/en/altro-/specifiche-precedenti)")
        api_key = ""
        legacy_a, legacy_b = st.columns(2)
        with legacy_a:
            terminal = st.text_input("Terminale merchant", type="password")
            alias = st.text_input("Alias Nexi", type="password")
        with legacy_b:
            mac_key = st.text_input("Chiave MAC", type="password", help="Resta nel client e viene inviata solo nell'header della richiesta MCP.")

    ollama_a, ollama_b = st.columns([1.2, 1])
    with ollama_a:
        ollama_url = st.text_input("Ollama URL", value=os.getenv("OLLAMA_URL", "http://localhost:11434"))
    models, model_error = ollama_models(ollama_url)
    with ollama_b:
        if models:
            model = st.selectbox("Modello Ollama", models, index=0, key="ollama_model")
        else:
            model = st.text_input("Modello Ollama", value=os.getenv("OLLAMA_MODEL", "qwen3"))
    if model_error:
        st.caption("Ollama non raggiungibile: controlla l'URL e che il servizio sia avviato.")
    st.caption(
        "Le credenziali vengono inserite nel client e non sono salvate. Se il client gira in Docker, "
        "usa `host.docker.internal` per raggiungere Ollama sul computer host. "
        "È visibile al modello solo il tipo di servizio selezionato."
    )

credentials = ClientCredentials(
    mcp_url=mcp_url.strip(),
    gateway_api_key=api_key,
    mcp_auth_token=mcp_token,
    environment=environment,
    terminal=terminal,
    alias=alias,
    legacy_mac_key=mac_key,
)

with st.container(border=True):
    st.subheader("Esegui una richiesta end-to-end")
    prompt = st.text_area("Prompt", value=DEFAULT_PROMPT, height=120, key="request_prompt")
    has_gateway_credentials = bool(api_key.strip()) if mode == REST_MODE else bool(
        terminal.strip() and alias.strip() and mac_key.strip()
    )
    ready = bool(mcp_url.strip() and mcp_token.strip() and has_gateway_credentials and model.strip() and not model_error)
    run_col, status_col = st.columns([1, 4])
    with run_col:
        run_clicked = st.button("Run with Ollama", type="primary", disabled=not ready or not prompt.strip(), use_container_width=True)
    with status_col:
        if not mcp_token.strip():
            st.caption("Inserisci il token del servizio MCP.")
        elif not has_gateway_credentials:
            st.caption("Mancano le credenziali della modalità selezionata.")
        elif model_error:
            st.caption("Ollama non risponde all'URL indicato.")
        else:
            st.caption("Pronto a inviare la richiesta al modello selezionato.")

    if run_clicked:
        try:
            with st.spinner("Connessione al server MCP e caricamento strumenti…"):
                tools = visible_tools(credentials, mode)
            if not tools:
                raise RuntimeError("Il server non ha restituito strumenti disponibili per la modalità selezionata.")
            st.session_state.tools = tools
            st.session_state.tool_mode = mode
            st.session_state.messages = [{"role": "user", "content": prompt.strip()}]
            st.session_state.pending = None
            run_model(credentials, model, ollama_url, mode)
            st.session_state.notice = "In attesa della tua approvazione." if st.session_state.pending else "Richiesta completata."
        except Exception as exc:
            st.session_state.notice = f"Errore: {exc}"

    st.markdown("#### Risposta dell'assistente e strumenti")
    if st.session_state.notice:
        st.info(st.session_state.notice)
    if st.session_state.tools:
        st.caption(f"{len(st.session_state.tools)} strumenti caricati · {st.session_state.tool_mode}")
    for item in st.session_state.messages:
        if item["role"] == "user":
            label, content = "Merchant", item.get("content", "")
        elif item["role"] == "assistant":
            label, content = "Assistente", item.get("content", "") or "Proposta di chiamata strumento"
        else:
            label = f"Risposta strumento · {item.get('tool_name', '')}"
            content = item.get("content", "")
        with st.chat_message("user" if item["role"] == "user" else "assistant"):
            st.markdown(f"**{label}**")
            st.write(content)

pending = st.session_state.pending
if pending:
    approval_matches = pending.get("fingerprint") == approval_fingerprint(credentials, mode)
    if not approval_matches:
        st.error("Configurazione cambiata dopo la proposta. Rifiuta la chiamata e invia di nuovo la richiesta con le credenziali corrette.")
    st.warning(f"Chiamata proposta: `{pending['name']}` · ambiente `{environment_label}`")
    st.json(pending["arguments"])
    if environment == "production":
        st.error("Ambiente produzione: verifica ordine, importo e impatto prima di autorizzare.")
    approve_col, reject_col = st.columns(2)
    if approve_col.button("Approva ed esegui", type="primary", key="approve_tool", disabled=not approval_matches):
        try:
            result = asyncio.run(call_mcp_tool(credentials, pending["name"], pending["arguments"]))
            st.session_state.messages.append({
                "role": "tool",
                "tool_name": pending["name"],
                "content": result_text(result, credentials),
            })
            st.session_state.pending = None
            st.session_state.notice = "Chiamata MCP completata."
            run_model(credentials, model, ollama_url, mode)
            st.session_state.notice = "In attesa della tua approvazione." if st.session_state.pending else "Richiesta completata."
        except Exception as exc:
            st.session_state.notice = f"Errore chiamata MCP: {exc}"
            st.session_state.pending = None
        st.rerun()
    if reject_col.button("Rifiuta", key="reject_tool"):
        st.session_state.messages.append({
            "role": "tool",
            "tool_name": pending["name"],
            "content": "Operatore ha rifiutato la chiamata.",
        })
        st.session_state.pending = None
        st.session_state.notice = "Chiamata rifiutata; il modello può proseguire senza eseguire l'operazione."
        try:
            run_model(credentials, model, ollama_url, mode)
        except Exception as exc:
            st.session_state.notice = f"Errore Ollama: {exc}"
        st.rerun()

with st.expander("Percorsi d'integrazione disponibili"):
    st.markdown(
        "Il trasporto MCP è Streamable HTTP su `/mcp`. Seleziona REST per ordini, HPP, "
        "Pay-by-Link, Build e API REST abilitate; seleziona Legacy per Simple Payment, "
        "Back Office e verifica MAC. Le operazioni mutative richiedono approvazione. "
        "Gli strumenti S2S con PAN/CVV e l'addebito su contratto memorizzato sono esclusi "
        "dalla console LLM."
    )

if st.button("Nuova conversazione", key="new_conversation"):
    st.session_state.messages = []
    st.session_state.pending = None
    st.session_state.notice = "Pronto. Usa le credenziali e l'ambiente di test del merchant."
    st.rerun()
