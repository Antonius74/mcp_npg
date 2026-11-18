"""OpenAI Responses function calling with MCP execution in the merchant client."""
import json
import os
from openai import OpenAI
from common import catalog, credentials, execute, schemas

creds = credentials()
tools = [
    {"type": "function", "name": t["function"]["name"],
     "description": t["function"]["description"],
     "parameters": t["function"]["parameters"], "strict": False}
    for t in schemas(catalog(creds))
]
client = OpenAI()
prompt = input("Request: ")
response = client.responses.create(
    model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), input=prompt, tools=tools
)
for _ in range(8):
    calls = [item for item in response.output if item.type == "function_call"]
    if not calls:
        print(response.output_text or "")
        break
    next_input = list(response.output)
    for call in calls:
        args = json.loads(call.arguments)
        output = execute(creds, call.name, args)
        next_input.append({
            "type": "function_call_output", "call_id": call.call_id, "output": output
        })
    response = client.responses.create(
        model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), input=next_input, tools=tools
    )
