import {
  ActionIcon,
  Button,
  Checkbox,
  Drawer,
  Group,
  SegmentedControl,
  Stack,
  Switch,
  Text,
  TextInput,
} from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import {
  IconAdjustmentsHorizontal,
  IconArchive,
  IconArchiveOff,
  IconArrowsDiagonal,
  IconArrowsDiagonalMinimize,
  IconMail,
  IconMailOpened,
  IconRefresh,
  IconSearch,
  IconTrash,
} from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";
import {
  listAllFeedItemsOptions,
  listAllFeedItemsQueryKey,
  listFeedsQueryKey,
} from "@/client/@tanstack/react-query.gen";
import { batchFeedItems } from "@/client/sdk.gen";
import type {
  FeedItemBatchAction,
  FeedItemBatchResponse,
  FeedItemListResponse,
  FeedItemReadState,
  FeedItemResponse,
  FeedItemState,
  FeedResponse,
} from "@/client/types.gen";
import { ListPagination } from "@/components/common/list-pagination";
import { PageSizeSelect } from "@/components/common/page-size-select";
import { SelectionBar } from "@/components/common/selection-bar";
import { useIdSelection } from "@/hooks/use-id-selection";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";
import { useResettingState } from "@/hooks/use-resetting-state";
import { extractErrorMessage } from "@/lib/api-error";
import { confirm } from "@/lib/confirm";
import { FEED_ITEM_READ_STATES, FEED_ITEM_STATES } from "@/lib/exhaustive-maps";
import { type DedupedFeedItem, dedupeFeedItems, dedupedItemIds } from "@/lib/feeds/dedupe";
import { UNGROUPED_GROUP } from "@/lib/feeds/groups";
import { feedNavDelta, nextFeedItemIndex, shouldIgnoreFeedNavHotkey } from "@/lib/feeds/keyboard";
import { feedDateBucket, feedDateBucketKey, feedDateBucketLabel } from "@/lib/feeds/time";
import { useUIStore } from "@/stores/ui";
import { FeedArticle } from "./feed-article";

type DateGroup = { key: string; label: string; items: DedupedFeedItem[] };

type FeedListEntry =
  | { kind: "header"; key: string; label: string }
  | { kind: "item"; key: string; row: DedupedFeedItem };

function isFeedItemState(value: string): value is FeedItemState {
  return value === "active" || value === "ignored" || value === "all";
}

function isFeedItemReadState(value: string): value is FeedItemReadState {
  return value === "unread" || value === "read" || value === "all";
}

function emptyBatch(): FeedItemBatchResponse {
  return { affected: 0, missing: 0, skipped: 0, submitted: 0, task_ids: [] };
}

/** 条目 id 到条目. 跨来源多选时选中项可能已不在当前列表, 因此取自查询缓存而非当前页. */
type FeedItemIndex = ReadonlyMap<number, FeedItemResponse>;

async function batchAcrossFeeds(
  index: FeedItemIndex,
  ids: readonly number[],
  action: FeedItemBatchAction,
): Promise<FeedItemBatchResponse> {
  const grouped = new Map<number, number[]>();
  const totals = emptyBatch();
  for (const id of ids) {
    const item = index.get(id);
    if (item == null) {
      totals.missing += 1;
      continue;
    }
    const list = grouped.get(item.feed_id);
    if (list == null) {
      grouped.set(item.feed_id, [id]);
    } else {
      list.push(id);
    }
  }
  for (const [feedId, feedIds] of grouped) {
    const { data } = await batchFeedItems({
      path: { feed_id: feedId },
      body: { action, ids: feedIds },
      throwOnError: true,
    });
    totals.affected += data.affected;
    totals.missing += data.missing;
    totals.skipped = (totals.skipped ?? 0) + (data.skipped ?? 0);
    totals.submitted = (totals.submitted ?? 0) + (data.submitted ?? 0);
    totals.task_ids = [...(totals.task_ids ?? []), ...(data.task_ids ?? [])];
  }
  return totals;
}

