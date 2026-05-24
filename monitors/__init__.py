"""
Platform monitors for the AI Social Listening & Outreach Pipeline.

This package provides monitor implementations for Reddit, Twitter/X,
and Discord that scan for keyword-matched leads and feed them into the
qualification pipeline.

Exports:
    Lead            — universal lead data model (Pydantic)
    BaseMonitor     — abstract base class every monitor inherits from
    RedditMonitor   — Reddit monitor via PRAW
    TwitterMonitor  — Twitter/X monitor via RSS / Nitter
    DiscordMonitor  — Discord monitor via discord.py
"""

from monitors.base_monitor import BaseMonitor, Lead

__all__ = [
    "Lead",
    "BaseMonitor",
]
