# engine

The agents behind TryEntitle. TryEntitle builds interactive websites for local brick-and-mortar businesses, and these agents handle go-to-market, lead gen, and site production.

## Setup

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in your keys
```

## GTM agent

Reads `agents/social_media/business_goals.md`, drafts one X post and one LinkedIn post with Claude, and sends them to Telegram for review.

```bash
python agents/social_media/gtm_agent.py --dry-run   # print only
python agents/social_media/gtm_agent.py             # send to Telegram
```

To change what the posts pitch, edit `business_goals.md`.

## Stack

- Python 3.11+, `anthropic` (Claude), `python-dotenv`, `requests`
- Scheduling: Paperclip heartbeat on the VPS, under PM2
- Phase 2: Google Places API (Playwright only where no API exists), Postgres in Docker
- Phase 3: customer sites on Vercel Pro or Cloudflare Pages

## Roadmap

- **Phase 0:** GTM agent running locally
- **Phase 1:** VPS hardened, agent scheduled twice daily
- **Phase 2:** Lead gen agent
- **Phase 3:** Web design agent
- **Phase 4:** First client
