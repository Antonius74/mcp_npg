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
export OPENAI_MODEL="gpt-6.2-sol"
uv run python examples/openai_responses.py
```

Gli esempi chiedono interattivamente token MCP e credenziali gateway. Il token MCP autentica verso il server; la chiave gateway viene inviata al server esclusivamente come `X-NPG-API-Key` per le chiamate MCP.

## OpenAI

La chiamata usa il function calling documentato nelle [guide OpenAI](https://platform.openai.com/docs/guides/function-calling).

```bash
export OPENAI_API_KEY="..."
export OPENAI_MODEL="gpt-6.2-sol"
uv run python examples/openai_responses.py
```

[`examples/openai_responses.py`](../examples/openai_responses.py) usa Responses API function calling. I tool REST che mutano stato richiedono digitare `APPROVE TEST` (o `APPROVE PRODUCTION`) nel terminale client.

## Gemini

Il loop manuale usa la Interactions API; il function calling è descritto nella [guida ufficiale Gemini al function calling](https://ai.google.dev/gemini-api/docs/function-calling).

```bash
export GEMINI_API_KEY="..."
export GEMINI_MODEL="gemini-4-hydrogen"
uv run --extra gemini python examples/gemini_interactions.py
```

[`examples/gemini_interactions.py`](../examples/gemini_interactions.py) usa la Gemini Interactions API, deriva le dichiarazioni dagli schemi MCP e rimanda i function result al modello dal client. Il codice esegue gli strumenti dopo la conferma merchant.

## Anthropic

La conversione `tool_use` / `tool_result` segue la [documentazione Messages API Anthropic](https://docs.anthropic.com/en/docs/build-with-claude/tool-use).

```bash
export ANTHROPIC_API_KEY="..."
export ANTHROPIC_MODEL="claude-sonnet-5"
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

## Snippet Python per i client LLM

Questi estratti mostrano il ciclo essenziale. Usano `examples/common.py` per leggere le credenziali dal terminale, scoprire gli strumenti MCP e approvare le mutazioni. Il codice completo ed eseguibile, con import, limiti di iterazione e gestione dei risultati, è in [`examples/`](../examples/).

In comune ai quattro esempi:

```python
import json
import os
from examples.common import catalog, credentials, execute, schemas

merchant = credentials()             # prompt nascosti; chiave gateway resta nel client
mcp_tools = schemas(catalog(merchant))
request = input("Richiesta: ")
```

### OpenAI Responses

```python
from openai import OpenAI

functions = [
    {"type": "function", "name": t["function"]["name"],
     "description": t["function"]["description"],
     "parameters": t["function"]["parameters"], "strict": False}
    for t in mcp_tools
]
client = OpenAI()
response = client.responses.create(model="gpt-6.2-sol", input=request, tools=functions)
for _ in range(8):
    calls = [step for step in response.output if step.type == "function_call"]
    if not calls:
        print(response.output_text)
        break
    next_input = list(response.output)
    for call in calls:
        result = execute(merchant, call.name, json.loads(call.arguments))
        next_input.append({"type": "function_call_output", "call_id": call.call_id, "output": result})
    response = client.responses.create(model="gpt-6.2-sol", input=next_input, tools=functions)
```

### Gemini Interactions

```python
import json
from google import genai

tools = [{"type": "function", "name": t["function"]["name"],
          "description": t["function"]["description"], "parameters": t["function"]["parameters"]}
         for t in mcp_tools]
client = genai.Client()
model = "gemini-4-hydrogen"
interaction = client.interactions.create(model=model, input=request, tools=tools)
for _ in range(8):
    calls = [step for step in interaction.steps if step.type == "function_call"]
    if not calls:
        print(interaction.output_text)
        break
    results = []
    for call in calls:
        result = execute(merchant, call.name, call.arguments or {})
        results.append({"type": "function_result", "name": call.name, "call_id": call.id,
                        "result": [{"type": "text", "text": json.dumps({"result": result})}]})
    interaction = client.interactions.create(model=model, previous_interaction_id=interaction.id,
                                             tools=tools, input=results)
```

### Anthropic Messages

```python
import os
import anthropic

tools = [{"name": t["function"]["name"], "description": t["function"]["description"],
          "input_schema": t["function"]["parameters"]} for t in mcp_tools]
client = anthropic.Anthropic()
messages = [{"role": "user", "content": request}]
for _ in range(8):
    reply = client.messages.create(model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5"),
                                   max_tokens=1600, tools=tools, messages=messages)
    messages.append({"role": "assistant", "content": reply.content})
    calls = [block for block in reply.content if block.type == "tool_use"]
    if not calls:
        print("\n".join(block.text for block in reply.content if block.type == "text"))
        break
    results = [{"type": "tool_result", "tool_use_id": call.id,
                "content": execute(merchant, call.name, call.input)} for call in calls]
    messages.append({"role": "user", "content": results})
```

### Ollama

```python
import ollama

client = ollama.Client(host=os.getenv("OLLAMA_URL", "http://localhost:11434"))
messages = [{"role": "user", "content": request}]
for _ in range(8):
    reply = client.chat(model=os.getenv("OLLAMA_MODEL", "qwen3"), messages=messages, tools=mcp_tools)
    messages.append(reply.message.model_dump(exclude_none=True))
    calls = reply.message.tool_calls or []
    if not calls:
        print(reply.message.content)
        break
    for call in calls:
        result = execute(merchant, call.function.name, dict(call.function.arguments or {}))
        messages.append({"role": "tool", "tool_name": call.function.name, "content": result})
```

In ogni caso è il codice merchant a chiamare MCP dopo la conferma. La chiave Nexi non compare nelle dichiarazioni di funzione, negli argomenti o nei messaggi inviati ai provider.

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
