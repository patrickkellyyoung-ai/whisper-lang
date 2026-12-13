"""WHISP-093: Whisper ATLAS native client stdlib module (`import atlas`)."""

from __future__ import annotations

import json
from typing import Any, Dict, List
from urllib.request import Request, urlopen


class AtlasClient:
    """Client for local Whisper ATLAS HTTP API (default `http://127.0.0.1:11435`)."""

    def __init__(self, base_url: str = "http://127.0.0.1:11435") -> None:
        self.base_url = base_url.rstrip("/")

    def list_models(self) -> List[Dict[str, Any]]:
        with urlopen(f"{self.base_url}/api/models", timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return list(data.get("models", []))

    def chat(self, model: str, prompt: str) -> str:
        payload = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        req = Request(
            f"{self.base_url}/v1/chat/completions",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data["choices"][0]["message"]["content"])


def connect(base_url: str = "http://127.0.0.1:11435") -> AtlasClient:
    return AtlasClient(base_url=base_url)
