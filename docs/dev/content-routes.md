# 类型路由与站点特性

> 默认 `content_routes` 的取舍、各源覆盖与站点特例. 资格真值 / `field_priority` / `field_blacklist` 编译见 [config.md](config.md), 建图见 [task-system.md](task-system.md). 成员与顺序以 `config/manager.py` 的默认表为准, 本文不列出.

站点可被搜索命中, 不构成纳入默认路由的条件.

## 原则

- 类型专属源靠前, 综合索引排在链尾.
- 厂牌站若对不匹配的番号仍发 HTTP, 不纳入默认表 (用户可按前缀自行加).
- 未配置即立即返回 `None` 的源 (theporndb 无 token、r18dev 无 PG、official 前缀未命中) 可以排在链尾.
- 会把无关番号拼成「看起来像详情页」的站不纳入默认表.

## 类型取舍

类型表示路由归属; 無修正由类型或文件的无码标记判定.

| 类型 | 意图 | 不纳入默认表 |
|------|------|----------|
| censored | 中文索引 → FANZA 权威图文 → 稳定镜像 → 可空返回的官网 / r18 | 单厂牌 API (Prestige 等对每个候选 SKU 都请求); iqqtv (每部有碼片都会请求中文站; 需要时加入本路由再把 `field_priority.title` 提前) |
| uncensored | 有独立无碼区的索引 + 无碼专站 | — |
| fc2 | javdb 分类 + 专用索引 + 官方电子市场 + BT 与在线看索引排在链尾 | fc2club (跳转镜像不稳定) |
| chinese | 有國產区的中文站第一, 综合 / BT 兜底 | javdb 当第一源 |
| amateur | MGS 第一; FANZA 有素人频道; javbus 首页能见到 `300MIUM-*` | MGS 不纳入有碼默认, 否则 MIDV 会请求 MGS |
| western | TPDB 第一 (需 token 才真正请求); 有歐美分类的索引排在链尾 | javbus 欧美域 (目录空); 不实现该域爬虫 |
| hentai | getchu 对路径关键词分类的里番第一; DMM 动画 / 同人; javdb 兜底 | getchu 商品是数字 id 不是 JAV 番号, 仅因路径分类而纳入此链 |

## 综合索引

**javdb.com** — 导航分有碼 / 無碼 / 歐美 / FC2 / 動漫, **没有国产分区** (个别国产厂当日本片商收录, 热搜有「麻豆」, 不是独立目录). 搜索带 `locale=zh`; **无码条目与其演员档案要求登录**, 搜索另按 IP 限次, 两种情况都整页渲染登录页并按 `login_required` 上报; 有码详情页公开, 不受限次影响; 几乎所有类型的默认成员; 默认 `use_proxy=True`, 部分网络会命中版权地域拦截页. 它是独立层而非 FANZA 的镜像: 中文 `current-title`, 隐藏 `origin-title` 来自零售目录 (爬虫不取); 社区评分非 FANZA 店评; 封面在 `jdbstatic.com` (通常重编码); 片商名跟官网英文商标. **不解析 plot.** 欧美条目年份有 2 位与 4 位两套写法, 同一检索词只命中其中一套.

**javbus.com** — 有碼首页、無碼 `/uncensored` (日期番号风格); 有碼首页会混素人号. 搜索回退带 `parent=ce`, 无碼主要靠 `/{number}` 直达. 有碼详情 `extrafanart` 热链 `pics.dmm.co.jp`, 发行日与 DMM 配信日相同, 片商用 DMM 日文名. 封面与海报按根一一对应: 有码 `/pics/cover/` → `/pics/thumb/`, 无码 `/imgs/cover/` → `/imgs/thumbs/` (目录是复数); 跨根拼出的地址是另一部作品的海报且照样 200, 不能回退; 图片校验同源 Referer (见 [crawlers.md](crawlers.md)). **不解析 plot**; 无碼是另一套目录. 欧美入口指向 `javbus.org`: 正文可以是字面 `404`, 关公告后没有影片网格, `javbus.hair` 证书无效 — **欧美目录不可用**, 不允许放入欧美默认路由.

