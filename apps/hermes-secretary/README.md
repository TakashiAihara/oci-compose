# hermes-secretary

秘書の Hermes インスタンス。毎朝 07:00 JST に #secretary (Matrix) へ 1 通を送る。中身は今日の予定、期日の近い kaneo タスク、習慣の確認。

- モデルは Devin (hermes-devin-acp)。Devin の shell は承認なしで動き、`/opt/data` の鍵を読めるので、鍵は読み取りに要るものだけを置く
- 朝の 1 通は `scripts/morning_brief.py` が組み、LLM を通さずに送る。他人からの招待は題を出さない

## volume に置くもの (repo の外)

| パス | 中身 |
|---|---|
| `/opt/data/.env` | `MATRIX_*` (bot `@hermes-secretary`、home room は #secretary) と `KANEO_API_KEY_HERMES` (kaneo の Hermes Secretary ユーザーの鍵) |
| `/opt/data/secretary/google.json` | `{"client_id", "client_secret", "refresh_token"}`。scope は `calendar.readonly` だけ |
| `/opt/data/secretary/habits.txt` | 1 行 1 習慣。`#` で始まる行は読まない |
| `/opt/data/.local/bin/kaneo` | kaneo CLI (TakashiAihara/kaneo-cli の linux_arm64) |
| `/opt/data/.local/share/devin/cli`、`/opt/data/plugins/model-providers/devin-acp` | Devin CLI と plugin (apps/hermes-devin と同じ) |
| `/opt/data/home/.local/share/devin/credentials.toml` | Devin のログイン。`HOME=/opt/data/home` で `devin auth login --force-manual-token-flow` |

鍵の正本は Infisical home/prod の `MATRIX_HERMES_SECRETARY_TOKEN` / `KANEO_API_KEY_HERMES`。

## 外部 network

oi1 で 1 回だけ作る。無いと、この app と apps/matrix / apps/kaneo のデプロイが失敗する。

```bash
ssh oi1 'sudo docker network create hermes-secretary-matrix; sudo docker network create hermes-secretary-kaneo'
```

## cron

コンテナの中で 1 回だけ登録する (job は volume の `cron/` に残る)。寝過ごした朝の分は送らない。

```bash
ssh oi1 'sudo docker exec -u 10000 "$(sudo docker ps --filter label=com.docker.compose.service=hermes-secretary --format {{.Names}})" /opt/hermes/.venv/bin/hermes cron create "0 7 * * *" --name morning-brief --script morning_brief.py --no-agent --deliver matrix --timezone Asia/Tokyo --catch-up off --no-wrap-response'
```

整形の検査は `python3 scripts/morning_brief.py --self-test` (外へは出ない)。
