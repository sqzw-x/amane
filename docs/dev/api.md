# API 层

> 入口: `src/amane/api/routes/`. 契约在 `api/models/` (与 routes 对齐). 端点签名从源码或 `web/openapi.json` 读; 本文只写划分、约定与易回归点.
> 启动见 [architecture.md](architecture.md), 模型见 [data-model.md](data-model.md), 任务提交见 [task-system.md](task-system.md).

## 包布局

HTTP 宿主与 DI 在 `app.py` / `deps.py` / `middleware.py` / `spa.py`; `routes/` 按资源一个模块, `models/` 与 routes 同名, 辅助单元在 `support/` (`path_validation` 的 resolve / exists / is_dir 经由 `@in_thread`).

## 路由划分

全部挂载于 `/api` (`API_PREFIX`); `bootstrap` 自身不设前缀, 路由为 `/agent-guide`, 随全局前缀暴露. 新端点纳入对应资源模块; 全新资源则新建模块并在 `routes/__init__.py` 注册.

| 模块 | 前缀 | 职责 |
|------|------|------|
| `health` | `/` | 就绪探测 |
| `system` | `/system` | 桌面契约 / 重启 (无监督者 403) / 版本检查 |
| `libraries` | `/libraries` | 库 CRUD; create 可携首刷; 路径模板 schema |
| `webhooks` | `/webhooks` | CloudDrive 回调; 见 [watcher.md](watcher.md) |
| `feeds` | `/feeds` | 源 CRUD + 立即拉取 + 条目历史检索 / 批量操作 / 重刮削; 见 [feeds.md](feeds.md) |
| `media` | `/media` | MediaFile + 记录批量删除 |
| `metadata` | `/metadata` | 番号条目 + 字段 merge / 条目 merge / crop / facet 筛选 / user-tag / batch / schema |
| `actors` | `/actors` | 演员浏览 (含用户标签筛选)、人物 PATCH / 锁、批量性别与批量清空、用户标签挂载; 单条刮削与单条清空已弃用; 身份治理经由 facets |
| `facets` | `/facets` | 分类目录与规则 |
| `comments` | `/comments` | 评论修改与删除; 新建经由 metadata |
| `tasks` | `/tasks` | 队列 + `POST /batch`(操作既有) + `POST /batch/submit`(批量入队) + worker 暂停领队 + 终态 `record` + 日志尾部 |
| `schedules` | `/schedules` | cron CRUD + trigger |
| `config` | `/config` | HotSettings + schema |
| `plugins` | `/plugins` | 插件目录、安装 / 卸载 / 热扫描、配置 schema 与启用状态 |
| `network` | `/network` | 刮削来源连通性探测 / 浏览器后端可用性 |
| `playback` | `/playback` | 播放源列表与码流 |
| `files` | `/files` | 目录浏览; 契约见下 |
| `resources` | `/resources` | 本地资源 + `GET /proxy` + `POST /upload` |
| `semantic` | `/semantic` | 语义检索的轻量状态 (`GET /status`)、手册诊断 (`GET /diagnostics`) 与手动释放内存索引; 查询并入 `/metadata` 的 `semantic_query`. 索引走 `SEMANTIC_INDEX` 任务, 性能测试走 `SEMANTIC_BENCHMARK` 任务 |
| `agent` | `/agent` | 会话 CRUD / 标题 / trace / AG-UI; 见 [agent.md](agent.md) |
| `saved-queries` | `/saved-queries` | 查询预设 CRUD / 结果 / 批量; 见 [agent.md](agent.md) |
| `tools` | `/tools` | 外部智能体的工具索引、单工具入参与派发; 见 [agent.md](agent.md)「外部接入」 |
| `bootstrap` | `/agent-guide` | 免鉴权的接入引导, 固定文本; 豁免见 `middleware.py::_TOKEN_EXEMPT` |
| `ws` | `/ws` | EventBus 广播 |

OpenAPI 列出参数, 不表达组合语义:

