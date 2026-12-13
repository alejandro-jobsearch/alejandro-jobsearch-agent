"""OpenAI-compatible LLM client (developed against GLM on Huawei Cloud ModelArts MaaS).

`LLM_PROVIDER` picks the endpoint: `maas` (default) reads MAAS_BASE_URL / MAAS_API_KEY / MAAS_MODEL, and
`openrouter` reads OPENROUTER_API_KEY / OPENROUTER_MODEL (OPENROUTER_BASE_URL optional). Both key sets can stay
configured at once, so switching is a one-variable change.

OpenRouter's free models stop at a daily request cap (50 a day without credits). When a run hits it and MaaS is
configured, `fall_back` moves the rest of the run to MaaS instead of leaving postings unscored until tomorrow.
"""
import logging
import os

from openai import OpenAI

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"

log = logging.getLogger(__name__)
_fallen_back = False      # set for the rest of the process once OpenRouter's daily cap is hit


def configured() -> str:
    p = (os.environ.get("LLM_PROVIDER") or "maas").strip().lower()
    if p not in ("maas", "openrouter"):
        raise ValueError(f"LLM_PROVIDER must be 'maas' or 'openrouter', got {p!r}")
    return p


def provider() -> str:
    return "maas" if _fallen_back else configured()


def daily_cap(e: Exception) -> bool:
    """OpenRouter's per-day limit (e.g. "Rate limit exceeded: free-models-per-day"), not a per-minute one."""
    return getattr(e, "status_code", None) == 429 and "per-day" in str(e)


def fall_back(e: Exception) -> bool:
    """Switch to MaaS for the rest of the run when `e` is OpenRouter's daily cap and MaaS is configured."""
    global _fallen_back
    if _fallen_back or provider() != "openrouter" or not daily_cap(e) \
            or not (os.environ.get("MAAS_BASE_URL") and os.environ.get("MAAS_API_KEY")):
        return False
    _fallen_back = True
    log.warning("OpenRouter daily cap reached: scoring the rest of the run with MaaS (%s)", model())
    return True


def client() -> OpenAI:
    if provider() == "openrouter":
        return OpenAI(base_url=os.environ.get("OPENROUTER_BASE_URL") or OPENROUTER_BASE_URL,
                      api_key=os.environ["OPENROUTER_API_KEY"])
    return OpenAI(base_url=os.environ["MAAS_BASE_URL"], api_key=os.environ["MAAS_API_KEY"])


def model() -> str:
    if provider() == "openrouter":
        return os.environ.get("OPENROUTER_MODEL") or OPENROUTER_MODEL
    return os.environ.get("MAAS_MODEL", "glm-5.3")
