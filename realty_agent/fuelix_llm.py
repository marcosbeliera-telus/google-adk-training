"""Minimal ADK model connector that talks to Fuel iX directly.

Fuel iX exposes an OpenAI-compatible `/v1/chat/completions` endpoint. ADK's
internal request/response types (`LlmRequest`/`LlmResponse`) use Gemini's
`google.genai.types.Content`, so this class only has to translate between
the two shapes and make the HTTP call.

Scope: text turns and tool calling. No streaming.
"""

from __future__ import annotations

import json
import os
from typing import AsyncGenerator

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.models.registry import LLMRegistry
from google.genai import types
from pydantic import Field


class FuelIXLlm(BaseLlm):
  """Calls Fuel iX's /v1/chat/completions endpoint directly."""

  # Defaults from the env let ADK build it from just a model name, which is
  # how LLMRegistry creates the judge model for LLM-based eval metrics.
  api_base: str = Field(default_factory=lambda: os.environ["FUELIX_BASE_URL"])
  api_key: str = Field(default_factory=lambda: os.environ["FUELIX_API_KEY"])

  @classmethod
  def supported_models(cls) -> list[str]:
    """Lists the model-name patterns LLMRegistry should route to this class.

    Returns:
      Regexes matched against model strings like "fuelix:gpt-4o-mini"; the
      registry strips the "fuelix:" prefix before creating the instance.
    """
    return [r"fuelix:.*"]

  # =========================== - ===========================

  def _content_to_messages(self, content: types.Content) -> list[dict]:
    """Converts one ADK message into one or more OpenAI-style chat messages.

    Args:
      content: ADK/Gemini message with a role ("user" or "model") and parts
        that can hold text, function calls or function responses.

    Returns:
      List of OpenAI message dicts: one "tool" message per function response,
      otherwise a single "user" or "assistant" message.
    """
    text = ""
    tool_calls = []
    tool_messages = []
    for part in content.parts or []:
      if part.text:
        text += part.text
      if part.function_call:
        tool_calls.append({
            "id": part.function_call.id,
            "type": "function",
            "function": {
                "name": part.function_call.name,
                "arguments": json.dumps(part.function_call.args or {}),
            },
        })
      if part.function_response:
        tool_messages.append({
            "role": "tool",
            "tool_call_id": part.function_response.id,
            "content": json.dumps(part.function_response.response, default=str),
        })

    # ADK sends tool results as function_response parts; OpenAI expects one
    # "tool" message per result, linked to its call by tool_call_id.
    if tool_messages:
      return tool_messages

    if content.role == "model":
      message = {"role": "assistant", "content": text or None}
      if tool_calls:
        message["tool_calls"] = tool_calls
      return [message]

    return [{"role": "user", "content": text}]

  # =========================== - ===========================

  def _build_messages(self, llm_request: LlmRequest) -> list[dict]:
    """Builds the full OpenAI `messages` list: system prompt plus history.

    Args:
      llm_request: ADK request with the agent instruction and all turns so far.

    Returns:
      List of OpenAI-style message dicts, system message first.
    """
    messages = []
    # ADK always passes the agent instruction as a plain string.
    if llm_request.config.system_instruction:
      messages.append(
          {"role": "system", "content": llm_request.config.system_instruction}
      )
    for content in llm_request.contents:
      messages.extend(self._content_to_messages(content))
    return messages

  # =========================== - ===========================

  def _build_tools(self, llm_request: LlmRequest) -> list[dict]:
    """Converts the agent's ADK tool declarations into OpenAI `tools` format.

    Args:
      llm_request: ADK request whose config holds the tool declarations.

    Returns:
      List of {"type": "function", "function": {...}} dicts; empty if the
      agent has no tools.
    """
    tools = []
    for tool in llm_request.config.tools or []:
      for declaration in tool.function_declarations or []:
        tools.append({
            "type": "function",
            "function": {
                "name": declaration.name,
                "description": declaration.description or "",
                # ADK already builds a standard JSON Schema from the type hints.
                "parameters": declaration.parameters_json_schema
                or {"type": "object", "properties": {}},
            },
        })
    return tools

  # =========================== - ===========================

  def _message_to_content(self, message: dict) -> types.Content:
    """Converts an OpenAI assistant message into an ADK model message.

    Args:
      message: The "message" object from a Fuel iX chat completion choice.

    Returns:
      ADK Content with role "model" holding the reply text and/or one
      function_call part per tool call requested by the model.
    """
    parts = []
    if message.get("content"):
      parts.append(types.Part(text=message["content"]))
    for tool_call in message.get("tool_calls") or []:
      parts.append(
          types.Part(
              function_call=types.FunctionCall(
                  id=tool_call["id"],
                  name=tool_call["function"]["name"],
                  args=json.loads(tool_call["function"]["arguments"] or "{}"),
              )
          )
      )
    return types.Content(role="model", parts=parts)

  # =========================== - ===========================

  async def generate_content_async(
      self, llm_request: LlmRequest, stream: bool = False
  ) -> AsyncGenerator[LlmResponse, None]:
    """Sends the conversation to Fuel iX and yields the model's reply.

    Args:
      llm_request: ADK request with the instruction, conversation history and
        tool declarations.
      stream: Must be False; streaming is not supported yet.

    Yields:
      A single LlmResponse with the reply (text and/or function calls) and
      token usage.
    """
    if stream:
      raise NotImplementedError("FuelIXLlm does not support streaming yet.")

    payload = {
        # ADK's eval judge passes the registry string ("fuelix:gpt-4o-mini")
        # as-is, but Fuel iX only knows the bare model name.
        "model": self.model.removeprefix("fuelix:"),
        "messages": self._build_messages(llm_request),
    }
    tools = self._build_tools(llm_request)
    if tools:
      payload["tools"] = tools

    async with httpx.AsyncClient() as client:
      response = await client.post(
          f"{self.api_base}/chat/completions",
          json=payload,
          headers={"Authorization": f"Bearer {self.api_key}"},
          timeout=30.0,
      )
      response.raise_for_status()
      data = response.json()

    # Map OpenAI-style token usage to ADK's (Gemini-style) usage metadata.
    usage = data.get("usage") or {}
    usage_metadata = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=usage.get("prompt_tokens"),
        candidates_token_count=usage.get("completion_tokens"),
        total_token_count=usage.get("total_tokens"),
    )

    yield LlmResponse(
        model_version=data.get("model"),
        content=self._message_to_content(data["choices"][0]["message"]),
        usage_metadata=usage_metadata,
    )

# =========================== - ===========================

async def call_llm_model(prompt: str, model: str) -> str:
  """Sends one prompt to a Fuel iX model and returns its text reply.

  For our own calls outside the agent loop (classifier, eval judges). The agent
  itself goes through ADK, which calls `FuelIXLlm.generate_content_async`.

  Args:
    prompt: The full text to send as a single user message.
    model: Fuel iX model name, e.g. "gpt-4o-mini".

  Returns:
    The model's text reply, or an empty string if it had none.
  """
  llm = FuelIXLlm(model=model)
  request = LlmRequest(
      model=model,
      contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
  )
  reply = ""
  async for response in llm.generate_content_async(request):
    if response.content and response.content.parts:
      reply = "".join(part.text or "" for part in response.content.parts)
  return reply

# =========================== - ===========================

# Lets ADK build this class from a model string such as "fuelix:gpt-4o-mini".
LLMRegistry.register(FuelIXLlm)