- 片库的关联分类组默认 AND, 仅指定任一匹配的组改用 OR; 标量分类与媒体库的组内语义固定为 OR. 演员的用户标签组同样默认 AND, 可选 OR. 空组不限制结果, 各组与其它条件始终求交. `saved_query_id` 不支持 `data` 实体 (400). 关联文件布尔条件: True = 至少一份具备, False = 没有任何一份具备. 片库 id 组上限在去重后计算; 关联分类每组只生成一条子查询.
- GET `/media` 的相位 query 作用在单行列上; `uncensored` 与 `content_type` 是例外: 两者都按所属条目判定 (`uncensored` = 条目无码或这一份带无码标记, `content_type` = 条目类型), 未绑定条目的文件只看自身标记、不命中任何类型; 布尔侧按空值安全比较. 未知 `definition` → 422; `SD` / `HD` 是 `480p` / `720p` 的别名 (大小写不敏感, web 侧同名映射在 `web/src/lib/exhaustive-maps.ts`, 改一处须同步另一处), 归一后照常筛选; 相位列不纳入 PATCH.
- 手动裁切基准是源图**当前本地文件**像素 (含就地超分后尺寸): 海报以 `thumb_urls[0]` 为源并替换 `poster_urls`, 演员头像以 `image_urls[0]` 为源并前插保留原图; 库路径海报不受影响. locator 见 [data-model.md](data-model.md).
- `GET /metadata` 的 `sort_by=random` 必须与 `seed` 同时出现 (缺种子 422); `seed` 是 32 位无符号整数, 越界 422. 排序键只依赖行 id 与种子, 同一 URL 翻页稳定, 换种子即换一批. 该排序忽略 `order`, 升序与降序返回相同顺序; 提供 `semantic_query` 时排序被接管, 种子不再必需. 其余排序字段忽略 `seed`. 排序键没有索引, 每页都要算出全表再排序; offset 越大跳过越多, 深页明显变慢, 档位由调用方控制.
- `POST /metadata/batch` 与 `POST /actors/batch` 是只带 `ids` 的动作信封: 请求体为 `{ids, action}`, 响应 `{changed, unchanged, deleted|cleared, missing, skipped}`, 字段按 `action` 解释, 未定义的结果恒为空. 影片的动作是 `favorite` / `unfavorite` / `delete`, 演员是 `favorite` / `unfavorite` / `clear_person`. 收藏由服务端按 `feature_tags.favorite` 现解析标签名并挂载 / 卸载同名用户标签, 调用方不读配置; 配置语义见 [config.md](config.md). 需要额外参数的动作不进这个信封, 仍是独立端点: `/metadata/batch/scrape` (缓存开关与内容类型)、`/metadata/batch/user-tags` 与 `/actors/batch/user-tags` (标签 id)、`/actors/batch/gender` (目标取值).
- `PUT /metadata/{id}/locks` 与 `PUT /actors/{id}/locks` 整体替换锁定字段集合; 锁语义见 [data-model.md](data-model.md)「字段锁定」.
- 影片、演员与分类的收藏是两套机制: 前两者写 `feature_tags.favorite` 名的 `UserTag` 挂载, 分类写实体自身的 `is_favorite` 列. 列表与详情响应都带 `is_favorite`, 由响应组装时按配置名称现查挂载; 因此改名后既有标记不迁移, 也不再计入收藏态. 该字段三态: 单条写接口原样回实体、不查标签, 因此留空 (`null`) 表示本次响应不为收藏态背书; 只有列表与详情会给出 `true` / `false`. 写后前端一律失效并重取列表, 不按响应回填缓存, 因此空值不会污染界面.
- `GET /facets/{kind}` 的 `favorite` 过滤与 `POST /facets/{kind}/batch` 的收藏写入只对可收藏分类成立 (`db/models.py::FAVORITE_FACET_KINDS`, 链接型的 `director` / `tag` 亦然): 传 `favorite` (取值无关) 或写收藏都是 400, 其余恒为 false, `delete` 不受此限; 空 `facet_ids` 与未登记的 `action` 是 422, 不存在的 id 计入 `missing`, 计数之和等于去重数; 规则删除不属于该 kind 的 id 同样计入 `missing`. 见 [data-model.md](data-model.md).
- 注册顺序有约束的五处: `/facets/{kind}/rules` 先于 `/{facet_id}` (否则 `rules` 被当成 facet_id); `/plugins/reload` 先于 `/plugins/{plugin_id}` (否则 `reload` 被当成插件 ID); `/tasks/batch` 与 `/tasks/worker*` 先于 `/{task_id}` (否则被当成非法整数 id); `/feeds/items` 先于 `/{feed_id}`; `/playback/sources` 先于 `/{source_id}`.
- 播放端点的形状 (流的一行、`available` / `key` / `detail` 的三种组合、Range、HLS 分片与字幕路径、404 / 502 语义) 见 [plugins.md](plugins.md)「播放源」.
- `/network/browser` 探测浏览器后端能否用于本实例: 本地引擎查模块是否在分发包内, `bsk` 调 CLI 的 `status` (HTTP 200 恒定, 结论就是响应体), Solver 只做一次 `sessions.list` 协议握手, 不渲染页面 — 真实抓取由 `/network/check` 覆盖.
- `/network/check` 的探测范围 = 当前热配置真正会请求的来源 (各类型路由的并集 + 演员资料来源 / 头像来源), 省略 `source_ids` 即全量. `source_id` 是 `str` 而非 `SiteName` 枚举 (第三方来源是 `namespace.local`, 且来源集合随插件增删变化), 未知值无法用 schema 拒绝, 不存在的 ID 计入条目返回 `SKIPPED`. 逐来源的失败只进条目, 端点始终 200 — 探测结果本身就是响应体; `reason` 只在失败时给出, `skip_reason` 只在未探测时给出, `detail` 是语言中立的补充说明 (界面原样渲染, 不翻译). 探测不进入任务队列, 也不写入站点 outcome (那是刮削任务的记录).
- 评论正文先去除首尾空白再校验长度, 全空白与超过 10000 字符均为 422. `updated_at` 晚于 `created_at` 表示正文被编辑过: PATCH 提交与库中一致的正文不写库, 也不刷新 `updated_at`, 前端据此判定「已编辑」; 排序由前端在详情响应上完成, 端点不提供 order 参数; 正文按 Markdown 存储与返回, 服务端不解析.
- `/metadata` 的语义参数: `semantic_query` 出现时接管排序, 整句只编码一次, 封面与剧照共用一次点积; 候选集来自同一套筛选 (含 `search` 与 `saved_query_id`), 无筛选时扫全索引. `semantic_kind=all|cover|still` 选参与排名的图片来源; `sort_by` / `order` 被忽略, `offset` / `limit` (上限 200) 直接分页, `total` 是候选条目总数 (按条目去重). `items` 用同一列表项模型, 命中图放在并列的 `semantic_hits` (`id` / `kind` / `resource_url` / `similarity`), 同一条目只保留名次最高的那张图; `similarity` 只在同一次查询内可比, 不设阈值; 同分按条目 id 升序, 翻页稳定. 模型未就绪时仅该参数出现时 503; 索引生命周期见 [semantic.md](semantic.md).
- `/files`: 路径解析为非严格 (虚拟 / 网络挂载盘无法规范化查询时按字面兜底), 相对 `path` 经 `base` 参数解析 (缺省 = 首个安全目录). 响应含规范 `path` (resolve 后的绝对路径), 前端文件浏览器以它为面包屑的唯一权威形态, 不做分段拼接.

