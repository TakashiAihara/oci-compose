# Forgejo の写し

oi1 の Forgejo のデータ (repo・issue・PR・設定・鍵) を、cron1 が毎日 4:30 ごろに取り、`/var/backups/forgejo` に 3 世代残す。中身は Forgejo の秘密を含むので、他の場所に置かない。

| ファイル | 置き場所 |
|---|---|
| `forgejo-backup-stream` | oi1 `/usr/local/bin/` (root、755) |
| `forgejo-backup` | cron1 `/usr/local/bin/` (755) |
| `forgejo-backup.service` / `.timer` | cron1 `/etc/systemd/system/` |

どちらも自動では追従しない。直したら `install` し直す。

cron1 の鍵 `/root/.ssh/id_ed_forgejo_backup` は、oi1 の `~ubuntu/.ssh/authorized_keys` で `restrict,command="sudo -n /usr/local/bin/forgejo-backup-stream"` に固定してある。何を頼んでも写しを返すだけになる。

失敗した unit が残ると、約 2 時間後に Uptime Kuma の `cron1 failed units` が知らせる。手で流すなら `ssh cron1 'systemctl start forgejo-backup'`。

## 戻す

戻す先の Forgejo は、写しを取ったときと同じ版を使う。2027-01-02 に d1 の使い捨ての volume で試し、20 repo の branch / tag の commit と issue・PR の件数が本番と一致した。

```bash
docker volume create forgejo-restore
ssh cron1 'cat "$(ls -1 /var/backups/forgejo/forgejo-*.tar.gz | sort | tail -1)"' | docker run --rm -i -v forgejo-restore:/data --entrypoint sh codeberg.org/forgejo/forgejo:16.0.7 -ec 'cd /data; tar -xzf -; mv gitea/backup-db/gitea.db gitea/gitea.db; rmdir gitea/backup-db; chown git:git gitea/gitea.db'
docker run -d --name forgejo-restore -p 127.0.0.1:3999:3000 -v forgejo-restore:/data -e FORGEJO__server__ROOT_URL=http://127.0.0.1:3999/ -e FORGEJO__mailer__ENABLED=false codeberg.org/forgejo/forgejo:16.0.7
```

検索の index・queue・log・一時ファイルは写しに入れていない。無くても起動した (16.0.7)。
