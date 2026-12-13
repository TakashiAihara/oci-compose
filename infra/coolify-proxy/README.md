# coolify-proxy

Files placed by hand in oi1's Traefik (the `coolify-proxy` container, Traefik v3.6). Coolify does not manage them; the file provider watches `/data/coolify/proxy/dynamic/` and reloads on change.

## dynamic/anthropic-connectors.yaml

Lets Claude custom connectors (used from Claude Duet) reach the Outline MCP and the kaneo-cli MCP (`apps/kaneo-mcp`), and nothing else, from Anthropic's outbound ranges `160.79.104.0/21` and `153.61.208.0/20` (platform docs, api/ip-addresses).

| From Anthropic's ranges | Answer |
|---|---|
| `outline.takashiaihara.site` `/mcp`, `/.well-known/oauth-*`, `/oauth/token`, `/oauth/register`, `/oauth/revoke` | Outline |
| `kaneo-mcp.takashiaihara.site` `/mcp` | kaneo-cli MCP (`apps/kaneo-mcp`) |
| any other host or path, on 443 or 80 | 403 |

Requests from anywhere else are routed as before.

Deploy:

```bash
ssh oi1 'sudo tee /data/coolify/proxy/dynamic/anthropic-connectors.yaml >/dev/null' < infra/coolify-proxy/dynamic/anthropic-connectors.yaml
```

Remove (the connectors stop working; nothing else changes):

```bash
ssh oi1 'sudo rm /data/coolify/proxy/dynamic/anthropic-connectors.yaml'
```

### NSG

The ranges reach 443 through two ingress rules in `nsg-home-only` (TCP 443, sources `160.79.104.0/21` and `153.61.208.0/20`, description `Anthropic outbound (Claude custom connectors); not managed by oci-nsg-sync`). `apps/oci-nsg-sync` rewrites only the rules named in its `MANAGED_RULES` (`22/tcp,51820/udp` on oi1), so it leaves these alone. Do not add `443/tcp` to `MANAGED_RULES`: sync.sh picks the first rule on that port and would overwrite one of these with the home address.

Before the NSG rules are added, the Traefik file has to be in place, or the ranges reach every app.

### Trying the routing without Anthropic's addresses

Copy the file with the two ranges replaced by your own address, under other router names, and request the hosts from that address. Every host answers 403 except the allowed paths:

```bash
sed -e 's#160\.79\.104\.0/21#192.168.0.151/32#g; s#153\.61\.208\.0/20#192.168.0.151/32#g; s/anthropic-/t-anthropic-/g; s/^    kaneo-mcp:/    t-kaneo-mcp:/' \
  infra/coolify-proxy/dynamic/anthropic-connectors.yaml | ssh oi1 'sudo tee /data/coolify/proxy/dynamic/zz-test-anthropic.yaml >/dev/null'
# ... requests from 192.168.0.151 ...
ssh oi1 'sudo rm /data/coolify/proxy/dynamic/zz-test-anthropic.yaml'
```
