# Architettura

`mcp_npg` separa il processo che parla con Nexi dal client merchant che parla con il modello LLM. Questa separazione consente al merchant di mantenere API key, token MCP e approvazioni fuori dai prompt.

```text
Provider LLM ⇄ app client merchant ⇄ MCP Streamable HTTP ⇄ server MCP ⇄ API Nexi
                 │                           │
                 ├─ UI / CLI / app Python     ├─ bearer token MCP
                 ├─ approvazione azioni       └─ credenziali gateway per richiesta
                 └─ chiave gateway in header
```

## Componenti

- [`server/`](../server/README.md) ospita il server MCP, l'autenticazione bearer e gli adapter REST, S2S e legacy. Non legge file di credenziali Nexi e non ha una API key gateway configurata nell'ambiente.
- [`client/`](../client/README.md) contiene il runtime MCP, il comando CLI, la UI Streamlit/Ollama e gli esempi provider. Il client riceve le credenziali dal merchant e le inietta nelle richieste MCP.
- [Esempi Python LLM](../client/python-examples.md) mostrano il loop function calling: catalogo, invio al modello, approvazione nel client, chiamata MCP e restituzione del risultato.

## Autenticazione e passaggio credenziali

Il client invia `Authorization: Bearer <NPG_MCP_AUTH_TOKEN>` per autenticarsi al server e invia la chiave Nexi in `X-NPG-API-Key`. I valori sono distinti. Le credenziali legacy, quando servono, viaggiano in header separati. Il middleware server li rende disponibili all'operazione corrente e li ripulisce alla fine della richiesta.

Al modello vengono passati gli schemi degli strumenti e i dati business necessari. L'app client non aggiunge i segreti gateway agli argomenti funzione inviati dal modello; prima della chiamata MCP associa il contesto credenziali al client autenticato.

## Trasporto

Il server espone Streamable HTTP su `/mcp`, per default `127.0.0.1:8082`. Un deployment remoto deve pubblicare un endpoint HTTPS con autenticazione, autorizzazione e limitazione di traffico adeguate. La console Streamlit è un client di test, non un proxy pubblico multi-tenant.
