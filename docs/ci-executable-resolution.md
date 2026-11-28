# Ubuntu Redis 启动回归修复

2026-11-29，Ubuntu 24.04 的 amd64 和 arm64 环境均已复现并验证。

apt 安装的 Redis 7.0.15 中，`/usr/bin/redis-server` 是指向 `redis-check-rdb` 的符号链接。同一个可执行文件按调用名称选择角色。旧测试脚本对 Redis 路径使用 `Path.resolve()`，把调用入口改成检查器名称，传入服务启动参数后输出 Usage 并退出 1。

`--version` 的退出码不能单独识别此错误：解析后的入口仍可退出 0，但显示 `redis-check-rdb`；原入口显示 `Redis server`。验证必须包含真实服务启动。

修复使用 `scripts/test_support.py::resolve_executable()`，定位并验证可执行文件，但保留所选符号链接入口，不调用 resolve/realpath。三个 Redis smoke 脚本统一使用此 helper，应用二进制自己的路径定位没有改变。

新增 9 个真实子进程回归测试，覆盖 PATH、绝对/相对/家目录路径、multicall 符号链接与无效可执行文件。该测试已加入 CI。

Ubuntu 24.04 两种架构下以下检查全部退出 0：

- executable-resolution 回归单测（9 项）；
- config_smoke.py；
- smoke.py；
- embedded_smoke.py；
- redis_domains_smoke.py。

验证使用真实 apt Redis 包、匹配架构的现有 Linux musl 二进制、只读仓库挂载和隔离网络，没有连接已有 Redis。原始记录位于本地忽略目录 `.artifacts/ubuntu-ci-amd64.txt` 和 `.artifacts/ubuntu-ci-arm64.txt`。云端 Actions 仍应以实际运行结果为准。
