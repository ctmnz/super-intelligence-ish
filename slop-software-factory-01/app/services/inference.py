"""Local LLM inference adapters for Ollama, llama.cpp, and vLLM."""

from __future__ import annotations

import time
from typing import Any

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from app.config import AGENT_STEP_TIMEOUT, PROVIDER_DEFAULTS
from app.models import AgentProvider, ProviderProbeResponse


def normalize_base_url(provider: AgentProvider, base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return PROVIDER_DEFAULTS[provider.value]["base_url"]
    if provider in (AgentProvider.LLAMA_CPP, AgentProvider.VLLM, AgentProvider.MLX_LM):
        if not url.endswith("/v1"):
            url = f"{url}/v1"
    return url


def build_chat_model(
    provider: AgentProvider | str,
    base_url: str,
    model_name: str,
    api_key: str = "",
    temperature: float = 0.2,
) -> BaseChatModel:
    """Instantiate a LangChain BaseChatModel configured for local inference."""
    prov = AgentProvider(provider) if isinstance(provider, str) else provider
    resolved_url = normalize_base_url(prov, base_url)

    if prov == AgentProvider.OLLAMA:
        if resolved_url.endswith("/v1"):
            return ChatOpenAI(
                model=model_name,
                base_url=resolved_url,
                api_key=api_key or "ollama",
                temperature=temperature,
                request_timeout=AGENT_STEP_TIMEOUT,
                max_retries=1,
            )
        return ChatOllama(
            model=model_name,
            base_url=resolved_url,
            temperature=temperature,
            client_kwargs={"timeout": AGENT_STEP_TIMEOUT},
        )

    if prov == AgentProvider.LLAMA_CPP:
        return ChatOpenAI(
            model=model_name,
            base_url=resolved_url,
            api_key=api_key or "llama-cpp-local",
            temperature=temperature,
            request_timeout=AGENT_STEP_TIMEOUT,
            max_retries=1,
        )

    if prov == AgentProvider.VLLM:
        return ChatOpenAI(
            model=model_name,
            base_url=resolved_url,
            api_key=api_key or "vllm-local",
            temperature=temperature,
            request_timeout=AGENT_STEP_TIMEOUT,
            max_retries=1,
        )

    if prov == AgentProvider.MLX_LM:
        return ChatOpenAI(
            model=model_name,
            base_url=resolved_url,
            api_key=api_key or "mlx-lm-local",
            temperature=temperature,
            request_timeout=AGENT_STEP_TIMEOUT,
            max_retries=1,
        )

    raise ValueError(f"Unsupported local inference provider: {provider}")


async def probe_provider(
    provider: AgentProvider,
    base_url: str = "",
    api_key: str = "",
) -> ProviderProbeResponse:
    """Ping a local inference server and discover available models."""
    resolved_url = normalize_base_url(provider, base_url)
    headers: dict[str, str] = {}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            if provider == AgentProvider.OLLAMA and not resolved_url.endswith("/v1"):
                resp = await client.get(f"{resolved_url}/api/tags", headers=headers)
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
                models = [
                    m["name"]
                    for m in data.get("models", [])
                    if isinstance(m, dict) and m.get("name")
                ]
                latency = round((time.perf_counter() - start) * 1000, 1)
                return ProviderProbeResponse(
                    reachable=True,
                    provider=provider,
                    base_url=resolved_url,
                    models=models,
                    latency_ms=latency,
                    detail=f"Connected to Ollama ({len(models)} model(s) found).",
                )

            # OpenAI-compatible endpoint (llama.cpp, vLLM, mlx-lm, or Ollama /v1)
            models_url = f"{resolved_url}/models"
            resp = await client.get(models_url, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            raw_entries = data.get("data") or data.get("models") or []
            models = [
                str(m.get("id") or m.get("name"))
                for m in raw_entries
                if isinstance(m, dict) and (m.get("id") or m.get("name"))
            ]
            latency = round((time.perf_counter() - start) * 1000, 1)
            return ProviderProbeResponse(
                reachable=True,
                provider=provider,
                base_url=resolved_url,
                models=models,
                latency_ms=latency,
                detail=f"Connected to {provider.value} ({len(models)} model(s) advertised).",
            )
    except httpx.HTTPError as exc:
        latency = round((time.perf_counter() - start) * 1000, 1)
        return ProviderProbeResponse(
            reachable=False,
            provider=provider,
            base_url=resolved_url,
            models=[],
            latency_ms=latency,
            detail=f"Could not reach {resolved_url}: {exc}",
        )
    except Exception as exc:
        latency = round((time.perf_counter() - start) * 1000, 1)
        return ProviderProbeResponse(
            reachable=False,
            provider=provider,
            base_url=resolved_url,
            models=[],
            latency_ms=latency,
            detail=f"Error probing {resolved_url}: {exc}",
        )
