#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import time
import uuid
import requests
import os
import urllib3

urllib3.disable_warnings()

url = os.getenv("ENEO_URL", "http://localhost:8000")
super_api_key = os.getenv("ENEO_SUPER_API_KEY", "")

gdm_config = {}
# The path is configurable so the mapping logic can be exercised outside the pod.
gdm_config_path = os.getenv("GDM_CONFIG_PATH", "/app/gdm.json")
with open(gdm_config_path, "r") as f:
    gdm_config = json.loads(f.read())

is_test = os.getenv("TESTCLUSTER", "").lower() == "true"
portal_base = "https://aidev.gdm.se" if is_test else "https://ai.gdm.se"

provider_config = {
    "name": "GDM",
    "provider_type": "hosted_vllm",
    "config": {
        "endpoint": f"{portal_base}/api/v1"
    },
    "credentials": {
        "api_key": gdm_config.get("apiKey", "")
    },
    "is_active": gdm_config.get("enabled", False)
}

# ── Model catalogue ────────────────────────────────────────────────────────────
# The models GDM serves are fetched from the portal instead of being hardcoded,
# so a new model in llmportal reaches every new Eneo instance without a chart
# change. The portal returns one entry per model with its API types and the
# token limits and capabilities Eneo needs.
#
# Eneo models are grouped by category, and each category has its own admin
# endpoint. A model can belong to several categories (a chat model that also
# does reranking), so a model is registered in every category its types match.
#
# Types Eneo has no equivalent for (systemone, forecast, document, speech,
# realtime) are skipped: Eneo cannot serve them.

# Portal model type -> Eneo model category.
CATEGORY_BY_TYPE = {
    "chatcompletion": "completion",
    "embedding": "embedding",
    "transcription": "transcription",
    "image": "image",
    "rerank": "rerank",
}

# Models that must not be registered in Eneo.
#
# flux2-klein-9b is a text+image model in the portal, so it arrives with the
# chatcompletion type and would be registered as a completion model. Eneo
# serves it through its own image capability (the Flux2 MCP server bound to
# the image model) instead, and a completion entry for it would show up as a
# chat model that cannot actually chat.
#
# gpt-oss-120b is being retired and qwen38-fnu is not offered to customers.
MODELS_EXCLUDED = {
    "flux2-klein-9b",
    "gpt-oss-120b",
    "qwen38-fnu",
}

# Eneo needs a context window and a generation cap for completion models.
# Fallbacks keep a model usable when the portal has no limits configured.
DEFAULT_MAX_INPUT_TOKENS = 128000
DEFAULT_MAX_OUTPUT_TOKENS = 8192

# Eneo's embedding family decides whether the "query:"/"passage:" prefixes are
# added. The portal does not carry the family, so it is derived from the name.
def embedding_family(model_id):
    if model_id.startswith("multilingual-e5"):
        return "e5"
    return "openai"


