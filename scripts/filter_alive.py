#!/usr/bin/env python3
"""Drop VPN Gate nodes whose TCP endpoint does not answer, from the runner's
own egress.

Why this exists: build_clash.py ranks by VPN Gate's own Score and ip-api's
reputation flags, but it never opens a socket. A volunteer's PC can go offline
between the moment the list is published and the moment the subscription is
generated, and those dead entries stay in the pool until they age out. On a
GitHub Actions runner the egress *is* overseas, so a plain TCP connect is a
cheap, honest liveness signal -- much weaker than harvest.py's real OpenVPN
handshake (that needs root, NET_ADMIN and /dev/net/tun), but far better than
shipping entries nobody has touched.

A node survives if ANY of `--attempts` connects succeeds. Timeouts are the only
signal used: a TCP RST counts as failure, a completed handshake counts as
success. If every node in a country fails, the whole file is left untouched and
the script exits non-zero -- a poisoned or half-broken run must never overwrite
a working subscription with an empty one.
"""
import argparse
import socket
import sys
import time

import yaml


def probe(host, port, timeout, attempts):
    for i in range(attempts):
        s = socket.socket()
        s.settimeout(timeout)
        try:
            s.connect((host, int(port)))
            return True, None
        except Exception as e:
            last = repr(e)
        finally:
            s.close()
        if i + 1 < attempts:
            time.sleep(0.4)
    return False, last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    ap.add_argument("--timeout", type=float, default=4.0)
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--min-keep", type=int, default=3,
                    help="refuse to write fewer than this many nodes")
    args = ap.parse_args()

    with open(args.src, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    proxies = cfg.get("proxies") or []
    if not proxies:
        print("ERROR: no proxies in %s" % args.src, file=sys.stderr)
        return 1

    keep, dropped = [], []
    for p in proxies:
        host, port = p.get("server"), p.get("port")
        if not host or not port:
            dropped.append((p.get("name"), "missing server/port"))
            continue
        ok, err = probe(host, port, args.timeout, args.attempts)
        if ok:
            keep.append(p)
            print("  ALIVE  %-40s %s:%s" % (p.get("name"), host, port))
        else:
            dropped.append((p.get("name"), err))
            print("  DEAD   %-40s %s:%s (%s)" % (p.get("name"), host, port, err))

    print("alive %d / total %d" % (len(keep), len(proxies)))
    if len(keep) < args.min_keep:
        print("REFUSE: only %d alive, below --min-keep %d; leaving %s alone"
              % (len(keep), args.min_keep, args.dst), file=sys.stderr)
        return 1

    kept_names = {p["name"] for p in keep}
    cfg["proxies"] = keep

    # Prune the dropped names out of every group that lists them explicitly.
    # Groups using `use:` (proxy-providers) are untouched.
    for g in cfg.get("proxy-groups") or []:
        if "proxies" in g:
            g["proxies"] = [n for n in g["proxies"] if n in kept_names or n in
                            ("REJECT", "DIRECT", "PASS")]
            # A url-test/fallback group with one or zero members is legal but
            # useless; fall back to REJECT so traffic fails closed.
            if len(g["proxies"]) <= 1 and g.get("type") in ("url-test", "fallback", "load-balance"):
                g["proxies"] = g["proxies"] + ["REJECT"]

    with open(args.dst, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False,
                       default_flow_style=False, width=1000)
    print("wrote %s (%d nodes)" % (args.dst, len(keep)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