## 依赖注入

端点经 `Depends` 读取 `app.state.runtime`; `agent_service` 未接入时 `AgentDep` 返回 503. Starlette WS 不支持 `Depends`, `ws.py` 手动读取同一 runtime; 插件路由经 `PluginManagerDep` 读取当前进程内的来源目录. 插件代码不从路由直接暴露 Repository 或 FastAPI 状态.

## 中间件顺序

`create_app` 先 `include_router` 再 `mount_spa` (SPA catch-all 会截获 `/api`), 最后注册 `LoggingMiddleware`. `add_middleware` 后注册者在栈外层 (`insert(0)`), 故 LoggingMiddleware 包住 TokenAuth / CORS / SPA fallback, 401 / 403 直返与内层中间件自身异常也进入请求日志. **新增自定义中间件时 LoggingMiddleware 必须仍为最外层.**

**免鉴权只有两条**, 都在 `middleware.py::_TOKEN_EXEMPT` 里显式登记: `/api/health` 与接入引导 `/api/agent-guide`. 其余 `/api/*` 一律要 token; 非 `/api` 路径 (SPA 静态资源) 不校验. `/api/resources/*` 另接受图片 token (`?token=` 或 Bearer), 该凭证只能读取资源, 见 [config.md](config.md). 接口文档挂在 `/api/docs`, schema 在 `/api/docs/openapi.json`, 同样受校验 —— 它们完整暴露接口结构, 不对匿名开放; 根级 `/docs` / `/redoc` / `/openapi.json` 已不注册. 浏览器无法加 `Authorization`, 只能靠登录下发的 cookie (`path=/api`), 先在 Web 登录再访问; 命令行与智能体用 Bearer.

