"""OpenAI remote MCP example with approval required for each call."""

import os

from openai import OpenAI

MODEL = os.environ["OPENAI_MODEL"]
TOOLS = [{
    "type": "mcp",
    "server_label": "npg_mcp",
    "server_url": os.environ["NPG_MCP_URL"],
    "headers": {"Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"},
    "allowed_tools": [
        "npg_get_order", "npg_get_operation", "npg_list_payment_methods",
        "npg_get_paybylink", "npg_rest_call", "npg_create_hpp_order",
        "npg_create_paybylink", "npg_create_build_order",
        "npg_legacy_simple_payment", "npg_legacy_backoffice",
        "npg_legacy_notification_mac",
    ],
    "require_approval": "always",
}]

client = OpenAI()
response = client.responses.create(
    model=MODEL,
    input=(
        "Prepare a TEST hosted payment page for order ORDER1002, EUR 10.00. "
        f"Return URL: {os.environ['NPG_RETURN_URL']}. "
        f"Cancel URL: {os.environ['NPG_CANCEL_URL']}. "
        f"Notification URL: {os.environ['NPG_NOTIFICATION_URL']}."
    ),
    tools=TOOLS,
)

while True:
    request = next(
        (item for item in response.output if item.type == "mcp_approval_request"),
        None,
    )
    if request is None:
        break
    print("Requested tool:", request.name)
    print("Arguments:", request.arguments)
    approved = input("Approve this exact test action? Type yes: ").strip().lower() == "yes"
    response = client.responses.create(
        model=MODEL,
        tools=TOOLS,
        previous_response_id=response.id,
        input=[{
            "type": "mcp_approval_response",
            "approve": approved,
            "approval_request_id": request.id,
        }],
    )

print(response.output_text)
