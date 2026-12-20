#!/usr/bin/env python3
"""Reply to a DingTalk bot message.

Usage: reply.py <session_webhook_url> [--card <out_track_id>]
                [--message-id <id> --conversation-id <id>]
Markdown text via stdin. With --card, first updates the AI card created
by the listener in place; on card failure falls back to the session
webhook. Without --card (data/config.json "use_card": false), sends one
direct message via the session webhook in the configured reply_format
("markdown" by default, or plain "text"). A card that was already
created is always finished, even if use_card was just toggled off, so
no "正在生成中" card is left stuck.

The listener tags the user's message with the configured
processing_reaction label (default "处理中") on receipt; once the
reply is delivered this script recalls that tag and adds the
done_reaction completion tag (default "OK") — same in card and
non-card mode (owner request 2026-12-20; either label can be set
to "" in data/config.json to disable it). The label texts are
snapshotted per message by the listener, so a config edit
mid-flight still recalls exactly what was put on. The Markdown
title is a one-line summary of the reply itself, so the
conversation list previews the AI content instead of a fixed
"Muse". Reaction targets come from
--message-id/--conversation-id, the card's stashed state, or
the claimed batch in state/processing.json. A failed reaction is
reported in parentheses but does not fail the send. Prints
SEND_OK_CARD / SEND_OK / SEND_OK_FALLBACK:<card error> /
SEND_FAILED:<detail>.
"""
import json
import os
import sys

import requests

import card as card_mod

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state")


def send_webhook(url, text, msgtype="markdown"):
    if msgtype == "text":
        # Plain text: the conversation-list preview shows the text
        # itself (a Markdown message previews its title instead).
        payload = {"msgtype": "text", "text": {"content": text}}
    else:
        # The list preview shows the Markdown title, so make it a
        # summary of the reply, not a fixed product name.
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": card_mod.summary_text(text)[:60],
                         "text": text},
        }
    resp = None
    data = {}
    last_err = None
    for attempt in range(2):
        try:
            resp = requests.post(url, json=payload, timeout=(5, 30))
            data = resp.json()
            last_err = None
            break
        except Exception as e:
            last_err = e
    if last_err is not None:
        return f"SEND_FAILED:{last_err!r}"
    if resp.status_code == 200 and data.get("errcode", 0) == 0:
        return "SEND_OK"
    return f"SEND_FAILED:http={resp.status_code} body={json.dumps(data, ensure_ascii=False)[:300]}"


def _batch_targets(webhook_url):
    """(message_id, conversation_id, processing_label, done_label)
    tuples for the claimed batch. Labels are the listener's per-message
    snapshot; None (older queue entries) means read current config.

    The worker claims pending.json -> processing.json before replying
    and merges the batch into one reply, so every entry there gets its
    processing tag recalled. Fall back to the pending entry matching
    this session webhook."""
    for name in ("processing.json", "pending.json"):
        try:
            with open(os.path.join(STATE, name)) as f:
                batch = json.load(f)
        except Exception:
            continue
        if not isinstance(batch, list):
            continue
        if name == "pending.json":
            batch = [e for e in batch
                     if e.get("session_webhook") == webhook_url]
        targets = [(e.get("message_id"), e.get("conversation_id"),
                    e.get("processing_reaction"),
                    e.get("done_reaction"))
                   for e in batch
                   if e.get("message_id") and e.get("conversation_id")]
        if targets:
            return targets
    return []


def _finish_reactions(targets, add_ok):
    """Recall the processing label on each target; optionally add the
    done label. Returns a parenthetical suffix describing failures,
    or ''."""
    problems = []
    seen = set()
    for message_id, conversation_id, processing_label, done_label in targets:
        if (message_id, conversation_id) in seen:
            continue
        seen.add((message_id, conversation_id))
        err = card_mod.recall_reaction(
            message_id, conversation_id, processing_label)
        if err:
            problems.append(
                f"{processing_label!r} recall failed: {err}")
        if add_ok:
            err = card_mod.add_reaction(
                message_id, conversation_id, done_label)
            if err:
                problems.append(f"{done_label!r} reaction failed: {err}")
    return f" ({'; '.join(problems)})" if problems else ""


def main():
    args = sys.argv[1:]
    card_id = None
    explicit = []
    for flag in ("--card", "--message-id", "--conversation-id"):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                print("SEND_FAILED:usage reply.py <session_webhook_url> "
                      "[--card <out_track_id>] "
                      "[--message-id <id> --conversation-id <id>]")
                return 1
            if flag == "--card":
                card_id = args[i + 1]
            else:
                explicit.append(args[i + 1])
            args = args[:i] + args[i + 2:]
    if len(args) != 1 or len(explicit) not in (0, 2):
        print("SEND_FAILED:usage reply.py <session_webhook_url> "
              "[--card <out_track_id>] "
              "[--message-id <id> --conversation-id <id>]")
        return 1
    text = sys.stdin.read().strip()
    if not text:
        print("SEND_FAILED:empty text")
        return 1
    targets = [tuple(explicit) + (None, None)] if explicit else []
    if card_id:
        # Peek before finish_card pops the stashed state.
        state = card_mod.peek_state(card_id)
        if state.get("message_id") and state.get("conversation_id"):
            # Front, so its label snapshot wins dedupe over an
            # explicit --message-id target for the same message.
            targets.insert(0, (state["message_id"],
                               state["conversation_id"],
                               state.get("processing_reaction"),
                               state.get("done_reaction")))
        if not targets:
            targets = _batch_targets(args[0])
        error = card_mod.finish_card(card_id, text)
        if error is None:
            print("SEND_OK_CARD" + _finish_reactions(targets, add_ok=True))
            return 0
        result = send_webhook(
            args[0], text, card_mod.reply_settings()["reply_format"])
        if result == "SEND_OK":
            suffix = _finish_reactions(targets, add_ok=True)
            print(f"SEND_OK_FALLBACK:card {error}{suffix}")
            return 0
        print(f"{result} (card also failed: {error})")
        return 1
    if not targets:
        targets = _batch_targets(args[0])
    result = send_webhook(
        args[0], text, card_mod.reply_settings()["reply_format"])
    if result == "SEND_OK":
        print(result + _finish_reactions(targets, add_ok=True))
        return 0
    print(result)
    return 1


if __name__ == "__main__":
    sys.exit(main())
