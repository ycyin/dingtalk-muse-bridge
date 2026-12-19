#!/usr/bin/env python3
"""Open a 10-minute owner-binding window.

Run this, then send the bot a DingTalk message within 10 minutes: the
first sender becomes the owner (written to data/owner.json). Only works
while no owner is bound yet; delete data/owner.json to re-bind.
"""
import os
import time

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "state")
os.makedirs(STATE, exist_ok=True)
with open(os.path.join(STATE, "bind_until"), "w") as f:
    f.write(str(int(time.time()) + 600))
print("BIND_WINDOW_OPEN: send the bot a message within 10 minutes")
