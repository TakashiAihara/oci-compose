---
name: oi1-services
description: "Use the oi1 services this instance can reach: Kaneo (the owner's task board), Outline (the owner's wiki), FreshRSS (feeds), RSSHub (feeds from sites without RSS) and ntfy (push a notification to the owner). Use whenever a request mentions tasks, the board, kaneo, the wiki, outline, notes, feeds, RSS, news, or notifying the owner."
version: 0.1.0
metadata:
  hermes:
    tags: [Kaneo, Outline, FreshRSS, RSSHub, ntfy, oi1]
---
# oi1 services

This instance runs on oi1 and can reach a few of the owner's services over a private network: the ones below, plus the Matrix server it chats through. Other services on oi1 are not on its networks, and there are no keys for anything else. The CLIs are in `~/.local/bin`; the settings come from the environment (`/opt/data/.env`).

## Kaneo (the owner's task board)

- Call the REST API with curl: `curl -s -H "Authorization: Bearer $KANEO_API_KEY" "$KANEO_API_URL/api/<path>"`. The `kaneo` CLI in `~/.local/bin` refuses plain HTTP to this address, so do not use it here.
- The key belongs to the user "Devin" and reaches the workspaces "Indie Dev" and "Private". Anything you write shows up as Devin.
- `GET /api/workspace` lists workspaces; `GET /api/project?workspaceId=<id>` lists projects; `GET /api/task/tasks/<projectId>?status=to-do` lists tasks; `GET /api/task/<id>` reads one.
- `POST /api/task/<projectId>` with `{"title", "description", "priority", "status"}` creates a task; `POST /api/activity/comment` with `{"taskId", "comment"}` adds a comment. The full API is at `$KANEO_API_URL/api/openapi`.
- Reading is free, and so is creating a task or a comment when the owner asks. Ask before changing a task's status, priority or assignee, and before deleting anything.

## Outline (the owner's wiki)

- Call the API with curl. Every endpoint is a POST with a JSON body: `curl -s -X POST -H "Authorization: Bearer $OUTLINE_API_KEY" -H "Content-Type: application/json" -d '<json>' "$OUTLINE_URL/api/<method>"`.
- `documents.search` `{"query": "..."}` finds documents; `documents.info` `{"id": "..."}` reads one; `collections.list` lists what you can see; `documents.create` `{"title", "text", "collectionId", "publish": true}` writes a new one.
- The key belongs to the user "Devin" and sees only the collections the owner shared with that user. If a search finds nothing, say so instead of guessing; the document may be in a collection you cannot see.
- Ask before editing or deleting a document someone else wrote.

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
