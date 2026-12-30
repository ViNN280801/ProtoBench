"""Shared channel and validation types."""

from protobench_core.channels import ChannelKind
from protobench_core.validation import Issue, Level, issue

__all__ = [
    "ChannelKind",
    "Issue",
    "Level",
    "issue",
]
