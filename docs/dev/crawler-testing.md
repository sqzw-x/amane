# 爬虫测试

> 运行器: `tests/crawlers/test_crawlers.py` (影片) / `test_actor_crawlers.py` (演员). TOML 字段语法以解析器源码为准; 本文只写约定与仍会影响采集的坑.
> 爬虫架构见 [crawlers.md](crawlers.md).

## 数据驱动

新增用例只增加 TOML 与真实响应, 不修改 Python. 真实 HTML / JSON 原样保存 (禁止编造、禁止裁剪); 同一爬虫多场景各自独立 TOML. 失败路径同样数据驱动: `expected_error` 给出 `FailureReason` 取值, 断言该步抛出该 reason 的 `SourceError`; 单个地址的 404 用 `status` 声明. 索引 / 目录这类大正文只留覆盖断言所需的部分并 gzip 保存, 裁剪口径写进 TOML 顶部注释.

## Fixture 仓库

用例在独立仓库 `amane-testdata`; `just fixtures` 按 `tests/.fixtures-rev` 钉住的 sha 检出到 `tests/crawlers/cases/` (gitignored), 由 `just test` / `just test-cov` 作为依赖执行, 因此 `just check` 间接执行、不单独声明; CI 经由 `FIXTURES_DEPLOY_KEY` 使用 SSH. 直接运行 `uv run pytest` 不会同步 fixture, 获取失败时依赖 `cases/` 的用例 skip, **不会失败**. 刷新方式: testdata 仓库重新采集并提交, 再推进指针.

## 采集

**IP 重于工具**: 住宅 IP 下 curl 常能过, 机房 IP 下所有工具都可能被拦.

| 方法 | 适用 |
|------|------|
| curl (`-L` + cookie jar) | API / 低反爬 |
| 项目 `WebClient` (curl_cffi) | curl 过不了的中等反爬 |
| 无头浏览器 (渲染路径 / camoufox 后端) | JS 渲染与 CF managed challenge |
| 真浏览器 DevTools → Copy Response | CF 盾 (往往是唯一可靠途径) |

每个 TOML **顶部注释必须记录**采集命令, 方便刷新; 一个 TOML 一个场景, 不能放入多个 case. 布局 `cases/{site}/`: 纯演员站 TOML 在站点根; 同名也在影片 registry 的站, 影片在根、演员只放 `actor/` (影片 runner 忽略 `actor/` 段; 演员 runner 不回退根目录). 查询键: 影片 `number`, 演员 `name`; 覆盖 `fetch()` 的站只写 `[fetch]`. `*.config` 段注入 `SiteConfig`. 命名: 影片 `{番号小写}_{变体}.toml`, 演员 `{名字或场景}_{变体}.toml`; 响应与 TOML 同目录, `.html` → `get_text`, `.json` → `post_json`. `[fetch]` 段的 `content_type` 给出该类型的路由归属, 与 Handler 填进 `SearchQuery` 的一致; 不写则跑的是无类型的回退分支, 按类型分端点的来源会测错路径. **番号用例的入参用管线产出的写法** (如 FC2 的 `FC2-<id>`), 站内写法与之不同时两种各一份 — 只用站内写法会绕过爬虫的检索形态改写.

## Ground truth

`expected` 段每个字段默认 `==` 全等 (含 list 顺序与完整 URL). `actors` 必须写 `[{ name, gender }]` 表 (性别可为 `unknown`), 与 `FilmActor` 全等. 社区评分随评价人数漂移, 用 `score_between` (闭区间, 填该站原分量表), 不写具体值; 断言的是爬虫产出的原分, 归一发生在聚合. 其它宽松断言 (`field_contains` 等) **仅特殊情况**, 且必须在该键旁注释为何不能全等 (如签名 CDN). `responses[].url_contains` 是 mock 路由键, 不是 ground truth.

每个站点 **必须有空结果用例** (`expected_none = true`; 覆盖 `fetch()` 的站写在 `[fetch]` 段): 对不存在的番号须返回 `None`, 否则筛选 bug 会被首页 / 推广链接掩盖.

## 解析约束

- **`url_contains` 子串匹配**: 多条都命中时**第一条生效**, 更具体的模式放前面; 同一 URL 上不同 GraphQL 操作再用 `body_contains` (匹配 POST JSON 正文).
- **`live` 不能替代 mock**: `@pytest.mark.live` 在 CI 跳过, 回归必须可重复.
- **Wikipedia 演员页**必须 `get_text`, 不能用 `get_html` (引用里的「年齢認証」会误判拦截).

许多站点长期 CF / DNS / 关站, 不能为「测得到」而编造 fixture; 采集失败则 skip, 并在 TOML 注释里记下当时用的方法.

## Python 测试范围

数据驱动只覆盖「输入 → 输出」解析. 下列放 `tests/crawlers/test_<site>.py`: 跨多个详情页的依赖 (如 official 路由转发)、副作用 (读 `partial_result` 路由、缓存与落盘写入)、错误恢复 (5xx 重试、限速).
