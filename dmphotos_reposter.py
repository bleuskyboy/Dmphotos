
import os
import json
import time
import random
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from atproto import Client, models

# ============================================================
# DMPHOTOS TOTAL REPOSTER - SINGLE RUN
# ============================================================

USERNAME = "dmphotos.bsky.social"
PASSWORD = os.getenv("DMPHOTOS_PASSWORD")
STATE_FILE = os.getenv("STATE_FILE", "dmphotos_state.json")

MAX_ACTIONS = 100
MAX_PER_USER = 5

NORMAL_LOOKBACK_HOURS = 10
REPOST_ALWAYS_LOOKBACK_HOURS = 10

PROMO_MAX_AGE_HOURS = 12
PROMO_RANDOM_POOL = 25
PROMO_RANDOM_REUSE_HOURS = 24

OWN_REBOOST_COUNT = 3
SLEEP_SECONDS = 2

REDFOX_FEED = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/feed/aaaoirmgh53zw"
)

REPOST_ALWAYS_LIST = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/lists/3n5so6ucse72s"
)

PROMO_RANDOM_LIST = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/lists/3miwek2ytgh2b"
)

PROMO_LAST_LIST = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/lists/3miwelc6uvb22"
)

HASHTAG_BLACKLIST_LIST = (
    "https://bsky.app/profile/did:plc:"
    "cxrt7ggxkamgzxa47cggtees/lists/3mkl4yhuimg2b"
)

HASHTAGS = ["", "", ""]


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)


def parse_dt(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except Exception:
        return None


def load_state():
    default = {
        "normal_reposts": {},
        "promo_random_used": {},
        "likes": {},
    }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, dict):
            data = {}

        for key, value in default.items():
            if not isinstance(data.get(key), dict):
                data[key] = value

        return data

    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_state(state):
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(
            state,
            f,
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )

    os.replace(temp_file, STATE_FILE)


def get_attr(obj, path, default=None):
    cur = obj
    for name in path.split("."):
        if cur is None:
            return default
        cur = getattr(cur, name, None)
    return default if cur is None else cur


def post_datetime(post):
    return (
        parse_dt(get_attr(post, "record.created_at"))
        or parse_dt(get_attr(post, "indexed_at"))
    )


def is_reply(post):
    return get_attr(post, "record.reply") is not None


def embed_type(post):
    for embed in (
        get_attr(post, "record.embed"),
        get_attr(post, "embed"),
    ):
        if embed is None:
            continue

        blob = " ".join((
            embed.__class__.__name__.lower(),
            str(getattr(embed, "py_type", "") or "").lower(),
            str(getattr(embed, "$type", "") or "").lower(),
        ))

        if "record_with_media" in blob or "recordwithmedia" in blob:
            return "quote_media"
        if "images" in blob:
            return "images"
        if "video" in blob:
            return "video"
        if "external" in blob:
            return "external"
        if "record" in blob:
            return "quote"

    return "none"


def is_quote(post):
    return embed_type(post) in {"quote", "quote_media"}


def has_media(post):
    return embed_type(post) in {"images", "video"}


def is_repost_feed_item(item):
    reason = getattr(item, "reason", None)
    return (
        reason is not None
        and "repost" in reason.__class__.__name__.lower()
    )


def suitable(post, allow_reply=False):
    return (
        has_media(post)
        and not is_quote(post)
        and (allow_reply or not is_reply(post))
    )


def age_ok(post, hours):
    dt = post_datetime(post)
    return bool(
        dt and dt >= now_utc() - timedelta(hours=hours)
    )


def list_uri(url):
    parts = url.rstrip("/").split("/")
    owner = parts[-3]
    rkey = parts[-1]

    did = (
        owner if owner.startswith("did:")
        else client.resolve_handle(owner).did
    )

    return f"at://{did}/app.bsky.graph.list/{rkey}"


def feed_uri(url):
    parts = url.rstrip("/").split("/")
    owner = parts[-3]
    rkey = parts[-1]

    did = (
        owner if owner.startswith("did:")
        else client.resolve_handle(owner).did
    )

    return f"at://{did}/app.bsky.feed.generator/{rkey}"


# ============================================================
# LISTS AND AUTHOR FEEDS
# ============================================================

def members_from_list(url, label="List"):
    out = []
    cursor = None
    uri = list_uri(url)

    print(f"[{label}] list ophalen")

    while True:
        try:
            res = client.app.bsky.graph.get_list({
                "list": uri,
                "limit": 100,
                "cursor": cursor,
            })

            out.extend(x.subject.did for x in res.items)
            cursor = res.cursor

            if not cursor:
                break

        except Exception as e:
            print(f"LIST ERROR {label}: {e}")
            break

    out = list(dict.fromkeys(out))
    print(f"[{label}] {len(out)} accounts")
    return out


