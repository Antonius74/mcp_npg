"""Local merchant console: Ollama proposes NPG tools; the client invokes MCP."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re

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
    "Avvia un pagamento Server-to-Server di test per EUR 1,00, order ID DEMO001, "
    "descrizione Ordine demo. Usa acquisizione implicita e completa il 3DS prima del pay."
)
S2S_MODE = "S2S · carta test"
REST_MODE = "REST · Nexi API Key"
LEGACY_MODE = "Legacy · terminali esistenti"
S2S_LLM_TOOL = {
    "type": "function",
    "function": {
        "name": "npg_s2s_init",
        "description": (
            "Propone un pagamento S2S di test. I dati carta sono inseriti separatamente "
            "nel client e non sono disponibili al modello."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "ID univoco ordine, max 27 caratteri."},
                "amount": {"type": "string", "description": "Importo in unità minori: EUR 1,00 = 100."},
                "currency": {"type": "string", "description": "Valuta ISO 4217, ad esempio EUR."},
                "description": {"type": "string", "description": "Descrizione breve dell'ordine."},
                "capture_type": {"type": "string", "enum": ["IMPLICIT", "EXPLICIT"]},
            },
            "required": ["order_id", "amount", "currency"],
            "additionalProperties": False,
        },
    },
}
S2S_SAFE_ARGUMENTS = {"order_id", "amount", "currency", "description", "capture_type"}
S2S_CARD_KEYS = ("s2s_pan", "s2s_expiry", "s2s_cvv")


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
    if mode == S2S_MODE:
        if not any(tool.name == "npg_s2s_init" for tool in catalog.tools):
            raise RuntimeError(
                "Il server non espone npg_s2s_init. Abilita NPG_ENABLE_PCI_TOOLS=true "
                "solo sul server di test isolato e riavvialo."
            )
        # Never send the server's PAN/CVV schema to Ollama. Card data is injected
        # by this client only after the merchant approves the safe proposal.
        return [S2S_LLM_TOOL]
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


def tool_payload(result: object) -> dict:
    """Decode a JSON MCP tool result into a dict when possible."""
    text = "\n".join(
        item.text for item in result.content if getattr(item, "text", None)
    )
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return {"message": text}
    return value if isinstance(value, dict) else {"result": value}


def s2s_llm_summary(result: object) -> str:
    """Keep the 3DS URL and any payment detail out of Ollama's tool history."""
    data = tool_payload(result)
    operation = data.get("operation", data)
    operation_id = operation.get("operationId")
    three_ds_url = operation.get("threeDSAuthUrl")
    st.session_state.s2s_operation_id = operation_id or ""
    st.session_state.s2s_three_ds_url = three_ds_url or ""
    st.session_state.s2s_context_fingerprint = st.session_state.get("active_s2s_fingerprint", "")
    return json.dumps({
        "operationId": operation_id,
        "threeDSRequired": bool(three_ds_url),
        "result": operation.get("operationResult") or operation.get("status"),
        "nextStep": "Complete the cardholder 3DS step in the merchant browser before calling pay.",
    })


def prompt_contains_card_number(prompt: str) -> bool:
    """Reject PAN-shaped number sequences before they can be sent to Ollama."""
    return bool(re.search(r"(?<!\d)(?:\d[ -]?){11,18}\d(?!\d)", prompt))


