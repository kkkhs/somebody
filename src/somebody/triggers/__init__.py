"""Three trigger detectors: @mention/DM, 3-in-a-row echo, and high-reaction proactive watcher."""

from somebody.triggers.echo import EchoDecision, EchoTrigger
from somebody.triggers.hot_reaction import HotReactionWatcher, WatchedMessage
from somebody.triggers.mention import MentionDecision, MentionTrigger

__all__ = [
    "EchoDecision",
    "EchoTrigger",
    "HotReactionWatcher",
    "MentionDecision",
    "MentionTrigger",
    "WatchedMessage",
]
