#!/usr/bin/env python3
"""DingTalk AI streaming-card helpers for the Muse bridge.

Flow: listener creates+delivers a card in PROCESSING state as soon as an
owner message arrives (the user sees "正在生成中" immediately); the reply worker
later updates the same card in place with the final Markdown (FINISHED).
Any failure returns an error string so callers can fall back to the plain
session-webhook Markdown message. Credentials are read from
data/config.json and never printed.
"""
import hashlib
import json
import os
import re
import uuid

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
CONFIG = os.path.join(DATA, "config.json")
CARD_CONFIG = os.path.join(DATA, "card.json")
CARD_STATE_DIR = os.path.join(BASE, "state", "cards")
ENDPOINT = "https://api.dingtalk.com"

# AICardStatus values from the official dingtalk-stream SDK.
PROCESSING, INPUTING, FINISHED, FAILED = 1, 2, 3, 5


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def _as_bool(value, default=True):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
    return default


def reply_settings():
    """Reply display settings from data/config.json, re-read per message
    so toggling takes effect on the next message without a restart.

    Backward compatible: a config with only client_id/client_secret
    behaves exactly as before (AI card, Markdown fallback). Optional:

        "use_card": false,          # default true
        "reply_format": "markdown"  # or "text"; used when not card

    A nested {"reply": {"use_card": ..., "format": ...}} and a
    "reply_mode": "card"|"markdown"|"text" alias are also accepted.
    Invalid values fall back to card/Markdown rather than breaking
    replies. Note DingTalk has no editable/streaming plain-text
    message: non-card replies are one direct text/Markdown message;
    true in-place streaming only exists on the AI card.
    """
    cfg = _load(CONFIG)
    if not isinstance(cfg, dict):
        cfg = {}
    merged = dict(cfg)
    nested = cfg.get("reply")
    if isinstance(nested, dict):
        merged.update(nested)
    use_card = _as_bool(merged.get("use_card", True), True)
    fmt = str(merged.get("reply_format",
                         merged.get("format", "markdown"))).strip().lower()
    if fmt not in ("markdown", "text"):
        fmt = "markdown"
    mode = str(merged.get("reply_mode", "")).strip().lower()
    if mode == "card":
        use_card = True
    elif mode in ("markdown", "text"):
        use_card, fmt = False, mode
    return {"use_card": use_card, "reply_format": fmt,
            "reply_mode": "card" if use_card else fmt}


DEFAULT_PROCESSING_REACTION = "处理中"
DEFAULT_DONE_REACTION = "OK"


def _reaction_text(value, default):
    # Missing/invalid -> default; an explicit empty string disables
    # that label entirely.
    if value is None or not isinstance(value, str):
        return default
    return value.strip()


def reaction_settings():
    """Emotion-label texts from data/config.json, re-read per message
    so edits take effect on the next message without a restart:

        "processing_reaction": "处理中",  # put on receipt, recalled after
        "done_reaction": "OK"            # put once the reply is sent

    Either may be set to "" to disable that label. A nested
    {"reactions": {"processing": ..., "done": ...}} is also accepted.
    Missing/invalid values fall back to the defaults above, so old
    configs behave exactly as before.
    """
    cfg = _load(CONFIG)
    if not isinstance(cfg, dict):
        cfg = {}
    nested = cfg.get("reactions")
    if not isinstance(nested, dict):
        nested = {}
    return {
        "processing_reaction": _reaction_text(
            cfg.get("processing_reaction", nested.get("processing")),
            DEFAULT_PROCESSING_REACTION),
        "done_reaction": _reaction_text(
            cfg.get("done_reaction", nested.get("done")),
            DEFAULT_DONE_REACTION),
    }