function FeedReaderRow({
  row,
  feed,
  expanded,
  selected,
  showFeedName,
  busy,
  onToggleExpand,
  onToggleSelect,
  onScrape,
  onIgnore,
  onUnignore,
  onMarkRead,
  onMarkUnread,
  onDelete,
  onOpenFeed,
}: {
  row: DedupedFeedItem;
  feed: FeedResponse | undefined;
  expanded: boolean;
  selected: boolean;
  showFeedName: boolean;
  busy: boolean;
  onToggleExpand: () => void;
  onToggleSelect: (id: number) => void;
  onScrape: (id: number) => void;
  onIgnore: (id: number) => void;
  onUnignore: (id: number) => void;
  onMarkRead: () => void;
  onMarkUnread: () => void;
  onDelete: (id: number) => void;
  onOpenFeed: (feed: FeedResponse) => void;
}) {
  return (
    <FeedArticle
      item={row.item}
      feed={feed}
      expanded={expanded}
      selected={selected}
      duplicateCount={row.duplicates.length}
      showFeedName={showFeedName}
      busy={busy}
      onToggleExpand={onToggleExpand}
      onToggleSelect={() => onToggleSelect(row.item.id)}
      onScrape={() => onScrape(row.item.id)}
      onIgnore={() => onIgnore(row.item.id)}
      onUnignore={() => onUnignore(row.item.id)}
      onMarkRead={onMarkRead}
      onMarkUnread={onMarkUnread}
      onDelete={() => onDelete(row.item.id)}
      onOpenFeed={onOpenFeed}
    />
  );
}

