#!/usr/bin/env python3
"""Self-check for gdm.py's portal->Eneo mapping logic.

Runs without a cluster: it stubs the portal responses and asserts the model
payloads and MCP server configs that would be sent to Eneo.

    python3 charts/eneo/files/gdm_check.py
"""

import json
import os
import sys
import tempfile

# gdm.py reads its config at import time, so point it at a temp file first.
_tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
json.dump({"enabled": True, "apiKey": "aigd_test", "mcpEnabled": True}, _tmp)
_tmp.close()
os.environ["GDM_CONFIG_PATH"] = _tmp.name

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gdm  # noqa: E402


def assert_eq(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


# ── Model catalogue ────────────────────────────────────────────────────────────

PORTAL_MODELS = {
    "object": "list",
    "data": [
        {
            "id": "gemma4-31b-it",
            "types": ["chatcompletion"],
            "max_input_tokens": 262144,
            "max_output_tokens": 32768,
            "vision": True,
            "reasoning": True,
            "tool_calling": True,
        },
        {
            "id": "multilingual-e5-large-instruct",
            "types": ["embedding"],
            "max_input_tokens": 512,
        },
        {
            "id": "bge-reranker-v2-m3",
            "types": ["rerank"],
            "max_input_tokens": 8192,
        },
        {
            "id": "kb-whisper-large",
            "types": ["transcription"],
        },
        {
            "id": "flux2-klein-9b",
            # The portal lists it as text+image, so it arrives with the
            # chatcompletion type too. Eneo serves it through its image
            # capability, not as a chat model.
            "types": ["chatcompletion", "image"],
        },
        # Models that must not be registered in Eneo.
        {"id": "gpt-oss-120b", "types": ["chatcompletion"]},
        {"id": "qwen38-fnu", "types": ["chatcompletion"]},
        # Types Eneo cannot serve are skipped.
        {"id": "clef", "types": ["systemone"]},
        {"id": "sten-tts-1.7b", "types": ["speech"]},
    ],
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def fake_get(url, **kwargs):
    if url.endswith("/api/v1/models"):
        return FakeResponse(PORTAL_MODELS)
    if url.endswith("/api/v1/mcp/servers"):
        return FakeResponse({
            "object": "list",
            "data": [
                {
                    "name": "riksdagen",
                    "display_name": "Riksdagen",
                    "description": "Öppna data om dokument och voteringar.",
                    "path": "/api/v1/mcp/riksdagen",
                    "allowed_tools": [],
                    "tool_count": 3,
                },
                {
                    "name": "scb",
                    "display_name": "SCB",
                    "description": None,
                    "path": "/api/v1/mcp/scb",
                    "allowed_tools": ["search"],
                    "tool_count": 2,
                },
                {
                    "name": "safesearch",
                    "display_name": "Saker webbsok",
                    "description": "Saker webbsok",
                    "path": "/api/v1/mcp/safesearch",
                    "allowed_tools": [],
                    "tool_count": 3,
                },
                {
                    "name": "imagegeneration",
                    "display_name": "Bildskaparen",
                    "description": "Bildskaparen",
                    "path": "/api/v1/mcp/imagegeneration",
                    "allowed_tools": [],
                    "tool_count": 1,
                },
            ],
        })
    raise AssertionError(f"unexpected URL: {url}")


gdm.requests.get = fake_get

models = gdm.fetch_portal_models()
# The portal lists 8 models; flux2-klein-9b, gpt-oss-120b and qwen38-fnu are
# excluded, and clef/sten-tts-1.7b have types Eneo cannot serve.
assert_eq(len(models), 4, "usable model count")

excluded = {m["name"] for m in models}
assert "flux2-klein-9b" not in excluded, "flux2 is not a chat model"
assert "gpt-oss-120b" not in excluded, "gpt-oss-120b is retired"
assert "qwen38-fnu" not in excluded, "qwen38-fnu is not offered"

payloads = gdm.build_category_payloads(models)
assert_eq(len(payloads["completion"]), 1, "completion count")
assert_eq(len(payloads["embedding"]), 1, "embedding count")
assert_eq(len(payloads["rerank"]), 1, "rerank count")
assert_eq(len(payloads["transcription"]), 1, "transcription count")
assert_eq(len(payloads["image"]), 0, "image count (flux2 is excluded)")

completion = payloads["completion"][0]
assert_eq(completion["name"], "gemma4-31b-it", "completion name")
assert_eq(completion["max_input_tokens"], 262144, "completion max_input_tokens")
assert_eq(completion["max_output_tokens"], 32768, "completion max_output_tokens")
assert_eq(completion["vision"], True, "completion vision")
assert_eq(completion["reasoning"], True, "completion reasoning")
assert_eq(completion["supports_tool_calling"], True, "completion supports_tool_calling")

# E5 embeddings need the e5 family so Eneo adds the query:/passage: prefixes.
assert_eq(payloads["embedding"][0]["family"], "e5", "embedding family")
assert_eq(payloads["embedding"][0]["max_input"], 512, "embedding max_input")

# A model without limits falls back to the defaults.
assert_eq(payloads["transcription"][0]["name"], "kb-whisper-large", "transcription name")

# ── MCP servers ────────────────────────────────────────────────────────────────

servers = gdm.fetch_portal_mcp_servers()
assert_eq(len(servers), 4, "mcp server count")

config = gdm.mcp_server_config_for(servers[0])
assert_eq(config["name"], "GDM riksdagen", "mcp server name")
assert_eq(config["http_url"], f"{gdm.portal_base}/api/v1/mcp/riksdagen", "mcp server url")
assert_eq(config["http_auth_type"], "bearer", "mcp auth type")
assert_eq(config["http_auth_config_schema"]["token"], "aigd_test", "mcp token")
assert_eq(config["description"], "Öppna data om dokument och voteringar.", "mcp description")

# A server without a description falls back to a generated one.
config = gdm.mcp_server_config_for(servers[1])
assert_eq(config["description"], "GDM AI MCP: scb", "mcp fallback description")

# A server without a mapped purpose stays "general": it is reached through the
# ordinary tool list and is not a switchable capability.
assert_eq(config["purpose"], "general", "unmapped mcp purpose")

# safesearch is the portal's web search and maps to Eneo's web_search
# capability, which is what an assistant switches on.
config = gdm.mcp_server_config_for(servers[2])
assert_eq(config["name"], "GDM safesearch", "safesearch mcp name")
assert_eq(config["purpose"], "web_search", "safesearch mcp purpose")

# imagegeneration is skipped: Eneo provides image generation natively through
# the tenant's image model (flux2-klein-9b), billed per megapixel.
assert "imagegeneration" in gdm.MCP_SERVERS_SKIPPED, "imagegeneration is skipped"
config = gdm.mcp_server_config_for(servers[3])
assert_eq(config["purpose"], "general", "imagegeneration would be general")

# ── Tool approval ─────────────────────────────────────────────────────────────
# Every tool of a server must end up approved and enabled, so a new instance
# can use them without a manual review step. Both calls are made regardless of
# what the sync reports.

calls = []


class FakeToolResponse(FakeResponse):
    def json(self):
        return {"items": [{"id": "t1", "name": "web_search"}, {"id": "t2", "name": "web_fetch"}]}


def fake_post(url, **kwargs):
    calls.append(("POST", url))
    return FakeResponse({})


def fake_get_tools(url, **kwargs):
    calls.append(("GET", url))
    return FakeToolResponse({})


def fake_put(url, **kwargs):
    calls.append(("PUT", url))
    return FakeResponse({})


gdm.requests.post = fake_post
gdm.requests.get = fake_get_tools
gdm.requests.put = fake_put

enabled = gdm.enable_all_tools("token", "server-1")
assert_eq(enabled, 2, "enabled tool count")

approved = [c for c in calls if c[0] == "POST" and "approve-all" in c[1]]
assert_eq(len(approved), 0, "enable_all_tools does not approve")

# The approval and the enabling are separate calls in setup_mcp.
calls.clear()
gdm.approve_all_mcp_tools("token", "server-1")
assert_eq(len(calls), 1, "approve call count")
assert "approve-all" in calls[0][1], "approve endpoint"

# ── Provider ───────────────────────────────────────────────────────────────────
# The provider is registered as hosted_vllm: Eneo maps that type to the
# hosted_vllm/ LiteLLM route, which works against an OpenAI-compatible
# endpoint. The plain "vllm" type would need the vllm Python package inside
# Eneo's container and fails with APIConnectionError.
assert_eq(gdm.provider_config["provider_type"], "hosted_vllm", "provider type")
assert_eq(
    gdm.provider_config["config"]["endpoint"],
    f"{gdm.portal_base}/api/v1",
    "provider endpoint",
)

# provider_type cannot be changed on an existing provider, so a provider with
# the wrong type is replaced rather than updated.
providers = [
    {"id": "p1", "name": "GDM", "provider_type": "hosted_vllm"},
    {"id": "p2", "name": "Other", "provider_type": "openai"},
]
updated = []
created = []
provider_calls = []


def fake_get_providers(url, **kwargs):
    return FakeResponse({"items": providers})


def fake_update_provider(url, **kwargs):
    updated.append(json.loads(kwargs["json"]) if "json" in kwargs else None)
    return FakeResponse({"id": "p1"})


def fake_create_provider(url, **kwargs):
    created.append(json.loads(kwargs["json"]) if "json" in kwargs else None)
    return FakeResponse({"id": "p-new", "provider_type": "hosted_vllm"})


gdm.requests.get = fake_get_providers
gdm.requests.post = fake_update_provider
gdm.requests.put = fake_update_provider
gdm.get_model_providers = lambda access_token: providers
gdm.update_model_provider = lambda access_token, provider_id, data: (
    updated.append(data),
    {"id": provider_id},
)[1]
gdm.create_model_provider = lambda access_token, data: (
    created.append(data),
    {"id": "p-new", "provider_type": data["provider_type"]},
)[1]

# A provider with the wanted type is updated in place.
gdm.ensure_model_provider("token", {"name": "GDM", "provider_type": "hosted_vllm"})
assert_eq(len(created), 0, "no create when the type already matches")
assert_eq(len(updated), 1, "update when the type already matches")

# A provider with the wrong type is renamed and replaced.
updated.clear()
created.clear()
providers[0] = {"id": "p1", "name": "GDM", "provider_type": "openai"}
gdm.ensure_model_provider("token", {"name": "GDM", "provider_type": "hosted_vllm"})
assert_eq(len(created), 1, "create when the type differs")
assert_eq(created[0]["provider_type"], "hosted_vllm", "new provider type")
assert_eq(updated[0]["name"], "GDM (legacy openai)", "old provider is renamed")

# The provider is part of the catalogue, so it is only touched when the
# catalogue is provisioned. An existing installation must keep the provider
# its models point at, even when the wanted type differs.
def run_main(provision_catalogue):
    """Run the main block's provider decision for a given flag."""
    calls = {"provider": 0, "models": 0}

    def fake_ensure_provider(access_token, provider_data):
        calls["provider"] += 1
        return {"id": "p1"}

    def fake_fetch_models(access_token=None):
        calls["models"] += 1
        return []

    gdm.ensure_model_provider = fake_ensure_provider
    gdm.fetch_portal_models = fake_fetch_models
    gdm.build_category_payloads = lambda models: {
        "completion": [],
        "embedding": [],
        "transcription": [],
        "image": [],
        "rerank": [],
    }
    for name in (
        "ensure_completion_models",
        "ensure_embedding_models",
        "ensure_transcription_models",
        "ensure_image_models",
        "ensure_rerank_models",
        "setup_mcp",
    ):
        setattr(gdm, name, lambda *a, **k: None)
    gdm.wait_for_health = lambda: None
    gdm.create_temp_admin_user = lambda: ("u1", "token")
    gdm.delete_temp_admin_user = lambda user_id: None

    gdm.gdm_config["provisionCatalogue"] = provision_catalogue
    gdm.gdm_config["enabled"] = True
    gdm.gdm_config["mcpEnabled"] = True

    # Run the main block's body up to the "while True" loop.
    source = open(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "gdm.py")
    ).read()
    body = source.split('if __name__ == "__main__":', 1)[1]
    body = body.split("while True:", 1)[0]
    # The block is indented under the if; dedent it so it can be exec'd.
    body = "\n".join(line[4:] if line.startswith("    ") else line for line in body.splitlines())
    exec(compile(body, "gdm.py-main", "exec"), gdm.__dict__)
    return calls


# Without the flag the provider is left alone.
calls = run_main(False)
assert_eq(calls["provider"], 0, "provider is not touched without the flag")
assert_eq(calls["models"], 0, "models are not fetched without the flag")

# With the flag the provider is created and the models fetched.
calls = run_main(True)
assert_eq(calls["provider"], 1, "provider is created with the flag")
assert_eq(calls["models"], 1, "models are fetched with the flag")

os.unlink(_tmp.name)
print("gdm.py portal mapping: OK")