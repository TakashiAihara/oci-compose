# coolify-proxy

Files placed by hand in oi1's Traefik (the `coolify-proxy` container, Traefik v3.6). Coolify does not manage them; the file provider watches `/data/coolify/proxy/dynamic/` and reloads on change.

## dynamic/anthropic-connectors.yaml

Lets Claude custom connectors (used from Claude Duet) reach the Outline MCP and the kaneo-cli MCP (`apps/kaneo-mcp`), and nothing else, from Anthropic's outbound ranges `160.79.104.0/21` and `153.61.208.0/20` (platform docs, api/ip-addresses).

| From Anthropic's ranges | Answer |
|---|---|
| `outline.takashiaihara.site` `/mcp`, `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource[/mcp]`, `/oauth/token`, `/oauth/register`, `/oauth/revoke` | Outline |
| `kaneo-mcp.takashiaihara.site` `/mcp` | kaneo-cli MCP (`apps/kaneo-mcp`) |
| `/ping` and `/.well-known/acme-challenge/` on port 80 | Traefik itself (its internal routers outrank every other) |
| any other host or path, on 443 or 80 | 403 |

Requests from anywhere else are routed as before.

Deploy:

```bash
ssh oi1 'sudo tee /data/coolify/proxy/dynamic/anthropic-connectors.yaml >/dev/null' < infra/coolify-proxy/dynamic/anthropic-connectors.yaml
```

Remove: delete the two NSG rules below first, then the file. Removing only the file leaves the ranges able to reach every app. The same happens if the file stops loading, so check `ssh oi1 'sudo docker logs --since 1m coolify-proxy 2>&1 | grep ERR'` after every edit.

```bash
ssh oi1 'sudo rm /data/coolify/proxy/dynamic/anthropic-connectors.yaml'
```

### NSG

The ranges reach 443 through two ingress rules in `nsg-home-only` (TCP 443, sources `160.79.104.0/21` and `153.61.208.0/20`, description `Anthropic outbound (Claude custom connectors); not managed by oci-nsg-sync`). `apps/oci-nsg-sync` rewrites only rules whose description is empty or its own, so it leaves these alone. Keep `443/tcp` out of its `MANAGED_RULES` (`22/tcp,51820/udp` on oi1): with no rule of its own on 443, sync.sh exits 1 every minute and stops updating the 22 and 51820 rules too.

Before the NSG rules are added, the Traefik file has to be in place, or the ranges reach every app.

### Trying the routing without Anthropic's addresses

With the real file in place, copy it with the two ranges replaced by your own address and the routers, the middleware and the Outline service renamed, and request the hosts from that address. Every host answers 403 except the allowed paths. Both ranges become the same address, so this does not catch a typo in one of them:

```bash
sed -e 's#160\.79\.104\.0/21#192.168.0.151/32#g; s#153\.61\.208\.0/20#192.168.0.151/32#g; s/anthropic-/t-anthropic-/g; s/^    kaneo-mcp:/    t-kaneo-mcp:/; s/^      service: kaneo-mcp$/      service: t-kaneo-mcp/' \
  infra/coolify-proxy/dynamic/anthropic-connectors.yaml | ssh oi1 'sudo tee /data/coolify/proxy/dynamic/zz-test-anthropic.yaml >/dev/null'
# ... requests from 192.168.0.151 ...
ssh oi1 'sudo rm /data/coolify/proxy/dynamic/zz-test-anthropic.yaml'
```
