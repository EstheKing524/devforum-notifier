#!/usr/bin/env python3
"""
DevForum -> Discord notifier.

Posts every new topic from the DevForum categories you pick into a Discord
channel, and sends a loud ping when a topic is UGC related, loudest of all
when it looks like a sign-up for a UGC program.

Needs only Python 3.8+ (no installs).

    python devforum_bot.py          run forever, checking every few minutes
    python devforum_bot.py --once   check one time and exit (for schedulers)
    python devforum_bot.py --test   send sample messages so you can see them
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ----------------------------- SETTINGS ---------------------------------

# Discord: channel settings > Integrations > Webhooks > New Webhook > Copy URL
FEED_WEBHOOK = os.environ.get("FEED_WEBHOOK", "PASTE_FEED_WEBHOOK_URL_HERE")

# Optional second webhook for the important UGC alerts (a different channel).
# Leave blank to send alerts to the same channel as the feed.
ALERT_WEBHOOK = os.environ.get("ALERT_WEBHOOK", "")

# Who gets pinged on UGC alerts:
#   "@everyone"            everyone in the channel
#   "123456789012345678"   one user (your Discord user ID)
#   "role:123456789012"    a role
PING = os.environ.get("PING", "@everyone")

# DevForum categories to watch, by the slug in their URL
# (devforum.roblox.com/c/updates/... -> "updates"). Subcategories are included.
CATEGORIES = ["updates"]

CHECK_EVERY_MINUTES = 5

# A topic is "UGC related" if its title or tags match one of these,
# or the post body mentions UGC at least twice.
UGC_PATTERNS = [
    r"\bugc\b", r"marketplace", r"avatar creators?", r"creator program",
    r"layered clothing", r"dynamic heads?", r"avatar items?", r"accessor(y|ies)",
    r"\bbundles?\b", r"\bbod(y|ies)\b", r"\bheads?\b", r"classic clothing",
    r"\blimiteds?\b", r"avatar shop", r"emotes?",
]

# A topic "looks like a sign-up" if its title or body matches one of these.
SIGNUP_PATTERNS = [
    r"sign[\s-]?ups?", r"\bapply (now|here|today|to|for)\b",
    r"applications? (are |is )?(now |currently )?(open|live|available)",
    r"accepting applica", r"\bapplication form\b", r"interest form",
    r"wait[\s-]?list", r"\benroll", r"\bregist(er|ration)\b",
    r"join the (program|beta|pilot|alpha)", r"early access", r"opt[\s-]in",
    r"\bpilot program\b", r"\bbeta program\b",
]

# ------------------------------------------------------------------------

FORUM = "https://devforum.roblox.com"
STATE_FILE = Path(__file__).with_name("devforum_seen.json")
UA = "DevForumDiscordNotifier/1.0 (personal use)"
MAX_AGE = timedelta(hours=48)  # ignore old topics that just got bumped


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def send(webhook, payload):
    data = json.dumps(payload).encode()
    for _ in range(5):
        req = urllib.request.Request(
            webhook, data=data,
            headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            urllib.request.urlopen(req, timeout=30).read()
            time.sleep(1)  # stay well under Discord's rate limit
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try:
                    wait = float(json.load(e).get("retry_after", 2))
                except Exception:
                    wait = 2
                time.sleep(wait + 0.5)
                continue
            print(f"Discord error {e.code}: {e.read()[:200]!r}")
            return False
    return False


def resolve_categories():
    """Turn the slugs in CATEGORIES into {id: (url_path, display_name)}."""
    cats = get_json(f"{FORUM}/site.json")["categories"]
    by_id = {c["id"]: c for c in cats}
    wanted = {}
    for c in cats:
        parent = by_id.get(c.get("parent_category_id"))
        if c["slug"] in CATEGORIES or (parent and parent["slug"] in CATEGORIES):
            path = f'{parent["slug"]}/{c["slug"]}' if parent else c["slug"]
            name = f'{parent["name"]} > {c["name"]}' if parent else c["name"]
            wanted[c["id"]] = (path, name)
    missing = [s for s in CATEGORIES if s not in {c["slug"] for c in cats}]
    if missing:
        print(f"Warning: no DevForum category with slug {missing}")
    return wanted


def first_post_text(topic_id):
    try:
        cooked = get_json(f"{FORUM}/t/{topic_id}.json")["post_stream"]["posts"][0]["cooked"]
    except Exception as e:
        print(f"Could not read topic {topic_id}: {e}")
        return ""
    text = re.sub(r"<[^>]+>", " ", cooked)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def hits(patterns, text):
    return [p for p in patterns if re.search(p, text, re.I)]


def classify(title, tags, body):
    head = title + " " + " ".join(tags)
    ugc = bool(hits(UGC_PATTERNS, head)) or len(re.findall(r"\bugc\b", body, re.I)) >= 2
    signup = bool(hits(SIGNUP_PATTERNS, title) or hits(SIGNUP_PATTERNS, body))
    return ugc, signup


def ping_parts():
    if PING == "@everyone":
        return "@everyone", {"parse": ["everyone"]}
    if PING.startswith("role:"):
        rid = PING[5:]
        return f"<@&{rid}>", {"roles": [rid]}
    if PING.isdigit():
        return f"<@{PING}>", {"users": [PING]}
    return "", {"parse": []}


def announce(title, url, category, body, ugc, signup):
    snippet = body[:220] + ("..." if len(body) > 220 else "")
    embed = {"title": title[:250], "url": url, "description": snippet,
             "footer": {"text": f"DevForum - {category}"}}
    if ugc:
        mention, allowed = ping_parts()
        if signup:
            label, embed["color"] = "\U0001F6A8\U0001F6A8 **UGC PROGRAM SIGN-UP** \U0001F6A8\U0001F6A8", 0xE0245E
        else:
            label, embed["color"] = "\U0001F514 **UGC update**", 0xF5A623
        return send(ALERT_WEBHOOK or FEED_WEBHOOK, {
            "content": f"{mention} {label}".strip(),
            "embeds": [embed], "allowed_mentions": allowed})
    embed["color"] = 0x5865F2
    content = "\U0001F4DD Possible sign-up (not UGC)" if signup else ""
    return send(FEED_WEBHOOK, {"content": content, "embeds": [embed],
                               "allowed_mentions": {"parse": []}})


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return None


def save_state(seen):
    STATE_FILE.write_text(json.dumps({"seen": sorted(seen)[-5000:]}))


def check(categories, seen, announce_new=True):
    now = datetime.now(timezone.utc)
    new = {}
    for cid, (path, name) in categories.items():
        try:
            topics = get_json(f"{FORUM}/c/{path}/{cid}.json")["topic_list"]["topics"]
        except Exception as e:
            print(f"Could not read category {name}: {e}")
            continue
        for t in topics:
            if t["id"] in seen or t["id"] in new:
                continue
            created = datetime.fromisoformat(t["created_at"].replace("Z", "+00:00"))
            if now - created <= MAX_AGE:
                # prefer the topic's own (most specific) category name
                own = categories.get(t.get("category_id"), (None, name))[1]
                new[t["id"]] = (created, t, own)
            else:
                seen.add(t["id"])
    for tid, (created, t, name) in sorted(new.items(), key=lambda kv: kv[1][0]):
        if announce_new:
            tags = [x if isinstance(x, str) else x.get("name", "") for x in t.get("tags") or []]
            body = first_post_text(tid)
            ugc, signup = classify(t["title"], tags, body)
            url = f'{FORUM}/t/{t["slug"]}/{tid}'
            if not announce(t["title"], url, name, body, ugc, signup):
                continue  # try again next round
            print(f'Posted: {t["title"]}  (ugc={ugc}, signup={signup})')
        seen.add(tid)
    save_state(seen)


def main():
    if not FEED_WEBHOOK or "PASTE_" in FEED_WEBHOOK:
        sys.exit("Open this file and paste your Discord webhook URL into FEED_WEBHOOK first.")

    if "--test" in sys.argv:
        url = f"{FORUM}/c/updates"
        announce("Sample: a normal DevForum update", url, "Updates", "This is what a regular post looks like.", False, False)
        announce("Sample: a UGC related update", url, "Updates", "This is what a UGC alert looks like.", True, False)
        announce("Sample: UGC program sign-ups are open", url, "Updates", "This is the loudest alert.", True, True)
        return

    categories = resolve_categories()
    print("Watching:", ", ".join(n for _, n in categories.values()) or "nothing!")

    state = load_state()
    if state is None:
        # First run: remember what's already there instead of spamming it all.
        seen = set()
        check(categories, seen, announce_new=False)
        send(FEED_WEBHOOK, {"content": "✅ DevForum notifier is running. New posts will show up here."})
    else:
        seen = set(state["seen"])
        check(categories, seen)

    if "--once" in sys.argv:
        return
    while True:
        time.sleep(CHECK_EVERY_MINUTES * 60)
        try:
            check(categories, seen)
        except Exception as e:
            print(f"Check failed, will retry: {e}")


if __name__ == "__main__":
    main()
