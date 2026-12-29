import os
import json
import time
import random
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from atproto import Client, models

# ============================================================
# DMPHOTOS TOTAL REPOSTER
# ============================================================

USERNAME = "dmphotos.bsky.social"
PASSWORD = os.getenv("DMPHOTOS_PASSWORD")
RUN_MODE = os.getenv("RUN_MODE", "RUN_1").upper()
STATE_FILE = os.getenv("STATE_FILE", "dmphotos_state.json")

MAX_ACTIONS = 100
MAX_PER_USER = 5

NORMAL_LOOKBACK_HOURS = 10
REPOST_ALWAYS_LOOKBACK_HOURS = 10

PROMO_MAX_AGE_HOURS = 12
PROMO_RANDOM_POOL = 25
PROMO_RANDOM_REUSE_HOURS = 24

OWN_REBOOST_COUNT = 3

MAX_PAGES = 30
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

HASHTAGS = [
    "",
    "",
    "",
]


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

        blob = " ".join(
            (
                embed.__class__.__name__.lower(),
                str(getattr(embed, "py_type", "") or "").lower(),
                str(getattr(embed, "$type", "") or "").lower(),
            )
        )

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

    if owner.startswith("did:"):
        did = owner
    else:
        did = client.resolve_handle(owner).did

    return f"at://{did}/app.bsky.graph.list/{rkey}"


def feed_uri(url):
    parts = url.rstrip("/").split("/")
    owner = parts[-3]
    rkey = parts[-1]

    if owner.startswith("did:"):
        did = owner
    else:
        did = client.resolve_handle(owner).did

    return f"at://{did}/app.bsky.feed.generator/{rkey}"


# ============================================================
# LIST AND AUTHOR FEEDS
# ============================================================

def members_from_list(url, label="List"):
    out = []
    cursor = None
    uri = list_uri(url)

    print(f"[{label}] list ophalen: {uri}")

    while True:
        try:
            res = client.app.bsky.graph.get_list(
                {
                    "list": uri,
                    "limit": 100,
                    "cursor": cursor,
                }
            )

            out.extend(
                [x.subject.did for x in res.items]
            )

            cursor = res.cursor

            if not cursor:
                break

        except Exception as e:
            print(f"LIST ERROR {url}: {e}")
            break

    out = list(dict.fromkeys(out))

    print(f"[{label}] {len(out)} account(s) gevonden")

    return out


def author_feed(actor, limit=100, label="AUTHOR"):
    try:
        res = client.app.bsky.feed.get_author_feed(
            {
                "actor": actor,
                "limit": min(100, limit),
            }
        )

        posts = []

        for item in res.feed:
            if is_repost_feed_item(item):
                continue

            posts.append(item.post)

        print(
            f"[{label}] {actor}: "
            f"{len(posts)} recente feed-item(s)"
        )

        return posts

    except Exception as e:
        print(
            f"AUTHOR ERROR {actor}: "
            f"{type(e).__name__}: {e}"
        )

        return []


def diagnostic_rejections(posts, label, max_show=5):
    counts = defaultdict(int)
    examples = []

    for p in posts:
        kind = embed_type(p)

        if not has_media(p):
            reason = f"geen foto/video ({kind})"
        elif is_quote(p):
            reason = "quote"
        elif is_reply(p):
            reason = "reply"
        else:
            reason = "geschikt"

        counts[reason] += 1

        if reason != "geschikt" and len(examples) < max_show:
            examples.append(
                f"{getattr(p, 'uri', '?')} -> {reason}"
            )

    print(f"[{label}] filter: {dict(counts)}")

    for example in examples:
        print(f"[{label}] FILTER VOORBEELD: {example}")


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

        time.sleep(0.5)

    except Exception as e:
        msg = str(e).lower()

        if "already" in msg or "duplicate" in msg:
            state["likes"][uri] = now_utc().isoformat()
        else:
            print(f"LIKE ERROR [{label}] {uri}: {e}")


# ============================================================
# NORMAL REPOST
# State is updated ONLY after successful repost.
# ============================================================

