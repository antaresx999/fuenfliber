"""Einordnung über die Claude-API (offizielles Paket «anthropic»)."""
import anthropic

from .llm import DEFAULT_MODEL, LLMError

# Diese Modelle können eine Anfrage aus Sicherheitsgründen ablehnen und kennen dafür den Ausweich-Weg der API:
# Lehnt das Modell ab, beantwortet ein anderes dieselbe Anfrage im selben Aufruf.
_WITH_FALLBACK = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1")


def ask(st, system, user, schema):
    """Stellt die Anfrage und gibt den Antworttext zurück (JSON nach ``schema``). Wirft LLMError."""
    # Mit eingetragenem Schlüssel diesen; sonst nimmt das Paket, was die Umgebung bietet (ANTHROPIC_API_KEY …)
    client = anthropic.Anthropic(api_key=st["api_key"], timeout=180.0) if st["api_key"] else anthropic.Anthropic(timeout=180.0)
    model = st["model"] or DEFAULT_MODEL
    request = dict(
        model=model,
        max_tokens=16000,
        system=system,
        messages=[{"role": "user", "content": user}],
        # Einordnen ist eine einfache Aufgabe: geringer Aufwand genügt. Die Antwort folgt dem Schema.
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
    )
    try:
        if model in _WITH_FALLBACK:
            response = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **request)
        else:
            response = client.messages.create(**request)
    except anthropic.AuthenticationError:
        raise LLMError("cls.err_auth")
    except anthropic.PermissionDeniedError:
        raise LLMError("cls.err_auth")
    except anthropic.NotFoundError:
        raise LLMError("cls.err_model", model=model)
    except anthropic.RateLimitError:
        raise LLMError("cls.err_rate")
    except anthropic.APIStatusError as exc:
        raise LLMError("cls.err_other", reason="{} {}".format(exc.status_code, str(exc.message)[:300]))
    except anthropic.APIConnectionError:
        raise LLMError("cls.err_network")
    except anthropic.AnthropicError as exc:      # etwa: kein Schlüssel eingetragen und keiner in der Umgebung
        raise LLMError("cls.err_other", reason=str(exc)[:300])
    if response.stop_reason == "refusal":
        raise LLMError("cls.err_refused")
    if response.stop_reason == "max_tokens":
        raise LLMError("cls.err_answer")
    text = next((block.text for block in response.content if block.type == "text"), "")
    if not text:
        raise LLMError("cls.err_answer")
    return text