def fetch_portal_models():
    """Fetch the models GDM serves from the portal.

    Returns a list of dicts with the portal's model fields plus the Eneo
    category each model belongs to.
    """
    api_key = gdm_config.get("apiKey", "")
    if not api_key:
        print("[Models] No API key configured, skipping model provisioning.")
        return []

    response = requests.get(
        f"{portal_base}/api/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()

    models = []
    for raw in payload.get("data", []):
        model_id = raw.get("id")
        types = raw.get("types") or []
        if not model_id:
            continue

        if model_id in MODELS_EXCLUDED:
            print(f"[Models] Skipping '{model_id}': it is not offered as a chat model in Eneo.")
            continue

        categories = []
        for model_type in types:
            category = CATEGORY_BY_TYPE.get(model_type)
            if category and category not in categories:
                categories.append(category)
        if not categories:
            continue

        models.append({
            "name": model_id,
            "display_name": model_id,
            "description": raw.get("description"),
            "types": types,
            "categories": categories,
            "max_input_tokens": raw.get("max_input_tokens"),
            "max_output_tokens": raw.get("max_output_tokens"),
            "vision": bool(raw.get("vision")),
            "reasoning": bool(raw.get("reasoning")),
            "tool_calling": bool(raw.get("tool_calling")),
        })

    print(f"[Models] Portal reported {len(models)} usable models.")
    return models


def build_category_payloads(models):
    """Split the portal models into per-category Eneo payloads.

    Returns {category: [payload, ...]}. Each payload is the body Eneo's
    tenant-model admin endpoint expects, minus provider_id (added later).
    """
    payloads = {category: [] for category in set(CATEGORY_BY_TYPE.values())}

    for model in models:
        max_input = model["max_input_tokens"] or DEFAULT_MAX_INPUT_TOKENS
        max_output = model["max_output_tokens"] or DEFAULT_MAX_OUTPUT_TOKENS

        for category in model["categories"]:
            if category == "completion":
                payload = {
                    "name": model["name"],
                    "display_name": model["display_name"],
                    "description": model["description"],
                    "max_input_tokens": max_input,
                    "max_output_tokens": max_output,
                    "vision": model["vision"],
                    "reasoning": model["reasoning"],
                    # Eneo only offers tools to models that can call them.
                    "supports_tool_calling": model["tool_calling"],
                    "hosting": "swe",
                    "family": "openai",
                    "is_active": True,
                }
            elif category == "embedding":
                payload = {
                    "name": model["name"],
                    "display_name": model["display_name"],
                    "description": model["description"],
                    "family": embedding_family(model["name"]),
                    "max_input": max_input,
                    "hosting": "swe",
                    "is_active": True,
                }
            elif category == "transcription":
                payload = {
                    "name": model["name"],
                    "display_name": model["display_name"],
                    "description": model["description"],
                    "hosting": "swe",
                    "family": "openai",
                    "is_active": True,
                }
            elif category == "image":
                payload = {
                    "name": model["name"],
                    "display_name": model["display_name"],
                    "description": model["description"],
                    "hosting": "swe",
                    "family": "openai",
                    "is_active": True,
                }
            elif category == "rerank":
                payload = {
                    "name": model["name"],
                    "display_name": model["display_name"],
                    "description": model["description"],
                    "hosting": "swe",
                    "family": "openai",
                    "is_active": True,
                }
            else:
                continue

            payloads[category].append(payload)

    return payloads

def wait_for_health():
    """Wait for the API healthz endpoint to return 200"""
    health_url = f"{url.rstrip('/')}/api/healthz"
    print(f"Waiting for {health_url} to be ready...")

    while True:
        try:
            response = requests.get(health_url, timeout=5, verify=False)
            if response.status_code == 200:
                print("Health check passed! Service is ready.")
                return
        except requests.exceptions.RequestException as e:
            print(f"Health check failed: {e}")

        print("Retrying in 5 seconds...")
        time.sleep(5)

def _find_owner_role_id(users):
    """Return the role ID for the predefined 'Owner' role."""
    for user in users:
        for role in user.get("roles", []):
            if role.get("predefined_source") == "Owner" or role.get("name") == "Owner":
                return role["id"]
    return None


def create_temp_admin_user():
    """Create a temporary Owner-level user and return (user_id, access_token).

    Uses ENEO_SUPER_API_KEY to:
      1. Scan existing users for the role ID that carries the 'admin' permission.
      2. Create a short-lived service user with that role.
      3. Mint a JWT for the new user.

    The caller MUST call delete_temp_admin_user(user_id) when done.
    """
    sysadmin_headers = {"X-API-Key": super_api_key}

    # List users to discover the tenant ID and the admin role ID
    users_url = f"{url}/api/v1/sysadmin/users/"
    response = requests.get(users_url, headers=sysadmin_headers, verify=False)
    response.raise_for_status()
    users = response.json().get("items", [])
    if not users:
        raise RuntimeError("No users found in Eneo – cannot determine tenant")

    tenant_id = users[0]["tenant_id"]
    admin_role_id = _find_owner_role_id(users)
    if admin_role_id is None:
        raise RuntimeError("No 'Owner' role found in tenant")

    # Create a temporary service user with the admin role
    tag = uuid.uuid4().hex[:8]
    payload = {
        "email": f"gdm-config-{tag}@gdm.internal",
        "username": f"gdm-config-{tag}",
        "password": uuid.uuid4().hex,
        "tenant_id": tenant_id,
        "roles": [{"id": admin_role_id}],
    }
    response = requests.post(users_url, headers=sysadmin_headers, json=payload, verify=False)
    response.raise_for_status()
    user_id = response.json()["id"]
    print(f"Created temp admin user {payload['email']} ({user_id})")

    # Mint a JWT for the temp user
    token_url = f"{url}/api/v1/sysadmin/users/{user_id}/access-token/"
    response = requests.post(token_url, headers=sysadmin_headers, verify=False)
    response.raise_for_status()
    access_token = response.json()
    return user_id, access_token


def delete_temp_admin_user(user_id):
    """Delete the temporary service user created by create_temp_admin_user."""
    sysadmin_headers = {"X-API-Key": super_api_key}
    delete_url = f"{url}/api/v1/sysadmin/users/{user_id}/"
    response = requests.delete(delete_url, headers=sysadmin_headers, verify=False)
    response.raise_for_status()
    print(f"Deleted temp admin user {user_id}")

def get_model_providers(access_token):
    api_url = f"{url}/api/v1/admin/model-providers/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.get(api_url, headers=headers, verify=False)
    response.raise_for_status()
    return response.json()

def create_model_provider(access_token, provider_data):
    api_url = f"{url}/api/v1/admin/model-providers/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=provider_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_model_provider(access_token, provider_id, provider_data):
    api_url = f"{url}/api/v1/admin/model-providers/{provider_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=provider_data, verify=False)
    response.raise_for_status()
    return response.json()

def ensure_model_provider(access_token, provider_data):
    """Create or update the model provider based on whether one named 'GDM' already exists.

    provider_type is immutable in Eneo: ModelProviderUpdate accepts config,
    credentials, is_active, name and outbound_headers, but not provider_type.
    A provider created with the wrong type therefore has to be replaced, not
    updated. The replacement is done by renaming the old one out of the way
    and creating a fresh provider with the wanted type; the models that
    pointed at the old provider keep their id and are re-pointed afterwards by
    ensure_*_models, which writes provider_id on every model it touches.
    """
    model_providers = get_model_providers(access_token)
    existing = next(
        (p for p in model_providers if p.get("name") == "GDM"),
        None
    )

    if existing:
        if existing.get("provider_type") == provider_data["provider_type"]:
            provider_id = existing["id"]
            print(f"Model provider 'GDM' already exists (id={provider_id}), updating...")
            result = update_model_provider(access_token, provider_id, provider_data)
            print("Updated:", json.dumps(result, indent=2))
            return result

        # Wrong type: Eneo cannot change it. Rename the old provider so the
        # name is free, then create a new one with the wanted type.
        old_id = existing["id"]
        old_type = existing.get("provider_type")
        print(
            f"Model provider 'GDM' has provider_type '{old_type}' but "
            f"'{provider_data['provider_type']}' is required. Eneo cannot change "
            f"provider_type on an existing provider, so it is replaced."
        )
        renamed = f"GDM (legacy {old_type})"
        try:
            update_model_provider(access_token, old_id, {"name": renamed})
            print(f"Renamed the old provider to '{renamed}'.")
        except requests.exceptions.HTTPError as e:
            print(f"Could not rename the old provider: {e}")

    print("Model provider 'GDM' not found, creating...")
    result = create_model_provider(access_token, provider_data)
    print("Created:", json.dumps(result, indent=2))

    return result

def get_ai_models(access_token):
    api_url = f"{url}/api/v1/ai-models/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.get(api_url, headers=headers, verify=False)
    response.raise_for_status()
    return response.json()

def create_completion_model(access_token, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/completion/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=model_data, verify=False)
    if not response.ok:
        print(
            f"Completion model create failed for '{model_data.get('name')}' "
            f"with status={response.status_code} body={response.text}"
        )
    response.raise_for_status()
    return response.json()

def update_completion_model(access_token, model_id, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/completion/{model_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=model_data, verify=False)
    if not response.ok:
        print(
            f"Completion model update failed for '{model_data.get('name')}' "
            f"(id={model_id}) with status={response.status_code} body={response.text}"
        )
    response.raise_for_status()
    return response.json()

def ensure_completion_models(access_token, provider_id, models):
    """Create or update completion models for the given provider."""
    ai_models = get_ai_models(access_token)
    existing_completion = ai_models.get("completion_models", [])
    existing_by_name = {m["name"]: m for m in existing_completion if m.get("name")}

    for model in models:
        model_data = {**model, "provider_id": provider_id}
        name = model["name"]

        try:
            if name in existing_by_name:
                model_id = existing_by_name[name]["id"]
                print(f"Completion model '{name}' already exists (id={model_id}), updating...")
                result = update_completion_model(access_token, model_id, model_data)
                print("Updated:", json.dumps(result, indent=2))
            else:
                print(f"Completion model '{name}' not found, creating...")
                result = create_completion_model(access_token, model_data)
                print("Created:", json.dumps(result, indent=2))
        except requests.exceptions.HTTPError as e:
            print(f"Skipping completion model '{name}' due to API validation error: {e}")
            continue

def create_embedding_model(access_token, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/embedding/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_embedding_model(access_token, model_id, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/embedding/{model_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def ensure_embedding_models(access_token, provider_id, models):
    """Create or update embedding models for the given provider."""
    ai_models = get_ai_models(access_token)
    existing_embedding = ai_models.get("embedding_models", [])
    existing_by_name = {m["name"]: m for m in existing_embedding if m.get("name")}

    for model in models:
        model_data = {**model, "provider_id": provider_id}
        name = model["name"]

        try:
            if name in existing_by_name:
                model_id = existing_by_name[name]["id"]
                print(f"Embedding model '{name}' already exists (id={model_id}), updating...")
                result = update_embedding_model(access_token, model_id, model_data)
                print("Updated:", json.dumps(result, indent=2))
            else:
                print(f"Embedding model '{name}' not found, creating...")
                result = create_embedding_model(access_token, model_data)
                print("Created:", json.dumps(result, indent=2))
        except requests.exceptions.HTTPError as e:
            print(f"Skipping embedding model '{name}' due to API validation error: {e}")
            continue

def create_transcription_model(access_token, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/transcription/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_transcription_model(access_token, model_id, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/transcription/{model_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def ensure_transcription_models(access_token, provider_id, models):
    """Create or update transcription models for the given provider."""
    ai_models = get_ai_models(access_token)
    existing_transcription = ai_models.get("transcription_models", [])
    existing_by_name = {m["name"]: m for m in existing_transcription if m.get("name")}

    for model in models:
        model_data = {**model, "provider_id": provider_id}
        name = model["name"]

        try:
            if name in existing_by_name:
                model_id = existing_by_name[name]["id"]
                print(f"Transcription model '{name}' already exists (id={model_id}), updating...")
                result = update_transcription_model(access_token, model_id, model_data)
                print("Updated:", json.dumps(result, indent=2))
            else:
                print(f"Transcription model '{name}' not found, creating...")
                result = create_transcription_model(access_token, model_data)
                print("Created:", json.dumps(result, indent=2))
        except requests.exceptions.HTTPError as e:
            print(f"Skipping transcription model '{name}' due to API validation error: {e}")
            continue


def create_image_model(access_token, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/image/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_image_model(access_token, model_id, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/image/{model_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def ensure_image_models(access_token, provider_id, models):
    """Create or update image models for the given provider."""
    ai_models = get_ai_models(access_token)
    existing_image = ai_models.get("image_models", [])
    existing_by_name = {m["name"]: m for m in existing_image if m.get("name")}

    for model in models:
        model_data = {**model, "provider_id": provider_id}
        name = model["name"]

        try:
            if name in existing_by_name:
                model_id = existing_by_name[name]["id"]
                print(f"Image model '{name}' already exists (id={model_id}), updating...")
                result = update_image_model(access_token, model_id, model_data)
                print("Updated:", json.dumps(result, indent=2))
            else:
                print(f"Image model '{name}' not found, creating...")
                result = create_image_model(access_token, model_data)
                print("Created:", json.dumps(result, indent=2))
        except requests.exceptions.HTTPError as e:
            print(f"Skipping image model '{name}' due to API validation error: {e}")
            continue


def create_rerank_model(access_token, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/rerank/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_rerank_model(access_token, model_id, model_data):
    api_url = f"{url}/api/v1/admin/tenant-models/rerank/{model_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json=model_data, verify=False)
    response.raise_for_status()
    return response.json()

def ensure_rerank_models(access_token, provider_id, models):
    """Create or update rerank models for the given provider."""
    if not models:
        return

    ai_models = get_ai_models(access_token)
    existing_rerank = ai_models.get("rerank_models", [])
    existing_by_name = {m["name"]: m for m in existing_rerank if m.get("name")}

    for model in models:
        model_data = {**model, "provider_id": provider_id}
        name = model["name"]

        try:
            if name in existing_by_name:
                model_id = existing_by_name[name]["id"]
                print(f"Rerank model '{name}' already exists (id={model_id}), updating...")
                result = update_rerank_model(access_token, model_id, model_data)
                print("Updated:", json.dumps(result, indent=2))
            else:
                print(f"Rerank model '{name}' not found, creating...")
                result = create_rerank_model(access_token, model_data)
                print("Created:", json.dumps(result, indent=2))
        except requests.exceptions.HTTPError as e:
            print(f"Skipping rerank model '{name}' due to API validation error: {e}")
            continue


# ---------------------------------------------------------------------------
# MCP server provisioning (creates MCP server entry in Eneo)
# ---------------------------------------------------------------------------

def get_mcp_servers(access_token):
    api_url = f"{url}/api/v1/mcp-servers/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.get(api_url, headers=headers, verify=False)
    response.raise_for_status()
    data = response.json()
    return data.get("items", data) if isinstance(data, dict) else data

def create_mcp_server(access_token, server_data):
    api_url = f"{url}/api/v1/mcp-servers/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=server_data, verify=False)
    response.raise_for_status()
    return response.json()

def update_mcp_server(access_token, server_id, server_data):
    api_url = f"{url}/api/v1/mcp-servers/{server_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json=server_data, verify=False)
    response.raise_for_status()
    return response.json()

def enable_mcp_server_for_tenant(access_token, server_id):
    api_url = f"{url}/api/v1/mcp-servers/settings/{server_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json={}, verify=False)
    response.raise_for_status()
    return response.json()

def activate_mcp_server(access_token, server_id):
    """Activate a capability provider (web_search, image_generation, ...).

    A server with a purpose is a capability provider: Eneo refuses the
    per-tenant enable for it ("Capability providers are switched with
    activate/deactivate, not enabled per tenant") and expects activate
    instead. The response carries the deactivated servers, which is how Eneo
    swaps one provider for another.
    """
    api_url = f"{url}/api/v1/mcp-servers/{server_id}/activate/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, json={}, verify=False)
    response.raise_for_status()
    return response.json()

def sync_mcp_server_tools(access_token, server_id):
    api_url = f"{url}/api/v1/mcp-servers/{server_id}/tools/sync/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, verify=False)
    response.raise_for_status()
    return response.json()

def approve_all_mcp_tools(access_token, server_id):
    api_url = f"{url}/api/v1/mcp-servers/{server_id}/tools/review/approve-all/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.post(api_url, headers=headers, verify=False)
    response.raise_for_status()
    return response.json()

def list_mcp_server_tools(access_token, server_id):
    """List the tools Eneo knows for one MCP server."""
    api_url = f"{url}/api/v1/mcp-servers/{server_id}/tools/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.get(api_url, headers=headers, verify=False)
    response.raise_for_status()
    payload = response.json()
    return payload.get("items", payload) if isinstance(payload, dict) else payload

def enable_mcp_tool(access_token, tool_id):
    """Enable one tool at tenant level."""
    api_url = f"{url}/api/v1/mcp-servers/settings/tools/{tool_id}/"
    headers = {"Authorization": f"Bearer {access_token}"}
    response = requests.put(api_url, headers=headers, json={"is_enabled": True}, verify=False)
    response.raise_for_status()
    return response.json()

def enable_all_tools(access_token, server_id):
    """Enable every tool of a server for the tenant.

    Approval and enabling are two different things in Eneo: approve-all clears
    the review state, while is_enabled decides whether the tool is offered to
    an assistant. Both are needed for a tool to be usable.

    Returns the number of tools that were enabled.
    """
    tools = list_mcp_server_tools(access_token, server_id)
    enabled = 0
    for tool in tools:
        tool_id = tool.get("id")
        if not tool_id:
            continue
        try:
            enable_mcp_tool(access_token, tool_id)
            enabled += 1
        except requests.exceptions.HTTPError as e:
            print(f"[MCP] Could not enable tool '{tool.get('name')}': {e}")
    return enabled

def ensure_mcp_server(access_token, server_data):
    """Create or update the GDM MCP Gateway server in Eneo."""
    servers = get_mcp_servers(access_token)
    existing = next(
        (s for s in servers if s.get("name") == server_data["name"]),
        None
    )

    if existing:
        server_id = existing["id"]
        print(f"[MCP] Server '{server_data['name']}' already exists (id={server_id}), updating...")
        result = update_mcp_server(access_token, server_id, server_data)
        print(f"[MCP] Updated MCP server.")
        return result.get("server", result) if isinstance(result, dict) else result
    else:
        print(f"[MCP] Server '{server_data['name']}' not found, creating...")
        result = create_mcp_server(access_token, server_data)
        server = result.get("server", result) if isinstance(result, dict) else result
        connection = result.get("connection", {})
        print(f"[MCP] Created MCP server (id={server.get('id', '?')})")
        if connection.get("success"):
            print(f"[MCP] Connection successful, {connection.get('tools_discovered', 0)} tools discovered.")
        elif connection.get("error_message"):
            print(f"[MCP] Connection failed: {connection['error_message']}")
        return server

    return result

def fetch_portal_mcp_servers():
    """Fetch the MCP servers the application key may use from the portal.

    Each entry names one gateway; the per-server endpoint exposes that
    server's tools without the namespace prefix.
    """
    api_key = gdm_config.get("apiKey", "")
    if not api_key:
        print("[MCP] No API key configured, skipping MCP setup.")
        return []

    response = requests.get(
        f"{portal_base}/api/v1/mcp/servers",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()

    servers = [s for s in payload.get("data", []) if s.get("name")]
    print(f"[MCP] Portal reported {len(servers)} MCP servers.")
    return servers


# Portal MCP server name -> Eneo capability purpose.
#
# Eneo exposes one capability per purpose ("web search", "image generation",
# ...) and a capability is what an assistant switches on. A server without a
# mapping stays "general" and is reached through the ordinary tool list.
#
# Only safesearch is mapped: it is the portal's web search, and Eneo's
# "web_search" capability is exactly that.
MCP_PURPOSE_BY_SERVER = {
    "safesearch": "web_search",
}

# Portal servers that Eneo provides natively and that must not be registered
# from the portal.
#
# imagegeneration is Eneo's image generation capability, which is bound to the
# tenant's image model (flux2-klein-9b) and bills per megapixel. Registering
# the portal's imagegeneration MCP server as well would give Eneo two servers
# for one capability, and the MCP one bills per call instead.
MCP_SERVERS_SKIPPED = {"imagegeneration"}


def mcp_server_config_for(portal_server):
    """Build the Eneo MCP server entry for one portal MCP server."""
    name = portal_server["name"]
    return {
        "name": f"GDM {name}",
        "http_url": f"{portal_base}{portal_server['path']}",
        "http_auth_type": "bearer",
        "http_auth_config_schema": {
            "token": gdm_config.get("apiKey", "")
        },
        "purpose": MCP_PURPOSE_BY_SERVER.get(name, "general"),
        "description": portal_server.get("description") or f"GDM AI MCP: {name}",
        "documentation_url": f"{portal_base}/api-docs",
    }


def setup_mcp(access_token):
    """Register one Eneo MCP server per MCP server the portal exposes.

    Each entry points at the portal's per-server endpoint
    (/api/v1/mcp/<name>) and authenticates with the application key, so the
    tools arrive in Eneo un-namespaced and are billed to the same key.
    """
    try:
        portal_servers = fetch_portal_mcp_servers()
        if not portal_servers:
            print("[MCP] No MCP servers available, skipping MCP setup.")
            return

        for portal_server in portal_servers:
            name = portal_server["name"]
            if name in MCP_SERVERS_SKIPPED:
                print(f"[MCP] Skipping '{name}': Eneo provides this capability natively.")
                continue

            config = mcp_server_config_for(portal_server)
            try:
                server = ensure_mcp_server(access_token, config)
                server_id = server.get("id")
                if not server_id:
                    print(f"[MCP] Could not determine server ID for '{config['name']}', skipping.")
                    continue

                # Enable MCP server for the tenant
                try:
                    enable_mcp_server_for_tenant(access_token, server_id)
                    print(f"[MCP] Enabled '{config['name']}' for tenant.")
                except requests.exceptions.HTTPError as e:
                    if e.response is not None and e.response.status_code == 409:
                        print(f"[MCP] '{config['name']}' already enabled for tenant.")
                    elif e.response is not None and e.response.status_code == 400 and "activate/deactivate" in e.response.text:
                        # A capability provider (purpose web_search, image_generation,
                        # ...) is switched with activate/deactivate, not with the
                        # per-tenant enable. Fall back to activate.
                        activate_mcp_server(access_token, server_id)
                        print(f"[MCP] Activated capability provider '{config['name']}'.")
                    else:
                        raise

                # Sync tools from the gateway
                sync_result = sync_mcp_server_tools(access_token, server_id)
                connection = sync_result.get("connection", {})
                if connection.get("success"):
                    new_count = len(sync_result.get("new_tools", []))
                    changed_count = len(sync_result.get("changed_tools", []))
                    unchanged = sync_result.get("unchanged_count", 0)
                    print(f"[MCP] '{config['name']}' sync: {new_count} new, {changed_count} changed, {unchanged} unchanged.")
                else:
                    print(f"[MCP] '{config['name']}' sync failed: {connection.get('error_message', 'unknown error')}")

                # Approve every tool, not only the ones the sync flagged as
                # pending. A tool that Eneo marks as requiring approval is
                # unusable until it is approved, and whether it is flagged
                # depends on the remote catalogue, not on the sync result. A
                # new instance must therefore end up with all tools approved
                # and enabled, so an assistant can use them without a manual
                # review step.
                approve_all_mcp_tools(access_token, server_id)
                print(f"[MCP] Approved all tools for '{config['name']}'.")

                enabled = enable_all_tools(access_token, server_id)
                if enabled:
                    print(f"[MCP] Enabled {enabled} tool(s) for '{config['name']}'.")

                # A capability provider must be active for its tools to be
                # offered to an assistant that switches the capability on.
                if config.get("purpose", "general") != "general":
                    activate_mcp_server(access_token, server_id)
                    print(f"[MCP] Activated capability '{config['purpose']}' via '{config['name']}'.")

            except requests.exceptions.HTTPError as e:
                print(f"[MCP] HTTP error for '{config['name']}': {e}")
                if e.response is not None:
                    print(f"[MCP] Response: {e.response.text[:500]}")
            except Exception as e:
                print(f"[MCP] Error for '{config['name']}': {e}")

    except requests.exceptions.HTTPError as e:
        print(f"[MCP] HTTP error during MCP setup: {e}")
        if e.response is not None:
            print(f"[MCP] Response: {e.response.text[:500]}")
    except Exception as e:
        print(f"[MCP] Error during MCP setup: {e}")


if __name__ == "__main__":
    wait_for_health()
    temp_user_id, access_token = create_temp_admin_user()
    try:
        if gdm_config.get("enabled", False):
            # Only a newly provisioned instance gets the full catalogue from the
            # portal. Existing installations keep the models they were created
            # with, so a chart upgrade never back-fills new models into them.
            #
            # The provider is part of the catalogue too. It is created with
            # provider_type hosted_vllm, and provider_type cannot be changed on
            # an existing provider, so touching it on an existing installation
            # would replace the provider its models still point at.
            if gdm_config.get("provisionCatalogue", False):
                provider = ensure_model_provider(access_token, provider_config)
                portal_models = fetch_portal_models()
                payloads = build_category_payloads(portal_models)
                ensure_completion_models(access_token, provider["id"], payloads["completion"])
                ensure_embedding_models(access_token, provider["id"], payloads["embedding"])
                ensure_transcription_models(access_token, provider["id"], payloads["transcription"])
                ensure_image_models(access_token, provider["id"], payloads["image"])
                ensure_rerank_models(access_token, provider["id"], payloads["rerank"])
            else:
                print("[Models] Catalogue provisioning is off for this instance, keeping the existing models.")
        else:
            print("GDM models disabled (gdm.json enabled=false), skipping model provisioning.")

        if gdm_config.get("enabled", False) and gdm_config.get("mcpEnabled", True):
            # The per-server MCP layout (one Eneo MCP server per portal MCP
            # server) is part of the catalogue, so it is gated the same way.
            # An instance created before the gate keeps the single aggregated
            # "GDM MCP Gateway" it already has; a chart upgrade never rewrites
            # the MCP setup of a running installation.
            if gdm_config.get("provisionCatalogue", False):
                setup_mcp(access_token)
            else:
                print("[MCP] Catalogue provisioning is off for this instance, keeping the existing MCP setup.")
    finally:
        delete_temp_admin_user(temp_user_id)

    while True:
        time.sleep(86400)  # Sleep for 24 hours at a time