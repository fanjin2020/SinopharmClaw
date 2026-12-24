"""Feedback persistence — ORM and SQL repository."""

from sinopharm.persistence.feedback.model import FeedbackRow
from sinopharm.persistence.feedback.sql import FeedbackRepository

__all__ = ["FeedbackRepository", "FeedbackRow"]
