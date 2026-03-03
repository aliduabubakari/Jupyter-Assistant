from src.agents.prompt import SYSTEM_MESSAGE_EDITOR
from src.agents.tools import tools, call_function
import asyncio
from src.agents.utils import broadcast_message
import json
from typing import Dict, Any
import logging

from src.llm.settings import LLMSettings
from src.llm.client_factory import get_client_and_model, MissingLLMConfig


# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _is_gpt5_model(model_name: str) -> bool:
    # Your rule mentions gpt-5-mini specifically; this covers the whole gpt-5 family too.
    return model_name.startswith("gpt-5")


def _build_chat_create_kwargs(
    *,
    model: str,
    messages,
    tools_,
    temperature: float,
    max_tokens: int | None,
    stream: bool,
    tool_choice: str,
    parallel_tool_calls: bool | None = None,
) -> dict:
    """
    Centralizes provider/model quirks.

    - gpt-5-mini:
      - temperature must be 0.0 (cannot be changed)
      - uses max_completion_tokens (not max_tokens)
    """
    is_gpt5 = _is_gpt5_model(model)

    final_temperature = 0.0 if is_gpt5 else temperature

    kwargs = {
        "model": model,
        "messages": messages,
        "tools": tools_,
        "tool_choice": tool_choice,
        "stream": stream,
        "temperature": final_temperature,
    }

    # Only set if caller provides it; some SDK versions/providers can be picky.
    if parallel_tool_calls is not None:
        kwargs["parallel_tool_calls"] = parallel_tool_calls

    if max_tokens is not None:
        if is_gpt5:
            kwargs["max_completion_tokens"] = max_tokens
        else:
            kwargs["max_tokens"] = max_tokens

    return kwargs


