"""Tools of the closing agent: pass a question to a human advisor, save the visitor's feedback."""

import uuid  # ids of new handoffs and feedback rows

from ...shared.db import read_write_connection  # database access

MAX_QUESTION_LENGTH = 1000
MAX_SUMMARY_LENGTH = 1000
MAX_COMMENT_LENGTH = 1000

# =========================== - ===========================

def handoff_to_human(email: str, question: str, summary: str) -> dict:
  """Passes a visitor's question to a human advisor of the agency.

  Use this only after you offered a human advisor and the visitor said yes.
  It is for questions about the agency, its properties or visits that
  get_agency_info and get_properties couldn't answer. Never use it for
  off-topic questions (weather, jokes, general knowledge).

  Args:
    email: The visitor's email, where the advisor will contact them.
    question: The visitor's question, in their own words.
    summary: A very short summary of the whole conversation so far (what the
      visitor wanted, what you answered, why you couldn't help), written
      for the advisor who will read it without seeing the chat.

  Returns:
    Dict with status "success", the "handoff" (id, email, question, summary,
    status) and a "message" to relay to the visitor, or status "error" and a
    message if the question or the summary is empty or too long.
  """
  question = question.strip()

  # Reject empty user's question
  if not question:
    return {"status": "error", "message": "The question is empty; ask the visitor what they need."}
  # Reject long user's question
  if len(question) > MAX_QUESTION_LENGTH:
    return {"status": "error", "message": f"The question is too long (max {MAX_QUESTION_LENGTH} characters); summarize it."}

  summary = summary.strip()
  # Reject empty summaries
  if not summary:
    return {"status": "error", "message": "The summary is empty; write a short summary of the conversation."}
  # Reject long summaries
  if len(summary) > MAX_SUMMARY_LENGTH:
    return {"status": "error", "message": f"The summary is too long (max {MAX_SUMMARY_LENGTH} characters); shorten it."}

  email = email.strip()
  conn = read_write_connection()

  try:
    # The model sometimes repeats an identical call; reuse the open handoff
    # instead of logging the same question twice.
    row = conn.execute(
        """
        SELECT id FROM handoffs
        WHERE lower(email) = lower(?) AND question = ? AND status = 'open'
        """,
        (email, question),
    ).fetchone()

    if row is None:
      handoff_id = str(uuid.uuid4())
      conn.execute(
          "INSERT INTO handoffs (id, email, question, summary) VALUES (?, ?, ?, ?)",
          (handoff_id, email, question, summary),
      )
      conn.commit()
    else:
      handoff_id = row["id"]

  finally:
    conn.close()

  return {
      "status": "success",
      "handoff": {"id": handoff_id, "email": email, "question": question, "summary": summary, "status": "open"},
      "message": f"An advisor will contact the visitor at {email}.",
  }

# =========================== - ===========================

def submit_feedback(rating: int = 0, comment: str = "") -> dict:
  """Saves the visitor's feedback about the conversation (anonymous).

  Use this once per conversation, after asking the visitor to rate their
  experience. Call it also when the visitor doesn't want to give feedback,
  with rating 0, so the conversation is not asked again.

  Args:
    rating: The visitor's rating from 1 (very bad) to 5 (very good), or 0 if
      the visitor didn't want to rate.
    comment: The visitor's comment in their own words, or an empty string
      if they gave none.

  Returns:
    Dict with status "success" and the saved "feedback" (id, rating,
    comment), or status "error" and a message if the rating is not between
    0 and 5 or the comment is too long.
  """
  if not 0 <= rating <= 5:
    return {"status": "error", "message": "The rating must be a whole number from 1 to 5 (or 0 if the visitor declined)."}

  comment = comment.strip()
  # Reject long comments
  if len(comment) > MAX_COMMENT_LENGTH:
    return {"status": "error", "message": f"The comment is too long (max {MAX_COMMENT_LENGTH} characters); shorten it."}

  feedback_id = str(uuid.uuid4())
  # 0 means "declined": stored as NULL, which is what the table's CHECK allows.
  stored_rating = rating or None
  conn = read_write_connection()
  try:
    conn.execute(
        "INSERT INTO feedback (id, rating, comment) VALUES (?, ?, ?)",
        (feedback_id, stored_rating, comment or None),
    )
    conn.commit()
  finally:
    conn.close()

  return {
      "status": "success",
      "feedback": {"id": feedback_id, "rating": stored_rating, "comment": comment},
  }