def repost(post, label, force=False, do_like=True):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri = post.uri
    cid = post.cid

    if not force and uri in state["normal_reposts"]:
        return False

    try:
        client.repost(uri, cid)

        actions += 1

        # Only save after confirmed successful API call.
        if not force:
            state["normal_reposts"][uri] = now_utc().isoformat()

        print(f"REPOST [{label}] {uri}")

        # Persist immediately after successful repost.
        save_state(state)

        if do_like:
            like_after_action(post, label)
            save_state(state)

        time.sleep(SLEEP_SECONDS)

        return True

    except Exception as e:
        print(f"REPOST ERROR [{label}] {uri}: {e}")
        return False


# ============================================================
# REBOOST
# ============================================================

def reboost(post, label, do_like=False):
    global actions

    if actions >= MAX_ACTIONS:
        return False

    uri = post.uri
    cid = post.cid

    try:
        res = client.app.bsky.feed.get_posts(
            {"uris": [uri]}
        )

        if res.posts:
            viewer = res.posts[0].viewer
            repost_uri = (
                getattr(viewer, "repost", None)
                if viewer else None
            )

            if repost_uri:
                client.delete_repost(repost_uri)
                time.sleep(SLEEP_SECONDS)

        client.repost(uri, cid)

        actions += 1

        print(f"REBOOST [{label}] {uri}")

        if do_like:
            like_after_action(post, label)

        time.sleep(SLEEP_SECONDS)

        return True

    except Exception as e:
        print(f"REBOOST ERROR [{label}] {uri}: {e}")
        return False


# ============================================================
# REDFOX
# Collect all eligible candidates.
# MAX_PER_USER is enforced later.
# ============================================================

def collect_redfox():
    candidates = []

    print("[REDFOX] feed ophalen...")

    try:
        res = None

        for attempt in range(1, 4):
            try:
                res = client.app.bsky.feed.get_feed(
                    {
                        "feed": feed_uri(REDFOX_FEED),
                        "limit": 100,
                    }
                )
                break

            except Exception as e:
                print(
                    f"[REDFOX] poging {attempt}/3 mislukt: "
                    f"{type(e).__name__}: {e}"
                )

                if attempt < 3:
                    time.sleep(5)
                else:
                    raise

        print(
            f"[REDFOX] {len(res.feed)} feed item(s) opgehaald"
        )

        media_count = 0
        recent_count = 0

        for item in res.feed:
            if is_repost_feed_item(item):
                continue

            p = item.post

            if suitable(p):
                media_count += 1

                if age_ok(p, NORMAL_LOOKBACK_HOURS):
                    recent_count += 1
                    candidates.append((p, "RedFoxOfficial"))

        print(
            f"[REDFOX] geschikte media totaal={media_count}, "
            f"binnen {NORMAL_LOOKBACK_HOURS}u={recent_count}, "
            f"kandidaten={len(candidates)}"
        )

    except Exception as e:
        print(
            f"FEED ERROR RedFoxOfficial: "
            f"{type(e).__name__}: {e}"
        )

    return candidates


# ============================================================
# REPOST ALWAYS
# Collect all eligible candidates.
# ============================================================

def collect_repost_always():
    candidates = []

    print("[REPOST ALWAYS] starten...")

    for actor in members_from_list(
        REPOST_ALWAYS_LIST,
        "REPOST ALWAYS",
    ):
        actor_posts = author_feed(
            actor,
            100,
            "REPOST ALWAYS",
        )

        diagnostic_rejections(
            actor_posts,
            f"REPOST ALWAYS {actor}",
            2,
        )

        for p in actor_posts:
            if (
                suitable(p)
                and age_ok(
                    p,
                    REPOST_ALWAYS_LOOKBACK_HOURS,
                )
            ):
                candidates.append((p, "Repost Always"))

    print(
        f"[REPOST ALWAYS] "
        f"repost kandidaten={len(candidates)}"
    )

    return candidates


# ============================================================
# HASHTAGS
# ============================================================

