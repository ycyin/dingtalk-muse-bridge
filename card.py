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


def _card_data(markdown, flow_status, query=""):
    # The reference AI-card template (see README)
    # binds lastMessage/config/query/preparations/charts/content/progress/
    # commandList; the previous AI-card template binds content/answer/
    # reasoning/hasReasoning/flowStatus and the SDK sample binds msgContent.
    # Send all aliases so either template renders. Per the Node example,
    # every cardParamMap value must be a string: non-strings are JSON-encoded.
    finished = flow_status == FINISHED
    summary = (markdown or "正在生成中…").strip().replace("\n", " ")[:100]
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


def _save_query(out_track_id, query):
    # finish_card runs in a separate process and the update replaces the
    # whole cardParamMap, so stash the query at create time to send it back.
    path = _query_path(out_track_id)
    if not path:
        return
    try:
        os.makedirs(CARD_STATE_DIR, exist_ok=True)
        with open(path, "w") as f:
            json.dump({"query": query or ""}, f, ensure_ascii=False)
        os.chmod(path, 0o600)
    except Exception:
        pass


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
                sender_nick, message_id, query=""):
    """Create+deliver a PROCESSING card. Returns (out_track_id, error)."""
    cfg = _load(CONFIG)
    card_cfg = _load(CARD_CONFIG)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        return None, "no_config"
    if not card_cfg or not card_cfg.get("card_template_id"):
        return None, "no_card_template"
    factor = f"{sender_staff_id}_{conversation_id}_{message_id}_{uuid.uuid1()}"
    out_track_id = hashlib.sha256(factor.encode()).hexdigest()
    last_message = "正在生成中…"
    body = {
        "cardTemplateId": card_cfg["card_template_id"],
        "outTrackId": out_track_id,
        "cardData": {"cardParamMap": _card_data("", PROCESSING, query)},
        "callbackType": "STREAM",
        "imGroupOpenSpaceModel": {
            "supportForward": True,
            "lastMessageI18n": {"ZH_CN": last_message},
        },
        "imRobotOpenSpaceModel": {
            "supportForward": True,
            "lastMessageI18n": {"ZH_CN": last_message},
            "searchSupport": {
                "searchDesc": (query or "")[:200],
            },
        },
    }
    if str(conversation_type) == "2":
        body["openSpaceId"] = f"dtv1.card//IM_GROUP.{conversation_id}"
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
        _save_query(out_track_id, query)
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
        errors = []
        resp = requests.put(
            ENDPOINT + "/v1.0/card/instances",
            headers=_headers(token),
            json={"outTrackId": out_track_id,
                  "cardData": {"cardParamMap": _card_data(
                      markdown, FINISHED, _pop_query(out_track_id))}},
            timeout=(5, 20))
        if resp.status_code != 200:
            errors.append("update:" + _err(resp))
            return "; ".join(errors)
        # The template's body is an AI streaming component bound to
        # "content": a plain instance update sets query/progress but the
        # body stays blank, so write the body through
        # the streaming endpoint and finalize it, per the SDK's
        # AICardReplier.streaming.
        resp = requests.put(
            ENDPOINT + "/v1.0/card/streaming",
            headers=_headers(token),
            json={"outTrackId": out_track_id,
                  "guid": str(uuid.uuid1()),
                  "key": "content",
                  "content": markdown,
                  "isFull": True,
                  "isFinalize": True,
                  "isError": False},
            timeout=(5, 20))
        if resp.status_code != 200:
            errors.append("streaming:" + _err(resp))
            return "; ".join(errors)
        return None
    except Exception as e:
        return repr(e)
