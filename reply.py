#!/usr/bin/env python3
"""Reply to a DingTalk bot message.

Usage: reply.py <session_webhook_url> [--card <out_track_id>]
Markdown text via stdin. With --card, first updates the AI card created
by the listener in place; on card failure falls back to the session
webhook. Prints SEND_OK_CARD / SEND_OK / SEND_OK_FALLBACK:<card error> /
SEND_FAILED:<detail>.
"""
import json
import sys

import requests

import card as card_mod


def send_webhook(url, text):
    payload = {
        "msgtype": "markdown",
        "markdown": {"title": "Muse", "text": text},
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


def main():
    args = sys.argv[1:]
    card_id = None
    if "--card" in args:
        i = args.index("--card")
        if i + 1 >= len(args):
            print("SEND_FAILED:usage reply.py <session_webhook_url> [--card <out_track_id>]")
            return 1
        card_id = args[i + 1]
        args = args[:i] + args[i + 2:]
    if len(args) != 1:
        print("SEND_FAILED:usage reply.py <session_webhook_url> [--card <out_track_id>]")
        return 1
    text = sys.stdin.read().strip()
    if not text:
        print("SEND_FAILED:empty text")
        return 1
    if card_id:
        error = card_mod.finish_card(card_id, text)
        if error is None:
            print("SEND_OK_CARD")
            return 0
        result = send_webhook(args[0], text)
        if result == "SEND_OK":
            print(f"SEND_OK_FALLBACK:card {error}")
            return 0
        print(f"{result} (card also failed: {error})")
        return 1
    result = send_webhook(args[0], text)
    print(result)
    return 0 if result == "SEND_OK" else 1


if __name__ == "__main__":
    sys.exit(main())