def author_feed(actor, limit=100, label="AUTHOR"):
    try:
        res = client.app.bsky.feed.get_author_feed({
            "actor": actor,
            "limit": min(100, limit),
        })

        posts = [
            item.post
            for item in res.feed
            if not is_repost_feed_item(item)
        ]

        print(f"[{label}] {actor}: {len(posts)} posts")
        return posts

    except Exception as e:
        print(f"AUTHOR ERROR {actor}: {e}")
        return []


# ============================================================
# LIKES
# ============================================================

def like_after_action(post, label):
    uri = post.uri

    if uri in state["likes"]:
        return

    try:
        client.like(uri, post.cid)
        state["likes"][uri] = now_utc().isoformat()
        print(f"LIKE [{label}] {uri}")
        save_state(state)
        time.sleep(0.5)

    except Exception as e:
        msg = str(e).lower()

        if "already" in msg or "duplicate" in msg:
            state["likes"][uri] = now_utc().isoformat()
            save_state(state)
        else:
            print(f"LIKE ERROR [{label}] {uri}: {e}")


# ============================================================
# NORMAL REPOST
# Only successful reposts enter normal_reposts.
# ============================================================

def repost(post, label, do_like=True):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri = post.uri

    if uri in state["normal_reposts"]:
        return False

    try:
        client.repost(uri, post.cid)
        actions += 1

        state["normal_reposts"][uri] = now_utc().isoformat()
        save_state(state)

        print(f"REPOST [{label}] {uri}")

        if do_like:
            like_after_action(post, label)

        time.sleep(SLEEP_SECONDS)
        return True

    except Exception as e:
        print(f"REPOST ERROR [{label}] {uri}: {e}")
        return False


# ============================================================
# REBOOST
# ============================================================

def reboost(post, label):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri = post.uri

    try:
        res = client.app.bsky.feed.get_posts({
            "uris": [uri]
        })

        if res.posts:
            viewer = res.posts[0].viewer
            repost_uri = (
                getattr(viewer, "repost", None)
                if viewer else None
            )

            if repost_uri:
                client.delete_repost(repost_uri)
                time.sleep(SLEEP_SECONDS)

        client.repost(uri, post.cid)
        actions += 1

        print(f"REBOOST [{label}] {uri}")
        time.sleep(SLEEP_SECONDS)
        return True

    except Exception as e:
        print(f"REBOOST ERROR [{label}] {uri}: {e}")
        return False


# ============================================================
# REDFOX
# ============================================================

def collect_redfox():
    candidates = []

    print("[REDFOX] ophalen")

    try:
        res = client.app.bsky.feed.get_feed({
            "feed": feed_uri(REDFOX_FEED),
            "limit": 100,
        })

        for item in res.feed:
            if is_repost_feed_item(item):
                continue

            post = item.post

            if (
                suitable(post)
                and age_ok(post, NORMAL_LOOKBACK_HOURS)
            ):
                candidates.append((post, "RedFoxOfficial"))

    except Exception as e:
        print(f"REDFOX ERROR: {e}")

    print(f"[REDFOX] kandidaten: {len(candidates)}")
    return candidates


# ============================================================
# REPOST ALWAYS
# ============================================================

def collect_repost_always():
    candidates = []

    print("[REPOST ALWAYS] starten")

    for actor in members_from_list(
        REPOST_ALWAYS_LIST,
        "REPOST ALWAYS",
    ):
        for post in author_feed(actor, 100, "REPOST ALWAYS"):
            if (
                suitable(post)
                and age_ok(post, REPOST_ALWAYS_LOOKBACK_HOURS)
            ):
                candidates.append((post, "Repost Always"))

    print(f"[REPOST ALWAYS] kandidaten: {len(candidates)}")
    return candidates


# ============================================================
# HASHTAGS
# ============================================================

def search_hashtag(tag, limit=100):
    query = tag if tag.startswith("#") else f"#{tag}"

    try:
        res = client.app.bsky.feed.search_posts({
            "q": query,
            "limit": min(100, limit),
            "sort": "latest",
        })
        return list(res.posts)

    except Exception as e:
        print(f"HASHTAG ERROR {query}: {e}")
        return []


def collect_hashtags():
    active = [x.strip() for x in HASHTAGS if x and x.strip()]

    if not active:
        print("[HASHTAGS] geen actieve hashtags")
        return []

    blacklist = set(members_from_list(
        HASHTAG_BLACKLIST_LIST,
        "HASHTAG BLACKLIST",
    ))

    candidates = []
    seen = set()

    for tag in active:
        for post in search_hashtag(tag, 100):
            if post.uri in seen:
                continue

            seen.add(post.uri)

            if post.author.did in blacklist:
                continue

            if (
                suitable(post)
                and age_ok(post, NORMAL_LOOKBACK_HOURS)
            ):
                candidates.append((post, f"Hashtag {tag}"))

    print(f"[HASHTAGS] kandidaten: {len(candidates)}")
    return candidates


# ============================================================
# PROMO LAST
# ============================================================

