# NPG MCP Client

Questa cartella contiene il **lato merchant/client**: trasporto MCP, inserimento credenziali, esempi di integrazione LLM e una UI Streamlit per provare il server con Ollama.

Il client mantiene la chiave gateway e la invia al server solo nell'header HTTPS `X-NPG-API-Key` quando esegue la chiamata MCP. La chiave non viene aggiunta a prompt, schema o argomenti degli strumenti. Il token MCP (`Authorization: Bearer`) autentica separatamente il client verso il server.

## UI con Ollama locale

Avviare Ollama sulla macchina su cui si esegue la UI; la lista modelli viene letta da `OLLAMA_URL/api/tags`. Se il server Ollama è su un'altra macchina raggiungibile, inserire il suo URL nella barra laterale.

```bash
cd client
uv sync
uv run streamlit run app.py
```

Nella UI inserire URL MCP, token MCP, chiave Nexi e ambiente. Le credenziali restano nei campi della UI e non vengono inviate a Ollama. Caricare gli strumenti e scrivere una richiesta. Le operazioni che modificano pagamenti richiedono conferma esplicita prima della chiamata MCP; produzione mostra un avviso dedicato. Gli strumenti S2S con PAN/CVV e gli addebiti su carta memorizzata sono esclusi dal client LLM.

La UI è pensata per test interattivi. Per deployment merchant, incorporare [mcp_runtime.py](mcp_runtime.py) nell'applicazione e applicare i propri controlli di accesso, approvazione e gestione segreti.

## CLI MCP

```bash
uv run python mcp_client.py
uv run python mcp_client.py npg_get_order '{"order_id":"ORD-1001"}' --environment test
```

Il client chiede i segreti con prompt nascosti; non passarli come argomenti CLI.

## Esempi LLM

Gli esempi implementano tool calling nell'applicazione merchant. OpenAI, Gemini, Anthropic e Ollama ricevono solo schema e argomenti degli strumenti; il codice client esegue poi la chiamata MCP con i propri header. Dettagli e comandi: [docs/llm-clients.md](docs/llm-clients.md).
