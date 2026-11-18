# Troubleshooting

| Sintomo | Verifica |
|---|---|
| Il client riceve `401` o `403` | Controlla che server e client usino lo stesso `NPG_MCP_AUTH_TOKEN` e che il proxy inoltri `Authorization`. |
| L'errore chiede la chiave gateway | Inserisci la chiave Nexi nel client/UI. Il server non ha una chiave preconfigurata; verifica che il client invii `X-NPG-API-Key`. |
| Nexi risponde con chiave non valida | Abbina chiave e ambiente (`test` o `production`) e verifica che il contratto abiliti l'API richiesta. |
| Il tool non appare in `tools/list` | S2S e addebito contratto sono disabilitati per default; controlla i relativi flag e riavvia il server. |
| S2S rifiuta la chiamata | Verifica l'abilitazione PCI del tool, la validità dei dati e il flusso 3DS lato browser. I test automatici non sostituiscono una prova sandbox. |
| La console non elenca i modelli | Controlla che Ollama sia avviato e che `OLLAMA_URL` punti all'istanza raggiungibile dal processo UI. In Docker, usa l'host gateway appropriato. |
| Streamlit non connette MCP | Controlla URL completo `/mcp`, rete, token bearer e log del server. |
| REST restituisce 403/404 | Verifica metodo, percorso, versione API e abilitazioni del contratto merchant nei riferimenti Nexi. |

Per vedere i log del server avviato in foreground, usa `LOG_LEVEL=DEBUG`. Rimuovi i segreti dai log prima di condividerli.

Per ripetere i test server:

```bash
cd server
uv run python -m unittest discover -s tests -v
```
