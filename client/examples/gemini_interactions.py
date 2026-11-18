"""Gemini Interactions function calling with MCP execution in the merchant client."""
import json
import os
from google import genai
from common import catalog, credentials, execute, schemas

creds = credentials()
tools = [
    {"type": "function", "name": t["function"]["name"],
     "description": t["function"]["description"],
     "parameters": t["function"]["parameters"]}
    for t in schemas(catalog(creds))
]
client = genai.Client()
model = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
interaction = client.interactions.create(
    model=model, input=input("Request: "), tools=tools
)
for _ in range(8):
    calls = [step for step in interaction.steps if step.type == "function_call"]
    if not calls:
        print(interaction.output_text or "")
        break
    results = []
    for call in calls:
        output = execute(creds, call.name, call.arguments or {})
        results.append({
            "type": "function_result",
            "name": call.name,
            "call_id": call.id,
            "result": [{"type": "text", "text": json.dumps({"result": output})}],
        })
    interaction = client.interactions.create(
        model=model,
        previous_interaction_id=interaction.id,
        tools=tools,
        input=results,
    )
