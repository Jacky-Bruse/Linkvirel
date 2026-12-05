# 短链接创建契约

- JSON、URL 编码表单、multipart 表单提交 longUrl 和可选 shortKey、ttlSecs。
- longUrl 支持明文与标准 Base64，仅允许带主机名的 HTTP(S)，解码后最多8192字符。
- 创建拒绝指向本服务的目标，防止重定向循环。
- 短码仅 ASCII 字母、数字、-、_，最长20字符；实际路由和预留短码不能被占用。
- 自动码冲突可有界重试；指定码冲突不覆盖已有映射。
- 可选 ttlSecs 指定有效期；省略用 short_ttl_secs，默认0即永久。非0默认值同时是上限，客户端只能缩短，上限最大100年。
- /short 保留旧 Code=1、ShortUrl 成功格式与业务错误HTTP200；/api/short使用语义状态。
- 可选 API_TOKEN 保护创建接口，解析公开；CORS支持预检和错误响应。

完整配置见README，外部行为用scripts/smoke.py和真实Redis验证。
