/**
 * 集中定义所有 `exhaustiveTuple` 映射 - - 将 OpenAPI 联合类型转换为可在运行时
 * 迭代的只读元组. 当后端新增枚举成员时, 此处编译报错, 迫使前端同步.
 *
 * 此文件仅依赖 `@/client/types.gen` (生成的) 与 `./exhaustive` (工具函数),
 * 不依赖任何组件或路由模块, 保持 `lib/` 层的无环依赖.
 */

import type {
  ActorSortField,
  CacheKind,
  ContentType,
  DownloadableResource,
  EmbeddingKind,
  FacetKind,
  FacetSortField,
  FeedItemReadState,
  FeedItemState,
  LibraryAutomation,
  LibraryIngest,
  LinkMode,
  LoggingConfig,
  MediaFileStatus,
  MediaSortField,
  MetadataField,
  MetadataMatchGroup,
  MetadataSortField,
  Mosaic,
  RescrapeTarget,
  RoutineType,
  SavedQueryEntity,
  ScanMode,
  SiteOutcomeKind,
  SortOrder,
  SubmitTaskData,
  TaskStatus,
  TaskType,
} from "@/client/types.gen";
import { exhaustiveTuple } from "./exhaustive";

export type TaskPayload = SubmitTaskData["body"];

export type SubmittableTaskType = TaskPayload["type"];

/** 面板专用类型: 由页内面板发起, 不出现在手动提交入口. */
export type PanelOnlyTaskType = "delete" | "semantic_benchmark";

export type ManualTaskType = Exclude<SubmittableTaskType, PanelOnlyTaskType>;

export type PayloadFor<K extends SubmittableTaskType> = Extract<TaskPayload, { type: K }>;

/** 与 `LoggingConfig.level` / WS 日志事件同源. */
export type LogLevel = NonNullable<LoggingConfig["level"]>;

export const SCAN_MODES = exhaustiveTuple<ScanMode>()("add", "remove");

export const CACHE_KINDS = exhaustiveTuple<CacheKind>()("metadata", "trans");

export const RESCRAPE_TARGETS = exhaustiveTuple<RescrapeTarget>()("metadata", "actor");

/** 查询预设的交付类型; 顺序即创建表单与筛选的选项顺序. */
export const SAVED_QUERY_ENTITIES = exhaustiveTuple<SavedQueryEntity>()(
  "metadata",
  "actor",
  "data",
);

export const CONTENT_TYPES = exhaustiveTuple<ContentType>()(
  "censored",
  "uncensored",
  "chinese",
  "western",
  "fc2",
  "amateur",
  "hentai",
);

export const MOSAICS = exhaustiveTuple<Mosaic>()("uncensored", "cracked", "leaked");

/** 顺序即优先级 (高→低). 与后端 DEFINITION_VALUES 对齐. */
export const FILE_DEFINITIONS = exhaustiveTuple<
  "8K" | "4K" | "1440p" | "1080p" | "720p" | "480p"
>()("8K", "4K", "1440p", "1080p", "720p", "480p");

/** 合并前的档位名 → 现档位; 与后端筛选别名一致, 大小写不敏感. */
export const LEGACY_FILE_DEFINITIONS: Record<string, (typeof FILE_DEFINITIONS)[number]> = {
  sd: "480p",
  hd: "720p",
};

export const TASK_STATUSES = exhaustiveTuple<TaskStatus>()("queued", "running", "done", "failed");

export const TASK_TYPES = exhaustiveTuple<TaskType>()(
  "refresh",
  "organize",
  "cleanup",
  "scrape",
  "upscale",
  "r18_import",
  "actor_scrape",
  "rescrape",
  "scan_invalid",
  "delete",
  "semantic_index",
  "semantic_benchmark",
  "actor_push",
);

export const DOWNLOADABLE_RESOURCES = exhaustiveTuple<DownloadableResource>()(
  "thumb",
  "poster",
  "extrafanart",
  "trailer",
);

