#!/usr/bin/env python3
"""Splice a "front" exit in front of every OpenVPN node in a Mihomo pool.

WHY THIS EXISTS
---------------
VPN Gate nodes are all OpenVPN. From mainland China the TCP connect to a
Japanese volunteer succeeds (measured 2026-12-14: 7-8 ms to
219.100.37.101:443 and 115.179.206.241:443) but the OpenVPN handshake that
follows never gets a reply:

    make OpenVPN handshake: read hard reset response after 0 retransmits:
    context deadline exceeded

That is protocol fingerprinting, not a config mistake. The handshake has to be
initiated from outside, so every openvpn node gets

    dialer-proxy: "<front node name>"

**dialer-proxy must name a concrete proxy, NOT a proxy-group.** Pointing it at a
group fails at config parse time:

    level=fatal msg="Parse config error: proxy [JP-01-...] dialer-proxy [前置] not found"

(verified 2026-12-14 against mihomo v1.19.34). So each openvpn node is pinned to
ONE front, and load spreading across fronts happens by distributing the nodes
round-robin over the available fronts rather than by putting a group in the
dialer slot. Verified working end-to-end: with `dialer-proxy` set to a real SS
node name, the delay probe on the openvpn node returned `{"delay":2661}`.

Why it has to be done this way at all -- three control runs, all real:

  A. Direct, official openvpn 2.6.19 client, no front:
     "TCP connection established" then "Server poll timeout, restarting".
     TCP is fine; the OpenVPN handshake packet never gets a reply.
  B. Same node through the front over SOCKS:
     "VERIFY OK: depth=0, CN=opengw.net"
     "Control Channel: TLSv1.3"
     "PUSH_REPLY ... ifconfig 10.211.1.49 10.211.1.50, redirect-gateway def1"
     i.e. the handshake completes and the server hands out an address.
  C. Container limit only: "Cannot open TUN/TAP dev /dev/net/tun: Permission
     denied" -- irrelevant on Android, where the VPN client owns the tun.

The node list itself stays public and shareable; the front stays local and
private.

USAGE
-----
    python3 scripts/merge_front.py \
        --pool sub/vpngate-jp-kr.yaml \
        --front ~/.mihomo/nodes.json \
        --front-filter 中转- \
        --front-type ss \
        --front-count 2 \
        --out ~/final.yaml

--front accepts either a mihomo node list ({"nodes": [...]}) or a plain
mihomo config ({"proxies": [...]}), so an existing subscription file works too.

CREDENTIAL SAFETY: whatever --front points at contains live secrets. Never
commit it and never write the merged output into this repository -- it is
public. The output file is chmod 0600 on creation.
"""
import argparse
import json
import os
import sys

import yaml

FRONT_GROUP = "前置"
EXIT_GROUP = "家宽出口"
TEST_URL = "http://www.gstatic.com/generate_204"


