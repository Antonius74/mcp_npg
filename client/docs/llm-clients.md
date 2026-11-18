# Collegare OpenAI, Gemini, Anthropic e Ollama

Gli esempi in `examples/` usano il function calling del provider ma mantengono il ruolo MCP nel client merchant:

1. il client legge `tools/list` dal server;
2. invia al modello solo schema e descrizione degli strumenti;
3. il modello restituisce nome e argomenti della funzione;
4. il client mostra una conferma per ogni operazione che può modificare pagamenti;
5. dopo l'approvazione il client chiama il server MCP, aggiungendo le credenziali in header;
6. il risultato torna al modello come risultato dello strumento.

La chiave gateway e le credenziali legacy non appaiono nei messaggi al provider. Il client usa prompt nascosti (`getpass`) e non accetta segreti negli argomenti CLI. Per la UI locale Ollama vedere [README client](../README.md).

## Installazione

```bash
cd client
uv sync --extra all
```

Avviare prima il server MCP (istruzioni in [server README](../../server/README.md)); poi impostare il solo URL MCP e le chiavi API del provider LLM richiesto:

```bash
export NPG_MCP_URL="https://mcp.merchant.example/mcp"
export OPENAI_API_KEY="..."       # solo per l'esempio OpenAI
export OPENAI_MODEL="gpt-4.1-mini"
uv run python examples/openai_responses.py
```

Gli esempi chiedono interattivamente token MCP e credenziali gateway. Il token MCP autentica verso il server; la chiave gateway viene inviata al server esclusivamente come `X-NPG-API-Key` per le chiamate MCP.

## OpenAI

La chiamata usa il function calling documentato nelle [guide OpenAI](https://platform.openai.com/docs/guides/function-calling).

```bash
export OPENAI_API_KEY="..."
export OPENAI_MODEL="gpt-4.1-mini"
uv run python examples/openai_responses.py
```

[`examples/openai_responses.py`](../examples/openai_responses.py) usa Responses API function calling. I tool REST che mutano stato richiedono digitare `APPROVE TEST` (o `APPROVE PRODUCTION`) nel terminale client.

## Gemini

Il loop manuale segue la [guida ufficiale Gemini al function calling](https://ai.google.dev/gemini-api/docs/function-calling).

```bash
export GEMINI_API_KEY="..."
export GEMINI_MODEL="gemini-2.5-flash"
uv run --extra gemini python examples/gemini_interactions.py
```

[`examples/gemini_interactions.py`](../examples/gemini_interactions.py) crea dichiarazioni di funzione Gemini dagli schemi MCP e gestisce le function response nel client. Il codice esegue gli strumenti dopo la conferma merchant.

## Anthropic

La conversione `tool_use` / `tool_result` segue la [documentazione Messages API Anthropic](https://docs.anthropic.com/en/docs/build-with-claude/tool-use).

```bash
export ANTHROPIC_API_KEY="..."
export ANTHROPIC_MODEL="claude-sonnet-4-5"
uv run --extra anthropic python examples/anthropic_messages.py
```

[`examples/anthropic_messages.py`](../examples/anthropic_messages.py) converte gli schemi in `input_schema`, elabora i blocchi `tool_use` e restituisce `tool_result` dopo l'approvazione.

## Ollama locale

La gestione di function/tool call segue la [guida ufficiale Ollama](https://docs.ollama.com/capabilities/tool-calling).

```bash
export OLLAMA_URL="http://localhost:11434"
export OLLAMA_MODEL="qwen3"
uv run python examples/ollama_mcp.py
```

[`examples/ollama_mcp.py`](../examples/ollama_mcp.py) interroga il runtime Ollama raggiungibile dal client merchant. Per un modello su un'altra macchina, impostare `OLLAMA_URL` all'indirizzo di quell'istanza. I segreti gateway non vengono mai inviati a Ollama.

## Trasporto MCP personalizzato

Usare [`mcp_runtime.py`](../mcp_runtime.py) per mantenere la stessa separazione in una propria app:

```python
from mcp_runtime import ClientCredentials, call_mcp_tool

credentials = ClientCredentials(
    mcp_url="https://mcp.merchant.example/mcp",
    mcp_auth_token=token_mcp,
    gateway_api_key=chiave_nexi_inserita_nel_client,
    environment="test",
)
result = await call_mcp_tool(credentials, "npg_get_order", {"order_id": "ORDER1001"})
```

Non inserire `gateway_api_key` nei parametri della funzione o nei messaggi LLM. Fornire sempre conferma esplicita per ordini, capture, rimborsi, annulli, addebiti e chiamate REST mutative. Gli strumenti PCI S2S e i pagamenti su contratto memorizzato sono esclusi dai cataloghi dei client di esempio.
