# 数据库

> Alembic 标准命令直接查 [官方文档](https://alembic.sqlalchemy.org/). 本文只记 Amane 特有的决策与陷阱.
> 数据模型设计见 [data-model.md](data-model.md).

## 数据库边界

主库不是项目里唯一的数据库:

| 库 | 引擎 | 归属 | 纳入 Alembic |
|----|------|------|------------|
| `amane.db` | SQLite | 主业务库 (metadata / tasks / resources ...) | ✅ 启动期 `upgrade head` |
| `translations.db` | SQLite | LLM 译文缓存 (会话级, 删文件即清空) | ❌ 自建表, 见 [llm.md](llm.md) |
| `embeddings.db` | SQLite | 语义向量 sidecar (删文件即清空) | ❌ 自建表, 见 [data-model.md](data-model.md) |
| r18.dev 镜像 | **PostgreSQL** | 外部只读数据源 (用户自备实例) | ❌ schema 由 r18 dump 决定, 项目不拥有 |

r18 库由项目导入 / 管理但 schema 不受我们控制, **不能纳入 Alembic** — 项目对其只读; 兼容性靠导入期探针校验, 不靠迁移, 见 [crawlers.md](crawlers.md).

## SQLite 选型

个人媒体库单机部署: 无需多进程并发写入, 零运维 (Docker 用户不必额外起数据库容器), 文件级备份方便. 已知约束是不支持部分 ALTER TABLE、写入排他锁、JSON 字段无法高效查询 — 个人规模可接受, 超过百万行需评估迁移到 PostgreSQL. 手工备份必须用 online backup, WAL 模式下不能只 `cp amane.db`. 单条语句的绑定变量数有上限 (SQLite 3.32 起为 32766), 数量随数据增长的 id 列表必须经 `src/amane/db/repos/base.py::chunks` 分批绑定, 不得整批放进一个 `IN`.

## 索引

列表排序键采用单列方向索引 (`(x DESC)`): SQLite 索引条目尾部自带 rowid 升序, 故 `ORDER BY x DESC, id ASC` 正反两个方向都能命中, 反向由 `TEMP B-TREE FOR LAST TERM` 兜底末列; 不创建双列索引, 也不保存正反两份.

## 写入事务边界

这类写入读取前统一经 `src/amane/db/repos/base.py::acquire_write_lock` 取得写锁 (条目的 upsert / update / merge、分类治理、用户标签挂载、整理侧 `MediaFile.path` 的改路径); 事务由 Repo 公开方法提交, `src/amane/db/repos/facet_helpers.py` 内的 helper 不提交. 也可写成带源状态谓词的单条 UPDATE 并检查命中行数 (任务状态迁移, 见 `src/amane/db/repos/tasks.py`).

- Repository 与 ResourceStore 共用主库写入锁. 纯读使用 `_session()`, 写入及同一事务内的读取使用 `_write_session()`. 写会话先排队再借连接, 关闭后释放锁. 联网、资源生成和内容校验在锁外, 正式路径只在取得 SQLite 写锁后变更.
- 临界区内的查询也须收敛: 条目写入所需的分类规则按本行候选名一次读出 (候选名含别名表解析出的展示名, 见 [data-model.md](data-model.md)「分类索引」), 不读整张规则表 — 规则表规模由用户决定, 全表读会线性拉长千次写入的持锁时间.
- 写事务内不得再借连接或嵌套写会话. 需要查询或写入的通知须在会话退出后调用.
- 会话在进入该调用之前不得已有未结束的数据库事务, 否则 `BEGIN IMMEDIATE` 失败.
- 该写法依赖驱动不自行发出 `BEGIN`; 驱动或方言改为显式发出时失效.
- 番号比较一律经 `src/amane/db/models.py::metadata_number_predicate`, 才能命中 `ix_metadata_number`.
- 同类窗口的另一处: `src/amane/db/repos/media.py::MediaRepoMixin.create_media_file` 直接提交, 两条并行 `REFRESH` 都会判定路径未见, 后提交者违反 `media_files.path` 的 UNIQUE 约束, 整个 `REFRESH` 失败且文件不入库. 整理改 `MediaFile.path` 时占用判定与写入须同处一个事务 (`update_media_file_path`), 先查后写会让整理整体失败; 监听侧另走 `update_media_file` 的裸 UPDATE.

连接级 PRAGMA (WAL / `synchronous=NORMAL` / `busy_timeout` / 外键) 只能在 `db/engine.py` 的连接钩子里逐连接下发, 别处另开业务引擎会退回驱动默认. 写锁被占用时连接等待至多 `busy_timeout` 才报 `database is locked`, 临界区短于该值即不失败. `synchronous=NORMAL` 的取舍限于 WAL 已开启: 掉电丢最近若干已提交事务而不损坏库, 换掉逐笔 fsync 拉长的持锁时间.

任务入队在 SQLite 写锁内判定互斥并分配 id. 创建与重试先执行 `BEGIN IMMEDIATE`, 后继复用父完成 UPDATE 的事务.

## 启动期自动迁移与安全网

`create_async_engine_from_path` (`db/engine.py`) 在创建业务引擎**之前**调用 `upgrade_sqlite_database` (`db/sqlite_migrate.py`):

1. **当前 revision 已是 head**: 什么都不做 (不备份、不升级).
2. **库中 revision 不在脚本树内** (程序被回退): 不备份、不升级, 直接报错, 保留现有备份待手工恢复.
3. **落后 head**: 先用 sqlite3 **online backup API** 写 `{db}.pre-migrate-{oldrev}-{utc}.bak` (含 WAL 一致快照; 同目录保留最近 5 份), 再升级.
4. **迁移连接**单独 `autocommit=False` + Alembic `transactional_ddl=True`: 单次 revision 内 DDL 与 `alembic_version` 同事务, 失败则回滚, 避免「表已创建但版本未升」的半成品. 业务连接不修改事务模式, 仍只开 WAL + FK.
5. **统计刷新**: 迁移完成后在业务引擎的短连接上执行一次 `PRAGMA optimize=0x10012`, 补齐 `sqlite_stat1`; 无参形式在启动期不检查已建统计的表, 显式掩码才会检查增长; 3.46 以前没有掩码语义, 回退到 `analysis_limit` + `ANALYZE`. 否则规划器对等值谓词一律估 10 行, 多个谓词并存的查询会选错索引. 该连接把 `busy_timeout` 降到 1s, 写锁被占用时放弃刷新并记 warning, 不阻断启动.

迁移内不允许文件系统 I/O 与其它无界等待: 整条链共用一个事务, 中止即整体回滚、重试仍从零开始, 而网盘挂载点上逐目录列举会把启动阻塞数分钟以上且没有可见进度. 需要遍历磁盘的回填由运行期承担 (如 `REFRESH` 库扫描). 迁移内也不允许中途 `commit()`: DDL 会随之提前落盘, 而 `alembic_version` 在 revision 返回后才推进, 失败后重跑报 `duplicate column name`.

CLI (`uv run alembic …`) 使用同一套 `env.py` 事务性 DDL, 但**不会**自动备份 — 依赖启动路径或手工 backup. `env.py` 自行创建的引擎在 upgrade 结束后必须 `dispose()`, 否则同一进程内多次升级 (测试) 会留下未关闭的连接.

SQLite 不能直接存储 Python `datetime`, 迁移回填中的裸 `INSERT` 须依赖 `sqlite_migrate` 在导入时注册的字符串转换, 否则会触发 Python 3.12 已弃用的默认转换.

用户更新版本后**不需要手动迁移**; 启动失败时可用 `AMANE_DATA_DIR` 指向独立目录隔离, 或用最近的 `*.pre-migrate-*.bak` 恢复 (先停服务, 换回主库文件并删除 `-wal` / `-shm`).

## Batch Mode

SQLite 不支持删列、改类型等 ALTER TABLE 操作, Alembic 通过 batch mode 重建整表绕过 (创建临时表 → 拷贝数据 → 删旧表 → 重命名). 代价是大表改动会卡 (全量拷贝), 当前规模可接受; 整次 revision 仍包在事务性 DDL 事务里, 失败应整体回滚.

## StrEnum 列

枚举型表列用 `Field(Enum)`: SQLAlchemy 按成员名落库, ORM `select` 得到真正的枚举, FastAPI / Pydantic 对外仍是 value. Python 里成员本身就是字符串, 不能写多余的 `.value`; 注解要 `str` 时用 `str(e)`.

| 层 | 形态 |
|----|------|
| Python / API / OpenAPI / 配置 TOML | value |
| JSON 列、`Task.payload`、`translations.db` | value |
| 枚举型表列 (`Field(Enum)`) | **成员名** |

SQLite 没有原生 enum, 列仍是 VARCHAR. 不能使用 `Column(String)` 或 `values_callable` 按 value 落库 — ORM 会读出 `str`. 落库的是大写成员名 (如 `TRASH`), 不是小写值 (`trash`); 裸 SQL 的条件与写入也按成员名, ORM 比较用 `is`.

## Autogenerate 盲区

`alembic revision --autogenerate` 不能检测:

- **列重命名** — 看作「删旧列 + 加新列」而丢数据, 必须手写 batch op.
- **索引 / 约束改动** — 部分漏检, 生成完一律审一遍. SQLite 在 SQLAlchemy 2 下无法反射表达式索引, autogenerate 会 skip, 须手补 `CREATE INDEX`.
- **已知噪声**: SQLite 无原生 enum, 反射把 SA Enum 列看成 VARCHAR, autogenerate 会报 `modify_type`; 与实际 schema 无关, 忽略.
- **JSON 列内部结构** — `Metadata.raw` 等 blob 不在 autogenerate 视野里. 爬虫 / 聚合模型修改字段名或类型时**结果列与 raw 快照是两份数据**, 只修改列定义不够, 必须另写 data revision 遍历 JSON; 站点级复用会把 raw 直接交给 `MediaMetadata`, 旧 key 会被 Pydantic 静默丢弃.
- **JSON 列表列** — 非空列的空集合存 `[]` 不是 JSON `null`, 改为 NOT NULL 须先 `UPDATE … '[]'` 回填 (含字面量 `'null'`), 再 `batch_alter_table` `nullable=False`.
- **枚举列** — `Metadata.content_type` / `MediaFile.mosaic` 与 `status` 同为枚举列: 迁移里重新声明时须列全当前成员 (`sa.Enum(*Enum.__members__, name=...)`); 加成员不产生 DDL, 值口径变化才需 data revision 回填存量行. `definition` 不是枚举.

## 非空 FK 与数据回填

给**已有数据**的表加**非空** FK 列不能一步到位, 且因启动期自动 `upgrade head`, 全部步骤必须在一个 `upgrade()` 内原子完成:

1. `batch_alter_table` 加**可空**新列 (SQLite 重建表).
2. 用 `op.get_bind()` 执行裸 SQL **回填**.
3. 匹配不到的行落入一个**兜底行** (如不可删的 `Unmanaged` library), 保证迁移不中止.
4. 再 `batch_alter_table` 把回填好的列 `alter_column(nullable=False)` + `create_foreign_key` + `create_index`.

迁移测试用临时文件 DB: `command.upgrade(cfg, "<prev>")` → 插旧 schema 数据 → `upgrade("<被测 revision>")` → 断言回填结果. 升到 head 会把后续无关迁移牵进断言. ORM 模型与枚举对应 head schema, 后续迁移改列或改成员会让旧用例失效: 建行与断言都用裸 SQL 与字面量, 不得经 ORM 或引用当前枚举. 只有测启动期升级路径 (`sqlite_migrate`) 的用例才升到 head.

## 测试策略

| 场景 | 方式 | 原因 |
|------|------|------|
| 迁移逻辑测试 | 临时文件 DB + `command.upgrade` | 测试「旧→新」路径 |
| 备份 / 事务性 DDL | `tests/db/test_sqlite_migrate_safety.py` | WAL 一致备份、失败 revision 回滚、启动路径冒烟 |

业务逻辑测试与 `copy_schema` 的用法见 [testing.md](testing.md).

## 路径与配置

`alembic.ini` 只提供 `script_location`; CLI 迁移所需的库路径由 `env.py` 按 `AMANE_DATA_DIR` (默认 `./data`) 计算, 该目录不存在时先创建. 应用启动不读 ini, 脚本目录与 URL 由 `sqlite_migrate.upgrade_sqlite_database` 直接给出.

## 迁移工作流

修改 `src/amane/db/models.py` 后, 用 `uv run alembic revision --autogenerate -m "描述"` 生成 (数据迁移用 `revision` 不加 `--autogenerate`), **绝对禁止手写 revision ID**. 生成后审脚本 — 重命名 / 特殊改动手补, 并补翻译之外的 data revision. 最后 `uv run alembic upgrade head` 本地验证 (或重启服务自动跑), 运行测试并提交迁移文件.