def run_model(
    credentials: ClientCredentials,
    model: str,
    ollama_url: str,
    mode: str,
    s2s_card: dict[str, str] | None = None,
) -> None:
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
        is_safe_s2s_proposal = mode == S2S_MODE and name == "npg_s2s_init"
        if name in NEVER_EXPOSE_TO_LLM and not is_safe_s2s_proposal:
            st.session_state.messages.append({
                "role": "tool",
                "tool_name": name,
                "content": "Questo strumento è escluso dall'interfaccia LLM.",
            })
            continue
        if is_safe_s2s_proposal:
            unexpected = set(arguments) - S2S_SAFE_ARGUMENTS
            if unexpected:
                st.session_state.messages.append({
                    "role": "tool",
                    "tool_name": name,
                    "content": "Proposta rifiutata: il modello ha incluso campi non consentiti.",
                })
                continue
            arguments = {key: value for key, value in arguments.items() if key in S2S_SAFE_ARGUMENTS}
        if not is_read_only(name, arguments):
            st.session_state.pending = {
                "name": name,
                "arguments": arguments,
                "fingerprint": approval_fingerprint(credentials, mode),
            }
            if is_safe_s2s_proposal:
                st.session_state.active_s2s_fingerprint = approval_fingerprint(credentials, mode)
            return

        result = asyncio.run(call_mcp_tool(credentials, name, arguments))
        content = s2s_llm_summary(result) if is_safe_s2s_proposal else result_text(result, credentials)
        st.session_state.messages.append({
            "role": "tool",
            "tool_name": name,
            "content": content,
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
for key, default in (
    ("s2s_operation_id", ""),
    ("s2s_three_ds_url", ""),
    ("s2s_context_fingerprint", ""),
    ("s2s_final_result", ""),
):
    if key not in st.session_state:
        st.session_state[key] = default
if st.session_state.pop("_clear_s2s_card", False):
    # Clear card inputs before recreating their widgets on the rerun.
    for card_key in S2S_CARD_KEYS:
        st.session_state[card_key] = ""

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
        mode = st.selectbox(
            "Flusso di pagamento",
            [S2S_MODE, REST_MODE, LEGACY_MODE],
            key="credential_mode_v2",
        )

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

    s2s_card: dict[str, str] = {}
    if mode in {REST_MODE, S2S_MODE}:
        api_key = st.text_input(
            "Chiave API Nexi (X-Api-Key)",
            type="password",
            help="Inserita nel client e inviata al server MCP solo nell'header della chiamata.",
        )
        terminal = alias = mac_key = ""
        if mode == S2S_MODE:
            st.warning(
                "Questa modalità usa un tool PCI del server. Abilita NPG_ENABLE_PCI_TOOLS=true "
                "solo sul server sandbox dedicato: il tool raw sarà disponibile a tutti i client MCP autenticati."
            )
            with st.container(border=True):
                st.markdown("**Carta di test · resta nel client e non viene inviata a Ollama**")
                st.caption(
                    "Inserisci solo una carta sandbox. Il client aggiunge questi campi alla chiamata MCP "
                    "dopo la proposta e l'approvazione del pagamento."
                )
                card_disabled = st.session_state.pending is not None
                card_a, card_b, card_c = st.columns([2, 1, 1])
                with card_a:
                    s2s_card["pan"] = st.text_input(
                        "PAN test",
                        type="password",
                        key="s2s_pan",
                        disabled=card_disabled,
                    ).strip()
                with card_b:
                    s2s_card["expiry_date"] = st.text_input(
                        "Scadenza (MMYY)",
                        type="password",
                        key="s2s_expiry",
                        disabled=card_disabled,
                    ).strip()
                with card_c:
                    s2s_card["cvv"] = st.text_input(
                        "CVV test",
                        type="password",
                        key="s2s_cvv",
                        disabled=card_disabled,
                    ).strip()
            st.caption("S2S carta è limitato al Collaudo in questa console; dopo init, il browser del titolare completa il 3DS prima del pay.")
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
    prompt = st.text_area("Prompt", value=DEFAULT_PROMPT, height=120, key="request_prompt_v2")
    if mode == S2S_MODE:
        card_values_valid = (
            s2s_card.get("pan", "").isdigit()
            and 12 <= len(s2s_card.get("pan", "")) <= 19
            and s2s_card.get("expiry_date", "").isdigit()
            and len(s2s_card.get("expiry_date", "")) in {4, 5}
            and (not s2s_card.get("cvv") or (s2s_card["cvv"].isdigit() and len(s2s_card["cvv"]) in {3, 4}))
        )
        has_gateway_credentials = bool(api_key.strip()) and card_values_valid
        s2s_environment_valid = environment == "test"
    elif mode == REST_MODE:
        has_gateway_credentials = bool(api_key.strip())
        s2s_environment_valid = True
    else:
        has_gateway_credentials = bool(terminal.strip() and alias.strip() and mac_key.strip())
        s2s_environment_valid = True
    ready = bool(
        mcp_url.strip()
        and mcp_token.strip()
        and has_gateway_credentials
        and model.strip()
        and not model_error
        and s2s_environment_valid
    )
    run_col, status_col = st.columns([1, 4])
    with run_col:
        run_clicked = st.button("Run with Ollama", type="primary", disabled=not ready or not prompt.strip(), use_container_width=True)
    with status_col:
        if not mcp_token.strip():
            st.caption("Inserisci il token del servizio MCP.")
        elif mode == S2S_MODE and environment != "test":
            st.caption("La chiamata S2S con carta dalla console è consentita solo in Collaudo.")
        elif mode == S2S_MODE and not has_gateway_credentials:
            st.caption("Inserisci la chiave API Nexi e dati validi di una carta sandbox.")
        elif not has_gateway_credentials:
            st.caption("Mancano le credenziali della modalità selezionata.")
        elif model_error:
            st.caption("Ollama non risponde all'URL indicato.")
        else:
            st.caption("Pronto a inviare la richiesta al modello selezionato.")

    if run_clicked:
        try:
            if prompt_contains_card_number(prompt):
                raise ValueError(
                    "Non inserire PAN nel prompt. Usa i campi carta del client nella modalità S2S test."
                )
            with st.spinner("Connessione al server MCP e caricamento strumenti…"):
                tools = visible_tools(credentials, mode)
            if not tools:
                raise RuntimeError("Il server non ha restituito strumenti disponibili per la modalità selezionata.")
            st.session_state.tools = tools
            st.session_state.tool_mode = mode
            st.session_state.messages = [{"role": "user", "content": prompt.strip()}]
            st.session_state.pending = None
            run_model(credentials, model, ollama_url, mode, s2s_card)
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
            approved_arguments = dict(pending["arguments"])
            is_s2s_init = mode == S2S_MODE and pending["name"] == "npg_s2s_init"
            if is_s2s_init:
                approved_arguments.update({
                    "environment": "test",
                    "amount": str(approved_arguments.get("amount", "")),
                    "pan": s2s_card["pan"],
                    "expiry_date": s2s_card["expiry_date"],
                    **({"cvv": s2s_card["cvv"]} if s2s_card.get("cvv") else {}),
                })
            result = asyncio.run(call_mcp_tool(credentials, pending["name"], approved_arguments))
            if result.isError:
                raise RuntimeError(result_text(result, credentials))
            if is_s2s_init:
                safe_summary = s2s_llm_summary(result)
                st.session_state.s2s_context_fingerprint = approval_fingerprint(credentials, S2S_MODE)
                st.session_state.messages.append({
                    "role": "tool",
                    "tool_name": "npg_s2s_init",
                    "content": safe_summary,
                })
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": (
                        "Inizializzazione S2S completata. Se è richiesto 3DS, apri il collegamento "
                        "mostrato qui sotto e completa il passaggio nel browser; poi usa il pulsante pay."
                    ),
                })
                st.session_state._clear_s2s_card = True
            else:
                st.session_state.messages.append({
                    "role": "tool",
                    "tool_name": pending["name"],
                    "content": result_text(result, credentials),
                })
            st.session_state.pending = None
            st.session_state.notice = "Chiamata MCP completata."
            if not is_s2s_init:
                run_model(credentials, model, ollama_url, mode, s2s_card)
                st.session_state.notice = "In attesa della tua approvazione." if st.session_state.pending else "Richiesta completata."
        except Exception as exc:
            st.session_state.notice = f"Errore chiamata MCP: {exc}"
            st.session_state.pending = None
            if mode == S2S_MODE:
                st.session_state._clear_s2s_card = True
        st.rerun()
    if reject_col.button("Rifiuta", key="reject_tool"):
        st.session_state.messages.append({
            "role": "tool",
            "tool_name": pending["name"],
            "content": "Operatore ha rifiutato la chiamata.",
        })
        st.session_state.pending = None
        if mode == S2S_MODE:
            st.session_state._clear_s2s_card = True
        st.session_state.notice = "Chiamata rifiutata; il modello può proseguire senza eseguire l'operazione."
        if mode != S2S_MODE:
            try:
                run_model(credentials, model, ollama_url, mode)
            except Exception as exc:
                st.session_state.notice = f"Errore Ollama: {exc}"
        st.rerun()

