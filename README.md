# vpngate-jp-sub

把 [VPN Gate](https://www.vpngate.net/) 的日本/韩国志愿者节点自动变成一份
[Mihomo](https://github.com/MetaCubeX/mihomo)（Clash Meta）订阅，每 6 小时刷新一次。

订阅地址（raw，可直接粘进 FlClash / Clash Verge / mihomo）：

```
https://raw.githubusercontent.com/slbjbw/vpngate-jp-sub/main/sub/vpngate-jp-kr.yaml
```

国内直连 raw 常被干扰，可套镜像前缀：

```
https://ghfast.top/https://raw.githubusercontent.com/slbjbw/vpngate-jp-sub/main/sub/vpngate-jp-kr.yaml
```

## 这个仓库产出的订阅能不能直接连

**国内直连大概率连不上。** 这不是配置写错，是协议特征：

VPN Gate 的节点全是 OpenVPN。实测（2026-12-14，北京联通）对日本志愿者节点做
TCP 探测是通的（`219.100.37.101:443` 7ms、`115.179.206.241:443` 8ms），但
mihomo 起 openvpn 出站后立刻报

```
make OpenVPN handshake: read hard reset response after 0 retransmits: context deadline exceeded
```

TCP 握手过了，OpenVPN 握手包发出去没有回应 —— 从中国大陆直连的 OpenVPN 握手
会被干扰。**握手必须从境外发起。**

所以本仓库只负责**产出节点池**这一层。要真正用上，需要给每个 openvpn 节点加一条
`dialer-proxy` 指向前置（一个能用的境外出口），让握手从前置发起：

```yaml
proxies:
  - name: "前置"
    type: ss
    # ...你的机场节点...

  - name: "JP-01-xxx"
    type: openvpn
    server: 116.67.212.245
    port: 1254
    # ...
    dialer-proxy: "前置"     # ← 关键：握手从这里出去
```

前置凭据**不进本仓库**（本仓库是 public，写进去等于公开你的机场订阅）。
合成这一步在本地做，见 `scripts/merge_front.py`。

## 数据源

- 节点清单：`https://www.vpngate.net/api/iphone/`（筑波大学公开 API，CSV）
- 采集由 GitHub Actions 的境外 runner 完成 —— 本机（国内）直连该 API 拿不到，
  DNS 被污染到 `108.160.173.207`，TCP 能连但 TLS 无响应
- IP 信誉：`ip-api.com/batch`（免费额度 45 req/min，结果缓存 6 小时）

## public-vpn 为什么排在最后

VPN Gate 清单里有两种节点：

| 类型 | HostName | 说明 |
|---|---|---|
| 真实志愿者 | `vpn123456789` 之类 | 个人 PC 上的 SoftEther，质量参差但独享 |
| 公共中继 | `public-vpn-*` | 筑波大学公共中继，**一个 IP 挂上万用户**，各家风控库重点标记 |

`public-vpn` 只能当备胎，不能当主力出口。2026-12-13 的快照上，上游脚本
`--country JP --top-n 8` 产出的 8 个节点里 6 个是 `public-vpn`，正好是最差的一批。
已修：真实志愿者优先，`public-vpn` 只在志愿者凑不够候选网时才补。

## 流水线

```
fetch CSV (境外 runner)
  → build_clash.py     按国家过滤 → 评分预排 → ip-api 信誉检查 → 分池 → 生成 YAML
  → filter_alive.py    TCP 探活，丢掉不应答的端点
  → mihomo -t          用真实内核校验配置合法性
  → commit            有变化才提交
```

任一步失败都**不会覆盖上一版订阅**：

- CSV 少于 10 行 → 判为错误页，`exit 1`
- 存活节点少于 `--min-keep 4` → `exit 1`
- 生成 0 个可用节点 → `exit 1`，旧文件原样保留

## 手动跑

```bash
# 需要一份本地 CSV 快照（境外机器上可以直接不传 --csv 走在线拉取）
python3 scripts/build_clash.py \
  --csv vpngate.csv --country JP,KR --top-n 10 --tcp-only \
  --out sub/vpngate-jp-kr.yaml

python3 scripts/filter_alive.py \
  --in sub/vpngate-jp-kr.yaml --out sub/vpngate-jp-kr.yaml \
  --timeout 4 --attempts 2 --min-keep 4
```

`--tcp-only` 丢掉 `proto: udp` 的节点：UDP 出站穿不过大多数前置，留着只会拖慢切换。

关掉 IP 信誉检查（省时间、省额度）：

```bash
VPNGATE_IP_CHECK=0 python3 scripts/build_clash.py --csv vpngate.csv --country JP
```

## 授权

脚本源自 [vpngate-home](https://github.com/erick-hj010/vpngate-auto-sub) skill 包
（MIT）。VPN Gate 节点本身由各志愿者提供，使用需遵守
[VPN Gate 的使用条款](https://www.vpngate.net/en/about_use.aspx)。
