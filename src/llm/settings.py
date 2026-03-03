import os
from dataclasses import dataclass
from typing import Optional


@dataclass
class LLMSettings:
    """
    Global provider selection (one provider at a time).
    Providers:
      - openai
      - azure
      - deepinfra (OpenAI-compatible)
      - openrouter (OpenAI-compatible)
    """

    # Global selection
    provider: str = os.getenv("LLM_PROVIDER", "openai").lower()
    model: str = os.getenv("LLM_MODEL", "gpt-4o")

    # Generation controls
    temperature: float = float(os.getenv("LLM_TEMPERATURE", "0.2"))
    max_tokens: Optional[int] = (
        int(os.getenv("LLM_MAX_TOKENS")) if os.getenv("LLM_MAX_TOKENS") else None
    )

    # OpenAI-compatible
    openai_api_key: Optional[str] = os.getenv("OPENAI_API_KEY")
    openai_base_url: Optional[str] = os.getenv("OPENAI_BASE_URL")

    # OpenRouter optional headers (recommended by OpenRouter)
    openrouter_site_url: Optional[str] = os.getenv("OPENROUTER_SITE_URL")
    openrouter_app_name: Optional[str] = os.getenv("OPENROUTER_APP_NAME")

    # Azure OpenAI
    azure_endpoint: Optional[str] = os.getenv("AZURE_OPENAI_ENDPOINT")
    azure_api_key: Optional[str] = os.getenv("AZURE_OPENAI_API_KEY")
    azure_api_version: str = os.getenv("AZURE_OPENAI_API_VERSION", "2024-12-01-preview")
    azure_deployment: Optional[str] = os.getenv("AZURE_OPENAI_DEPLOYMENT")

    def resolved_base_url(self) -> Optional[str]:
        """
        If OPENAI_BASE_URL is not explicitly set, infer it from the provider for
        OpenAI-compatible hosts.
        """
        if self.openai_base_url:
            return self.openai_base_url

        if self.provider == "deepinfra":
            return "https://api.deepinfra.com/v1/openai"

        if self.provider == "openrouter":
            return "https://openrouter.ai/api/v1"

        # openai: None means default OpenAI base URL
        return None