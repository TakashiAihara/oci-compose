# Forgejo の写し

oi1 の Forgejo のデータ (repo・issue・PR・設定・鍵) を、cron1 が毎日 4:30 ごろに取り、`/var/backups/forgejo` に 3 世代残す。中身は Forgejo の秘密を含むので、他の場所に置かない。

| ファイル | 置き場所 |
|---|---|
| `forgejo-backup-stream` | oi1 `/usr/local/bin/` (root、755) |
| `forgejo-backup` | cron1 `/usr/local/bin/` (755) |
| `forgejo-backup.service` / `.timer` | cron1 `/etc/systemd/system/` |
| `forgejo-backup-fresh.service` / `.timer` | 同上。写しが 30 時間より古ければ失敗する |

自動では追従しない。直したら、この repo の直下で次を打って置き直す (cron1 の `install` は、既にあるファイルを stdin から上書きできない)。

```bash
ssh oi1 'sudo install -m 755 /dev/stdin /usr/local/bin/forgejo-backup-stream' < apps/forgejo/backup/forgejo-backup-stream
tar -C apps/forgejo/backup -cf - forgejo-backup | ssh cron1 'tar -C /usr/local/bin -xf - --no-same-owner'
tar -C apps/forgejo/backup -cf - forgejo-backup.service forgejo-backup.timer forgejo-backup-fresh.service forgejo-backup-fresh.timer | ssh cron1 'tar -C /etc/systemd/system -xf - --no-same-owner && systemctl daemon-reload && systemctl enable --now forgejo-backup.timer forgejo-backup-fresh.timer'
```

cron1 の鍵 `/root/.ssh/id_ed_forgejo_backup` は、oi1 の `~ubuntu/.ssh/authorized_keys` で `restrict,command="sudo -n /usr/local/bin/forgejo-backup-stream"` に固定してある。何を頼んでも写しを返すだけになる。cron1 を作り直したら、鍵を作ってこの行を入れ替え、oi1 の `/etc/ssh/ssh_host_ed25519_key.pub` を `10.0.0.58` の名前で cron1 の `/root/.ssh/known_hosts` に足す。

失敗した unit が残ると、約 2 時間後に Uptime Kuma の `cron1 failed units` が知らせる。手で流すなら `ssh cron1 'systemctl start forgejo-backup'`。

## 戻す

戻す先の Forgejo は、写しを取ったときの本番と同じ版を使う (下は 16.0.7)。確かめるだけなら、終わったら `docker rm -f forgejo-restore` と `docker volume rm forgejo-restore` で消す。本番の秘密が全部入っている。2027-01-02 に d1 の使い捨ての volume で試し、20 repo の branch / tag の commit と issue・PR の件数が本番と一致した。

```bash
docker volume create forgejo-restore
ssh cron1 'cat "$(ls -1 /var/backups/forgejo/forgejo-*.tar.gz | sort | tail -1)"' | docker run --rm -i -v forgejo-restore:/data --entrypoint sh codeberg.org/forgejo/forgejo:16.0.7 -ec 'cd /data; tar -xzf -; mv gitea/backup-db/gitea.db gitea/gitea.db; rmdir gitea/backup-db'
docker run -d --name forgejo-restore -p 127.0.0.1:3999:3000 -v forgejo-restore:/data -e FORGEJO__server__ROOT_URL=http://127.0.0.1:3999/ -e FORGEJO__mailer__ENABLED=false -e FORGEJO__mirror__ENABLED=false codeberg.org/forgejo/forgejo:16.0.7
```

検索の index・queue・log・一時ファイルは写しに入れていない。無くても起動した (16.0.7)。