**freejavbt.com** — 显式分有碼 / 無碼 / 歐美 / FC2, 首页还有「國產」「成人動畫」. 覆盖最宽的 BT 向索引, 元数据质量一般, 适合排在链尾; 详情页按语言前缀 (`/zh` / `/en` / `/ru`) 给同一份内容, 栏位没有片商与发行商. 站内把素人日期号的 `_` 写法重定向到 `-` 写法的另一部 (一本道 → 加勒比), 检索页两种写法各列一张卡片.

**avsox.shop** — 日本无码情报站. 同源 AVMOO = 有碼, AVHEAT = 欧美 (`avheat.shop`), 项目只接入 AVSOX. 搜索对有无短横线都能命中, `_` 与 `-` 是两部; 对不上不取首条. **同一 `MMDDYY_NNN` 号在该站并存多个厂牌的作品** (一本道 / カリビアンコムプレミアム 等, 应答的 `from` 字段给出出处), 而检索应答不区分厂牌, 爬虫取第一条精确命中, 因此写进的可能是别的厂牌的同号作品 — 即 #773 的错配来源. 该站对这些厂的 `sampleLarge` 恒空, 预告片只能由官网补.

**d2pass 家族 (1pondo.tv / caribbeancom.com / 10musume.com / pacopacomama.com / muramura.tv)** — 同一运营方的五个无码厂牌官网, 内容自产, 不是 FANZA 或索引站的镜像. 番号都是日期号, 各厂牌写法不同: カリビアンコム 用 `MMDDYY-NNN`, 一本道 / パコパコママ 用 `MMDDYY_NNN`, 天然むすめ 用 `MMDDYY_NN`, ムラムラ 用 `MMDDYY_NNN(N)`. **同集团的日期号会跨厂牌撞号** (实测 一本道 ∩ パコパコママ = 11 条同号不同作品, カリビアンコムプレミアム 命中 一本道 编号 28%), 因此爬虫按形态分流, 形态不符时不发 HTTP — 单厂牌站「对不匹配番号仍发 HTTP」的顾虑在这里不成立. 形态相同的几站 (一本道 / パコパコママ / カリビアンコムプレミアム) 无法靠番号区分, 归属即由路由顺序决定; カリビアンコムプレミアム 因此不纳入默认表. 同号多条目本身由 #556 跟踪, 接官网不解此根因. 字段与索引站重复, 增量是**预告片** (全部五站都提供 240p–1080p 档) 与更完整的剧情; カリビアンコム 取页面声明的完整样品, 早年条目没有样品, 不按命名规则构造地址. 竖版海报只有 一本道 / 天然むすめ / カリビアンコム 有, 按命名推导, 取不到时回退详情缩略; パコパコママ / ムラムラ 是正方形缩略, 由刮削流程裁切. 剧照取公开样本: 会员样本不取, 站点未声明的张数不推测; 早年条目与现行条目分属两代接口, 由详情声明的标志择一. カリビアンコム 页面是 euc-jp, 爬虫按该编码取值; 其余四站的详情都是同构的 `dyn/phpauto` JSON, 共用 `sites/d2pass.py`.

**jav321.com** — DMM 目录镜像; 有碼与素人排链尾, 无无碼 / FC2 / 欧美入口. 检索是 POST `sn` 表单, 详情地址为站内 content id; 相近番号也会被重定向, 必须按详情页的 品番 确认. 信息面板首图是竖版缩略 (`ps.jpg` 或 Prestige 系的 `pf_o1`), 横版封面与剧照在快照序列: 首张是封面, 其余 `jp-N` / `cap_e_N` 是剧照.

**javlibrary.com** — 常命中 Cloudflare 等待页, 不纳入默认表.

**avbase.net** — 名单来自用户投稿而非官方; 受 Cloudflare managed challenge 保护, 指纹不过关即拦截. 不纳入默认表: 进入 `censored` 会让每次刮削多一次可能退化为浏览器 / solver 的请求.

