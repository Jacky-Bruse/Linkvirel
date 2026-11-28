# 本地性能与验收记录

日期：2026-11-29（Asia/Shanghai）。结果来自实际执行，不是容量承诺。

## 环境

- 原生 macOS arm64，Apple M4 Max，16 个逻辑核心。
- Rust 1.95.0，`cargo build --release --locked`；Redis 7.4.2 原生进程、同机回环网络、DB 3。
- 每应用实例 8 个复用的异步 Redis 连接，Redis 并发上限 4096，HTTP 并发上限 16384。
- 本地缓存最多 100000 条、正向 TTL 上限 30 秒、负向缓存关闭。
- ApacheBench 2.3，HTTP keep-alive，不跟随重定向。成功结果应为 302，故 ab 的 `Non-2xx responses` 计数等于请求数，不表示失败；同时检查 `Failed requests` 为 0。
- 以下是同一短码的读取测试。回源场景明确关闭本地缓存，每个请求都会访问 Redis；不是大工作集、写入、TLS 或跨机网络测试。原生临时 Redis 未开启持久化。

## 百万请求读取结果

| 场景 | 请求数 | 并发 | 请求/秒 | p50 ms | p95 ms | p99 ms | 失败 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 原生单实例 / 热点 GET | 1,000,000 | 512 | 133211.79 | 4 | 5 | 5 | 0 |
| 原生单实例 / 热点 HEAD | 1,000,000 | 512 | 144070.13 | 3 | 5 | 5 | 0 |
| 原生单实例 / 每次回源 Redis GET | 1,000,000 | 512 | 99700.87 | 5 | 9 | 10 | 0 |

三轮时长分别约 7.51、6.94、10.03 秒，ab 的延迟百分位为整数毫秒。它们是短时本机读取结果，不能据此承诺生产环境持续承载相同吞吐。

复现命令（`benchmark` 需预先写入测试 DB；18882 为关闭本地缓存的另一个实例）：

```bash
ab -k -n 1000000 -c 512 http://127.0.0.1:18880/benchmark
ab -i -k -n 1000000 -c 512 http://127.0.0.1:18880/benchmark
ab -k -n 1000000 -c 512 http://127.0.0.1:18882/benchmark
```

原始输出及百分位 CSV 保存在本地 `.artifacts/ab-sustained-*.txt` 与 `.artifacts/ab-sustained-*-percentiles.csv`。Python 标准库客户端的 20000 次、128 并发对照约 1.96–2.08 万请求/秒，且纯健康接口与热点接口接近，说明该轻量客户端明显限制测量值；正式压测应使用独立负载机。

## 三副本经 Nginx / Docker Desktop 的读取结果

三副本配置使用 Redis DB 3 和 AOF，同机 Docker Desktop 经已发布的回环端口访问；该数据与原生单实例数据不能直接用于推导扩容倍率。

| 轮次 | 请求数 | 并发 | 请求/秒 | 失败 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 200000 | 256 | 93834.42 | 0 |
| 2 | 200000 | 256 | 95837.63 | 0 |
| 3 | 200000 | 256 | 92981.09 | 0 |

独立 Python HTTP/1.1 客户端 50000 请求、256 并发也全部返回预期 302，零传输错误；约 13863 请求/秒，p99 51.606 ms，此客户端开销较大。

最初一次 ab 200000/256 尝试在只完成 1 次请求后收到 TCP connection reset（exit 54）。保留失败记录，**未改部署参数**连续复测三轮均成功；Python HTTP/1.0 与 HTTP/1.1 各连续 1100 次也能在 Nginx 第 1000 次正常关闭连接后继续重连。未发现 Nginx 错误、OOM、重启、FD 或连接耗尽证据。该次传输 reset 的根因尚未确定，不将其归咎于 ab 或正常 keep-alive 轮换，也不把上述成功轮次写成“从未出现过错误”。原始证据见本地 `.artifacts/ab-compose-hot-get.txt`、`ab-compose-200k-reproduce-{1,2,3}.txt` 和 `nginx-reset-diagnostic.txt`。

## 协议与部署验收

- `cargo fmt --all -- --check`、`cargo test --all-targets --locked`（19 单测）、Clippy `-D warnings`、release 构建通过。
- `scripts/smoke.py` 使用临时独立真实 Redis，通过 DB 0/7 隔离、原始 string 键/TTL、永久键、两个实例并发抢码只一个成功、缓存过期不续命，以及禁用缓存后的外部改删可见性测试。
- 32 个同一短码的并发冷读只增加 1 次 Redis EVALSHA；创建成功更新本实例缓存，避免已有负缓存遮挡。
- JSON、URL encoded、Multipart、标准 Base64 输入及旧成功/业务错误格式通过；Bearer、CORS allowlist、OPTIONS 和错误响应跨域通过。
- 用 `Stash/5.0.0` User-Agent 验证 301 与 302：旧短码 GET/HEAD 状态和 Location 相同，HEAD 空正文；第一跳不会抓取目标地址。跟随 HEAD 到本地订阅 fixture 后，200 响应包含 upload/download/total/expire 四字段。未使用客户私人订阅，也未冒称实测 Stash App。
- 三个 Docker 应用副本 + Nginx + Redis 实际启动，容器均 healthy；经反代创建、GET/HEAD、OPTIONS 和错误跨域通过。三个副本 UID 都为 10001，共享 DB 3；Redis AOF 已开启且不发布 Redis/app 宿主端口。验收入口仅绑定 127.0.0.1:18881。
- Chromium 浏览器实测桌面 1440×1000、手机 390×844，无水平溢出，创建/复制/重复短码/空输入正常，console 无 error/warn。截图在本地 `.artifacts/preview-desktop.png` 和 `.artifacts/preview-mobile.png`。

Docker 原始验收日志位于本地 `.artifacts/docker-verification.txt`，测试 Compose 配置位于 `.artifacts/compose.test.yaml`。`.artifacts/` 为本地忽略目录，不随 Git 提交；需要留档时可独立复制。
