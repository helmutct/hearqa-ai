"""Chats package — Adi-first chat surface.

Replaces ``live_ai/router.py``'s session-bound flow. Each row in DDB is
a CHAT#{chatId} with chatType discriminating general / live_audio /
live_visual / practice. Live capture path stays in ``live_ai/`` for the
coexistence window.
"""
