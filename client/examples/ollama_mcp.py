"""Ollama tool calling with client-held credentials and approval prompts."""
import json
import os
import ollama
from common import catalog, credentials, execute, schemas

creds = credentials()
client = ollama.Client(host=os.getenv("OLLAMA_URL", "http://localhost:11434"))
messages = [{"role": "user", "content": input("Request: ")}]
tools = schemas(catalog(creds))
for _ in range(8):
    reply = client.chat(model=os.getenv("OLLAMA_MODEL", "qwen3"), messages=messages, tools=tools)
    messages.append(reply.message.model_dump(exclude_none=True))
    calls = reply.message.tool_calls or []
    if not calls:
        print(reply.message.content or "")
        break
    for call in calls:
        args = dict(call.function.arguments or {})
        output = execute(creds, call.function.name, args)
        messages.append({"role": "tool", "tool_name": call.function.name, "content": output})
