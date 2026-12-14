#!/usr/bin/env python3
"""
Roblox Marketplace trending digest -> Discord.

Once a day, posts the best-selling community-made items of the past week:
  - UGC items (accessories, clothing, heads and bodies) to one channel
  - animation bundles and emotes to another

Markers:  NEW = item was created in the last 30 days
          UP  = item was not on yesterday's chart

    python trending.py           post today's digests
    python trending.py --dry     print them instead of posting
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TREND_WEBHOOK = os.environ.get("TREND_WEBHOOK", "")
ANIM_WEBHOOK = os.environ.get("ANIM_WEBHOOK", "")

TOP_N = 10               # items shown per section
NEW_DAYS = 30            # "NEW" = created within this many days
ROBLOX_CREATOR_ID = 1    # Roblox's own items are left out

CATALOG = "https://catalog.roblox.com/v1/search/items/details"
STATE_FILE = Path(__file__).with_name("trending_seen.json")
HISTORY_FILE = Path(__file__).with_name("trending_history.json")
RISE_N = 5               # climbers shown per section
UA = "TrendingDigest/1.0 (personal use)"
DRY = "--dry" in sys.argv

NL = chr(10)
DOT = " " + chr(0xB7) + " "
NEW_MARK = chr(0x1F195) + " NEW"
UP_MARK = chr(0x1F4C8) + " UP"
HEART = chr(0x2764)
INDENT = chr(0x2003)
DASH = chr(0x2014)
ROBUX = "R" + chr(36)


def get_json(url, tries=4):
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < tries - 1:
                time.sleep(15 * (attempt + 1))
                continue
            raise
    return None


def search(category, pages=1, subcategory=None):
    """Best sellers of the past week in a Marketplace category, paid items only."""
    items, cursor = [], ""
    for _ in range(pages):
        params = {"Category": category, "SortType": 2, "SortAggregation": 3,
                  "MinPrice": 1, "Limit": 30}
        if subcategory:
            params["Subcategory"] = subcategory
        if cursor:
            params["Cursor"] = cursor
        page = get_json(CATALOG + "?" + urllib.parse.urlencode(params))
        items += page.get("data", [])
        cursor = page.get("nextPageCursor")
        if not cursor:
            break
        time.sleep(3)
    return [i for i in items if i.get("creatorTargetId") != ROBLOX_CREATOR_ID]


def taxonomy(item):
    names = [t.get("taxonomyName", "") for t in item.get("taxonomy") or []]
    return names[0] if names else ""


def link(item):
    kind = "bundles" if item.get("itemType") == "Bundle" else "catalog"
    return "https://www.roblox.com/" + kind + "/" + str(item["id"])


def thumbnail(item):
    try:
        base = "https://thumbnails.roblox.com/v1/"
        tail = str(item["id"]) + "&size=150x150&format=Png"
        if item.get("itemType") == "Bundle":
            url = base + "bundles/thumbnails?bundleIds=" + tail
        else:
            url = base + "assets?assetIds=" + tail
        return get_json(url, tries=1)["data"][0].get("imageUrl")
    except Exception:
        return None


def short(n):
    n = n or 0
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def clean(text):
    for ch in "[]()*_~|" + chr(96):
        text = text.replace(ch, "")
    return " ".join(text.split())[:60] or "(no name)"


def section(title, key, items, previous, color):
    """Build one Discord embed for a chart, and return it with the ids shown."""
    items = items[:TOP_N]
    if not items:
        return None, []
    now = datetime.now(timezone.utc)
    before = set(previous.get(key, []))
    lines = []
    for rank, it in enumerate(items, 1):
        marks = []
        try:
            created = datetime.fromisoformat(it["itemCreatedUtc"].replace("Z", "+00:00"))
            if now - created <= timedelta(days=NEW_DAYS):
                marks.append(NEW_MARK)
        except Exception:
            pass
        if before and it["id"] not in before:
            marks.append(UP_MARK)
        kind = taxonomy(it)
        mark_text = (" " + " ".join(marks)) if marks else ""
        kind_text = (kind + DOT) if kind else ""
        name = clean(it.get("name", ""))
        creator = clean(it.get("creatorName", "?"))
        price = str(it.get("price", "?"))
        favs = short(it.get("favoriteCount"))
        lines.append(
            "**" + str(rank) + ".** [" + name + "](" + link(it) + ")" + mark_text + NL
            + INDENT + kind_text + "by " + creator + DOT + price + " " + ROBUX
            + DOT + HEART + " " + favs)
    embed = {"title": title, "description": NL.join(lines)[:4000], "color": color}
    thumb = thumbnail(items[0])
    if thumb:
        embed["thumbnail"] = {"url": thumb}
    return embed, [it["id"] for it in items]


def rising_section(title, key, items, history, stamp, color):
    """Items outside the top 10 that are climbing the weekly sales chart."""
    days = sorted(d for d in history.get(key, {}) if d != stamp)
    picks = []
    if days:
        old = history[key][days[0]]
        old_rank = {v: n for n, v in enumerate(old, 1)}
        floor = len(old) + 1
        for rank, it in enumerate(items, 1):
            if rank <= TOP_N:
                continue
            gain = old_rank.get(it["id"], floor) - rank
            if gain >= 5:
                note = "up " + str(gain) if it["id"] in old_rank else "new on the chart"
                picks.append((gain, rank, it, note))
        picks.sort(key=lambda p: -p[0])
    else:
        # no history yet: show recently made items that already rank
        now = datetime.now(timezone.utc)
        for rank, it in enumerate(items, 1):
            if rank <= TOP_N:
                continue
            try:
                created = datetime.fromisoformat(it["itemCreatedUtc"].replace("Z", "+00:00"))
            except Exception:
                continue
            if now - created <= timedelta(days=NEW_DAYS):
                picks.append((0, rank, it, "new item"))
    if not picks:
        return None
    lines = []
    for gain, rank, it, note in picks[:RISE_N]:
        kind = taxonomy(it)
        kind_text = (kind + DOT) if kind else ""
        name = clean(it.get("name", ""))
        creator = clean(it.get("creatorName", "?"))
        price = str(it.get("price", "?"))
        favs = short(it.get("favoriteCount"))
        lines.append(
            "**#" + str(rank) + "** (" + note + ") [" + name + "](" + link(it) + ")" + NL
            + INDENT + kind_text + "by " + creator + DOT + price + " " + ROBUX
            + DOT + HEART + " " + favs)
    return {"title": title, "description": NL.join(lines)[:4000], "color": color}


def post(webhook, heading, embeds):
    embeds = [e for e in embeds if e]
    if not embeds:
        print("Nothing to post for: " + heading)
        return
    if DRY:
        print(heading)
        for e in embeds:
            print(NL + "== " + e["title"] + " ==" + NL + e["description"])
        return
    # one message per chart keeps each under the Discord size limit
    for n, embed in enumerate(embeds):
        payload = {"content": heading if n == 0 else "", "embeds": [embed],
                   "allowed_mentions": {"parse": []}}
        req = urllib.request.Request(
            webhook, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": UA})
        urllib.request.urlopen(req, timeout=30).read()
        time.sleep(1)


def safe_search(label, category, pages=1, subcategory=None):
    try:
        found = search(category, pages, subcategory)
        print(label + ": " + str(len(found)) + " items")
        return found
    except Exception as e:
        print("Could not load " + label + ": " + str(e))
        return []


def main():
    if not DRY and not (TREND_WEBHOOK and ANIM_WEBHOOK):
        sys.exit("Set the TREND_WEBHOOK and ANIM_WEBHOOK secrets first.")

    previous = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    current = {}
    history = json.loads(HISTORY_FILE.read_text()) if HISTORY_FILE.exists() else {}
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rise_note = ("**Rising " + DASH + " outside the top 10 but climbing the weekly chart**" + NL
                 + "#rank now, and how many places it moved up over the past week.")

    def climb(title, key, items, color):
        embed = rising_section(title, key, items, history, stamp, color)
        if items:
            days = history.setdefault(key, {})
            days[stamp] = [i["id"] for i in items]
            for old_day in sorted(days)[:-8]:
                del days[old_day]
        return embed
    today = datetime.now(timezone.utc).strftime("%b %d")
    footer = (NL + NEW_MARK + " = made in the last 30 days" + DOT
              + UP_MARK + " = new on the chart since yesterday")

    def build(title, key, items, color):
        embed, ids = section(title, key, items, previous, color)
        # keep yesterday's list if today's could not be loaded
        current[key] = ids or previous.get(key, [])
        return embed

    # ---- UGC items ----
    accessories = safe_search("Accessories", 11, pages=3)
    time.sleep(3)
    clothing = safe_search("Clothing", 3, pages=3)
    time.sleep(3)
    heads = safe_search("Heads", 18, pages=3, subcategory=66)
    time.sleep(3)
    bodies = safe_search("Full bodies", 18, pages=3, subcategory=37)
    post(TREND_WEBHOOK,
         "**Best-selling UGC this week " + DASH + " " + today + "**" + footer,
         [build("Accessories", "accessories", accessories, 0xF5A623),
          build("Clothing", "clothing", clothing, 0x3BA55D),
          build("Heads", "heads", heads, 0xEB459E),
          build("Full bodies", "bodies", bodies, 0xED4245)])
    post(TREND_WEBHOOK, rise_note,
         [climb("Rising accessories", "accessories", accessories, 0xF5A623),
          climb("Rising clothing", "clothing", clothing, 0x3BA55D),
          climb("Rising heads", "heads", heads, 0xEB459E),
          climb("Rising full bodies", "bodies", bodies, 0xED4245)])

    # ---- Animations ----
    time.sleep(3)
    animations = safe_search("Animations", 12, pages=4)
    packs = [i for i in animations if i.get("itemType") == "Bundle"]
    emotes = [i for i in animations if i.get("itemType") != "Bundle"]
    post(ANIM_WEBHOOK,
         "**Best-selling animations this week " + DASH + " " + today + "**" + footer,
         [build("Animation bundles", "anim_bundles", packs, 0x5865F2),
          build("Emotes", "emotes", emotes, 0x9B59B6)])
    post(ANIM_WEBHOOK, rise_note,
         [climb("Rising animation bundles", "anim_bundles", packs, 0x5865F2),
          climb("Rising emotes", "emotes", emotes, 0x9B59B6)])

    if not DRY:
        STATE_FILE.write_text(json.dumps(current))
        HISTORY_FILE.write_text(json.dumps(history))


if __name__ == "__main__":
    main()
