#!/usr/bin/env python3
"""TryEntitle GTM agent.

Reads business_goals.md, asks Claude to draft one X post and one LinkedIn post,
and sends them to your Telegram bot so you can review and publish manually.

Usage:
    python agents/social_media/gtm_agent.py --dry-run   # print only, no Telegram
    python agents/social_media/gtm_agent.py             # draft + send to Telegram
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import anthropic
import requests
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GOALS_FILE = HERE / "business_goals.md"
HISTORY_FILE = HERE / "drafts_log.jsonl"

DEFAULT_MODEL = "claude-sonnet-5"
X_LIMIT = 280
TELEGRAM_LIMIT = 4096
HISTORY_IN_PROMPT = 6
MAX_REWRITES = 2

log = logging.getLogger("gtm_agent")

SYSTEM_PROMPT = """You are the social media copywriter for TryEntitle, a small agency that \
builds high-converting interactive websites for local brick-and-mortar businesses. \
The signature feature is a 3D transition video that starts outside the storefront and \
zooms inside, giving customers an instant "vibe check" before they visit.

Rules:
- Pitch to local business owners (cafes, retail, restaurants), not to developers.
- Never invent client names, testimonials, results, statistics, or awards. The company \
is early-stage, so write from the perspective of a founder building in public.
- No fake urgency, no spammy tone, at most 2 hashtags on LinkedIn and 0-1 on X.
- X post: punchy, under 270 characters including any link or hashtag, no thread.
- LinkedIn post: professional but human, 600-1,100 characters, short paragraphs, \
ends with a clear low-pressure call to action.
- Each run must take a different angle from the recent posts you are shown.