class Agent:
    def __init__(self):
        self.message_history = []

        # Global provider configuration
        self.settings = LLMSettings()

        # Lazy init (prevents container crash when key is missing)
        self._client = None
        self._model_name = None

    def clear_history(self):
        """Clear the message history and reset to initial state"""
        self.message_history = []
        return "Message history cleared."

    def _ensure_client(self):
        if self._client is not None and self._model_name is not None:
            return
        self._client, self._model_name = get_client_and_model(self.settings)
        logger.info(
            "LLM configured: provider=%s model=%s",
            self.settings.provider,
            self._model_name,
        )

    async def process_query(self, query: Dict[str, Any]):
        # Handle special commands
        if query.get("message", "").strip().lower() == "clear_history":
            result = self.clear_history()
            print("Cleared history")
            return result

        # Ensure LLM is configured (do NOT crash server if missing)
        try:
            self._ensure_client()
        except MissingLLMConfig as e:
            await broadcast_message(
                "Assistant",
                (
                    "\n\nLLM is not configured.\n"
                    f"- Error: {e}\n"
                    "- Fix: set the required keys in `.env` (docker compose) or environment variables.\n"
                    "  For OpenAI/DeepInfra/OpenRouter: OPENAI_API_KEY\n"
                    "  For Azure: AZURE_OPENAI_ENDPOINT + AZURE_OPENAI_API_KEY + AZURE_OPENAI_DEPLOYMENT\n\n"
                ),
            )
            return

        selected_cells_content = query.get("selected_cells", "")
        user_message = query.get("message", "")

        if not hasattr(self, "message_history"):
            self.message_history = []

        if selected_cells_content:
            file_context = "# Inputs\n\n# Current Cells\n Here are the cells i am looking at\n"

            if len(self.message_history) > 0:
                messages = self.message_history.copy()
                messages.append(
                    {
                        "role": "user",
                        "content": file_context + selected_cells_content,
                        "name": "potential_context",
                    }
                )
                messages.append({"role": "user", "content": "\n\n" + user_message})
            else:
                messages = [
                    {"role": "system", "content": SYSTEM_MESSAGE_EDITOR},
                    {"role": "user", "content": file_context + selected_cells_content},
                    {"role": "user", "content": "\n\n" + user_message},
                ]
                self.message_history = messages.copy()
        else:
            if len(self.message_history) > 0:
                messages = self.message_history.copy()
                messages.append({"role": "user", "content": "\n\n" + user_message})
            else:
                messages = [
                    {"role": "system", "content": SYSTEM_MESSAGE_EDITOR},
                    {"role": "user", "content": "\n\n" + user_message},
                ]
                self.message_history = messages.copy()

        logger.info("Whole Messages: %s", json.dumps(messages, indent=2))

        # --- First completion ---
        create_kwargs = _build_chat_create_kwargs(
            model=self._model_name,
            messages=messages,
            tools_=tools,
            temperature=self.settings.temperature,
            max_tokens=self.settings.max_tokens,
            stream=True,
            tool_choice="auto",
            parallel_tool_calls=(self.settings.provider == "deepinfra"),
        )

        response = self._client.chat.completions.create(**create_kwargs)

        assistant_message = {"role": "assistant", "content": ""}

        # Process the streaming response
        for chunk in response:
            delta = chunk.choices[0].delta

            # Handle content chunks
            if delta.content:
                content = delta.content
                assistant_message["content"] += content
                await broadcast_message("Assistant", content)
                await asyncio.sleep(0)

            # Handle tool calls
            elif hasattr(delta, "tool_calls") and delta.tool_calls:
                if "tool_calls" not in assistant_message:
                    assistant_message["tool_calls"] = []

                for tool_call in delta.tool_calls:
                    tool_call_index = tool_call.index

                    # Initialize or update tool call
                    while len(assistant_message["tool_calls"]) <= tool_call_index:
                        assistant_message["tool_calls"].append(
                            {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            }
                        )

                    current_call = assistant_message["tool_calls"][tool_call_index]

                    # Update ID if present
                    if hasattr(tool_call, "id") and tool_call.id is not None:
                        current_call["id"] = tool_call.id

                    # Update function information if present
                    if hasattr(tool_call, "function"):
                        if (
                            hasattr(tool_call.function, "name")
                            and tool_call.function.name is not None
                        ):
                            current_call["function"]["name"] = tool_call.function.name
                        if (
                            hasattr(tool_call.function, "arguments")
                            and tool_call.function.arguments is not None
                        ):
                            current_call["function"]["arguments"] += (
                                tool_call.function.arguments
                            )

        # Clean up any remaining null values before appending
        if "tool_calls" in assistant_message:
            for call in assistant_message["tool_calls"]:
                if not call["id"]:
                    call["id"] = ""
                if not call["function"]["name"]:
                    call["function"]["name"] = ""
                if not call["function"]["arguments"]:
                    call["function"]["arguments"] = "{}"

        logger.info(
            "Debug - Assistant response: %s", json.dumps(assistant_message, indent=2)
        )
        messages.append(assistant_message)

        tool_calls = assistant_message.get("tool_calls", [])
        counter = 0

        # --- Tool loop ---
        while tool_calls and counter < 10:
            for tool_call in tool_calls:
                try:
                    name = tool_call["function"]["name"] or ""
                    args = tool_call["function"]["arguments"] or "{}"

                    tool_message = f"{counter}. round: Calling *tool {name}*"
                    await broadcast_message("Assistant", f"\n\n🔧 {tool_message}\n\n")

                    tool_result = await call_function(name, args)
                    await asyncio.sleep(0)
                except Exception as e:
                    error_message = f"Error calling tool {name}: {str(e)}"
                    await broadcast_message(
                        "Assistant", f"\n\nError message: {error_message}\n\n"
                    )
                    await asyncio.sleep(0)
                    tool_result = error_message

                toolresult = {
                    "role": "tool",
                    "tool_call_id": tool_call["id"] or "",
                    "name": name or "",
                    "content": str(tool_result),
                }
                messages.append(toolresult)

                logger.info(
                    "Debug - Tool call Result: %s", json.dumps(toolresult, indent=2)
                )

            # Next completion
            tool_choice = "auto" if counter < 9 else "none"

            create_kwargs_2 = _build_chat_create_kwargs(
                model=self._model_name,
                messages=messages,
                tools_=tools,
                temperature=self.settings.temperature,
                max_tokens=self.settings.max_tokens,
                stream=True,
                tool_choice=tool_choice,
                parallel_tool_calls=(self.settings.provider == "deepinfra"),
            )

            response_2 = self._client.chat.completions.create(**create_kwargs_2)

            assistant_message = {"role": "assistant", "content": ""}

            for chunk in response_2:
                delta = chunk.choices[0].delta

                if delta.content:
                    content = delta.content
                    assistant_message["content"] += content
                    await broadcast_message("Assistant", content)
                    await asyncio.sleep(0)

                elif hasattr(delta, "tool_calls") and delta.tool_calls:
                    if "tool_calls" not in assistant_message:
                        assistant_message["tool_calls"] = []

                    for tool_call in delta.tool_calls:
                        tool_call_index = tool_call.index

                        while len(assistant_message["tool_calls"]) <= tool_call_index:
                            assistant_message["tool_calls"].append(
                                {
                                    "id": "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                }
                            )

                        current_call = assistant_message["tool_calls"][tool_call_index]

                        if hasattr(tool_call, "id") and tool_call.id is not None:
                            current_call["id"] = tool_call.id

                        if hasattr(tool_call, "function"):
                            if (
                                hasattr(tool_call.function, "name")
                                and tool_call.function.name is not None
                            ):
                                current_call["function"]["name"] = tool_call.function.name
                            if (
                                hasattr(tool_call.function, "arguments")
                                and tool_call.function.arguments is not None
                            ):
                                current_call["function"]["arguments"] += (
                                    tool_call.function.arguments
                                )

            if "tool_calls" in assistant_message:
                for call in assistant_message["tool_calls"]:
                    if not call["id"]:
                        call["id"] = ""
                    if not call["function"]["name"]:
                        call["function"]["name"] = ""
                    if not call["function"]["arguments"]:
                        call["function"]["arguments"] = "{}"

            logger.info(
                "Debug - Assistant response: %s", json.dumps(assistant_message, indent=2)
            )
            messages.append(assistant_message)
            tool_calls = assistant_message.get("tool_calls", [])
            counter += 1

        # Save conversation
        self.message_history = messages.copy()
        logger.info("Agent: Completion message sent")
        return