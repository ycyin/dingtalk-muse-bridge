#!/usr/bin/env python3
"""DingTalk Stream bridge listener for Muse.

Receives bot messages via DingTalk Stream mode, queues owner messages to
state/pending.json for the Muse hook worker, and ignores everyone else.
Credentials live in data/config.json (0600, never share).
"""
import asyncio
import fcntl
import json
import os
import sys
import time

import dingtalk_stream
from dingtalk_stream import AckMessage, ChatbotHandler, ChatbotMessage, Credential

import card as card_mod

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
STATE = os.path.join(BASE, "state")
CONFIG = os.path.join(DATA, "config.json")
OWNER = os.path.join(DATA, "owner.json")
PENDING = os.path.join(STATE, "pending.json")
HEARTBEAT = os.path.join(STATE, "heartbeat")
BIND_UNTIL = os.path.join(STATE, "bind_until")
UNKNOWN = os.path.join(STATE, "unknown_senders.json")


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def queue_message(entry):
    lock_path = PENDING + ".lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        batch = load_json(PENDING, [])
        if not isinstance(batch, list):
            batch = []
        if any(e.get("message_id") == entry["message_id"] for e in batch):
            return
        batch.append(entry)
        atomic_write(PENDING, batch)


class Handler(ChatbotHandler):
    async def process(self, callback):
        try:
            msg = ChatbotMessage.from_dict(callback.data)
            sender = msg.sender_staff_id or ""
            owner = load_json(OWNER, {})
            owner_ids = owner.get("owner_ids", [])

            if sender not in owner_ids:
                bind_until = 0
                try:
                    bind_until = float(open(BIND_UNTIL).read().strip())
                except Exception:
                    pass
                if not owner_ids and time.time() < bind_until and sender:
                    atomic_write(OWNER, {"owner_id": sender, "owner_ids": [sender]})
                    print(f"BIND_OK:{sender}", flush=True)
                    # fall through and queue this first message too
                else:
                    unknown = load_json(UNKNOWN, {})
                    rec = unknown.get(sender, {"count": 0})
                    rec["count"] += 1
                    rec["last_seen"] = int(time.time())
                    rec["nick"] = msg.sender_nick
                    unknown[sender] = rec
                    atomic_write(UNKNOWN, unknown)
                    return AckMessage.STATUS_OK, "OK"

            text = ""
            if msg.text is not None:
                text = getattr(msg.text, "content", "") or ""
            message_id = getattr(msg, "message_id", None) or f"dt-{int(time.time()*1000)}"
            # Skip redeliveries already queued (avoid duplicate cards).
            queued = load_json(PENDING, [])
            if isinstance(queued, list) and any(
                    e.get("message_id") == message_id for e in queued):
                return AckMessage.STATUS_OK, "OK"
            # Display mode is config-driven (data/config.json use_card,
            # default true for backward compatibility) and re-read per
            # message, so toggling needs no listener restart. Card mode
            # immediately delivers a "正在生成中" AI card that the reply
            # worker updates in place; non-card mode creates nothing and
            # the worker replies with one direct text/Markdown message
            # via the session webhook. Card failure -> webhook fallback.
            settings = card_mod.reply_settings()
            reactions = card_mod.reaction_settings()
            # Processing tag on the user's message as soon as it is
            # received (owner request 2026-12-20; text configurable
            # via processing_reaction, "" disables); reply.py recalls
            # it and puts the done_reaction tag once the reply is
            # delivered. Failure only loses the tag, never the message.
            reaction_error = await asyncio.to_thread(
                card_mod.add_reaction, message_id,
                getattr(msg, "conversation_id", None),
                reactions["processing_reaction"])
            if not reactions["processing_reaction"]:
                print("REACTION:SKIPPED processing_reaction disabled",
                      flush=True)
            else:
                print(f"REACTION:{'OK' if not reaction_error else 'FAILED:' + str(reaction_error)}",
                      flush=True)
            if settings["use_card"]:
                card_id, card_error = await asyncio.to_thread(
                    card_mod.create_card, msg.conversation_type,
                    getattr(msg, "conversation_id", None), sender,
                    msg.sender_nick, message_id, text,
                    reactions["processing_reaction"],
                    reactions["done_reaction"])
                print(f"CARD:{'OK' if card_id else 'FAILED:' + str(card_error)}",
                      flush=True)
            else:
                card_id, card_error = None, None
                print(f"CARD:SKIPPED reply_mode={settings['reply_mode']}",
                      flush=True)
            entry = {
                "message_id": message_id,
                "sender_id": sender,
                "sender_nick": msg.sender_nick,
                "conversation_type": msg.conversation_type,
                "conversation_id": getattr(msg, "conversation_id", None),
                "text": text,
                "session_webhook": msg.session_webhook,
                "session_webhook_expired_time": msg.session_webhook_expired_time,
                "card_out_track_id": card_id,
                "card_error": card_error,
                "use_card": settings["use_card"],
                "reply_mode": settings["reply_mode"],
                "processing_reaction": reactions["processing_reaction"],
                "done_reaction": reactions["done_reaction"],
                "processing_reaction_error": reaction_error,
                "ts": int(time.time()),
            }
            queue_message(entry)
            print(f"QUEUED:{entry['message_id']}", flush=True)
        except Exception as e:  # never crash the stream loop on one message
            print(f"HANDLER_ERROR:{e!r}", flush=True)
        return AckMessage.STATUS_OK, "OK"


async def heartbeat_loop():
    while True:
        try:
            with open(HEARTBEAT, "w") as f:
                f.write(str(int(time.time())))
        except Exception:
            pass
        await asyncio.sleep(20)


def main():
    cfg = load_json(CONFIG, None)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        print("NO_CONFIG: data/config.json missing client_id/client_secret", flush=True)
        return 2
    os.makedirs(STATE, exist_ok=True)
    credential = Credential(cfg["client_id"], cfg["client_secret"])
    client = dingtalk_stream.DingTalkStreamClient(credential)
    client.register_callback_handler(ChatbotMessage.TOPIC, Handler())

    async def run():
        asyncio.create_task(heartbeat_loop())
        await client.start()

    print("LISTENER_START", flush=True)
    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
