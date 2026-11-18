# NPG MCP Client

Client merchant per collegarsi al server MCP, inserire le credenziali Nexi, usare Ollama e integrare provider LLM. La console locale riproduce il flusso end-to-end del progetto XPay: selezione ambiente e modalità REST/Legacy, modello locale, richiesta, chiamate MCP e approvazione delle operazioni mutative.

```bash
cd client
uv sync
uv run streamlit run app.py --server.address 127.0.0.1 --server.port 8081
```

Apri [http://127.0.0.1:8081](http://127.0.0.1:8081). Per i dettagli completi, tutti gli snippet Python e la documentazione d'integrazione, consulta il [README principale](../README.md#console-client-e2e-con-ollama).
