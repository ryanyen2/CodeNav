"""Which model codoc's passes run on, and the clients that call it.
Environment variables: docs/architecture.md (Environment variables).
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, replace

from dotenv import dotenv_values, find_dotenv

# A repo's .env may not redirect API calls (a base URL would send the key elsewhere) or log prompts.
_UNTRUSTED_FROM_DOTENV = frozenset({
    "CODOC_BASE_URL", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", "CODOC_LOG_PROMPTS",
})


@functools.cache
def _fill_from_dotenv() -> None:
    """Fill the variables the environment leaves unset from the nearest ``.env``, once per process."""
    path = find_dotenv(usecwd=True)  # without usecwd it searches from site-packages
    if path:
        for k, v in dotenv_values(path).items():
            if v is not None and k not in _UNTRUSTED_FROM_DOTENV:
                os.environ.setdefault(k, v)


@dataclass
class LLMConfig:
    provider: str  # "openai" | "anthropic" | "ollama" | "claude"
    model: str
    api_key: str | None = None
    base_url: str | None = None
    temperature: float | None = 0.2  # None: send none, for a model that accepts only its default
    max_tokens: int = 16000          # a reasoning model spends this on hidden reasoning too
    # Sent only when set: a model that does not know the field rejects the call.
    reasoning_effort: str | None = None
    verbosity: str | None = None
    timeout: float = 300.0


# The newest small model is also the cheapest (2026-11 prices). The CLI takes an alias, the API an id.
_DEFAULT_MODELS = {
    "openai": "gpt-6-luna",
    "anthropic": "claude-haiku-5-5",
    "claude": "haiku",
}


def fast_llm_config(base: LLMConfig | None = None) -> LLMConfig:
    """The config for the high-volume passes: ``CODOC_MODEL_FAST`` when it fits the provider."""
    cfg = base or get_llm_config()
    fast = os.environ.get("CODOC_MODEL_FAST")
    if fast and _model_fits_provider(cfg.provider, fast):
        return replace(cfg, model=fast)
    return cfg


def _is_claude_family_model(model: str) -> bool:
    m = model.lower()
    return any(tag in m for tag in ("sonnet", "opus", "haiku", "claude"))


def _model_fits_provider(provider: str, model: str) -> bool:
    """Whether ``model`` can run on ``provider`` (a ``gpt-…`` exported for another tool does not fit ``claude``)."""
    if provider in ("claude", "anthropic"):
        return _is_claude_family_model(model)
    if provider == "openai":
        return not _is_claude_family_model(model)
    return True  # ollama / unknown: trust the user's explicit model


def _temperature_from_env() -> float | None:
    """The temperature to send: 0.2 when unset, None when set empty."""
    raw = os.environ.get("CODOC_TEMPERATURE")
    if raw is None:
        return 0.2
    raw = raw.strip()
    if raw == "" or raw.lower() in ("none", "off", "default"):
        return None
    try:
        return float(raw)
    except ValueError:
        return 0.2


def _resolve_provider() -> str:
    explicit = os.environ.get("CODOC_PROVIDER")
    if explicit:
        return explicit
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "claude"


def get_llm_config() -> LLMConfig:
    _fill_from_dotenv()
    provider = _resolve_provider()
    default_model = _DEFAULT_MODELS.get(provider, "gpt-6-luna")
    model = os.environ.get("CODOC_MODEL") or default_model
    if not _model_fits_provider(provider, model):
        model = default_model
    key_var = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(provider)
    return LLMConfig(
        provider=provider,
        model=model,
        api_key=os.environ.get(key_var) if key_var else None,
        base_url=os.environ.get("CODOC_BASE_URL"),
        temperature=_temperature_from_env(),
        max_tokens=int(os.environ.get("CODOC_MAX_TOKENS", "16000")),
        reasoning_effort=os.environ.get("CODOC_REASONING_EFFORT") or None,
        verbosity=os.environ.get("CODOC_VERBOSITY") or None,
        timeout=float(os.environ.get("CODOC_LLM_TIMEOUT", "300")),
    )


def complete(
    prompt: str,
    config: LLMConfig | None = None,
    *,
    prefix_parts: list[str] | None = None,
) -> str:
    """The model's raw reply. ``prefix_parts`` are the stable segments before ``prompt``, most
    stable first, which a provider may cache; every provider shows them before ``prompt``."""
    if config is None:
        config = get_llm_config()
    parts = [p for p in (prefix_parts or []) if p]

    log_prompts = os.environ.get("CODOC_LOG_PROMPTS", "0") == "1"
    if log_prompts:
        print(f"[CODOC] PROMPT:\n{_joined(parts, prompt)}", file=sys.stderr)

    if config.provider == "openai":
        response_text = _complete_openai(prompt, config, parts)
    elif config.provider == "ollama":
        response_text = _complete_ollama(prompt, config, parts)
    elif config.provider == "anthropic":
        response_text = _complete_anthropic(prompt, config, parts)
    elif config.provider in ("claude", "claude-code"):
        response_text, cost = _complete_claude(prompt, config, parts)
        if cost is not None:
            with _spent_lock:
                _spent[0] += 1
                _spent[1] += cost
    else:
        raise ValueError(f"Unknown LLM provider: {config.provider!r}")

    if log_prompts:
        print(f"[CODOC] RESPONSE:\n{response_text}", file=sys.stderr)

    return response_text


# (calls that reported a cost, US dollars). Only the CLI reports a price; a token price table would go stale.
_spent = [0, 0.0]
_spent_lock = threading.Lock()


def spent() -> tuple[int, float]:
    """``(calls that reported a cost, their total in US dollars)``."""
    with _spent_lock:
        return _spent[0], _spent[1]


def cost_since(mark: tuple[int, float]) -> float | None:
    """US dollars spent since ``mark``, or None when no call since reported a cost."""
    n, usd = spent()
    return usd - mark[1] if n > mark[0] else None


def _joined(parts: list[str], prompt: str) -> str:
    return "\n\n".join(parts + [prompt]) if parts else prompt


# Bounded retries and a timeout: a wedged connection would hang the daemon.
_LLM_RETRIES = 2

# Models the API said accept only their default temperature.
_REFUSES_TEMPERATURE: set[str] = set()


def _complete_openai(prompt: str, config: LLMConfig, parts: list[str]) -> str:
    try:
        import openai
    except ImportError as exc:
        raise ImportError("openai package is required for provider='openai'. Run: pip install openai") from exc

    kwargs: dict = {"timeout": config.timeout, "max_retries": _LLM_RETRIES}
    if config.api_key is not None:
        kwargs["api_key"] = config.api_key
    if config.base_url is not None:
        kwargs["base_url"] = config.base_url

    client = openai.OpenAI(**kwargs)
    # prompt_cache_key routes this workspace to one cache shard. Only on the stock endpoint:
    # strict compatible servers 400 on unknown body fields.
    extra: dict = {}
    if config.base_url is None:
        try:
            extra["prompt_cache_key"] = "codoc-" + hashlib.sha1(
                os.getcwd().encode(), usedforsecurity=False
            ).hexdigest()[:16]
        except Exception:  # noqa: BLE001 (cache hint only)
            pass

    def _send(budget: int):
        req = {
            "model": config.model,
            "messages": [{"role": "user", "content": _joined(parts, prompt)}],
            "max_completion_tokens": budget,
            "extra_body": extra or None,
        }
        if config.temperature is not None and config.model not in _REFUSES_TEMPERATURE:
            req["temperature"] = config.temperature
        if config.reasoning_effort:
            req["reasoning_effort"] = config.reasoning_effort
        if config.verbosity:
            req["verbosity"] = config.verbosity
        try:
            return client.chat.completions.create(**req)
        except openai.BadRequestError as exc:
            # Learned from the API, not a model list; costs one refused call per model per process.
            if "temperature" not in str(exc) or "temperature" not in req:
                raise
            _REFUSES_TEMPERATURE.add(config.model)
            req.pop("temperature")
            return client.chat.completions.create(**req)

    # A reply cut off by hidden reasoning is retried once with a larger budget, not returned half-written.
    budget = config.max_tokens
    for attempt in range(2):
        response = _send(budget)
        choice = response.choices[0]
        content = choice.message.content or ""
        if choice.finish_reason != "length" or attempt == 1:
            return content
        budget = min(budget * 3, 64000)
    return content


def _complete_ollama(prompt: str, config: LLMConfig, parts: list[str]) -> str:
    try:
        import ollama
    except ImportError as exc:
        raise ImportError("ollama package is required for provider='ollama'. Run: pip install ollama") from exc

    response = ollama.chat(
        model=config.model,
        messages=[{"role": "user", "content": _joined(parts, prompt)}],
        options=({"num_predict": config.max_tokens}
                 | ({} if config.temperature is None else {"temperature": config.temperature})),
    )
    return response["message"]["content"]


def _complete_anthropic(prompt: str, config: LLMConfig, parts: list[str]) -> str:
    try:
        import anthropic
    except ImportError as exc:
        raise ImportError(
            "provider='anthropic' needs the anthropic package. Run: pip install 'codoc[anthropic]'"
        ) from exc

    kwargs: dict = {"timeout": config.timeout, "max_retries": _LLM_RETRIES}
    if config.api_key is not None:
        kwargs["api_key"] = config.api_key
    if config.base_url is not None:
        kwargs["base_url"] = config.base_url

    client = anthropic.Anthropic(**kwargs)
    create_kwargs: dict = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if config.temperature is not None:
        create_kwargs["temperature"] = config.temperature
    if parts:  # the first two parts get a cache breakpoint (the API allows four)
        create_kwargs["system"] = [
            {"type": "text", "text": part, "cache_control": {"type": "ephemeral"}}
            for part in parts[:2]
        ] + [{"type": "text", "text": part} for part in parts[2:]]
    message = client.messages.create(**create_kwargs)
    return "".join(
        block.text for block in message.content if getattr(block, "type", None) == "text"
    )


# Replaces Claude Code's agent prompt, which with tools and user config added ~37K tokens per call.
_CLAUDE_MIN_SYSTEM = (
    "You are codoc's structured code-analysis engine. Follow the user message "
    "exactly and return output only in the format it requests."
)


def _complete_claude(prompt: str, config: LLMConfig, parts: list[str]) -> tuple[str, float | None]:
    """``(text, cost in US dollars or None)`` from the ``claude`` CLI in headless JSON mode, under
    the user's Claude login: its OAuth token is not an API key, so only the binary can use it.
    No ``--bare``: bare mode skips the keychain read and so demands a key."""
    claude = shutil.which("claude")
    if claude is None:
        raise RuntimeError(
            "provider='claude' needs the `claude` CLI on PATH "
            "(install Claude Code, or set CODOC_PROVIDER=openai)."
        )

    # A key in the child's env overrides the login and bills another account.
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    # The model rides in argv: refuse a flag-shaped value the CLI could read as options.
    if config.model and config.model.startswith("-"):
        raise ValueError(f"Refusing a flag-shaped CODOC_MODEL: {config.model!r}")

    # Repo-derived content (titles) goes through a file and the prompt on stdin, never argv:
    # argv shows in `ps` and a flag-shaped value would be read as options.
    system_text = "\n\n".join([_CLAUDE_MIN_SYSTEM] + parts)
    cmd = [
        claude, "-p",
        "--output-format", "json",
        "--max-turns", "1",
        "--allowedTools", "",
        "--disallowedTools", "*",        # no tool schemas in the prompt
        # Keep the user's own setup (CLAUDE.md, plugin hooks, MCP servers, skills: ~23K tokens) out.
        "--setting-sources", "project",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
    ]
    if config.model:
        cmd += ["--model", config.model]

    sf = tempfile.NamedTemporaryFile(
        "w", suffix=".txt", prefix="codoc-sys-", delete=False
    )
    system_file = sf.name
    try:
        with sf:
            sf.write(system_text)
        proc = subprocess.run(
            cmd + ["--system-prompt-file", system_file],
            input=prompt, capture_output=True, text=True,
            cwd=tempfile.gettempdir(),  # so the repo's own hooks, MCP server and CLAUDE.md do not load
            env=env, timeout=config.timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"`claude -p` timed out after {config.timeout:.0f}s"
        ) from exc
    finally:
        try:
            os.unlink(system_file)
        except OSError:
            pass
    if proc.returncode != 0:
        raise RuntimeError(
            f"`claude -p` failed (exit {proc.returncode}): "
            f"{(proc.stderr or proc.stdout or '').strip()[:300]}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"`claude -p` returned non-JSON output: {proc.stdout[:300]!r}"
        ) from exc
    # A billing or rate-limit subtype must surface, not return half an answer.
    if payload.get("is_error") or payload.get("subtype") not in (None, "success"):
        raise RuntimeError(
            f"`claude -p` did not succeed (subtype={payload.get('subtype')!r}): "
            f"{str(payload.get('result') or '')[:300]}"
        )
    cost = payload.get("total_cost_usd")
    return str(payload.get("result", "")), float(cost) if isinstance(cost, (int, float)) else None
