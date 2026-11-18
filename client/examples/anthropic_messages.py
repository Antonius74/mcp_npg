"""Anthropic tool use with approval and MCP execution in the merchant client."""
import json
import os
import anthropic
from common import catalog, credentials, execute, schemas

creds = credentials()
tools = [{"name": t["function"]["name"], "description": t["function"]["description"], "input_schema": t["function"]["parameters"]} for t in schemas(catalog(creds))]
client = anthropic.Anthropic()
messages = [{"role": "user", "content": input("Request: ")}]
for _ in range(8):
    reply = client.messages.create(model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5"), max_tokens=1600, tools=tools, messages=messages)
    messages.append({"role": "assistant", "content": reply.content})
    calls = [block for block in reply.content if block.type == "tool_use"]
    if not calls:
        print("\n".join(block.text for block in reply.content if block.type == "text"))
        break
    results = []
    for call in calls:
        output = execute(creds, call.name, call.input)
        results.append({"type": "tool_result", "tool_use_id": call.id, "content": output})
    messages.append({"role": "user", "content": results})
