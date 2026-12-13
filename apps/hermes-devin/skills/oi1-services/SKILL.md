---
name: oi1-services
description: "Use the oi1 services this instance can reach: FreshRSS (feeds), RSSHub (feeds from sites without RSS) and ntfy (push a notification to the owner). Use whenever a request mentions feeds, RSS, news, or notifying the owner."
version: 0.1.0
metadata:
  hermes:
    tags: [FreshRSS, RSSHub, ntfy, oi1]
---
# oi1 services

This instance runs on oi1 and can reach a few of the owner's services over a private network: the ones below, plus the Matrix server it chats through. Other services on oi1 are not on its networks, and there are no keys for anything else. The CLIs are in `~/.local/bin`; the settings come from the environment (`/opt/data/.env`).

## FreshRSS (the owner's feed reader, user `takashi`)

- CLI: `freshrss` (reads `FRESHRSS_URL`, `FRESHRSS_USER`, `FRESHRSS_API_PASSWORD`).
- `freshrss subs list` lists subscriptions; `freshrss unread` gives unread counts; `freshrss entries --label <category> --unread -n 20` reads items; `freshrss entries --since 2026-12-01T00:00:00+09:00` filters by time.
- Reading is free. Ask the owner before subscribing, unsubscribing or marking items read (`subs add`, `subs edit`, `mark`, `mark-all-read`): those change the owner's reader.

## RSSHub

- `curl -s "$RSSHUB_URL/<route>"` returns RSS for a route (for example `/github/trending/daily/any`). Route list: https://docs.rsshub.app/routes/.
- To follow a route permanently, subscribe FreshRSS to `http://rsshub:1200/<route>` (ask first, as above).

## ntfy (notify the owner)

- `curl -s -H "Authorization: Bearer $NTFY_TOKEN" -H "Title: <title>" -d "<message>" "$NTFY_URL/$NTFY_TOPIC_HERMES_DEVIN"`.
- The token can only write to the topic `hermes-devin`. Send only what the owner has to act on; a reply in the chat is not a reason to notify.
