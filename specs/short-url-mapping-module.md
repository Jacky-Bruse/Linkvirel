# Redis 映射与多实例契约

本项目仅使用 Redis。每实例持有复用连接和有界请求预算，所有实例共享 Redis 地址和 redis_db。逻辑 DB 不是 Cluster hash slot；本版本不实现 Cluster 路由。

- 原始短码 string key 和 URL value 不加前缀，不要求迁移存量 Redis 数据。
- 原子 SET NX（有 TTL 时带 PX）防覆盖，不续期同名有效映射；不得盲目重发结果不明的创建操作。
- 读取保留原 TTL，永久 key 仍可解析；正常 miss 与存储故障需要区分。
- 缓存实例间独立，寿命受剩余 TTL 约束，外部删改可能暂时不可见。
- GET/HEAD 的重定向状态和 Location 一致，HEAD 空 body，不访问目标网站。
- /api/healthz 检查进程存活，/api/readyz 检查 Redis。

验证：cargo test --all-targets --locked，以及 scripts/smoke.py 的真实 Redis 黑盒测试。
