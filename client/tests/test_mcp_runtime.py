import pytest

from mcp_runtime import ClientCredentials


def test_client_credentials_strip_environment_label_and_surrounding_spaces():
    credentials = ClientCredentials(
        "http://127.0.0.1:8082/mcp",
        "  STG: d16bac6e-3cd1-436f-af42-f0a073622a97  ",
    )

    assert credentials.gateway_api_key == "d16bac6e-3cd1-436f-af42-f0a073622a97"
    assert credentials.headers()["X-NPG-API-Key"] == credentials.gateway_api_key


def test_client_credentials_reject_control_characters_in_api_key():
    with pytest.raises(ValueError, match="caratteri di controllo"):
        ClientCredentials("http://127.0.0.1:8082/mcp", "test-key\nInjected: value")


def test_client_credentials_reject_empty_key_after_environment_label():
    with pytest.raises(ValueError, match="Inserisci la X-Api-Key"):
        ClientCredentials("http://127.0.0.1:8082/mcp", "STG:")


def test_client_credentials_allow_omitting_gateway_key_for_tool_discovery():
    credentials = ClientCredentials("http://127.0.0.1:8082/mcp", "")

    assert credentials.gateway_api_key == ""


def test_client_credentials_normalize_bearer_prefix_and_outer_whitespace():
    credentials = ClientCredentials(
        "http://127.0.0.1:8082/mcp",
        "key",
        "  Bearer mcp-token-value  \n",
    )

    assert credentials.mcp_auth_token == "mcp-token-value"
    assert credentials.headers()["Authorization"] == "Bearer mcp-token-value"


def test_client_credentials_reject_control_characters_in_bearer_token():
    with pytest.raises(ValueError, match="Token Bearer MCP"):
        ClientCredentials("http://127.0.0.1:8082/mcp", "key", "mcp-token\nInjected: value")
