# Linkvirel 本轮配置、交付与构建验收

日期：2026-11-29（Asia/Shanghai）。以下记录区分实际验证与尚未触发的云端构建。

## 当前配置契约

- 裸二进制默认读取其旁边的 `Linkvirel.json`，不依赖当前工作目录，也不接受业务环境变量覆盖；首次缺失时原子创建完整模板，Unix 权限 0600，不覆盖已有文件。
- 默认 CORS 开启、端口 28765、Redis DB 0、无 API token。域名字段为 `public_base_urls: []`，必须使用数组；空数组按当前访问 Host/IP 和端口生成 HTTP 短链。
- 多域名按请求 Host 匹配已配置 origin，并使用对应的 HTTPS/HTTP scheme；未匹配时使用数组首项。域名只是生成链接的公共地址，不为 Redis key 划分租户，全部共享原始短码、目标 URL、TTL 和统一配置。所有已配置域名均参与自指拦截。
- Redis 通过 `redis_host/redis_port/redis_password/redis_db` 明确配置。端口默认 6379；密码空字符串不发送 AUTH，非空密码原样保留，包括特殊字符、Unicode 和空格。可选 ACL username/TLS 仍可配置。
- Docker 只读指定 `.env`，不生成 JSON、不回退进程环境；八个核心键必须出现。数组使用单引号包裹 JSON，例如 `LINKVIREL_PUBLIC_BASE_URLS='["https://v1.mk","https://d1.mk"]'`。
- JSON/.env 在进程启动时加载。修改 Docker 应用端口后应重建 app/Nginx 容器，以同步 Nginx env_file，而不是仅 restart。

## 本轮实际通过的验证

1. 配置/HTTP 库的 34 个单元测试、全目标 Clippy 零警告和 native release 构建。
2. `scripts/config_smoke.py`：默认值、文件权限、与 cwd 无关、十二进程并发首次生成、已有坏文件不覆盖、环境和业务 CLI 不覆写 JSON、新八键、旧 URL 迁移及混用拒绝。
3. `scripts/smoke.py`：独立真实 Redis、原始 key/TTL 与永久键、DB 隔离、301/302 GET/HEAD、Stash/5.0.0、最终订阅四字段、表单/Base64、CORS、认证、32 并发冷读只一次回源、并发抢码和过期。
4. `scripts/embedded_smoke.py`：部署目录仅复制二进制和写入 JSON，从第三个目录启动；HTML/JS/CSS/SVG/PNG/ICO 正常，无 CDN/外部字体依赖。API 与 DB3 正常，直接读取 HEAD 线包确认空正文，部署目录运行前、中、后始终恰好两个文件。
5. `scripts/redis_domains_smoke.py`：仅连接本地临时 Redis，用 Host 头模拟 v1.mk/d1.mk；JSON 与 dotenv 两实例按域名生成 HTTPS 链接、跨域名读取同一码、全局防冲突、首域回退、默认端口规范化、自指保护。非默认 Redis 端口和含保留字符/$/中文/首尾空格密码可用；错误或漏填密码启动失败且不泄密；无密码实例不发送 AUTH。
6. 实际 Docker 三副本 + Nginx + Redis 均 healthy；文件内 DB3、内部端口 29001、空 token 生效，进程注入的 port=1/DB15/错误 token 不能覆盖文件。外部仅绑定 127.0.0.1:28765，逐副本非 root UID10001，直接读取共享短码和原生健康检查成功。数据写 DB3 而不写 DB0/15。只更新自己的演示 app/Nginx，Redis 数据保留。
7. 本轮前端无框架/CDN，明亮/夜间/跟随系统已通过桌面和手机交互、持久化与无水平溢出检查。前端源码目录只用于编译，运行时无需分发。
8. PM2 示例已用隔离 PM2_HOME 实测原生 fork/interpreter:none 启动与 SIGKILL 后自动拉起；未影响用户的其他 PM2 进程。