`TokenAuthMiddleware` 与 `LoggingMiddleware` 都是 `BaseHTTPMiddleware`: 它交给下游的是包装过的 `receive`, 必须真正挂起等待才会收到 `http.disconnect`, 因此 `Request.is_disconnected()` (立刻取消式探测) 在本栈内恒为 `False`; 需要感知客户端离开的长响应改用 `DisconnectSignal` (见 [plugins.md](plugins.md)).

**浏览器来源**: cookie 认证的非安全方法要求 `Sec-Fetch-Site` 为 `same-origin` / `none`, `same-site` / `cross-site` 一律 403; 缺该头时退回 `Origin` — 无 `Origin` (脚本) 放行, 否则须与 `Host` 同 host:port 或命中 `AMANE_TRUSTED_ORIGINS` (未配置时信任开发默认 `http://localhost:5173` / `http://127.0.0.1:5173`, 因为 Vite 代理改写了 `Host`). Bearer 请求与只读方法不检查, `/ws` 握手同规则. CORS 只在 token 开启时全开 (`*`, 无凭据); token 关闭时只允许 `AMANE_CORS_ORIGINS` (默认空 = 同源可用, 预检不通过). 该检查按页面同源判定, 不防 DNS rebinding. 相关实现: `middleware.py::browser_source_allowed` / `::CORSPolicyMiddleware`.

## 约定

**错误**: `HTTPException(detail=中文)`. 路径校验位于 `support/path_validation.py` (存在 / 类型 / `safe_dirs` → 400 / 403 / 404; `ALLOW_ALL` 时跳过边界层). `/files` 的失败映射: 不存在 → 404, 不在 `safe_dirs` → 403, 空名单 → 500, `os.scandir` 的 `OSError` (含网络盘挂载失效) → 500 + strerror detail, `PermissionError` → 403. 错误日志统一由 LoggingMiddleware 打点 (见 [observability.md](observability.md)), handler 内不自行打印.

**列表**: `media` / `metadata` / `tasks` / `facets` / `actors` 同构 `offset` + `limit` + `sort_by` + `order`, 响应 `{items, total}`; `sort_by` 是各资源 `*SortField` 枚举, 显式映射到列或计算表达式 (片库评分按 `scores` 首值, 与响应 `score` 同源), 禁止反射列名. 清理清单的 `cleanup/inventory/nodes` 同样分页, 顺序由树决定, 因此没有排序参数 (见 [task-system.md](task-system.md)). `libraries` / `schedules` / `feeds` 全量无分页. `GET /metadata` 列表项不含 `raw` / `field_sources` (详情才有); `GET /actors` 列表项不填简介 / 别名 / 用户标签 / 源字典 / `raw` (详情仍全量); `GET /tasks` 与其 `/children` 同样不带 `payload` 与 `result`, 展开单个任务时才取详情.

**状态码**: 创建 201、任务入队 202、无返回体 204; 空 PATCH / 非法 cron → 422; 任务状态不允许的 record → 409.

**资源缓存**: `/resources/{hash}` 与 `/proxy` 因就地超分 URL 不变, 不可 immutable — `Cache-Control: public, no-cache` + `content_hash` ETag. proxy 上游失败 502, 进程内负缓存 15 分钟 (不纳入配置), 同 URL singleflight; 刮削下载不经由该缓存. 图片 token 的 proxy 请求只从缓存读取: 未命中返回 404, 不经过负缓存与 singleflight, 也不发起请求.
`POST /upload` 收 multipart `file` (一张图), 只按**内容**判定格式 (文件名与 Content-Type 不作数), 只收 JPEG / PNG / WebP; 响应的 `url` 是内部资源 URL, 可原样写入影片的图片字段, 同一份字节重复上传复用同一条 Resource (locator 见 [data-model.md](data-model.md)). 空内容 / 不是图片 / 其它格式 422, 超过 20 MB 413 (按块读入, 超限即中断). 上传只落 Resource, 不改任何字段: 前端在保存字段前调用, 未被引用的条目由 CLEANUP 回收.

