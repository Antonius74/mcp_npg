"""Streamlit test console: Ollama proposes tools; the merchant client runs them."""

from __future__ import annotations

import asyncio
import json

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


st.set_page_config(page_title="mcp_npg · test console", page_icon="💳")
st.title("mcp_npg · console di test")
st.caption("Ollama propone gli strumenti. Il client MCP conserva le credenziali e invia le chiamate al server.")

with st.sidebar:
    st.header("Connessioni")
    mcp_url = st.text_input("URL server MCP", "http://127.0.0.1:8082/mcp")
    mcp_token = st.text_input("Token servizio MCP", type="password")
    api_key = st.text_input("Chiave API Nexi", type="password")
    environment = st.selectbox("Ambiente gateway", ["test", "production"])
    st.divider()
    st.caption("Solo per gli strumenti legacy")
    terminal = st.text_input("Terminale", type="password")
    alias = st.text_input("Alias", type="password")
    mac_key = st.text_input("Legacy MAC key", type="password")
    st.divider()
    ollama_url = st.text_input("URL Ollama", "http://localhost:11434")
    model_names: list[str] = []
    try:
        tags = httpx.get(f"{ollama_url.rstrip('/')}/api/tags", timeout=2).json()
        model_names = [item["name"] for item in tags.get("models", [])]
    except Exception:
        st.caption("Ollama non raggiungibile: verifica URL e avvio del servizio.")
    model = st.selectbox("Modello locale", model_names) if model_names else st.text_input("Nome modello Ollama", "qwen3")

credentials = ClientCredentials(
    mcp_url=mcp_url,
    gateway_api_key=api_key,
    mcp_auth_token=mcp_token,
    environment=environment,
    terminal=terminal,
    alias=alias,
    legacy_mac_key=mac_key,
)

if "messages" not in st.session_state:
    st.session_state.messages = []
if "tools" not in st.session_state:
    st.session_state.tools = []
if "pending" not in st.session_state:
    st.session_state.pending = None

if st.button("Carica strumenti MCP"):
    try:
        catalog = asyncio.run(list_mcp_tools(credentials))
        st.session_state.tools = [
            {"type": "function", "function": {
                "name": tool.name,
                "description": tool.description or "Operazione gateway NPG",
                "parameters": tool.inputSchema,
            }}
            for tool in catalog.tools if tool.name not in NEVER_EXPOSE_TO_LLM
        ]
        st.success(f"Caricati {len(st.session_state.tools)} strumenti (gli strumenti PCI/ricorrenti sono esclusi).")
    except Exception as exc:
        st.error(f"Impossibile leggere il catalogo MCP: {exc}")

for item in st.session_state.messages:
    display_role = item["role"] if item["role"] in {"user", "assistant"} else "assistant"
    with st.chat_message(display_role):
        label = "Risultato strumento" if item["role"] == "tool" else item["role"].capitalize()
        st.markdown(f"**{label}:**\n\n{item['content']}")

def run_model() -> None:
    """Run Ollama until it answers or proposes a write needing approval."""
    client = ollama.Client(host=ollama_url)
    for _ in range(8):
        response = client.chat(model=model, messages=st.session_state.messages, tools=st.session_state.tools)
        msg = response.message
        calls = msg.tool_calls or []
        stored = msg.model_dump(exclude_none=True)
        if calls:
            stored["tool_calls"] = [calls[0].model_dump(exclude_none=True)]
        st.session_state.messages.append(stored)
        if not calls:
            return
        # Process one call at a time so each mutation has its own visible approval.
        call = calls[0]
        name, arguments = call.function.name, dict(call.function.arguments or {})
        if name in NEVER_EXPOSE_TO_LLM:
            st.session_state.messages.append({"role": "tool", "tool_name": name, "content": "Tool non disponibile dal client LLM."})
            continue
        if not is_read_only(name, arguments):
            st.session_state.pending = {"name": name, "arguments": arguments}
            return
        result = asyncio.run(call_mcp_tool(credentials, name, arguments))
        st.session_state.messages.append({"role": "tool", "tool_name": name, "content": result_text(result, credentials)})
    st.session_state.messages.append({"role": "assistant", "content": "Interrotto dopo 8 passaggi di strumenti."})

if prompt := st.chat_input("Prova una richiesta, ad esempio: leggi l’ordine ORDER1001"):
    if not st.session_state.tools:
        st.error("Prima carica gli strumenti MCP.")
    else:
        st.session_state.messages.append({"role": "user", "content": prompt})
        try:
            run_model()
        except Exception as exc:
            st.session_state.messages.append({"role": "assistant", "content": f"Errore: {exc}"})
        st.rerun()

pending = st.session_state.pending
if pending:
    st.warning(f"Chiamata proposta: `{pending['name']}` · ambiente `{environment}`")
    st.code(json.dumps(pending["arguments"], ensure_ascii=False, indent=2), language="json")
    if environment == "production":
        st.error("Ambiente produzione: controlla importo, ordine e impatto prima di autorizzare.")
    col_approve, col_reject = st.columns(2)
    if col_approve.button("Approva ed esegui", type="primary"):
        try:
            result = asyncio.run(call_mcp_tool(credentials, pending["name"], pending["arguments"]))
            st.session_state.messages.append({"role": "tool", "tool_name": pending["name"], "content": result_text(result, credentials)})
            st.session_state.pending = None
            run_model()
        except Exception as exc:
            st.session_state.messages.append({"role": "assistant", "content": f"Errore chiamata MCP: {exc}"})
            st.session_state.pending = None
        st.rerun()
    if col_reject.button("Rifiuta"):
        st.session_state.messages.append({"role": "tool", "tool_name": pending["name"], "content": "Operatore ha rifiutato la chiamata."})
        st.session_state.pending = None
        try:
            run_model()
        except Exception as exc:
            st.session_state.messages.append({"role": "assistant", "content": f"Errore Ollama: {exc}"})
        st.rerun()

if st.button("Nuova conversazione"):
    st.session_state.messages = []
    st.session_state.pending = None
    st.rerun()