export function FeedReader({
  feeds,
  feedId,
  group,
  q,
  state,
  read,
  page,
  dedupe,
  onQueryChange,
  onStateChange,
  onReadChange,
  onPageChange,
  onDedupeChange,
  onOpenFeed,
}: {
  feeds: readonly FeedResponse[];
  feedId: number | undefined;
  group: string | undefined;
  q: string | undefined;
  state: FeedItemState;
  read: FeedItemReadState;
  page: number;
  dedupe: boolean;
  onQueryChange: (q: string | undefined) => void;
  onStateChange: (state: FeedItemState) => void;
  onReadChange: (read: FeedItemReadState) => void;
  onPageChange: (page: number) => void;
  onDedupeChange: (dedupe: boolean) => void;
  onOpenFeed: (feed: FeedResponse) => void;
}) {
  const { t, i18n } = useTranslation(["feeds", "common"]);
  const queryClient = useQueryClient();
  const narrowViewport = useNarrowViewport("md");
  const [filtersOpened, { open: openFilters, close: closeFilters }] = useDisclosure(false);
  const limit = useUIStore((s) => s.pageSizes.feedItems);
  const [searchInput, setSearchInput] = useResettingState(() => q ?? "", q);
  // 仅记录逐条打开的条目, 值表示收起时是否需要自动标记已读.
  const [expanded, setExpanded] = useState<Map<number, boolean>>(() => new Map());
  const [collapsed, setCollapsed] = useState<Set<number>>(() => new Set());
  const [expandAll, setExpandAll] = useState(false);
  const [cursorId, setCursorId] = useState<number | null>(null);
  const [navSeq, setNavSeq] = useState(0);
  const virtuosoRef = useRef<VirtuosoHandle>(null);
  const pendingScrollIndex = useRef<number | null>(null);
  const { selected, selectedIds, toggleOne, toggleAll, isAllSelected, clear } = useIdSelection();

  const feedsById = useMemo(() => new Map(feeds.map((feed) => [feed.id, feed])), [feeds]);

  const itemQuery = useMemo(() => {
    const query: {
      offset: number;
      limit: number;
      state: FeedItemState;
      read: FeedItemReadState;
      search?: string;
      feed_id?: number;
      group?: string;
    } = {
      offset: (page - 1) * limit,
      limit,
      state,
      read,
    };
    if (q != null && q !== "") {
      query.search = q;
    }
    if (feedId != null) {
      query.feed_id = feedId;
    } else if (group === UNGROUPED_GROUP) {
      query.group = "";
    } else if (group != null && group !== "") {
      query.group = group;
    }
    return query;
  }, [feedId, group, limit, page, q, read, state]);

  const { data, isLoading } = useQuery(listAllFeedItemsOptions({ query: itemQuery }));
  const items = data?.items ?? [];
  const total = data?.total ?? 0;

  /**
   * 跨来源多选: 在别的来源勾选的条目切走后已不在当前列表, 提交时仍要能按 id 找回它所属的源.
   * 这些条目此前被浏览过, 都还在查询缓存里; 当前页优先, 同名条目的最新副本以当前页为准.
   */
  function readItemIndex(): FeedItemIndex {
    const index = new Map<number, FeedItemResponse>();
    for (const [, cached] of queryClient.getQueriesData<FeedItemListResponse>({
      queryKey: listAllFeedItemsQueryKey(),
    })) {
      for (const item of cached?.items ?? []) {
        index.set(item.id, item);
      }
    }
    for (const item of items) {
      index.set(item.id, item);
    }
    return index;
  }

  const totalPages = Math.max(1, Math.ceil(total / limit));

  const rows = useMemo(
    () =>
      dedupe
        ? dedupeFeedItems(data?.items ?? [])
        : (data?.items ?? []).map((item) => ({ item, duplicates: [] })),
    [dedupe, data?.items],
  );
  /** 代表行 id 展开为该行折叠的全部条目; 非代表 id 原样保留. */
  const readIds = useCallback(
    (ids: readonly number[]): number[] => {
      const byId = new Map(rows.map((row) => [row.item.id, row]));
      return ids.flatMap((id) => {
        const row = byId.get(id);
        return row == null ? [id] : dedupedItemIds(row);
      });
    },
    [rows],
  );
  const groups = useMemo(() => {
    const labels = {
      today: t("reader.dateBuckets.today"),
      yesterday: t("reader.dateBuckets.yesterday"),
    };
    const result: DateGroup[] = [];
    for (const row of rows) {
      const bucket = feedDateBucket(row.item.published_at ?? row.item.created_at);
      const key = feedDateBucketKey(bucket);
      const last = result.at(-1);
      if (last == null || last.key !== key) {
        result.push({
          key,
          label: feedDateBucketLabel(bucket, labels, i18n.language),
          items: [row],
        });
      } else {
        last.items.push(row);
      }
    }
    return result;
  }, [i18n.language, rows, t]);
  const listEntries = useMemo((): FeedListEntry[] => {
    const entries: FeedListEntry[] = [];
    for (const section of groups) {
      entries.push({ kind: "header", key: `h:${section.key}`, label: section.label });
      for (const row of section.items) {
        entries.push({ kind: "item", key: `i:${row.item.id}`, row });
      }
    }
    return entries;
  }, [groups]);
  const virtuosoIndexByItemId = useMemo(() => {
    const map = new Map<number, number>();
    listEntries.forEach((entry, index) => {
      if (entry.kind === "item") {
        map.set(entry.row.item.id, index);
      }
    });
    return map;
  }, [listEntries]);
  const flatItems = useMemo(() => groups.flatMap((section) => section.items), [groups]);
  const visibleIds = rows.map((row) => row.item.id);
  const allSelected = isAllSelected(visibleIds);

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: listAllFeedItemsQueryKey() });
    void queryClient.invalidateQueries({ queryKey: listFeedsQueryKey() });
  }

  const patchReadAt = useCallback(
    (ids: readonly number[], nextRead: boolean) => {
      const idSet = new Set(ids);
      const stamp = new Date().toISOString();
      queryClient.setQueryData<FeedItemListResponse>(
        listAllFeedItemsQueryKey({ query: itemQuery }),
        (current) => {
          if (current == null) {
            return current;
          }
          return {
            ...current,
            items: current.items.map((item) => {
              if (!idSet.has(item.id)) {
                return item;
              }
              if (nextRead) {
                return item.read_at != null ? item : { ...item, read_at: stamp };
              }
              return { ...item, read_at: null };
            }),
          };
        },
      );
    },
    [itemQuery, queryClient],
  );

  const batchMutation = useMutation({
    mutationFn: ({
      action,
      ids,
    }: {
      action: Exclude<FeedItemBatchAction, "scrape" | "read" | "unread">;
      ids: number[];
    }) => batchAcrossFeeds(readItemIndex(), ids, action),
    onSuccess: (result) => {
      const message =
        result.missing > 0
          ? t("batchActionResultWithMissing", {
              affected: result.affected,
              missing: result.missing,
            })
          : t("batchActionResult", { affected: result.affected });
      notifications.show({ message, color: "blue" });
      clear();
      invalidate();
    },
    onError: (error) =>
      notifications.show({
        message: extractErrorMessage(error, t("common:toast.operationFailed")),
        color: "red",
      }),
  });
  const readMutation = useMutation({
    mutationFn: ({ action, ids }: { action: "read" | "unread"; ids: number[]; notify?: boolean }) =>
      batchAcrossFeeds(readItemIndex(), ids, action),
    onSuccess: (result, vars) => {
      patchReadAt(vars.ids, vars.action === "read");
      void queryClient.invalidateQueries({ queryKey: listFeedsQueryKey() });
      if (vars.notify === false) {
        return;
      }
      const message =
        result.missing > 0
          ? t("batchActionResultWithMissing", {
              affected: result.affected,
              missing: result.missing,
            })
          : t("batchActionResult", { affected: result.affected });
      notifications.show({ message, color: "blue" });
      clear();
    },
    onError: (error) => {
      invalidate();
      notifications.show({
        message: extractErrorMessage(error, t("common:toast.operationFailed")),
        color: "red",
      });
    },
  });
  /** 已读状态按折叠组整体写入: 代表行与它的重复条目共进退. */
  const setRead = useCallback(
    (action: "read" | "unread", ids: readonly number[], notify?: boolean) => {
      const itemIds = readIds(ids);
      if (action === "unread") {
        // 用户主动标为未读后, 当前这次展开不再触发自动已读.
        setExpanded((prev) => {
          if (!itemIds.some((id) => prev.get(id))) {
            return prev;
          }
          const next = new Map(prev);
          for (const id of itemIds) {
            if (next.has(id)) {
              next.set(id, false);
            }
          }
          return next;
        });
      }
      readMutation.mutate({ action, ids: itemIds, notify });
    },
    [readIds, readMutation],
  );
  const scrapeMutation = useMutation({
    mutationFn: (ids: number[]) => batchAcrossFeeds(readItemIndex(), ids, "scrape"),
    onSuccess: (result) => {
      notifications.show({
        message: t("scrapeBatchResult", {
          submitted: result.submitted,
          skipped: result.skipped,
          missing: result.missing,
        }),
        color: "blue",
      });
      clear();
      invalidate();
    },
    onError: (error) =>
      notifications.show({
        message: extractErrorMessage(error, t("common:toast.operationFailed")),
        color: "red",
      }),
  });

  const busy = scrapeMutation.isPending || batchMutation.isPending || readMutation.isPending;
  const showIgnore = state !== "ignored";
  const showUnignore = state !== "active";
  const showMarkRead = read !== "read";
  const showMarkUnread = read !== "unread";

  function applySearch() {
    clear();
    onQueryChange(searchInput.trim() || undefined);
  }

  function changeState(next: string) {
    if (!isFeedItemState(next)) {
      return;
    }
    clear();
    onStateChange(next);
  }

  function changeRead(next: string) {
    if (!isFeedItemReadState(next)) {
      return;
    }
    clear();
    onReadChange(next);
  }

  const deleteIds = useCallback(
    async (ids: number[]) => {
      if (ids.length === 0) {
        return;
      }
      const ok = await confirm({
        title: ids.length === 1 ? t("confirm.deleteItemTitle") : t("confirm.deleteItemsTitle"),
        message:
          ids.length === 1
            ? t("confirm.deleteItemMessage")
            : t("confirm.deleteItemsMessage", { count: ids.length }),
        confirmLabel: t("common:actions.delete"),
      });
      if (ok) {
        batchMutation.mutate({ action: "delete", ids });
      }
    },
    [batchMutation, t],
  );

  const markClosedRead = useCallback(
    (closed: readonly DedupedFeedItem[]) => {
      const ids = closed
        .filter(({ item }) => expanded.get(item.id) && item.read_at == null)
        .map(({ item }) => item.id);
      if (ids.length > 0) {
        setRead("read", ids, false);
      }
    },
    [expanded, setRead],
  );

  const toggleExpand = useCallback(
    (row: DedupedFeedItem) => {
      const { id, read_at } = row.item;
      const isOpen = expandAll ? !collapsed.has(id) : expanded.has(id);
      setCursorId(id);
      if (isOpen) {
        markClosedRead([row]);
      }
      setExpanded((prev) => {
        const next = new Map(prev);
        if (isOpen) {
          next.delete(id);
        } else {
          next.set(id, read_at == null);
        }
        return next;
      });
      if (expandAll) {
        setCollapsed((prev) => {
          const next = new Set(prev);
          if (isOpen) {
            next.add(id);
          } else {
            next.delete(id);
          }
          return next;
        });
      }
    },
    [collapsed, expandAll, expanded, markClosedRead],
  );

  const currentItemIndex = useCallback((): number => {
    if (cursorId != null) {
      const indexed = flatItems.findIndex((row) => row.item.id === cursorId);
      if (indexed >= 0) {
        return indexed;
      }
    }
    for (let index = 0; index < flatItems.length; index += 1) {
      const id = flatItems[index]?.item.id;
      if (id == null) {
        continue;
      }
      const isOpen = expandAll ? !collapsed.has(id) : expanded.has(id);
      if (isOpen) {
        return index;
      }
    }
    return -1;
  }, [collapsed, cursorId, expandAll, expanded, flatItems]);

  const openItemAt = useCallback(
    (index: number) => {
      const row = flatItems[index];
      if (row == null) {
        return;
      }
      const id = row.item.id;
      pendingScrollIndex.current = virtuosoIndexByItemId.get(id) ?? null;
      setCursorId(id);
      setNavSeq((seq) => seq + 1);
      setExpandAll(false);
      setCollapsed(new Set());
      markClosedRead(flatItems.filter(({ item }) => item.id !== id));
      setExpanded((prev) => {
        const unread = row.item.read_at == null;
        return new Map([[id, prev.get(id) ?? unread]]);
      });
    },
    [flatItems, markClosedRead, virtuosoIndexByItemId],
  );

  const moveExpanded = useCallback(
    (delta: number) => {
      const next = nextFeedItemIndex(currentItemIndex(), delta, flatItems.length);
      if (next == null) {
        return;
      }
      openItemAt(next);
    },
    [currentItemIndex, flatItems.length, openItemAt],
  );

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) {
        return;
      }
      const delta = feedNavDelta(event.key);
      if (delta == null || shouldIgnoreFeedNavHotkey(event.target)) {
        return;
      }
      event.preventDefault();
      moveExpanded(delta);
    }
    document.documentElement.addEventListener("keydown", onKeyDown);
    return () => document.documentElement.removeEventListener("keydown", onKeyDown);
  }, [moveExpanded]);

  // 在绘制前滚动: 收起的旧条目与新条目的滚动落在同一帧, 不会先画出中间态.
  useLayoutEffect(() => {
    if (navSeq === 0) {
      return;
    }
    const index = pendingScrollIndex.current;
    if (index == null) {
      return;
    }
    pendingScrollIndex.current = null;
    // scrollIntoView 在条目已可见时不滚动, 键盘导航必须无条件顶到最上方.
    virtuosoRef.current?.scrollToIndex({ index, align: "start", behavior: "auto" });
  }, [navSeq]);

  const renderListEntry = useCallback(
    (_index: number, entry: FeedListEntry) => {
      if (entry.kind === "header") {
        return (
          <Text size="xs" tt="uppercase" c="dimmed" fw={600} pt="sm" pb={4}>
            {entry.label}
          </Text>
        );
      }
      const row = entry.row;
      return (
        <FeedReaderRow
          row={row}
          feed={feedsById.get(row.item.feed_id)}
          expanded={expandAll ? !collapsed.has(row.item.id) : expanded.has(row.item.id)}
          selected={selected.has(row.item.id)}
          showFeedName={feedId == null}
          busy={busy}
          onToggleExpand={() => toggleExpand(row)}
          onToggleSelect={toggleOne}
          onScrape={(id) => scrapeMutation.mutate([id])}
          onIgnore={(id) => batchMutation.mutate({ action: "ignore", ids: [id] })}
          onUnignore={(id) => batchMutation.mutate({ action: "unignore", ids: [id] })}
          onMarkRead={() => setRead("read", [row.item.id])}
          onMarkUnread={() => setRead("unread", [row.item.id])}
          onDelete={(id) => void deleteIds([id])}
          onOpenFeed={onOpenFeed}
        />
      );
    },
    [
      batchMutation,
      busy,
      collapsed,
      deleteIds,
      expandAll,
      expanded,
      feedId,
      feedsById,
      onOpenFeed,
      scrapeMutation,
      selected,
      setRead,
      toggleExpand,
      toggleOne,
    ],
  );

  // 筛选控件只在窄屏的面板与宽屏的标题行之间渲染一处: 两处都渲染会让同一个输入框在 DOM 里存在两个.
  const filters = (
    <>
      <SegmentedControl
        value={state}
        onChange={changeState}
        data={FEED_ITEM_STATES.map((value) => ({
          value,
          label: t(`historyStates.${value}`),
        }))}
      />
      <SegmentedControl
        value={read}
        onChange={changeRead}
        data={FEED_ITEM_READ_STATES.map((value) => ({
          value,
          label: t(`historyReadStates.${value}`),
        }))}
      />
      <TextInput
        value={searchInput}
        onChange={(event) => setSearchInput(event.currentTarget.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            applySearch();
          }
        }}
        onBlur={applySearch}
        placeholder={t("historySearchPlaceholder")}
        leftSection={<IconSearch size={16} />}
        w={{ base: "100%", sm: 240 }}
      />
      <Switch
        size="sm"
        checked={dedupe}
        onChange={(event) => onDedupeChange(event.currentTarget.checked)}
        label={t("reader.dedupe")}
      />
    </>
  );

  const expandButton = (
    <Button
      size="xs"
      variant="light"
      leftSection={
        expandAll ? <IconArrowsDiagonalMinimize size={14} /> : <IconArrowsDiagonal size={14} />
      }
      onClick={() => {
        if (expandAll) {
          markClosedRead(rows);
          setExpanded(new Map());
        }
        setExpandAll((prev) => !prev);
        setCollapsed(new Set());
      }}
    >
      {expandAll ? t("reader.collapseAll") : t("reader.expandAll")}
    </Button>
  );

  const pageSizeSelect = (
    <PageSizeSelect
      sizeKey="feedItems"
      onChanged={() => {
        clear();
        onPageChange(1);
      }}
    />
  );

  const selectAllCheckbox = (
    <Checkbox
      checked={allSelected}
      disabled={visibleIds.length === 0 || busy}
      onChange={() => toggleAll(visibleIds)}
      label={t("reader.selectPage")}
    />
  );

  return (
    <Stack gap="sm" style={{ flex: 1, minHeight: 0, minWidth: 0 }}>
      {narrowViewport ? (
        // 窄屏: 筛选与每页条数收进底部面板.
        <Group gap="xs" wrap="nowrap" align="center" style={{ minWidth: 0 }}>
          {selectAllCheckbox}
          <Text size="sm" c="dimmed" truncate style={{ flex: 1, minWidth: 0 }}>
            {t("reader.itemCount", { count: total })}
          </Text>
          <ActionIcon
            variant="light"
            size="lg"
            aria-label={t("common:actions.filters")}
            onClick={openFilters}
          >
            <IconAdjustmentsHorizontal size={18} />
          </ActionIcon>
        </Group>
      ) : (
        <>
          <Group justify="space-between" wrap="wrap" align="flex-end">
            <Group gap="xs" wrap="wrap">
              {filters}
            </Group>
            <Group gap="xs">
              {expandButton}
              {pageSizeSelect}
            </Group>
          </Group>

          <Group gap="xs">
            {selectAllCheckbox}
            <Text size="sm" c="dimmed">
              {t("reader.itemCount", { count: total })}
            </Text>
            {flatItems.length > 0 && (
              <Text size="sm" c="dimmed">
                {t("reader.shortcutHint")}
              </Text>
            )}
          </Group>
        </>
      )}

      <SelectionBar count={selectedIds.length}>
        {showMarkRead && (
          <Button
            size="xs"
            variant="light"
            leftSection={<IconMailOpened size={14} />}
            loading={readMutation.isPending}
            disabled={selectedIds.length === 0 || busy}
            onClick={() => setRead("read", selectedIds)}
          >
            {t("actions.markRead")}
          </Button>
        )}
        {showMarkUnread && (
          <Button
            size="xs"
            variant="light"
            leftSection={<IconMail size={14} />}
            loading={readMutation.isPending}
            disabled={selectedIds.length === 0 || busy}
            onClick={() => setRead("unread", selectedIds)}
          >
            {t("actions.markUnread")}
          </Button>
        )}
        {showIgnore && (
          <Button
            size="xs"
            variant="light"
            leftSection={<IconArchive size={14} />}
            loading={batchMutation.isPending}
            disabled={selectedIds.length === 0 || busy}
            onClick={() => batchMutation.mutate({ action: "ignore", ids: selectedIds })}
          >
            {t("actions.ignore")}
          </Button>
        )}
        {showUnignore && (
          <Button
            size="xs"
            variant="light"
            leftSection={<IconArchiveOff size={14} />}
            loading={batchMutation.isPending}
            disabled={selectedIds.length === 0 || busy}
            onClick={() => batchMutation.mutate({ action: "unignore", ids: selectedIds })}
          >
            {t("actions.unignore")}
          </Button>
        )}
        <Button
          size="xs"
          variant="light"
          color="red"
          leftSection={<IconTrash size={14} />}
          loading={batchMutation.isPending}
          disabled={selectedIds.length === 0 || busy}
          onClick={() => void deleteIds(selectedIds)}
        >
          {t("common:actions.delete")}
        </Button>
        <Button
          size="xs"
          variant="light"
          leftSection={<IconRefresh size={14} />}
          loading={scrapeMutation.isPending}
          disabled={selectedIds.length === 0 || busy}
          onClick={() => scrapeMutation.mutate(selectedIds)}
        >
          {t("actions.scrape")}
        </Button>
      </SelectionBar>

      <Drawer
        opened={filtersOpened && narrowViewport}
        onClose={closeFilters}
        position="bottom"
        size="65%"
        title={t("common:actions.filters")}
      >
        <Stack gap="md" style={{ minWidth: 0 }}>
          <Group gap="xs" wrap="wrap">
            {filters}
          </Group>
          <Group gap="xs" wrap="wrap">
            {expandButton}
            {pageSizeSelect}
          </Group>
        </Stack>
      </Drawer>

      {/* 列表下界: 窄屏筛选行与批量条折行后, 缺下界时列表会被压成 0 高. */}
      <div style={{ flex: 1, minHeight: 160 }}>
        {!isLoading && rows.length === 0 ? (
          <Text c="dimmed" size="sm" ta="center" py="xl">
            {t("historyEmpty")}
          </Text>
        ) : (
          <Virtuoso
            ref={virtuosoRef}
            key={`${itemQuery.offset}:${itemQuery.state}:${itemQuery.read}:${itemQuery.search ?? ""}:${itemQuery.feed_id ?? ""}:${itemQuery.group ?? ""}`}
            style={{ height: "100%" }}
            data={listEntries}
            computeItemKey={(_index, entry) => entry.key}
            // 上下各预渲染一段: 向上滚动时条目已挂载测量过, 不会先按旧高度定位再被撑开.
            increaseViewportBy={400}
            itemContent={renderListEntry}
          />
        )}
      </div>

      <Group justify="center">
        <ListPagination
          totalPages={totalPages}
          page={page}
          onChange={(next) => {
            clear();
            onPageChange(next);
          }}
        />
      </Group>
    </Stack>
  );
}
