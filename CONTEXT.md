# Linkvirel 运行约定

- Rust/Axum 与 Redis-only；二进制名 Linkvirel，crate linkvirel。
- 二进制/PM2唯一业务配置为JSON。默认读取二进制同目录Linkvirel.json，非cwd；缺文件安全生成，不覆盖已有/错误文件。支持--config、--init-config、--check-config。
- Docker镜像为rust:alpine静态musl编译、scratch运行（无glibc，规避Docker<20.10.10的seccomp拒绝clone3，如群晖20.10.3），仅amd64/arm64，关闭provenance以兼容老客户端。
- Docker镜像运行 Linkvirel --env，从容器环境变量读取LINKVIREL_*（Compose/Portainer/NAS界面设置），不读JSON、不挂载文件；仅Redis host必填，其余缺省用默认值；PUBLIC_BASE_URLS可填JSON数组或逗号分隔网址（容忍外层引号/方括号/中文逗号，逐项仍严格校验），未知LINKVIREL_键拒绝启动。--env-file（dotenv文件、核心八键必须存在）保留给需要文件的场景。
- 核心默认：cors_enabled=true、public_base_urls=[]、host=0.0.0.0、port=28765、redis_db=0、api_token空。空public地址按请求Host保留外部IP:端口生成HTTP短链；HTTPS显式配置完整public_base_urls域名列表。
- 多域名按请求Host匹配，未匹配回退首项，[]按访问IP:端口。域名不分割Redis key，同码互通，自指拒绝全部alias。
- Redis连接字段为redis_host=127.0.0.1、redis_port=6379、redis_password空（不AUTH），可选redis_username空/redis_tls=false；旧JSON redis_url兼容但不能混用。
- 运行仅需二进制+JSON，前端资源编译内嵌，不分发public目录，不依赖Node/npm/CDN（PM2为可选守护工具）。
- JSON/环境变量启动时读取，修改后需重启；Docker修改环境变量或端口需重新部署（重建容器）。
- Compose为单文件、仅app+redis两个镜像，容器名固定为linkvirel-app/linkvirel-redis，无Nginx、无.env；app直接发布端口，不支持--scale。
- 日志由log_filter字段控制，默认warn,linkvirel=info，不读取RUST_LOG。Docker高级字段统一LINKVIREL_前缀。
- PM2 interpreter:none + fork单实例，35秒kill_timeout；多实例需要各自JSON和不同端口，经代理共享public地址与Redis DB。
- Redis短码string key和URL值保持无前缀，存量TTL不续期。DB不是Cluster槽位。SET NX（有TTL带PX）防覆盖，缓存实例间独立且可能短暂stale。
- 短链默认永久(short_ttl_secs=0)；ttlSecs按请求指定，非0默认值即上限。启动时Redis未开持久化仅告警。
- /short保留Code/ShortUrl，业务错误HTTP200；/api/short使用语义HTTP状态。
- GET/HEAD状态和Location一致，HEAD空body，不抓取目标，不复制远端Subscription-Userinfo。默认302，可配置301/307/308。
- 健康路径/api/healthz、/api/readyz，不遮蔽旧healthz/readyz短码。Docker健康检查使用同一组环境变量的--env --healthcheck。
- 配置示例、部署、Release固定产物名见README；完整六平台运行结果以GitHub runners为准，不把旧性能报告当本轮实测。
