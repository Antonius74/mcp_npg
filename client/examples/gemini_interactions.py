"""Gemini function calling with MCP execution in the merchant client."""
import os
from google import genai
from google.genai import types
from common import catalog, credentials, execute, schemas

creds = credentials()
function_declarations = [
    {"name": t["function"]["name"],
     "description": t["function"]["description"],
     "parameters": t["function"]["parameters"]}
    for t in schemas(catalog(creds))
]
model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
client = genai.Client()
config = types.GenerateContentConfig(
    tools=[types.Tool(function_declarations=function_declarations)],
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
)
contents = [types.Content(role="user", parts=[types.Part.from_text(text=input("Request: "))])]
for _ in range(8):
    response = client.models.generate_content(model=model, contents=contents, config=config)
    candidate = response.candidates[0].content
    calls = [part.function_call for part in candidate.parts if part.function_call]
    if not calls:
        print(response.text or "")
        break
    contents.append(candidate)
    results = []
    for call in calls:
        output = execute(creds, call.name, call.args or {})
        results.append(types.Part.from_function_response(
            name=call.name, response={"result": output}, id=call.id
        ))
    contents.append(types.Content(role="user", parts=results))