Return ONLY this format, nothing else:
<x_post>...</x_post>
<linkedin_post>...</linkedin_post>"""


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def load_config() -> dict:
    load_dotenv(ROOT / ".env")
    load_dotenv()  # fallback: .env in the current working directory

    cfg = {
        "api_key": os.getenv("ANTHROPIC_API_KEY"),
        "tg_token": os.getenv("TELEGRAM_BOT_TOKEN"),
        "tg_chat_id": os.getenv("TELEGRAM_CHAT_ID"),
        "model": os.getenv("ANTHROPIC_MODEL") or DEFAULT_MODEL,
    }
    missing = [
        name
        for name, key in (
            ("ANTHROPIC_API_KEY", "api_key"),
            ("TELEGRAM_BOT_TOKEN", "tg_token"),
            ("TELEGRAM_CHAT_ID", "tg_chat_id"),
        )
        if not cfg[key]
    ]
    if missing:
        sys.exit(f"Missing required .env values: {', '.join(missing)}")
    return cfg


def read_goals() -> str:
    if not GOALS_FILE.exists():
        sys.exit(f"Missing {GOALS_FILE}. Create it before running the agent.")
    text = GOALS_FILE.read_text(encoding="utf-8").strip()
    if not text:
        sys.exit(f"{GOALS_FILE} is empty.")
    return text


# --------------------------------------------------------------------------- #
# History (keeps posts from repeating)
# --------------------------------------------------------------------------- #
def load_recent_x_posts(n: int = HISTORY_IN_PROMPT) -> list[str]:
    if not HISTORY_FILE.exists():
        return []
    posts = []
    for line in HISTORY_FILE.read_text(encoding="utf-8").splitlines()[-n:]:
        try:
            posts.append(json.loads(line)["x_post"])
        except (json.JSONDecodeError, KeyError):
            continue
    return posts


def save_to_history(x_post: str, linkedin_post: str) -> None:
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "x_post": x_post,
        "linkedin_post": linkedin_post,
    }
    with HISTORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- #
# Claude
# --------------------------------------------------------------------------- #
def parse_posts(text: str) -> tuple[str, str]:
    x = re.search(r"<x_post>(.*?)</x_post>", text, re.DOTALL)
    li = re.search(r"<linkedin_post>(.*?)</linkedin_post>", text, re.DOTALL)
    if not x or not li:
        raise ValueError("Model response did not contain both post tags.")
    return x.group(1).strip(), li.group(1).strip()


def response_text(message) -> str:
    return "".join(b.text for b in message.content if b.type == "text")


def generate_posts(client: anthropic.Anthropic, model: str, goals: str) -> tuple[str, str]:
    recent = load_recent_x_posts()
    recent_block = (
        "Recent X posts (do NOT repeat these angles or openings):\n"
        + "\n".join(f"- {p}" for p in recent)
        if recent
        else "No recent posts yet."
    )
    now = datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
    user_prompt = (
        f"Current time: {now}\n\n"
        f"<business_goals>\n{goals}\n</business_goals>\n\n"
        f"{recent_block}\n\n"
        "Write today's X post and LinkedIn post."
    )

    messages = [{"role": "user", "content": user_prompt}]
    x_post = linkedin_post = ""

    for attempt in range(MAX_REWRITES + 1):
        msg = client.messages.create(
            model=model,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            messages=messages,
        )
        text = response_text(msg)
        x_post, linkedin_post = parse_posts(text)
        if len(x_post) <= X_LIMIT:
            return x_post, linkedin_post

        log.warning("X post was %d chars (limit %d); asking for a rewrite.", len(x_post), X_LIMIT)
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": (
                    f"The X post is {len(x_post)} characters. Rewrite it to be under 270 "
                    "characters. Return both tags again in the same format."
                ),
            },
        ]

    log.warning("X post still over the limit after rewrites; sending it flagged.")
    return x_post, linkedin_post


# --------------------------------------------------------------------------- #
# Telegram
# --------------------------------------------------------------------------- #
def send_telegram(token: str, chat_id: str, text: str, retries: int = 3) -> None:
    """Send plain text (no parse_mode, so nothing needs escaping).

    Exceptions from `requests` can embed the request URL, which contains the bot
    token, so we only ever log the exception type, never its message.
    """
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text[:TELEGRAM_LIMIT],
        "disable_web_page_preview": True,
    }
    for attempt in range(1, retries + 1):
        try:
            r = requests.post(url, json=payload, timeout=15)
        except requests.RequestException as exc:
            log.warning("Telegram request failed (%s), attempt %d/%d", type(exc).__name__, attempt, retries)
            time.sleep(2**attempt)
            continue

        if r.status_code == 429:
            wait = r.json().get("parameters", {}).get("retry_after", 5)
            log.warning("Telegram rate limit, waiting %ss", wait)
            time.sleep(wait)
            continue
        if r.ok and r.json().get("ok"):
            return
        # Description is safe to log; it never contains the token.
        desc = r.json().get("description", "unknown error") if r.content else "empty response"
        raise RuntimeError(f"Telegram error {r.status_code}: {desc}")

    raise RuntimeError("Telegram send failed after retries.")


def format_messages(x_post: str, linkedin_post: str) -> tuple[str, str]:
    flag = "" if len(x_post) <= X_LIMIT else "  (OVER LIMIT, trim before posting)"
    x_msg = f"X POST ({len(x_post)}/{X_LIMIT}){flag}\n\n{x_post}"
    li_msg = f"LINKEDIN POST ({len(linkedin_post)} chars)\n\n{linkedin_post}"
    return x_msg, li_msg


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser(description="TryEntitle GTM social media agent")
    parser.add_argument("--dry-run", action="store_true", help="print drafts, skip Telegram")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    goals = read_goals()

    try:
        client = anthropic.Anthropic(api_key=cfg["api_key"], max_retries=3, timeout=90.0)
        log.info("Generating posts with %s", cfg["model"])
        x_post, linkedin_post = generate_posts(client, cfg["model"], goals)
        x_msg, li_msg = format_messages(x_post, linkedin_post)

        if args.dry_run:
            print("\n" + x_msg + "\n\n" + "-" * 60 + "\n\n" + li_msg + "\n")
            return 0

        send_telegram(cfg["tg_token"], cfg["tg_chat_id"], x_msg)
        send_telegram(cfg["tg_token"], cfg["tg_chat_id"], li_msg)
        save_to_history(x_post, linkedin_post)
        log.info("Drafts sent to Telegram.")
        return 0

    except Exception as exc:  # noqa: BLE001 - top-level guard so failures reach you
        log.error("GTM agent failed: %s: %s", type(exc).__name__, exc)
        if not args.dry_run:
            try:
                send_telegram(
                    cfg["tg_token"],
                    cfg["tg_chat_id"],
                    f"GTM agent failed: {type(exc).__name__}. Check the server logs.",
                    retries=1,
                )
            except Exception:  # noqa: BLE001
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