本轮域名测试均为本地 Host 头模拟，没有修改 v1.mk/d1.mk 的 DNS、证书或真实站点。浏览器本机历史属于各浏览器 origin 的 localStorage；共享的是服务端 Redis 短链数据。

## 构建与发布

- 六平台 Release workflow 与 GHCR workflow 已完成，Action 引用经官方 GitHub API 核对，actionlint 通过；不重复将静态检查描述为云端执行成功。
- **当前多域名/Redis拆分配置源码**已实际构建 Linux amd64/ARMv7/ARM64 musl，file 确认架构与静态链接，SHA256 校验通过；同时构建 macOS Intel 与 Apple Silicon。
- Windows MSVC workflow 使用静态 CRT，产物名按要求保留 `-musl.exe`；尚未在本机执行 Windows 编译/运行。所有六平台最终云端结果以 GitHub runner 为准。
- 上述本地验收阶段尚未推送远端。后续代码推送、Actions、Release 与 GHCR 状态以目标仓库实时记录为准；本地验证不等同于云端构建通过。
- 五个已实编产物及独立 SHA256 在本地忽略目录 `.artifacts/release-validation/`；Windows 不使用其他平台文件冒充。

旧的百万请求数字仍留在 [上一版性能基线](https://github.com/youshandefeiyang/Linkvirel/blob/HEAD/docs/verification.md)，不冒充当前配置与多域名版本的新压测。

## 本地证据

- `.artifacts/linkvirel-compose-verification.txt`：当前三副本、Host 多域名、文件权威、DB3、端口与 UID。
- `.artifacts/linkvirel-docker-config-verification.txt`：缺 .env/仅进程 env/缺字段失败与 check-config/healthcheck。
- `.artifacts/pm2-verification.txt`：隔离 PM2 进程启动与重启。
- `.artifacts/cross-{amd64,armv7,arm64}.log`：当前三个 musl 编译日志。
- `.artifacts/linkvirel-{light,dark}-{desktop,mobile}.png`：两主题、两种尺寸截图。

演示项目 `linkvirel-review` 保留运行，入口 `http://127.0.0.1:28765`。演示文件为 `.artifacts/compose.linkvirel.test.yaml` 和 `.artifacts/docker-demo/.env`，没有覆盖根目录用户 `.env`。演示域名首项为本地地址，随后是 v1/d1 测试 alias，避免普通本地操作生成外站地址。

## 极简界面与目标仓库链接更新

同日按使用要求移除介绍侧栏、口号、英文宣传徽章、内联 API 文档和宣传页脚。当前界面为 680px 单列表单，保留创建、结果复制、折叠凭证、本机记录与三主题。当前截图为 `.artifacts/linkvirel-minimal-light-desktop.png`、`linkvirel-minimal-dark-desktop.png` 和 `linkvirel-minimal-mobile.png`；之前截图保留为历史版本，不代表当前布局。

文档入口为 `https://github.com/youshandefeiyang/Linkvirel#api`，源码为仓库根；README 提供部署、配置和 API 的稳定锚点。

仅重新验证本轮受影响的内容：JS/DOM 与链接检查、native release、独立双文件内嵌测试、极简页明暗/手机/创建复制/冲突/主题持久化浏览器验收、五个本地产物的当前前端资源内嵌和对应 SHA、新 Docker app 镜像的页面字节一致性与健康状态。没有重复无改动的 Redis/配置/密码/旧性能/Actions 平台引用/PM2 阶段。

当前五个已实编产物均包含极简页和目标 GitHub 字符串；Windows 仍需 GitHub runner。Docker 仅更新 app，Nginx/Redis/配置保持，三个 app 均 healthy；经回环入口取得的 HTML/CSS/JS 与当前 public 逐字节一致。证据为 `.artifacts/minimal-ui-deployment.txt`。系统字体直接由操作系统提供，不存在随二进制内嵌字体文件的要求。
