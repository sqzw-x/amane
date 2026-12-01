# 配置预设

> 预设的存储、注册表、展开边界与引用生命周期. 哪些字段纳入预设不在本文, 见 `amane.presets.kinds` 的注册清单.

预设是**可被引用的配置片段库**, 不是生效层: 没有绑定表, 也没有层叠与覆盖优先级. 一类配置需要成套切换时, 先把它收拢为一个结构体字段, 再让该字段取 `T | PresetRef[T]`. 复制实体 (如新建媒体库时套用已有配置) 由前端预填完成, 不产生后端状态.

## 纳入一个字段

两步, 与字段所在位置无关:

1. 字段类型改成 `T | PresetRef[T]`, 值以 `{"kind": ..., "id": ...}` 的形态持久化.
2. 在注册清单追加一项 `PresetKind(key, T)`.

遍历由注解驱动 (见 `amane.presets.tree`), 因此字段可以出现在 section 顶层、子结构体、列表或 dict 值里, 展开逻辑不认字段名也不认深度. 接口层要展示引用本身时读 `ConfigManager.raw`, 展开值在 `ConfigManager.hot`.

## 展开边界

引用只存在于持久化形态. 展开收束在三处, 之后执行层与业务层只拿到结构体:

- **写入校验**: `PATCH /api/config` 与实体增改在写库前展开一次, 引用不存在或内容不可校验即拒绝整次写入.
- **实体加载**: `Repository.get_library` / `list_libraries` 用 `resolve_tree` 展开整份实体. 需要展示引用形态本身时改用 `get_library_stored` / `list_libraries_stored`, 接口层走后者.
- **配置编译**: `ConfigManager` 同时持有写入形态 (`raw`) 与展开值 (`hot`). 展开延迟到首次读取, 因为展开依赖预设内容, 而预设读自数据库 —— 配置先于数据库就绪. 补丁合并到 `raw` 上而不是 `hot` 上: 合并到展开值会把未提及的引用静默变成字面量.

`path_templates` 与 `handlers/file` 经 `require_resolved` 断言拿到的是展开值: 引用泄漏进执行层时直接报出位置, 而不是按错误对象读出属性失败. 引用失效一律报错, 不回退默认值, 也不就地展开成字面量.

预设内容变化与配置变化经同一次 `Runtime.apply_rebuild` 生效: 它先重读预设 (`ConfigManager.set_presets`), 再重建依赖热配置的对象.

## 存储与身份

`presets` 表存 `id` / `kind` / `name` / `content` (JSON). `id` 与 `kind` 创建后不可变, 名称只用于展示. `kind` 对应 `amane/presets/kinds.py` 的注册项, 已发布的值写入用户数据库, 改名等于让历史预设失去身份; 结构体变更须在注册项上配 `upgrade`, 否则旧内容读取时按校验失败报错.

预设不按存放位置分家: 全局配置的预设与实体列的预设同表, 否则两类字段无法互相引用. 预设内容本身可含引用, 保存时做环检测, 展开只在读取时进行一次.

## 接口分工

预设内容与引用关系由不同端点修改: `/api/presets` 只管预设本身, 谁引用哪个预设由持有该字段的配置或实体决定. 修改预设内容后必须重建运行时, 否则引用方继续使用上一次编译结果.

删除前扫描配置与实体列两处引用, 有引用则 409 并给出引用方清单 — 报错策略要求删除在此阻断, 不把失败推给下一次加载. 扫描读 `ConfigManager.raw`: 展开值里已不存在引用.

## 前端

预设页统一管理所有类型; 其它页面只使用 `components/presets/preset-select.tsx` 的候选组件. 读取接口对引用形态只给出 `id` 与展示名, 前端据此把该字段置为只读; 断开引用即提交字面量, 后端视为显式取消引用. 把解析后的值回写会静默断开引用, 这是操作方的责任, 后端不猜测意图.

schema-form 按 schema 上的两个标记渲染: `x-preset-kind` 标出可引用的字段, `x-preset-ref` 标出联合里表示引用的那一支. 标记由 `amane.presets.schema` 按注册表补上, 因此新增可引用字段不需要改前端. 引用期间该字段不渲染可编辑控件, 内容只在预设页修改.

`LibraryResponse.templates` 用 `{preset, templates}` 两个互斥字段表达两种形态; `LibraryCreateRequest.templates` 直接接受 `OutputTemplates | PresetRef`.