**airav.io** — 中文标题补强, 不是国产分区; 国产路由里置于 iqqtv 之后, fc2 路由里链尾 (官方电子市场下架的作品只剩这类索引站收录); FC2 番号站内恒写 `FC2-PPV-<id>`, 检索词用该写法; caribbeancom / 1pondo / 10musume / pacopacomama 会在番号前加来源名 (可带前导 `_`, 其后可接 `_` / `-` / 数字), 检索词先按原样、未命中再按剥除后的番号尝试, 比对与取值都按来源名 + 番号处理, 入参带来源名时要求同一来源名; 裸入参不限定来源名, 同号多厂牌按检索顺序取首个 (#556).

**iqqtv** (`iqqbl.com`, 站方轮换域名) — 导航有國產区 (爱豆傳媒、杏吧傳媒等, 不是 MD 号为主), 国产路由第一源; 爬虫带 `/cn|/jp|/en` 语言前缀; 检索标题末段的番号也带来源名前缀, 按与 airav 相同的规则比对, 详情番号同样剥除.

## 类型专属 / 官方

**mgstage.com** (`adc=1` 通过年龄墙) — Prestige 集团素人站; 首页同时有 `ABF-*` (有碼号, 番号分类会判成 censored) 与 `300MIUM-*`. 素人路由第一源; 竖版海报由封面地址推导 (`pb_e_` → `pf_e_`), 页面不引用. 剧照在 `sample-photo`; 预告片要拿详情页的 pid 换 `sampleRespons.php`, 站点返回的 `.ism/request?...` 须按播放器脚本改写成 `.mp4`. 出演栏是站点代名 (名字后跟年龄与职业), 不写出演者 — 留给 javdb. 站内检索只做 token 前缀匹配, 多写的一段数字无法推导, 因此先查站点商品目录, 未收录才退到直连与尾号检索, 见 [crawlers.md](crawlers.md).

**dmm.co.jp / FANZA** — 有碼权威源, 高清图, 字段齐全 (含 plot), 覆盖几乎全部有碼厂; 也是素人第二源, 动漫可排在链尾. 不是 FC2 / 欧美 / 国产站.

**adult.contents.fc2.com** — 官方 FC2 电子市场, 商品 ID 纯数字; 元数据偏卖家自填, 但属第一方, 置于 javdb / fc2ppvdb 之后.

**fc2ppvdb.com** — FC2 专用索引, 可能被 Cloudflare Access denied; 拦截后回退后续源.

**fc2club.top** — 打开后跳转镜像, 不稳定, 不纳入默认表.

**getchu.com** — 美少女游戏 / 同人 / 动画周边, 商品是数字 id; 里番靠路径关键词分类, 所以是里番第一源.

**h4610.com / c0930.com / h0930.com** — 同模板三站 (エッチな4610 / エッチな0930 人妻 / エッチな0930 熟女), 无码路由成员。番号须带 `H4610-` / `C0930-` / `H0930-` 前缀, 裸站内 id 不发 HTTP; **同一个 id 在三站是三部不同作品**, 归属只由前缀与路由决定, 不允许跨站重试。不存在的 id 回 302 到首页 (200) 而非 404, 命中由页面自报的 `movie_id` 确认。页是 euc-jp 静态 HTML + schema.org `Movie` JSON-LD (与同集团 d2pass 站群的 `/dyn/phpauto/` JSON 接口不同, 该接口在这三站 404); 站点无系列字段, 简介是站点截断的摘要。

**heyzo.com** — 单厂牌无码自营, 无码路由成员。番号 `HEYZO-NNNN`, 站内 id 严格 4 位补零, 少位或多位都不拼地址; 旧路径 `/moviepages/<id>/index.html` 一律 301 到 `/movie/<id>`。站点在 Cloudflare 后但**不做挑战**: 缺 `Accept` 头时 Apache 直接回 404, 补上即 200, 判定浏览器与否只看这一个头。页无 JSON-LD, 标题 / 简介 / 封面 / 预告片取 `og:`, 出演与日期 / 标签按「标签文字 + 相邻兄弟」定位, **不锚定带构建哈希的 CSS-module 类名**; 新条目把「配信日」换成「配信期間」(区间)。未知 id 的 404 页也带 `og:title` / `og:description`, 因此以只有条目页才有的 `og:image` 判定命中。预告片是 HLS 单档; 页内无时长字段, `runtime` 恒为空。

**kin8tengoku.com** — 单厂牌, 不纳入默认表. 番号 `KIN8-####` 的类型归欧美链 (第一源 theporndb, 按 4 位 `movie_id` 对齐其 `external_id`), `release` 恒为空; 番号须带 `kin8` / `kin8tengoku` 前缀, 数字段 1–9999 补零为 4 位拼详情页, 越界或无前缀不发 HTTP. 页是 Next.js 应用, 可解析的只剩 `og:` 元标签与 CSS-module 类名.

**theporndb.net** — 欧美路由第一, 与演员爬虫共用 `site_config.api_token`, 无则两者直接 `None`. 影片走 REST (`api.theporndb.net`), 演员仍走 GraphQL; 该面是自研的 stash-box 兼容层, 可空标注与上游不一致, 请求按最严、应答按最宽松形态解析. 一条目只在一个池, 按 `content_type` 只发判定得了的那个端点; `parse` 未命中时按 `external_id` 对同一批端点重查 (纯数字番号即场景的 `external_id`). 只有 censored / uncensored 有样本. 欧美日期号同查 movie 与 scene 两池: 同厂同日两边各有一条, 只查一池会命中错的那条; 同厂同日多条与 `external_id` 多条命中都用文件名做标题包含性校验, 不唯一即未命中.

**official** — Will / Outvision 官网集群; 前缀对不上不发 HTTP.

**r18dev** — 未配 PG 直接 skip; dump 图片补全后是 DMM CDN, 见 [crawlers.md](crawlers.md).

**prestige / faleno / dahlia / giga** — 单厂牌, 对每个候选 SKU 都发 API 请求, 不纳入默认表; prestige 的商品常只有同捆特典版 SKU (番号前带 `TKT` / `GOOE` 等前缀), 裸番号直连会落空, 因此先用站点全量 SKU 索引查同番号再挑裸番号版, 索引不可用时退回直连与站点检索, 见 [crawlers.md](crawlers.md) 的「来源自建索引」; faleno / dahlia 同属一个 WordPress `works` 主题 (共用 `sites/wp_works.py`), faleno.jp 兼发 maryGOLD 与 JimmyScandal, 发行商按番号前缀判定. **giga** 的检索与商品页要求年龄确认会话 (经 `/cookie_set.php` 领取) 与站内 Referer, 缺任一项都只回年龄确认页; 确认态是出站通道 cookie 罐里的一份会话, 未确认的请求会覆盖它, 因此该来源同一时刻只允许一个请求在途 (领取与取页都在内). **xcity.jp** 与 DMM 重叠且年龄墙严格, 同样不纳入; 检索与详情要求站内 Referer, 检索结果行没有品番, 只能按详情页确认.

## 官网与 FANZA

制作委员会把包装文案 (日文标题、女优、类型、时长) 同时送到厂牌官网与 FANZA, 两套都不是从对方爬来的, 也不是超集:

- **厂牌官网** 只挂横版封面, 竖版按封面命名推导 (`-pl` → `-ps`, `_2` → `_1`), 哈希文件名无规律; slider 首张是封面, 其余是该厂牌自己的一套剧照, 只有一张图的总集编不走懒加载且没有剧照. 剧情与监督都有, 监督为空时部分厂牌写占位 `---`; 缺的是配信開始日、メーカー与评分.
- **FANZA (DMM)** 是最大数字分发柜台, 另叠零售层: 配信開始日、用户评分、独占 / 4K 柜台标签、竖版封面、样品图、预告、plot、导演.

同一番号的日期是 SKU 分层 (DMM / javbus 用配信開始日, official 用発売日, javdb 自选一个零售日), 三者不必相等. **权威图文采用 DMM; 官网在需要厂牌摄影或発売日时具有独立价值.**

## 索引站来源关系

**javbus** 是 FANZA 目录映射 + 磁力; **jav321 / r18dev / 多数 javlibrary 类站** 是同一 FANZA 目录的镜像或离线快照; **javdb** 见上文独立层. 中文站 (iqqtv / airav) 有自己的剧情翻译, 底本仍是日文柜台文案. 综合索引 javdb / javbus **不解析 plot**, 长简介来自柜台、中文站与专用源.

## 覆盖缺口

**javdb 国产**: 国产路由以 iqqtv 为第一源, javdb 只当搜得到就用的兜底. **javdb 欧美**: 欧美不是主库存, 编号形态与 JAV 番号不同, 地域拦截时无法核列表; 欧美默认第一源为 theporndb, 未接入的 AVHEAT 优先级仍低于它.