**资源出站**: 第三方 URL 进入下载通道前经过 `net/egress` — 协议白名单对每次请求生效, 地址判定由调用点选择 (`/proxy` 只在缓存未命中时判定; 刮削下载允许内网以支持 LAN 镜像), 重定向逐跳复查. 地址判定只拒绝指向本机与内网的段, fake-IP 与 DNS 封堵应答照常放行, 连接失败按上游失败处理. 判定依据本机解析, 不防御 DNS rebinding, 也无法约束由代理解析目标的路径 (HTTP 代理、`socks5h`、TUN); 因此 `/proxy` 另按内容兜底: 不论是否命中缓存, 只回放按内容判定为图片的文件, 下载到非图片时不写入资源记录. 浏览器渲染通道不经该客户端, 不受这条判定约束.

**资源响应类型**: 按文件头判定, 扩展名白名单兜底, 都不命中时附件下载 + `nosniff`. 记录里的媒体类型不参与该判定.

- **批量**: 命名分两层 — `batch` 后接**主体** (不接即资源本身), 动作进 body 的 `action` 当且仅当同一主体下的动作共享同一份参数 (`/metadata/batch` 的 favorite / unfavorite / delete, `/actors/batch` 的 favorite / unfavorite / clear_person, `/tasks/batch` 的 cancel / delete / retry, `/facets/{kind}/batch` 的收藏与删除, `/feeds/{id}/items/batch`, 两条 `batch/user-tags` 的 attach / detach); 参数形状不同或只有单动作时动作进路径 (`/metadata/batch/scrape`, `/media/batch/delete`, `/actors/batch/gender`, `/facets/{kind}/rules/batch/delete`, `/tasks/batch/submit`). 判据是参数形状而非动作用途: 只共享 `ids` 就足以合并, 需要各自独立参数 (scrape 的 use_cache、gender 的取值) 才拆到路径. 不存在的 id 一律计入 `missing` 而不报 404, 参数级错误 (403 路径越界 / 422 参数互斥) 仍是整请求错误, 其余条目照常处理 (不是 all-or-nothing 事务). `skipped` 的语义与是否存在都按端点自定, 不要跨端点套用, 各以响应模型与对应模块文档为准: 有的数请求内重复条目 (`/metadata/batch`、`/actors/batch`), 有的数无番号条目 (`/feeds/{id}/items/batch`, 见 [feeds.md](feeds.md)), 有的数不可执行的任务 (`/tasks/batch`), 有的根本不回该字段 (`/actors/batch/gender`、`/facets/{kind}/batch`). 只有 `missing` 是可通用的: 不存在的 id 计入它而不报 404. 单条写入复用所属批量端点 (单元素列表).
- **批量落库**: 一个批量请求不在服务端逐条提交 — 实体批量写各自一次事务与一次 `IN` 查询 (演员删除的别名判定逐实体进行); 任务批量入队 (`/tasks/batch/submit`) 逐项与 `POST /tasks` 同形且不设类型白名单, 按 `task_type` 合并为每类一次入队事务, 其 `missing` 只覆盖目标实体不存在的 404, 同番号不同文件各建一条 (逐文件结算不合并). 逐条循环提交不允许, 前端多选一律走批量端点 (见 [frontend.md](frontend.md)). `/tasks/batch` 的选择集是 `task_ids` **或**与列表同形的 `status` / `type` (两者互斥, 未传则不限): `cancel` 把排队 / 运行中标 `failed` 而不删行, `delete` 只动终态并清除磁盘产物, `retry` 只对 `failed` 按原 type / payload / priority 再入队并返回新 `task_ids`, 求交后为空则 `affected=0`. FeedItem 的历史操作是单端点 + 单一 action, 语义见 [feeds.md](feeds.md). 用户标签挂载 (影片 / 演员各一端点) 与标签新建 (`POST /facets/user_tag`: 按名称取回或新建, 响应与入参同序) 都只有批量入口: 未知标签 id 是请求级 404, 不存在的实体计入 `missing`, 已处于目标态计入 `unchanged`.

## WebSocket

`/ws` 只接收不发送, 协议层 PING/PONG. 前端入站处理集中在 `web/src/lib/connection.ts`, 各 store 的消费见 `web/src/stores/`; EventBus 须最先初始化见 [architecture.md](architecture.md).