if st.session_state.s2s_operation_id:
    with st.container(border=True):
        st.subheader("Pagamento S2S · 3DS e completamento")
        st.caption(f"Operation ID: {st.session_state.s2s_operation_id} · Ambiente: Collaudo")
        if st.session_state.s2s_three_ds_url:
            st.markdown("L'URL di autenticazione è mostrato solo al merchant, non a Ollama.")
            st.link_button("Apri il passaggio 3DS", st.session_state.s2s_three_ds_url)
            st.caption("Dopo che il titolare ha completato 3DS ed è tornato al merchant, puoi completare il pagamento.")
        context_matches = (
            mode == S2S_MODE
            and environment == "test"
            and st.session_state.s2s_context_fingerprint == approval_fingerprint(credentials, S2S_MODE)
        )
        if not context_matches:
            st.warning("Server o credenziali diversi da quelli dell'inizializzazione S2S; ripristinali per proseguire.")
        if st.button("Completa pagamento dopo 3DS", type="primary", disabled=not context_matches, key="s2s_pay"):
            try:
                result = asyncio.run(call_mcp_tool(credentials, "npg_s2s_pay", {
                    "environment": "test",
                    "operation_id": st.session_state.s2s_operation_id,
                    "idempotency_key": f"NPG-{st.session_state.s2s_operation_id}",
                }))
                if result.isError:
                    raise RuntimeError(result_text(result, credentials))
                data = tool_payload(result)
                operation = data.get("operation", data)
                status = operation.get("operationResult") or operation.get("status") or "Risposta ricevuta"
                st.session_state.s2s_final_result = str(status)
                st.session_state.messages.append({
                    "role": "tool",
                    "tool_name": "npg_s2s_pay",
                    "content": f"Pagamento completato; esito gateway: {status}.",
                })
                st.session_state.s2s_operation_id = ""
                st.session_state.s2s_three_ds_url = ""
                st.session_state.s2s_context_fingerprint = ""
                st.session_state.notice = f"S2S pay completato: {status}."
            except Exception as exc:
                st.session_state.notice = f"Errore S2S pay: {exc}"
            st.rerun()

with st.expander("Percorsi d'integrazione disponibili"):
    st.markdown(
        "Il trasporto MCP è Streamable HTTP su `/mcp`. Seleziona REST per ordini, HPP, "
        "Pay-by-Link, Build e API REST abilitate; seleziona Legacy per Simple Payment, "
        "Back Office e verifica MAC. Le operazioni mutative richiedono approvazione. "
        "In S2S, Ollama riceve solo i campi dell'ordine: PAN/CVV sono inseriti qui nel client "
        "e aggiunti alla chiamata MCP solo dopo approvazione. Il tool S2S raw non è esposto al modello. "
        "L'addebito su contratto memorizzato resta escluso dalla console LLM."
    )

if st.button("Nuova conversazione", key="new_conversation"):
    st.session_state.messages = []
    st.session_state.pending = None
    st.session_state._clear_s2s_card = True
    st.session_state.notice = "Pronto. Usa le credenziali e l'ambiente di test del merchant."
    st.rerun()