export const LIBRARY_AUTOMATIONS = exhaustiveTuple<LibraryAutomation>()("none", "watch", "scrape");

export const LIBRARY_INGESTS = exhaustiveTuple<LibraryIngest>()("native", "clouddrive");

export const LINK_MODES = exhaustiveTuple<LinkMode>()("strm", "symlink");

export const MEDIA_FILE_STATUSES = exhaustiveTuple<MediaFileStatus>()(
  "pending",
  "scraped",
  "failed",
  "skip",
);

export const MEDIA_SORT_FIELDS = exhaustiveTuple<MediaSortField>()(
  "number",
  "path",
  "status",
  "size",
  "created_at",
  "updated_at",
);

export const ROUTINE_TYPES = exhaustiveTuple<RoutineType>()(
  "cleanup",
  "upscale",
  "r18_import",
  "rescrape",
  "semantic_index",
);

export const FACET_KINDS = exhaustiveTuple<FacetKind>()(
  "actor",
  "director",
  "tag",
  "studio",
  "publisher",
  "series",
  "user_tag",
);

export const METADATA_MATCH_KINDS = exhaustiveTuple<MetadataMatchGroup>()(
  "actor",
  "director",
  "tag",
  "user_tag",
);

export const FEED_ITEM_STATES = exhaustiveTuple<FeedItemState>()("active", "ignored", "all");

export const FEED_ITEM_READ_STATES = exhaustiveTuple<FeedItemReadState>()("unread", "read", "all");

/** 分类浏览页 kind (演员已独立为 /actors). */
export const CATALOG_FACET_KINDS = exhaustiveTuple<Exclude<FacetKind, "actor">>()(
  "director",
  "tag",
  "studio",
  "publisher",
  "series",
  "user_tag",
);

/** 支持收藏的分类; 与后端 `FAVORITE_FACET_KINDS` 对应, 缺成员在此编译失败. */
export const FAVORITE_FACET_KINDS = exhaustiveTuple<Exclude<FacetKind, "actor" | "user_tag">>()(
  "director",
  "tag",
  "studio",
  "publisher",
  "series",
);

export const ACTOR_SORT_FIELDS = exhaustiveTuple<ActorSortField>()(
  "name",
  "count",
  "updated_at",
  "has_image",
  "birthday",
  "height",
  "bust",
  "waist",
  "hip",
  "cup",
);

export const MANUAL_TASK_TYPES = exhaustiveTuple<ManualTaskType>()(
  "scrape",
  "refresh",
  "organize",
  "scan_invalid",
  "cleanup",
  "upscale",
  "r18_import",
  "actor_scrape",
  "rescrape",
  "semantic_index",
  "actor_push",
);

/** 刮削站点结果分组顺序. */
export const SITE_OUTCOME_KINDS = exhaustiveTuple<SiteOutcomeKind>()("ok", "cache_hit", "failed");

export const SORT_ORDERS = exhaustiveTuple<SortOrder>()("asc", "desc");

/** 语义检索的图片来源筛选; 顺序即分段控件顺序. */
export const EMBEDDING_KINDS = exhaustiveTuple<EmbeddingKind>()("cover", "still");

export const METADATA_SORT_FIELDS = exhaustiveTuple<MetadataSortField>()(
  "number",
  "title",
  "studio",
  "release",
  "created_at",
  "updated_at",
  "file_count",
  "score",
  "random",
);

export const FACET_SORT_FIELDS = exhaustiveTuple<FacetSortField>()("name", "count");

export const METADATA_FIELDS = exhaustiveTuple<MetadataField>()(
  "title",
  "plot",
  "actors",
  "directors",
  "tags",
  "series",
  "release",
  "runtime",
  "publisher",
  "studio",
  "poster_urls",
  "thumb_urls",
  "trailer_urls",
  "extrafanart",
  "score",
);

export const LOG_LEVELS = exhaustiveTuple<LogLevel>()(
  "DEBUG",
  "INFO",
  "WARNING",
  "ERROR",
  "CRITICAL",
);