def search_hashtag(tag, limit=100):
    query = (
        tag if tag.startswith("#")
        else f"#{tag}"
    )

    try:
        res = client.app.bsky.feed.search_posts(
            {
                "q": query,
                "limit": min(100, limit),
                "sort": "latest",
            }
        )

        return list(res.posts)

    except Exception as e:
        print(
            f"HASHTAG SEARCH ERROR {query}: "
            f"{type(e).__name__}: {e}"
        )

        return []


def collect_hashtags():
    active = [
        x.strip()
        for x in HASHTAGS
        if x and x.strip()
    ]

    if not active:
        print("[HASHTAGS] geen actieve hashtags")
        return []

    print(
        f"[HASHTAGS] actief: {', '.join(active)}"
    )

    blacklist = set(
        members_from_list(
            HASHTAG_BLACKLIST_LIST,
            "HASHTAG BLACKLIST",
        )
    )

    candidates = []
    seen = set()

    for tag in active:
        posts = search_hashtag(tag, 100)

        print(
            f"[HASHTAG {tag}] "
            f"{len(posts)} zoekresultaten opgehaald"
        )

        for p in posts:
            if p.uri in seen:
                continue

            seen.add(p.uri)

            if p.author.did in blacklist:
                continue

            if not suitable(p):
                continue

            if not age_ok(p, NORMAL_LOOKBACK_HOURS):
                continue

            candidates.append((p, f"Hashtag {tag}"))

    print(
        f"[HASHTAGS] totaal kandidaten={len(candidates)}"
    )

    return candidates


# ============================================================
# PROMO LAST
# ============================================================

