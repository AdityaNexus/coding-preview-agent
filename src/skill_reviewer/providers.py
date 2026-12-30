import re
from os import getenv

import httpx
from openai import OpenAI

LOCAL_PARAMS = {"stop": ["[END_OF_TEXT]", "<|im_end|>", "<|endoftext|>"]}


def error_details(response, secret=None):
    try:
        body = response.json()
    except ValueError:
        body = response.text
    if isinstance(body, list):
        body = body[0] if body else {}
    if isinstance(body, dict):
        body = body.get("error", body)
    message = body.get("message") if isinstance(body, dict) else body
    message = str(message or "API request failed")
    if secret:
        message = message.replace(secret, "[redacted]")
    message = re.sub(r"(?i)(?:bearer\s+|(?:api[_-]?)?key[\"']?\s*[:=]\s*[\"']?)\S+|"
                     r"(?:AIza|sk-|fake-key-)[\w-]+|[\w-]{32,}", "[redacted]", message)
    return {"status_code": response.status_code, "message": message}


def get_provider(name, server="http://127.0.0.1:8080"):
    if name == "local":
        client = OpenAI(base_url=server.rstrip("/") + "/v1", api_key="local",
                        timeout=600, max_retries=0, http_client=httpx.Client(trust_env=False))
        return client, "local", LOCAL_PARAMS
    if name != "gemini":
        raise ValueError("Unknown provider")
    key = (getenv("GEMINI_API_KEY") or "").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise SystemExit("Gemini requires a valid GEMINI_API_KEY.")

    def check_response(response):
        # Stop reflected credentials before SDK error formatting, logging or tracing.
        response.read()
        try:
            body = str(response.json())
        except ValueError:
            body = response.text
        if key in body or key in response.text or key in str(response.headers):
            blocked = httpx.RequestError("Unsafe Gemini response", request=response.request)
            if response.is_error:
                blocked.safe_error = error_details(response, key)
            raise blocked

    http = httpx.Client(trust_env=False, event_hooks={"response": [check_response]})
    client = OpenAI(base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                    api_key=key, timeout=600, max_retries=0, http_client=http)
    return client, None, {}