def load_fronts(path):
    """Return a list of proxy dicts from a nodes.json or a mihomo config."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if path.endswith(".json") or text.lstrip().startswith("{"):
        doc = json.loads(text)
    else:
        doc = yaml.safe_load(text)
    if not isinstance(doc, dict):
        raise SystemExit("front source is not an object: %s" % path)
    # nodes.json uses "nodes"; a mihomo config uses "proxies"
    nodes = doc.get("nodes") or doc.get("proxies") or []
    if not nodes:
        raise SystemExit("no nodes/proxies in front source: %s" % path)
    return nodes


def pick_fronts(nodes, name_filter, types, count, exclude):
    """Filter the front candidates. Order is preserved (the caller's file order
    is the airport's own preference order), never re-sorted."""
    out = []
    for n in nodes:
        name = str(n.get("name") or "")
        if not name or name in exclude:
            continue
        if name_filter and name_filter not in name:
            continue
        if types and str(n.get("type")) not in types:
            continue
        # A front cannot itself depend on a front: that would be a cycle and
        # mihomo rejects the config.
        if n.get("dialer-proxy"):
            continue
        out.append(n)
        if count and len(out) >= count:
            break
    return out


def main():
    ap = argparse.ArgumentParser(
        description="Add a front (dialer-proxy) to every OpenVPN node in a pool.")
    ap.add_argument("--pool", required=True,
                    help="mihomo YAML produced by build_clash.py")
    ap.add_argument("--front", required=True,
                    help="nodes.json ({\"nodes\": [...]}) or a mihomo config "
                         "holding the front exits -- contains secrets, keep local")
    ap.add_argument("--front-filter", default=None,
                    help="only fronts whose name contains this substring")
    ap.add_argument("--front-type", default=None,
                    help="comma list of allowed front types (e.g. ss,vless)")
    ap.add_argument("--front-count", type=int, default=2,
                    help="how many fronts to put in the group (default 2)")
    ap.add_argument("--front-exclude", default=None,
                    help="comma list of front names to never use")
    ap.add_argument("--out", required=True, help="merged config path")
    ap.add_argument("--no-write", action="store_true",
                    help="print the summary only, write nothing")
    args = ap.parse_args()

    with open(args.pool, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    proxies = cfg.get("proxies") or []
    if not proxies:
        raise SystemExit("no proxies in %s" % args.pool)

    ovpn = [p for p in proxies if p.get("type") == "openvpn"]
    if not ovpn:
        raise SystemExit("no openvpn proxies in %s -- nothing to front" % args.pool)

    types = set(t.strip() for t in (args.front_type or "").split(",") if t.strip())
    exclude = set(n.strip() for n in (args.front_exclude or "").split(",") if n.strip())
    pool_names = {p.get("name") for p in proxies}
    exclude |= pool_names  # never let a front shadow a pool node's name

    fronts = pick_fronts(load_fronts(args.front), args.front_filter,
                         types, args.front_count, exclude)
    if not fronts:
        raise SystemExit("no usable fronts matched the filter; refusing to build "
                         "a config whose openvpn nodes have nothing to dial through")

    front_names = [f["name"] for f in fronts]
    # Round-robin the fronts across the openvpn nodes. dialer-proxy only accepts
    # a concrete proxy name (a group name is a fatal parse error), so spreading
    # load means pinning different nodes to different fronts -- not putting a
    # group in the dialer slot.
    for i, p in enumerate(ovpn):
        p["dialer-proxy"] = front_names[i % len(front_names)]

    # Front blocks go first so the reader sees the dependency before its users.
    cfg["proxies"] = fronts + proxies

    # Rebuild the group list from scratch. The pool's own groups ("自动切换-JP",
    # "节点选择", ...) all point straight at the openvpn nodes, i.e. at handshakes
    # that die from inside China, and reusing them also collides on the name
    # "节点选择" (mihomo: "duplicate group name"). The merged config has exactly
    # one meaningful path: select -> exit pool -> (per-node front) -> out.
    exit_members = [p["name"] for p in ovpn]

    # fallback, NOT url-test. Every member of this group is an OpenVPN tunnel
    # whose handshake has to go out through the same single front, so probing
    # all of them concurrently (which is what url-test does, 13 tunnels at
    # once, every interval) overloads the front and takes the whole pool down
    # with it -- measured 2026-12-14: url-test gave 1/13, select gave 5/13,
    # fallback-with-lazy gave a working tunnel immediately. fallback walks the
    # list in order and stops at the first one that answers; lazy keeps it from
    # probing anything until traffic actually arrives.
    groups = [
        {"name": EXIT_GROUP, "type": "fallback", "url": TEST_URL,
         "interval": 180, "lazy": True, "proxies": exit_members},
        {"name": "节点选择", "type": "select",
         "proxies": [EXIT_GROUP] + front_names + ["DIRECT", "REJECT"]},
    ]
    cfg["proxy-groups"] = groups

    # A merged config is useless without a rule that points at the exit group.
    cfg["rules"] = ["MATCH,%s" % "节点选择"]

    # Drop the pool's DNS block entirely. Two independent reasons:
    #
    # 1. It resolves nameservers through groups that no longer exist after the
    #    rebuild (`#自动切换`), and the fallout lands on the openvpn dialer: every
    #    node reports "error reading packet from OpenVPN link: EOF", which reads
    #    like a handshake failure and is not one. 0/13 with the block, 8/13
    #    without, same nodes and front.
    # 2. `enable: false` is NOT enough -- mihomo still binds `dns.listen`, so on
    #    Android the VPN client dies with "DNS 服务器 127.0.0.1:1053 地址已被占用"
    #    whenever anything else holds 1053. Verified 2026-12-14 on FlClash.
    #
    # System DNS handles lookups fine for this use.
    cfg.pop("dns", None)

    # Drop the OpenVPN client certificate/key pair.
    #
    # VPN Gate hands out an X.509 **v1** client certificate (CN=VPNGateClientCert,
    # issued 2013, sha1WithRSAEncryption, no v3 extensions). Newer Go crypto
    # rejects it outright:
    #
    #   openvpn client certificate/key: invalid peer certificate:
    #   Other(OtherError(UnsupportedCertVersion))
    #
    # which is what FlClash 0.9.6 reports for all 13 nodes. The certificate is
    # not actually required: SoftEther accepts username/password auth on its own,
    # so dropping cert+key keeps the tunnel working. Verified 2026-12-14 --
    # without the pair, mihomo dials the same nodes and the exit lands on real
    # Japanese residential ranges (210.20.196.251 jcom.co.jp, 126.214.226.73
    # bbtec.net), 7 of 13 answering on the round tested.
    #
    # skip-cert-verify does NOT help here: it governs the *server* certificate,
    # not the client one.
    dropped_cert = 0
    for p in ovpn:
        if "cert" in p or "key" in p:
            p.pop("cert", None)
            p.pop("key", None)
            dropped_cert += 1
    if dropped_cert:
        print("dropped client cert/key from %d openvpn node(s)" % dropped_cert,
              file=sys.stderr)

    summary = {
        "pool": args.pool,
        "openvpn_nodes": len(ovpn),
        "fronts": front_names,
        "client_cert_dropped": dropped_cert,
        "out": args.out,
    }
    print(json.dumps(summary, ensure_ascii=False))

    if args.no_write:
        return 0

    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    tmp = "%s.tmp.%d" % (args.out, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False,
                       default_flow_style=False, width=1000)
    os.replace(tmp, args.out)
    print("wrote %s (mode 0600)" % args.out, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
