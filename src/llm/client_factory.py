from __future__ import annotations

from typing import Tuple, Optional, Dict

from openai import OpenAI, AzureOpenAI

from src.llm.settings import LLMSettings


class MissingLLMConfig(RuntimeError):
    pass


def get_client_and_model(settings: Optional[LLMSettings] = None) -> Tuple[object, str]:
    """
    Returns:
      (client, model_to_send)

    For Azure, model_to_send must be the *deployment name*.
    For OpenAI-compatible providers, model_to_send is the model string.
    """
    settings = settings or LLMSettings()
    provider = settings.provider

    if provider in ("openai", "deepinfra", "openrouter"):
        if not settings.openai_api_key:
            raise MissingLLMConfig("OPENAI_API_KEY is not set")

        base_url = settings.resolved_base_url()

        default_headers: Dict[str, str] = {}
        if provider == "openrouter":
            # Optional but recommended by OpenRouter.
            if settings.openrouter_site_url:
                default_headers["HTTP-Referer"] = settings.openrouter_site_url
            if settings.openrouter_app_name:
                default_headers["X-Title"] = settings.openrouter_app_name

        client = OpenAI(
            api_key=settings.openai_api_key,
            base_url=base_url,
            default_headers=default_headers or None,
        )
        return client, settings.model

    if provider == "azure":
        if not settings.azure_api_key:
            raise MissingLLMConfig("AZURE_OPENAI_API_KEY is not set")
        if not settings.azure_endpoint:
            raise MissingLLMConfig("AZURE_OPENAI_ENDPOINT is not set")

        # IMPORTANT: with Azure, the `model` parameter you pass to .create()
        # is the deployment name, not the raw model name.
        deployment = settings.azure_deployment or settings.model
        if not deployment:
            raise MissingLLMConfig(
                "AZURE_OPENAI_DEPLOYMENT (or LLM_MODEL) must be set for azure provider"
            )

        client = AzureOpenAI(
            api_key=settings.azure_api_key,
            azure_endpoint=settings.azure_endpoint,
            api_version=settings.azure_api_version,
        )
        return client, deployment

    raise MissingLLMConfig(f"Unsupported LLM_PROVIDER: {provider}")