def process_promo_last():
    print("[PROMO LAST] starten...")

    for actor in members_from_list(
        PROMO_LAST_LIST,
        "PROMO LAST",
    ):
        if actions >= MAX_ACTIONS:
            break

        eligible = [
            p
            for p in author_feed(
                actor,
                20,
                "PROMO LAST",
            )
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

            reboost(
                chosen,
                "Promo Last",
                do_like=False,
            )


# ============================================================
# PROMO RANDOM
# ============================================================

def process_promo_random():
    print("[PROMO RANDOM] starten...")

    for actor in members_from_list(
        PROMO_RANDOM_LIST,
        "PROMO RANDOM",
    ):
        if actions >= MAX_ACTIONS:
            break

        eligible = [
            p
            for p in author_feed(
                actor,
                60,
                "PROMO RANDOM",
            )
            if (
                suitable(p)
                and age_ok(p, PROMO_MAX_AGE_HOURS)
            )
        ][:PROMO_RANDOM_POOL]

        print(
            f"[PROMO RANDOM] {actor}: "
            f"{len(eligible)} geschikte post(s) in pool"
        )

        if not eligible:
            continue

        used = state["promo_random_used"].setdefault(
            actor,
            {},
        )

        cutoff = now_utc() - timedelta(
            hours=PROMO_RANDOM_REUSE_HOURS
        )

        fresh = [
            p for p in eligible
            if p.uri not in used
        ]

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
                print(
                    f"PROMO RANDOM SKIP {actor}: "
                    f"geen post beschikbaar na "
                    f"{PROMO_RANDOM_REUSE_HOURS}u-regel"
                )
                continue

            chosen = random.choice(reusable)

        if reboost(
            chosen,
            "Promo Random",
            do_like=False,
        ):
            used[chosen.uri] = now_utc().isoformat()
            save_state(state)


# ============================================================
# OWN POSTS
# ============================================================

def process_own_posts():
    print("[OWN POSTS] ophalen via eigen author feed...")

    own_did = client.me.did

    try:
        result = client.get_author_feed(
            actor=own_did,
            limit=100,
        )

    except Exception as e:
        print(
            f"OWN POSTS ERROR: "
            f"{type(e).__name__}: {e}"
        )
        return

    own_posts = []

    for item in result.feed:
        post = item.post
        record = post.record

        if getattr(item, "reason", None) is not None:
            continue

        if post.author.did != own_did:
            continue

        if not isinstance(
            record,
            models.AppBskyFeedPost.Record,
        ):
            continue

        if getattr(record, "reply", None) is not None:
            continue

        embed = getattr(record, "embed", None)

        if isinstance(
            embed,
            (
                models.AppBskyEmbedRecord.Main,
                models.AppBskyEmbedRecordWithMedia.Main,
            ),
        ):
            continue

        if not isinstance(
            embed,
            (
                models.AppBskyEmbedImages.Main,
                models.AppBskyEmbedVideo.Main,
            ),
        ):
            continue

        own_posts.append(post)

        if len(own_posts) >= OWN_REBOOST_COUNT:
            break

    print(
        f"[OWN POSTS] {len(own_posts)} eigen "
        f"originele mediapost(s) gevonden"
    )

    if not own_posts:
        print("[OWN POSTS] geen eigen mediapost gevonden")
        return

    own_posts.reverse()

    print("[OWN POSTS] reboost laatste 3 oud -> nieuw")

    for post in own_posts:
        if actions >= MAX_ACTIONS:
            break

        reboost(
            post,
            "Own Posts",
            do_like=False,
        )


# ============================================================
# START
# ============================================================

if not PASSWORD:
    raise SystemExit("DMPHOTOS_PASSWORD ontbreekt")

if RUN_MODE not in {"RUN_1", "RUN_2"}:
    raise SystemExit("RUN_MODE moet RUN_1 of RUN_2 zijn")


client = Client()
client.login(USERNAME, PASSWORD)

state = load_state()
actions = 0

print("=" * 60)
print("DMPHOTOS TOTAL REPOSTER")
print(f"MODE: {RUN_MODE}")
print(f"TIME: {now_utc().isoformat()}")
print("=" * 60)


# ------------------------------------------------------------
# COLLECT NORMAL CANDIDATES
# ------------------------------------------------------------

normal_candidates = []

normal_candidates.extend(collect_redfox())
normal_candidates.extend(collect_repost_always())
normal_candidates.extend(collect_hashtags())


# ------------------------------------------------------------
# DEDUPLICATE
# ------------------------------------------------------------

unique = {}

for p, label in normal_candidates:
    unique.setdefault(p.uri, (p, label))

ordered = sorted(
    unique.values(),
    key=lambda x: post_datetime(x[0]) or now_utc(),
)

print(
    f"[NORMAL] unieke kandidaten verzameld: {len(ordered)}"
)


# ------------------------------------------------------------
# PROCESS NORMAL CANDIDATES
#
# Important:
# - State is checked BEFORE per-user count.
# - Only successful reposts count towards MAX_PER_USER.
# - Already processed posts do not consume the limit.
# ------------------------------------------------------------

per_author = defaultdict(int)

skipped_state = 0
skipped_limit = 0
successful = 0

for p, label in ordered:

    if actions >= MAX_ACTIONS:
        print("[NORMAL] MAX_ACTIONS bereikt")
        break

    author = p.author.did

    # Skip already successfully reposted posts.
    # This happens BEFORE counting the author.
    if p.uri in state["normal_reposts"]:
        skipped_state += 1
        continue

    # Only successful reposts count towards this limit.
    if per_author[author] >= MAX_PER_USER:
        skipped_limit += 1
        continue

    if repost(
        p,
        label,
        do_like=True,
    ):
        per_author[author] += 1
        successful += 1

print(
    f"[NORMAL] succesvolle reposts={successful}"
)

print(
    f"[NORMAL] overgeslagen wegens state={skipped_state}"
)

print(
    f"[NORMAL] overgeslagen wegens MAX_PER_USER={skipped_limit}"
)

print(
    f"[NORMAL] auteurs verwerkt={len(per_author)}"
)


# ------------------------------------------------------------
# RUN-SPECIFIC PROMO
# ------------------------------------------------------------

if RUN_MODE == "RUN_1":
    process_promo_random()
else:
    process_promo_last()


# ------------------------------------------------------------
# OWN POSTS
# ------------------------------------------------------------

process_own_posts()


# ------------------------------------------------------------
# SAVE STATE
# ------------------------------------------------------------

save_state(state)

print("=" * 60)
print(f"DONE: {actions} repost/reboost actions")
print("=" * 60)