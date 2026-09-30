"""Custom ADK eval metrics: Context Recall and Context Precision.

Both use an LLM judge (gpt-4o-mini through FuelIXLlm). The "context" is what
the agent's tools returned during the invocation, e.g. the agency info text
or the property rows. `adk eval` loads them from `evals/test_config.json`.
"""

import json
import re
import statistics
from typing import Any, Optional

from google.adk.evaluation.eval_case import Invocation, get_all_tool_responses
from google.adk.evaluation.eval_metrics import EvalMetric
from google.adk.evaluation.evaluator import EvaluationResult, PerInvocationResult
from google.adk.evaluation.llm_as_judge_utils import get_eval_status
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from .fuelix_llm import FuelIXLlm

JUDGE_MODEL = "gpt-4o-mini"
DEFAULT_THRESHOLD = 0.8

RECALL_PROMPT = """You evaluate a retrieval system.

<question>
{question}
</question>

<reference_answer>
{reference}
</reference_answer>

<retrieved_context>
{context}
</retrieved_context>

Split the reference answer into its individual factual claims. For each claim,
say whether it can be found in the retrieved context (supported) or not.
Reply with ONLY this JSON, no other text:
{{"claims": [{{"claim": "...", "supported": true}}]}}
"""

PRECISION_PROMPT = """You evaluate a retrieval system.

<question>
{question}
</question>

<retrieved_chunks>
{chunks}
</retrieved_chunks>

For each numbered chunk, say whether it contains information that is useful
to answer the question (relevant) or not.
Reply with ONLY this JSON, no other text:
{{"chunks": [{{"index": 1, "relevant": true}}]}}
"""

# =========================== - ===========================

def _text(content: Optional[types.Content]) -> str:
  """Joins the text parts of a message.

  Args:
    content: A message, or None.

  Returns:
    The concatenated text, or an empty string.
  """
  if content is None or not content.parts:
    return ""
  return "".join(part.text or "" for part in content.parts)

# =========================== - ===========================

def _unwrap(response: dict) -> Any:
  """Unwraps a tool response into plain data.

  MCP tools arrive as {"content": [{"type": "text", "text": "<json>"}]}; local
  tools already return the dict itself.

  Args:
    response: The `response` of a function response.

  Returns:
    The parsed JSON payload for MCP tools, otherwise the dict unchanged.
  """
  content = response.get("content")
  if isinstance(content, list) and content and "text" in content[0]:
    try:
      return json.loads(content[0]["text"])
    except json.JSONDecodeError:
      return content[0]["text"]
  return response

# =========================== - ===========================

def _chunks(invocation: Invocation) -> list[str]:
  """Splits everything the tools returned in an invocation into chunks.

  A list of rows (properties, bookings) becomes one chunk per row; any other
  tool response is a single chunk.

  Args:
    invocation: The invocation to read tool responses from.

  Returns:
    List of chunk texts, empty if no tool was called.
  """
  chunks = []
  for tool_response in get_all_tool_responses(invocation.intermediate_data):
    payload = _unwrap(tool_response.response or {})
    rows = None
    if isinstance(payload, dict):
      rows = next(
          (v for v in payload.values() if isinstance(v, list) and v and isinstance(v[0], dict)),
          None,
      )
    if rows:
      chunks.extend(json.dumps(row, ensure_ascii=False) for row in rows)
    else:
      chunks.append(json.dumps(payload, ensure_ascii=False))
  return chunks

# =========================== - ===========================

async def _ask_judge(prompt: str) -> dict:
  """Sends a prompt to the judge model and parses its JSON reply.

  Args:
    prompt: The full judge prompt, which must ask for a JSON-only reply.

  Returns:
    The parsed JSON object, or an empty dict if the reply had none.
  """
  judge = FuelIXLlm(model=JUDGE_MODEL)
  request = LlmRequest(
      model=JUDGE_MODEL,
      contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
  )
  reply = ""
  async for response in judge.generate_content_async(request):
    reply = _text(response.content)
  match = re.search(r"\{.*\}", reply, re.DOTALL)
  return json.loads(match.group(0)) if match else {}

# =========================== - ===========================

def _build_result(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: Optional[list[Invocation]],
    scores: list[Optional[float]],
) -> EvaluationResult:
  """Packs per-invocation scores into the EvaluationResult ADK expects.

  Args:
    eval_metric: The metric being evaluated; its criterion holds the threshold.
    actual_invocations: What the agent did.
    expected_invocations: The evalset references, if any.
    scores: One score (or None if not evaluable) per invocation.

  Returns:
    EvaluationResult with per-invocation scores and their mean as overall.
  """
  threshold = eval_metric.criterion.threshold if eval_metric.criterion else DEFAULT_THRESHOLD
  expected_list = expected_invocations or [None] * len(actual_invocations)
  per_invocation = [
      PerInvocationResult(
          actual_invocation=actual,
          expected_invocation=expected,
          score=score,
          eval_status=get_eval_status(score, threshold),
      )
      for actual, expected, score in zip(actual_invocations, expected_list, scores)
  ]
  valid = [s for s in scores if s is not None]
  overall = statistics.mean(valid) if valid else None
  return EvaluationResult(
      overall_score=overall,
      overall_eval_status=get_eval_status(overall, threshold),
      per_invocation_results=per_invocation,
  )

# =========================== - ===========================

async def context_recall(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: Optional[list[Invocation]] = None,
    conversation_scenario: Any = None,
) -> EvaluationResult:
  """Scores how much of the reference answer is backed by what the tools returned.

  Args:
    eval_metric: The metric being evaluated.
    actual_invocations: What the agent did.
    expected_invocations: The evalset references; their final_response is the
      reference answer.
    conversation_scenario: Unused.

  Returns:
    EvaluationResult where each score is supported claims / total claims.
  """
  scores: list[Optional[float]] = []
  for index, actual in enumerate(actual_invocations):
    expected = expected_invocations[index] if expected_invocations else None
    reference = _text(expected.final_response) if expected else ""
    chunks = _chunks(actual)
    if not reference or not chunks:
      scores.append(None)
      continue
    verdict = await _ask_judge(RECALL_PROMPT.format(
        question=_text(actual.user_content),
        reference=reference,
        context="\n".join(chunks),
    ))
    claims = verdict.get("claims", [])
    scores.append(sum(1 for c in claims if c.get("supported")) / len(claims) if claims else None)
  return _build_result(eval_metric, actual_invocations, expected_invocations, scores)

# =========================== - ===========================

async def context_precision(
    eval_metric: EvalMetric,
    actual_invocations: list[Invocation],
    expected_invocations: Optional[list[Invocation]] = None,
    conversation_scenario: Any = None,
) -> EvaluationResult:
  """Scores how much of what the tools returned is relevant to the question.

  Args:
    eval_metric: The metric being evaluated.
    actual_invocations: What the agent did.
    expected_invocations: The evalset references (unused by this metric).
    conversation_scenario: Unused.

  Returns:
    EvaluationResult where each score is relevant chunks / total chunks.
  """
  scores: list[Optional[float]] = []
  for actual in actual_invocations:
    chunks = _chunks(actual)
    if not chunks:
      scores.append(None)
      continue
    numbered = "\n".join(f"[{i}] {chunk}" for i, chunk in enumerate(chunks, start=1))
    verdict = await _ask_judge(PRECISION_PROMPT.format(
        question=_text(actual.user_content), chunks=numbered
    ))
    judged = verdict.get("chunks", [])
    scores.append(sum(1 for c in judged if c.get("relevant")) / len(judged) if judged else None)
  return _build_result(eval_metric, actual_invocations, expected_invocations, scores)
