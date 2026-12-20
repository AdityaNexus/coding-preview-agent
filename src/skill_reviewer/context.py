"""Context engineering: decide what the model sees on the next call.

The model has no memory. Every call, we send the whole message list again.
So 'managing context' just means editing that list.
"""
import httpx
import json 

class TokenCounter:
    def __init__(self , server : str):
        self.url = server.rstrip("/") + "/tokenize"

    def count(self, messages : list[dict])->int:
        text = json.dumps(messages, ensure_ascii=False)
        try:
            with httpx.Client(timeout=30, trust_env=False) as client:
                r = client.post(self.url, json={"content": text})
            r.raise_for_status()
            return len(r.json()["tokens"])
        except (httpx.HTTPError, KeyError, ValueError):
            return len(text) // 4  # rough fallback


def compact(messages :list[dict] , counter : TokenCounter , budget : int)->tuple[list[dict],int]:
    """Over budget? Replace the oldest file dumps with a one-line stub.

    Kept: system prompt, task, skill instructions, and the newest tool result.
    Stubbing (not deleting) keeps each tool call paired with its answer.
    """

    messages = [ dict(m) for m in messages]
    dropped = 0
    tool_selections = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    for i in tool_selections[:-1]: #
        if counter.count(messages) <= budget:
            break
        content = messages[i]["content"]
        if content.startswith("FILE "):
            header = content.splitlines()[0]
            messages[i]["content"] = f"{header} - removed to save context ; findings are saved"
            dropped += 1
    return messages , dropped