def process_promo_last():
    print("[PROMO LAST] starten")

    for actor in members_from_list(
        PROMO_LAST_LIST,
        "PROMO LAST",
    ):
        if actions >= MAX_ACTIONS:
            break

        eligible = [
            p for p in author_feed(actor, 20, "PROMO LAST")
            if (
                suitable(p)
                and age_ok(p, PROMO_MAX_AGE_HOURS)
            )
        ]

        if eligible:
            chosen = max(
                eligible,
                key=lambda p: post_datetime(p) or now_utc(),
            )
            reboost(chosen, "Promo Last")


# ============================================================
# PROMO RANDOM
# ============================================================

def process_promo_random():
    print("[PROMO RANDOM] starten")

    for actor in members_from_list(
        PROMO_RANDOM_LIST,
        "PROMO RANDOM",
    ):
        if actions >= MAX_ACTIONS:
            break

        eligible = [
            p for p in author_feed(actor, 60, "PROMO RANDOM")
            if (
                suitable(p)
                and age_ok(p, PROMO_MAX_AGE_HOURS)
            )
        ][:PROMO_RANDOM_POOL]

        if not eligible:
            continue

        used = state["promo_random_used"].setdefault(actor, {})

        cutoff = now_utc() - timedelta(
            hours=PROMO_RANDOM_REUSE_HOURS
        )

        fresh = [p for p in eligible if p.uri not in used]

        if fresh:
            chosen = random.choice(fresh)
        else:
            reusable = [
                p for p in eligible
                if (
                    parse_dt(used.get(p.uri)) or now_utc()
                ) <= cutoff
            ]

            if not reusable:
                print(f"[PROMO RANDOM] geen post beschikbaar: {actor}")
                continue

            chosen = random.choice(reusable)

        if reboost(chosen, "Promo Random"):
            used[chosen.uri] = now_utc().isoformat()
            save_state(state)


# ============================================================
# OWN POSTS
# ============================================================

def process_own_posts():
    print("[OWN POSTS] ophalen")

    own_did = client.me.did

    try:
        result = client.get_author_feed(
            actor=own_did,
            limit=100,
        )
    except Exception as e:
        print(f"OWN POSTS ERROR: {e}")
        return

    own_posts = []

    for item in result.feed:
        post = item.post
        record = post.record

        if getattr(item, "reason", None) is not None:
            continue

        if post.author.did != own_did:
            continue

        if not isinstance(record, models.AppBskyFeedPost.Record):
            continue

        if getattr(record, "reply", None) is not None:
            continue

        embed = getattr(record, "embed", None)

        if isinstance(embed, (
            models.AppBskyEmbedRecord.Main,
            models.AppBskyEmbedRecordWithMedia.Main,
        )):
            continue

        if not isinstance(embed, (
            models.AppBskyEmbedImages.Main,
            models.AppBskyEmbedVideo.Main,
        )):
            continue

        own_posts.append(post)

        if len(own_posts) >= OWN_REBOOST_COUNT:
            break

    print(f"[OWN POSTS] gevonden: {len(own_posts)}")

    own_posts.reverse()

    for post in own_posts:
        if actions >= MAX_ACTIONS:
            break

        reboost(post, "Own Posts")


# ============================================================
# START
# ============================================================

if not PASSWORD:
    raise SystemExit("DMPHOTOS_PASSWORD ontbreekt")

client = Client()
client.login(USERNAME, PASSWORD)

state = load_state()
actions = 0

print("=" * 60)
print("DMPHOTOS TOTAL REPOSTER - SINGLE RUN")
print(f"TIME: {now_utc().isoformat()}")
print("=" * 60)

# Collect normal candidates
normal_candidates = []
normal_candidates.extend(collect_redfox())
normal_candidates.extend(collect_repost_always())
normal_candidates.extend(collect_hashtags())

# Deduplicate
unique = {}

for post, label in normal_candidates:
    unique.setdefault(post.uri, (post, label))

ordered = sorted(
    unique.values(),
    key=lambda x: post_datetime(x[0]) or now_utc(),
)

print(f"[NORMAL] unieke kandidaten: {len(ordered)}")

# Process normal reposts
per_author = defaultdict(int)

skipped_state = 0
skipped_limit = 0
successful = 0

for post, label in ordered:
    if actions >= MAX_ACTIONS:
        print("[NORMAL] MAX_ACTIONS bereikt")
        break

    author = post.author.did

    if post.uri in state["normal_reposts"]:
        skipped_state += 1
        continue

    if per_author[author] >= MAX_PER_USER:
        skipped_limit += 1
        continue

    if repost(post, label, do_like=True):
        per_author[author] += 1
        successful += 1

print(f"[NORMAL] succesvol: {successful}")
print(f"[NORMAL] state skips: {skipped_state}")
print(f"[NORMAL] auteur limiet skips: {skipped_limit}")

# Both promo systems every run
process_promo_random()
process_promo_last()

# Own posts last
process_own_posts()

save_state(state)

print("=" * 60)
print(f"DONE: {actions} repost/reboost actions")
print("=" * 60)