def _summary(text, fallback="正在生成中…"):
    # One-line plain-text summary for the conversation-list preview:
    # strip Markdown markers, collapse whitespace, cap the length.
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text or "")
    s = re.sub(r"[#>*`_~|]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return (s or fallback)[:100]


def _card_data(markdown, flow_status, query=""):
    # The reference AI-card template (see README)
    # binds lastMessage/config/query/preparations/charts/content/progress/
    # commandList; the previous AI-card template binds content/answer/
    # reasoning/hasReasoning/flowStatus and the SDK sample binds msgContent.
    # Send all aliases so either template renders. Per the Node example,
    # every cardParamMap value must be a string: non-strings are JSON-encoded.
    finished = flow_status == FINISHED
    # The template's lastMessage variable carries the question while
    # generating and "已完成：<question>" once finished, in case the
    # template binds it. The conversation-list preview itself stays
    # the generic "交互卡片消息" (owner preference 2026-12-20: a
    # trailing "已完成：…" text message looked ugly); completion is
    # signalled by an "OK" emotion reply on the user's message
    # instead (see add_reaction).
    if query:
        summary = ("已完成：" + _summary(query))[:100] if finished \
            else _summary(query)
    else:
        summary = _summary(markdown)
    raw = {
        "lastMessage": summary,
        "config": {"autoLayout": True},
        "query": (query or "")[:500],
        "preparations": (
            [{"name": "正在生成回复", "progress": 100}] if finished
            else [{"name": "正在生成回复", "progress": 60}]
        ),
        "charts": [],
        "content": markdown,
        "progress": 100 if finished else 20,
        "commandList": [],
        # Aliases for the previous template / rollback.
        "answer": markdown,
        "msgContent": markdown,
        "staticMsgContent": markdown,
        "reasoning": "",
        "hasReasoning": False,
        "flowStatus": flow_status,
    }
    return {
        k: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        for k, v in raw.items()
    }


def _query_path(out_track_id):
    # out_track_id is our own sha256 hex; reject anything else as a path.
    if not out_track_id or not all(
            c in "0123456789abcdef" for c in str(out_track_id)):
        return None
    return os.path.join(CARD_STATE_DIR, str(out_track_id) + ".json")


def _save_query(out_track_id, query, message_id="", conversation_id="",
                processing_reaction=None, done_reaction=None):
    # finish_card runs in a separate process and the update replaces the
    # whole cardParamMap, so stash the query at create time to send it
    # back. The original message/conversation ids ride along so reply.py
    # can swap the emotion labels on the user's message once done; the
    # label texts are snapshotted too, so a config edit mid-flight
    # still recalls exactly the label that was put on receipt.
    path = _query_path(out_track_id)
    if not path:
        return
    try:
        os.makedirs(CARD_STATE_DIR, exist_ok=True)
        with open(path, "w") as f:
            json.dump({"query": query or "",
                       "message_id": message_id or "",
                       "conversation_id": conversation_id or "",
                       "processing_reaction": processing_reaction,
                       "done_reaction": done_reaction},
                      f, ensure_ascii=False)
        os.chmod(path, 0o600)
    except Exception:
        pass


def peek_state(out_track_id):
    """Read the stashed create-time state without consuming it
    (reply.py needs the message ids after finish_card pops it)."""
    path = _query_path(out_track_id)
    if not path:
        return {}
    try:
        with open(path) as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def _pop_query(out_track_id):
    path = _query_path(out_track_id)
    if not path:
        return ""
    try:
        with open(path) as f:
            query = json.load(f).get("query", "")
    except Exception:
        query = ""
    try:
        os.remove(path)
    except Exception:
        pass
    return query


def _access_token(cfg):
    resp = requests.post(
        ENDPOINT + "/v1.0/oauth2/accessToken",
        json={"appKey": cfg["client_id"], "appSecret": cfg["client_secret"]},
        timeout=(5, 15),
    )
    resp.raise_for_status()
    return resp.json()["accessToken"]


def _headers(token):
    return {"Content-Type": "application/json", "Accept": "*/*",
            "x-acs-dingtalk-access-token": token}


def _err(resp):
    return f"http={resp.status_code} body={resp.text[:300]}"


def create_card(conversation_type, conversation_id, sender_staff_id,
                sender_nick, message_id, query="",
                processing_reaction=None, done_reaction=None):
    """Create+deliver a PROCESSING card. Returns (out_track_id, error)."""
    cfg = _load(CONFIG)
    card_cfg = _load(CARD_CONFIG)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        return None, "no_config"
    if not card_cfg or not card_cfg.get("card_template_id"):
        return None, "no_card_template"
    factor = f"{sender_staff_id}_{conversation_id}_{message_id}_{uuid.uuid1()}"
    out_track_id = hashlib.sha256(factor.encode()).hexdigest()
    # Conversation-list preview: the space model's lastMessageI18n is
    # the documented field, but on this app every request carrying it
    # returns 503 ServiceUnavailable (probed 2026-12-20 ~04:50 CST with
    # 15 shapes: zh_CN / zh_CN+en_US / zh-CN / zh+en / default locales,
    # ASCII summary, both space models, two-step create-then-deliver,
    # searchSupport, notification.alertContent, no supportForward /
    # userId / robotCode / callbackType, lowercase space id -- all
    # 503; a string instead of a map gives 400 InvalidlastMessageI18n,
    # so the map shape is right and the failure is server-side).
    # AppendSpace (PUT /v1.0/card/instances/spaces) with
    # lastMessageI18n likewise 503s for both models. So do not send
    # lastMessageI18n at all: it only delayed the card by a failed
    # call plus a retry. The list preview therefore stays the generic
    # "交互卡片消息" in both states, which the owner prefers over a
    # trailing completion text; reply.py marks completion with an
    # "OK" emotion on the user's message instead. Re-probe
    # lastMessageI18n if the app/template permissions change.
    body = {
        "cardTemplateId": card_cfg["card_template_id"],
        "outTrackId": out_track_id,
        "cardData": {"cardParamMap": _card_data("", PROCESSING, query)},
        "callbackType": "STREAM",
    }
    if str(conversation_type) == "2":
        body["openSpaceId"] = f"dtv1.card//IM_GROUP.{conversation_id}"
        body["imGroupOpenSpaceModel"] = {"supportForward": True}
        body["imGroupOpenDeliverModel"] = {
            "robotCode": cfg["client_id"],
            "atUserIds": {sender_staff_id: sender_nick or ""},
        }
    else:
        # Per the template example: robotCode is the app
        # clientId and userIdType=1 (staffId). The example writes the space
        # id lowercase (im_robot); keep the uppercase form already proven
        # against this app with the previous template.
        body["userId"] = sender_staff_id
        body["userIdType"] = 1
        body["openSpaceId"] = f"dtv1.card//IM_ROBOT.{sender_staff_id}"
        body["imRobotOpenSpaceModel"] = {"supportForward": True}
        body["imRobotOpenDeliverModel"] = {
            "spaceType": "IM_ROBOT",
            "robotCode": cfg["client_id"],
        }
    try:
        token = _access_token(cfg)
        resp = requests.post(
            ENDPOINT + "/v1.0/card/instances/createAndDeliver",
            headers=_headers(token), json=body, timeout=(5, 20))
        if resp.status_code != 200:
            return None, _err(resp)
        _save_query(out_track_id, query, message_id, conversation_id,
                    processing_reaction, done_reaction)
        return out_track_id, None
    except Exception as e:
        return None, repr(e)


def finish_card(out_track_id, markdown):
    """Update the card in place with the final Markdown. Returns error or None."""
    cfg = _load(CONFIG)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        return "no_config"
    try:
        token = _access_token(cfg)
        # Order matters, and the FINISHED instance update must come last.
        # The template's body is an AI streaming component bound to
        # "content": a plain instance update sets query/progress but the
        # body stays blank, so write the body through the streaming
        # endpoint first (isFinalize=False, per the SDK's
        # AIMarkdownCardInstance.ai_streaming -> ai_finish flow), then
        # put flowStatus=FINISHED. Doing it the other way round (FINISHED
        # first, streaming finalize last) left the conversation list
        # showing the robot as "正在输入中" after the reply was done,
        # because the trailing streaming call put the card back into an
        # inputting state.
        resp = requests.put(
            ENDPOINT + "/v1.0/card/streaming",
            headers=_headers(token),
            json={"outTrackId": out_track_id,
                  "guid": str(uuid.uuid1()),
                  "key": "content",
                  "content": markdown,
                  "isFull": True,
                  "isFinalize": False,
                  "isError": False},
            timeout=(5, 20))
        if resp.status_code != 200:
            return "streaming:" + _err(resp)
        resp = requests.put(
            ENDPOINT + "/v1.0/card/instances",
            headers=_headers(token),
            json={"outTrackId": out_track_id,
                  "cardData": {"cardParamMap": _card_data(
                      markdown, FINISHED, _pop_query(out_track_id))}},
            timeout=(5, 20))
        if resp.status_code != 200:
            return "update:" + _err(resp)
        # No AppendSpace preview update: it 503s on this app
        # (see create_card); the list preview stays generic.
        return None
    except Exception as e:
        return repr(e)


def add_reaction(message_id, conversation_id, text=None):
    """Put a custom-text emotion reply on the user's original message
    (owner request 2026-12-20: a processing label on receipt, a done
    label once the reply is sent; both texts configurable via
    reaction_settings()). text=None reads the configured done label;
    text="" disables. Returns error or None. Shape per other DingTalk
    agent bridges using POST /v1.0/robot/emotion/reply with
    emotionType=2 (custom text): emotionId 2659900 /
    backgroundId im_bg_1 are the platform's custom-text constants."""
    if text is None:
        text = reaction_settings()["done_reaction"]
    return _reaction(message_id, conversation_id, text, "reply")


def recall_reaction(message_id, conversation_id, text=None):
    """Remove a custom-text emotion reply previously put on the user's
    message (POST /v1.0/robot/emotion/recall, same body as reply).
    text=None reads the configured processing label; text="" is a
    no-op. Returns error or None."""
    if text is None:
        text = reaction_settings()["processing_reaction"]
    return _reaction(message_id, conversation_id, text, "recall")


def summary_text(text, fallback="Muse"):
    """One-line plain-text summary of a reply (conversation-list
    preview / Markdown title)."""
    s = _summary(text, fallback=fallback)
    s = re.sub(r"\s+([：，。；、！？:,.!?）)])", r"\1", s)
    s = re.sub(r"([（(])\s+", r"\1", s)
    return s


def _reaction(message_id, conversation_id, text, action):
    if not text:  # label disabled in config
        return None
    if not message_id or not conversation_id:
        return "no_message_id"
    cfg = _load(CONFIG)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        return "no_config"
    try:
        token = _access_token(cfg)
        resp = requests.post(
            ENDPOINT + f"/v1.0/robot/emotion/{action}",
            headers=_headers(token),
            json={"robotCode": cfg["client_id"],
                  "openMsgId": message_id,
                  "openConversationId": conversation_id,
                  "emotionType": 2,
                  "emotionName": text,
                  "textEmotion": {"emotionId": "2659900",
                                  "emotionName": text,
                                  "text": text,
                                  "backgroundId": "im_bg_1"}},
            timeout=(5, 20))
        if resp.status_code != 200:
            return _err(resp)
        try:
            if resp.json().get("success") is False:
                return "success=false body=" + resp.text[:300]
        except Exception:
            pass
        return None
    except Exception as e:
        return repr(e)

