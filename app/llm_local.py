"""Einordnung über einen eigenen Dienst mit OpenAI-kompatibler Schnittstelle (Ollama, llama.cpp, LM Studio …).

Das ist bewusst kein Weg zu Claude: Für die Claude-API steht app/llm_anthropic.py.
"""
import json
import urllib.error
import urllib.request

from . import fx
from .llm import LLMError


TIMEOUT = 900        # Sekunden je Anfrage: Ohne Grafikkarte braucht ein Stapel ein bis zwei Minuten, auf alten Rechnern mehr


def ask(st, system, user):
    """Stellt die Anfrage an <Adresse>/chat/completions und gibt den Antworttext zurück. Wirft LLMError."""
    # Modelle, die vor der Antwort «nachdenken» (Qwen, DeepSeek …), brauchen dafür ein Vielfaches der Zeit; für
    # das Einordnen bringt es nichts. Dienste, die das Feld nicht kennen, übergehen es.
    extra = {"reasoning_effort": "none"} if st.get("no_think") else {}
    body = json.dumps({
        **extra,
        "model": st["model"],
        "messages": [{"role": "system", "content": system + "\n\nAnswer with one JSON object of the form "
                                                             '{"items": [{"id": 0, "type": "expense", "category_id": 0}]}'
                                                             " and nothing else."},
                     {"role": "user", "content": user}],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "stream": False,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "fuenfliber"}
    if st["api_key"]:
        headers["Authorization"] = "Bearer " + st["api_key"]
    url = st["base_url"].rstrip("/") + "/chat/completions"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=fx._tls() if url.startswith("https://") else None) as resp:
            data = json.loads(resp.read(8 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise LLMError("cls.err_auth")
        if exc.code == 404:
            raise LLMError("cls.err_model", model=st["model"])
        raise LLMError("cls.err_other", reason="HTTP {}".format(exc.code))
    except (urllib.error.URLError, OSError):
        raise LLMError("cls.err_network")
    except ValueError:
        raise LLMError("cls.err_answer")
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise LLMError("cls.err_answer")
