import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Checkbox,
  Group,
  Menu,
  Modal,
  MultiSelect,
  rem,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  type MantineBreakpoint,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import {
  IconArrowMerge,
  IconDots,
  IconEraser,
  IconPencil,
  IconRefresh,
  IconStar,
  IconStarOff,
  IconTag,
  IconTrash,
  IconUser,
} from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { memo, useCallback, useState } from "react";
import type { ParseKeys } from "i18next";
import { useTranslation } from "react-i18next";
import {
  batchActorUserTagsMutation,
  batchActorsMutation,
  listActorsQueryKey,
  listFacetsOptions,
} from "@/client/@tanstack/react-query.gen";
import { batchActorGender, batchActors, batchSubmitTasks } from "@/client/sdk.gen";
import type {
  ActorGender,
  ActorResponse,
  ActorSortField,
  CacheKind,
  SortOrder,
} from "@/client/types.gen";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { ListToolbar } from "@/components/common/list-toolbar";
import { ResizableTh, SortableTh } from "@/components/common/sortable-th";
import { SelectionBar } from "@/components/common/selection-bar";
import { FacetRulesPanel } from "./facet-rules-panel";
import { type FacetNamedTarget, useFacetIdentityActions } from "@/hooks/use-facet-identity-actions";
import { useFavoritePending } from "@/hooks/use-favorite-pending";
import { useLatestRef } from "@/hooks/use-latest-ref";
import { useIdSelection } from "@/hooks/use-id-selection";
import { useResizableColumns } from "@/hooks/use-resizable-columns";
import { extractErrorMessage } from "@/lib/api-error";
import { confirm } from "@/lib/confirm";
import { USER_TAG_FACET_LIST } from "@/lib/facets";
import { exhaustiveRecord } from "@/lib/exhaustive";
import { ageFromBirthday } from "@/lib/format-birthday";
import { proxyImageUrl } from "@/lib/utils";
import { ClearPersonNotice } from "@/components/media/clear-person-notice";
import { FavoriteStarButton } from "@/components/media/favorite-star";
import { MergeNotice } from "@/components/media/merge-notice";
import { ProxyImage } from "@/components/media/proxy-image";
import { type ActorTableColumnKey, useUIStore } from "@/stores/ui";
import classes from "./actor-table.module.css";

/** 表头可排序列 = ActorSortField 全集 (与 SortMenu 对齐). */
const SORTABLE_COLUMNS = [
  "name",
  "count",
  "birthday",
  "height",
  "bust",
  "waist",
  "hip",
  "cup",
  "has_image",
  "updated_at",
] as const satisfies readonly ActorSortField[];

type SortableColumn = (typeof SORTABLE_COLUMNS)[number];

const DEFAULT_COLUMN_WIDTHS = {
  name: 160,
  count: 72,
  gender: 72,
  birthday: 120,
  height: 72,
  bust: 64,
  waist: 64,
  hip: 64,
  cup: 56,
  has_image: 72,
  updated_at: 100,
} as const satisfies Record<ActorTableColumnKey, number>;

const CELL_OVERFLOW = { overflow: "hidden", maxWidth: 0 } as const;

/**
 * 各列的隐藏断点: 可见列宽之和超出容器时表格横向滚动, 名称列随之移出首屏.
 * 该映射同时决定表头与单元格的显隐, 任一处缺失即列错位.
 */
const COLUMN_VISIBLE_FROM: Partial<Record<ActorTableColumnKey, MantineBreakpoint>> = {
  bust: "lg",
  waist: "lg",
  hip: "lg",
  cup: "lg",
  has_image: "lg",
  updated_at: "lg",
  birthday: "md",
  height: "md",
  count: "xs",
};

/** 头像列 (表头无标签) 与 count 列的信息价值低于名称与性别, 在 xs 以下隐藏. */
const PHOTO_VISIBLE_FROM: MantineBreakpoint = "xs";

type MetadataKey = ParseKeys<"metadata">;

const GENDER_I18N_KEY = exhaustiveRecord<ActorGender>()({
  female: "browse.person.genderFemale",
  male: "browse.person.genderMale",
  unknown: "browse.person.genderUnknown",
} as const satisfies Record<ActorGender, MetadataKey>);

const SORT_COLUMN_I18N_KEY = exhaustiveRecord<SortableColumn>()({
  name: "manage.name",
  count: "manage.count",
  birthday: "browse.person.birthday",
  height: "browse.person.height",
  bust: "browse.person.bust",
  waist: "browse.person.waist",
  hip: "browse.person.hip",
  cup: "browse.person.cup",
  has_image: "actors.hasImage",
  updated_at: "columns.updated",
} as const satisfies Record<SortableColumn, MetadataKey>);

/**
 * 单行. 收藏切换后列表重新取数, 未变行因 structuralSharing 保持对象引用, memo 后只重绘被点的那行.
 */
interface ActorTableRowProps {
  actor: ActorResponse;
  favoritePending: boolean;
  mergePending: boolean;
  clearing: boolean;
  onToggleOne: (id: number) => void;
  onToggleFavorite: (actor: ActorResponse) => void;
  onRenameActor: (actor: ActorResponse) => void;
  /** 该行是否选中 (着色与勾选框); 合并的源集合见 selectedSet. */
  selected: boolean;
  /** 合并动作需要完整的已选集合, 与 selected 并存. */
  selectedSet: Set<number>;
  onMergeActor: (actor: ActorResponse, selected: Set<number>) => void;
  onClearPerson: (actor: ActorResponse) => void;
  onDeleteActor: (actor: ActorResponse) => void;
}

const ActorTableRow = memo(function ActorTableRow({
  actor,
  selected,
  selectedSet,
  favoritePending,
  mergePending,
  clearing,
  onToggleOne,
  onToggleFavorite,
  onRenameActor,
  onMergeActor,
  onClearPerson,
  onDeleteActor,
}: ActorTableRowProps) {
  const { t } = useTranslation(["metadata", "common"]);
  return (
    <Table.Tr bg={selected ? "var(--mantine-color-blue-light)" : undefined}>
      <Table.Td>
        <Checkbox checked={selected} onChange={() => onToggleOne(actor.id)} />
      </Table.Td>
      <Table.Td visibleFrom={PHOTO_VISIBLE_FROM}>
        {actor.image_urls?.[0] ? (
          <ProxyImage
            src={proxyImageUrl(actor.image_urls[0]) ?? actor.image_urls[0]}
            loading="lazy"
            referrerPolicy="no-referrer"
            alt=""
            style={{
              display: "block",
              width: rem(40),
              height: rem(40),
              objectFit: "cover",
              borderRadius: "var(--mantine-radius-sm)",
            }}
            placeholder={
              <span
                aria-hidden
                style={{
                  display: "block",
                  width: rem(40),
                  height: rem(40),
                  borderRadius: "var(--mantine-radius-sm)",
                }}
              />
            }
          />
        ) : (
          <Text size="xs" c="dimmed">
            —
          </Text>
        )}
      </Table.Td>
      <Table.Td style={CELL_OVERFLOW}>
        <Link
          to="/actors/$actorId"
          params={{ actorId: String(actor.id) }}
          style={{ textDecoration: "none", color: "inherit", display: "block" }}
        >
          <Text span c="brand" size="sm" truncate title={actor.name}>
            {actor.name}
          </Text>
        </Link>
      </Table.Td>
      <Table.Td style={CELL_OVERFLOW}>
        <Badge
          size="sm"
          variant={actor.gender === "unknown" ? "outline" : "light"}
          color={actor.gender === "unknown" ? "gray" : undefined}
        >
          {t(GENDER_I18N_KEY[actor.gender ?? "unknown"])}
        </Badge>
      </Table.Td>
      {SORTABLE_COLUMNS.filter((f) => f !== "name").map((field) => {
        const raw = cellValue(actor, field);
        const age = field === "birthday" && actor.birthday ? ageFromBirthday(actor.birthday) : null;
        const value =
          field === "birthday" && raw && age != null
            ? t("actors.birthdayWithAge", { date: raw, age })
            : raw;
        return (
          <Table.Td key={field} style={CELL_OVERFLOW} visibleFrom={COLUMN_VISIBLE_FROM[field]}>
            {field === "count" ? (
              <Badge variant="light">{actor.count}</Badge>
            ) : (
              <Text size="sm" truncate title={value || undefined}>
                {value || "—"}
              </Text>
            )}
          </Table.Td>
        );
      })}
      <Table.Td>
        {/* 窄屏动作列只容得下一个按钮, 四个动作移入菜单. */}
        <Group gap={4} justify="flex-end" wrap="nowrap" visibleFrom="sm">
          <FavoriteStarButton
            isFavorite={actor.is_favorite}
            loading={favoritePending}
            iconSize={16}
            onToggle={() => onToggleFavorite(actor)}
          />
          <HintedActionIcon
            variant="subtle"
            label={t("common:actions.edit")}
            onClick={() => onRenameActor(actor)}
          >
            <IconPencil size={16} />
          </HintedActionIcon>
          <HintedActionIcon
            variant="subtle"
            label={t("manage.merge")}
            disabled={mergePending}
            onClick={() => void onMergeActor(actor, selectedSet)}
          >
            <IconArrowMerge size={16} />
          </HintedActionIcon>
          <HintedActionIcon
            variant="subtle"
            label={t("actors.clearPerson")}
            disabled={clearing}
            onClick={() => void onClearPerson(actor)}
          >
            <IconEraser size={16} />
          </HintedActionIcon>
          <HintedActionIcon
            variant="subtle"
            color="red"
            label={t("common:actions.delete")}
            onClick={() => void onDeleteActor(actor)}
          >
            <IconTrash size={16} />
          </HintedActionIcon>
        </Group>
        {/* Menu 不接受 visibleFrom / hiddenFrom, 显隐由外层 Box 承担. */}
        <Box hiddenFrom="sm" style={{ display: "flex", justifyContent: "flex-end" }}>
          <Menu position="bottom-end" withinPortal>
            <Menu.Target>
              <ActionIcon size="sm" variant="subtle" aria-label={t("columns.actions")}>
                <IconDots size={14} />
              </ActionIcon>
            </Menu.Target>
            <Menu.Dropdown>
              <Menu.Item
                leftSection={
                  actor.is_favorite ? (
                    <IconStarOff size={14} />
                  ) : (
                    <IconStar size={14} fill="currentColor" />
                  )
                }
                onClick={() => onToggleFavorite(actor)}
              >
                {actor.is_favorite ? t("favorite.remove") : t("favorite.add")}
              </Menu.Item>
              <Menu.Item
                leftSection={<IconPencil size={14} />}
                onClick={() => onRenameActor(actor)}
              >
                {t("common:actions.edit")}
              </Menu.Item>
              <Menu.Item
                leftSection={<IconArrowMerge size={14} />}
                disabled={mergePending}
                onClick={() => void onMergeActor(actor, selectedSet)}
              >
                {t("manage.merge")}
              </Menu.Item>
              <Menu.Item
                leftSection={<IconEraser size={14} />}
                disabled={clearing}
                onClick={() => void onClearPerson(actor)}
              >
                {t("actors.clearPerson")}
              </Menu.Item>
              <Menu.Item
                color="red"
                leftSection={<IconTrash size={14} />}
                onClick={() => void onDeleteActor(actor)}
              >
                {t("common:actions.delete")}
              </Menu.Item>
            </Menu.Dropdown>
          </Menu>
        </Box>
      </Table.Td>
    </Table.Tr>
  );
});

export interface ActorTableProps {
  items: ActorResponse[];
  isLoading: boolean;
  total: number;
  page: number;
  sortBy: ActorSortField | undefined;
  order: SortOrder | undefined;
  /** 可见集合的标识; 变化时清空多选. 见 useIdSelection. */
  selectionScope: string;
  onPageChange: (page: number) => void;
  onSort: (field: ActorSortField) => void;
}

function cellValue(actor: ActorResponse, field: SortableColumn): string {
  switch (field) {
    case "name":
      return actor.name;
    case "count":
      return String(actor.count);
    case "birthday":
      return actor.birthday?.trim() ?? "";
    case "height":
      return actor.height != null ? String(actor.height) : "";
    case "bust":
      return actor.bust != null ? String(actor.bust) : "";
    case "waist":
      return actor.waist != null ? String(actor.waist) : "";
    case "hip":
      return actor.hip != null ? String(actor.hip) : "";
    case "cup":
      return actor.cup ?? "";
    case "has_image":
      return actor.image_urls?.length ? "✓" : "";
    case "updated_at":
      return actor.updated_at ? new Date(actor.updated_at).toLocaleDateString() : "";
    default: {
      const _: never = field;
      return _;
    }
  }
}

function MergeActorNotice({ name, count }: { name: string; count: number }) {
  const { t } = useTranslation("metadata");
  return (
    <MergeNotice
      lead={t("manage.mergeActorLead", { count, name })}
      items={[
        t("manage.mergeActorAlias"),
        t("manage.mergeActorFill"),
        t("manage.mergeActorTags"),
        t("manage.mergeActorDelete"),
      ]}
    />
  );
}

function actorMergeNotice(target: FacetNamedTarget, count: number) {
  return <MergeActorNotice name={target.name} count={count} />;
}

export function ActorTable({
  items,
  isLoading,
  total,
  page,
  sortBy,
  order,
  selectionScope,
  onPageChange,
  onSort,
}: ActorTableProps) {
  const { t } = useTranslation(["metadata", "common"]);
  const queryClient = useQueryClient();
  const kind = "actor" as const;
  const pageIds = items.map((i) => i.id);
  const limit = useUIStore((s) => s.pageSizes.actorsList);
  const totalPages = Math.max(1, Math.ceil(total / limit));

  const storedWidths = useUIStore((s) => s.actorColumnWidths);
  const setActorColumnWidths = useUIStore((s) => s.setActorColumnWidths);
  const { effectiveWidth, getResizeHandleProps } = useResizableColumns({
    defaults: DEFAULT_COLUMN_WIDTHS,
    stored: storedWidths,
    onChange: setActorColumnWidths,
  });

  const { selected, selectedIds, toggleOne, toggleAll, isAllSelected, clear } = useIdSelection(
    `${selectionScope}:${limit}`,
  );
  const identity = useFacetIdentityActions({
    kind,
    listQueryKey: listActorsQueryKey(),
    mergeNotice: actorMergeNotice,
    onMerged: clear,
    onDeleted: clear,
  });

  const [batchScraping, setBatchScraping] = useState(false);
  const [batchGendering, setBatchGendering] = useState(false);
  const [batchClearing, setBatchClearing] = useState(false);
  const [tagModalOpen, setTagModalOpen] = useState(false);
  const [tagIds, setTagIds] = useState<string[]>([]);

  const { data: userTags } = useQuery(listFacetsOptions(USER_TAG_FACET_LIST));
  const tagOptions = (userTags?.items ?? []).map((tag) => ({
    value: String(tag.id),
    label: tag.name,
  }));

  const favoriteFail = (err: unknown) =>
    notifications.show({
      message: extractErrorMessage(err, t("common:toast.operationFailed")),
      color: "red",
    });

  const invalidateActors = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: listActorsQueryKey() }),
    [queryClient],
  );

  /** 行内星标: loading 按演员 id 归属, 不阻塞同页其它行. */
  const rowFavorite = useMutation({ ...batchActorsMutation(), onError: favoriteFail });
  // mutation 实例每次渲染都是新对象; 用 ref 持有才能让行回调保持稳定, 不击穿行的 memo.
  const rowFavoriteRef = useLatestRef(rowFavorite);
  const { pendingIds: favoritePendingIds, run: runFavorite } = useFavoritePending();

  /** 批量按钮: 独立实例, 只让批量按钮进入 loading. */
  const batchFavorite = useMutation({
    ...batchActorsMutation(),
    onSuccess: (res) => {
      notifications.show({
        message: t("favorite.batchUpdated", { count: res.changed }),
        color: "blue",
      });
      invalidateActors();
    },
    onError: favoriteFail,
  });

  const toggleFavorite = useCallback(
    (actor: ActorResponse) => {
      void runFavorite(actor.id, async () => {
        await rowFavoriteRef.current.mutateAsync({
          body: { ids: [actor.id], action: actor.is_favorite ? "unfavorite" : "favorite" },
        });
        invalidateActors();
      });
    },
    [runFavorite, rowFavoriteRef, invalidateActors],
  );

  const batchTags = useMutation({
    ...batchActorUserTagsMutation(),
    onSuccess: (_res, variables) => {
      const attached = variables.body.action === "attach";
      notifications.show({
        message: attached ? t("common:toast.userTagAttached") : t("common:toast.userTagDetached"),
        color: "blue",
      });
      setTagModalOpen(false);
      setTagIds([]);
      clear();
      void queryClient.invalidateQueries({ queryKey: listActorsQueryKey() });
    },
    onError: (err) =>
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      }),
  });

  async function scrapeIds(ids: number[], useCache: CacheKind[]) {
    if (ids.length === 0) return;
    setBatchScraping(true);
    try {
      const { data } = await batchSubmitTasks({
        body: {
          submissions: ids.map((id) => ({
            type: "actor_scrape",
            actor_id: id,
            use_cache: useCache,
          })),
        },
        throwOnError: true,
      });
      if (data.submitted > 0) {
        notifications.show({
          message: t("common:toast.batchScrapeStarted", { count: data.submitted }),
          color: "blue",
        });
      }
      if (data.missing > 0) {
        notifications.show({
          message: t("common:toast.batchScrapeFailed", { count: data.missing }),
          color: "red",
        });
      }
    } catch (err) {
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.batchScrapeFailed")),
        color: "red",
      });
    } finally {
      setBatchScraping(false);
    }
  }

  async function handleBatchScrape(useCache: CacheKind[]) {
    await scrapeIds(selectedIds, useCache);
    clear();
  }

  async function handleScrapeMissing(useCache: CacheKind[]) {
    const ids = items
      .filter((i) => !i.birthday && !i.height && !i.image_urls?.length)
      .map((i) => i.id);
    if (ids.length === 0) {
      notifications.show({ message: t("actors.noneMissing"), color: "gray" });
      return;
    }
    await scrapeIds(ids, useCache);
  }

  async function handleBatchGender(gender: ActorGender) {
    if (selectedIds.length === 0) return;
    setBatchGendering(true);
    try {
      const { data } = await batchActorGender({
        body: { ids: selectedIds, gender },
        throwOnError: true,
      });
      if (data.updated > 0) {
        notifications.show({
          message: t("actors.batchGenderDone", {
            count: data.updated,
            gender: t(GENDER_I18N_KEY[gender]),
          }),
          color: "blue",
        });
        clear();
        void queryClient.invalidateQueries({ queryKey: listActorsQueryKey() });
      }
      if (data.missing > 0) {
        notifications.show({
          message: t("actors.batchGenderFailed", { count: data.missing }),
          color: "red",
        });
      }
    } catch (err) {
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      });
    } finally {
      setBatchGendering(false);
    }
  }

  const handleClearPerson = useCallback(
    async (ids: number[], opts?: { name?: string; clearSelection?: boolean }) => {
      if (ids.length === 0) return;
      const ok = await confirm({
        title: t("actors.clearPerson"),
        message: (
          <ClearPersonNotice
            first={
              ids.length === 1 && opts?.name
                ? t("actors.clearPersonFields", { name: opts.name })
                : t("actors.batchClearPersonFields", { count: ids.length })
            }
          />
        ),
        confirmLabel: t("actors.clearPerson"),
      });
      if (!ok) return;
      setBatchClearing(true);
      try {
        const { data } = await batchActors({
          body: { ids, action: "clear_person" },
          throwOnError: true,
        });
        if ((data.cleared ?? 0) > 0) {
          notifications.show({
            message:
              ids.length === 1
                ? t("actors.clearPersonDone")
                : t("actors.batchClearPersonDone", { count: data.cleared ?? 0 }),
            color: "blue",
          });
          if (opts?.clearSelection) clear();
          void queryClient.invalidateQueries({ queryKey: listActorsQueryKey() });
        }
        if ((data.missing ?? 0) > 0) {
          notifications.show({
            message: t("actors.batchClearPersonFailed", { count: data.missing ?? 0 }),
            color: "red",
          });
        }
      } catch (err) {
        notifications.show({
          message: extractErrorMessage(err, t("common:toast.operationFailed")),
          color: "red",
        });
      } finally {
        setBatchClearing(false);
      }
    },
    [t, clear, queryClient],
  );

  /** 行组件只拿得到演员本身, 这里转成身份动作要求的目标对象. */
  // identity 的 openXxx 依赖 mutation 实例, 每次渲染都换新引用; 经 ref 取最新值才能让行回调稳定.
  const identityRef = useLatestRef(identity);
  const renameActor = useCallback(
    (actor: ActorResponse) => identityRef.current.openRename({ id: actor.id, name: actor.name }),
    [identityRef],
  );
  const deleteActor = useCallback(
    (actor: ActorResponse) =>
      void identityRef.current.openDelete([{ id: actor.id, name: actor.name }]),
    [identityRef],
  );
  const mergeActor = useCallback(
    (actor: ActorResponse, ids: Set<number>) =>
      void identityRef.current.openMerge({ id: actor.id, name: actor.name }, ids),
    [identityRef],
  );
  const clearPersonRow = useCallback(
    (actor: ActorResponse) => void handleClearPerson([actor.id], { name: actor.name }),
    [handleClearPerson],
  );

  const effectiveSortBy = sortBy ?? "name";
  const effectiveOrder = order ?? "asc";
  const allSelected = isAllSelected(pageIds);
  const busy =
    batchScraping ||
    batchGendering ||
    batchClearing ||
    identity.busy ||
    batchTags.isPending ||
    batchFavorite.isPending;
  // 行内星标不并入 busy: 它只影响自身, 不应禁用批量区与其它行的动作.

  function handlePageChange(p: number) {
    clear();
    onPageChange(p);
  }

  function columnWidth(key: keyof typeof DEFAULT_COLUMN_WIDTHS): number {
    return effectiveWidth(key);
  }

  return (
    <>
      <ListToolbar
        totalPages={totalPages}
        page={page}
        onChange={handlePageChange}
        header={
          <SelectionBar count={selected.size} hint={t("manage.mergeGuide")}>
            <Menu shadow="md" position="bottom-start">
              <Menu.Target>
                <Button size="xs" variant="light" loading={busy}>
                  {t("actors.scrapeMissingOnPage")}
                </Button>
              </Menu.Target>
              <Menu.Dropdown>
                <Menu.Item onClick={() => void handleScrapeMissing(["metadata", "trans"])}>
                  <Text size="sm">{t("common:actions.scrapeNormal")}</Text>
                  <Text size="xs" c="dimmed">
                    {t("common:actions.scrapeNormalDesc")}
                  </Text>
                </Menu.Item>
                <Menu.Item onClick={() => void handleScrapeMissing([])}>
                  <Text size="sm">{t("common:actions.scrapeForce")}</Text>
                  <Text size="xs" c="dimmed">
                    {t("common:actions.scrapeForceDesc")}
                  </Text>
                </Menu.Item>
              </Menu.Dropdown>
            </Menu>
            <Menu shadow="md" position="bottom-start">
              <Menu.Target>
                <Button
                  size="xs"
                  variant="light"
                  leftSection={<IconRefresh size={14} />}
                  loading={busy}
                  disabled={selected.size === 0}
                >
                  {t("actions.batchScrape")}
                </Button>
              </Menu.Target>
              <Menu.Dropdown>
                <Menu.Item onClick={() => void handleBatchScrape(["metadata", "trans"])}>
                  <Text size="sm">{t("common:actions.scrapeNormal")}</Text>
                  <Text size="xs" c="dimmed">
                    {t("common:actions.scrapeNormalDesc")}
                  </Text>
                </Menu.Item>
                <Menu.Item onClick={() => void handleBatchScrape([])}>
                  <Text size="sm">{t("common:actions.scrapeForce")}</Text>
                  <Text size="xs" c="dimmed">
                    {t("common:actions.scrapeForceDesc")}
                  </Text>
                </Menu.Item>
              </Menu.Dropdown>
            </Menu>
            <Menu shadow="md" position="bottom-start">
              <Menu.Target>
                <Button
                  size="xs"
                  variant="light"
                  leftSection={<IconUser size={14} />}
                  loading={busy}
                  disabled={selected.size === 0}
                >
                  {t("actors.batchGender")}
                </Button>
              </Menu.Target>
              <Menu.Dropdown>
                {(["female", "male", "unknown"] as const).map((g) => (
                  <Menu.Item key={g} onClick={() => void handleBatchGender(g)}>
                    {t(GENDER_I18N_KEY[g])}
                  </Menu.Item>
                ))}
              </Menu.Dropdown>
            </Menu>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconTag size={14} />}
              loading={batchTags.isPending}
              disabled={selected.size === 0}
              onClick={() => setTagModalOpen(true)}
            >
              {t("detail.userTags")}
            </Button>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconStar size={14} />}
              loading={batchFavorite.isPending}
              disabled={selected.size === 0}
              onClick={() =>
                batchFavorite.mutate({ body: { ids: selectedIds, action: "favorite" } })
              }
            >
              {t("favorite.add")}
            </Button>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconStarOff size={14} />}
              loading={batchFavorite.isPending}
              disabled={selected.size === 0}
              onClick={() =>
                batchFavorite.mutate({ body: { ids: selectedIds, action: "unfavorite" } })
              }
            >
              {t("favorite.remove")}
            </Button>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconEraser size={14} />}
              loading={busy}
              disabled={selected.size === 0}
              onClick={() => void handleClearPerson(selectedIds, { clearSelection: true })}
            >
              {t("actors.batchClearPerson")}
            </Button>
            <Button
              size="xs"
              variant="light"
              color="red"
              leftSection={<IconTrash size={14} />}
              loading={identity.deletePending}
              disabled={selected.size === 0}
              onClick={() =>
                void identity.openDelete(
                  items
                    .filter((actor) => selected.has(actor.id))
                    .map(({ id, name }) => ({ id, name })),
                )
              }
            >
              {t("common:actions.delete")}
            </Button>
          </SelectionBar>
        }
        trailing={
          <FacetRulesPanel
            kind={kind}
            onDeleteRules={identity.deleteRules}
            deleting={identity.deleteRulePending}
            deletedTick={identity.rulesDeletedTick}
          />
        }
      >
        <Table
          stickyHeader
          highlightOnHover
          verticalSpacing="sm"
          layout="fixed"
          w="100%"
          className={classes.table}
        >
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36}>
                <Checkbox checked={allSelected} onChange={() => toggleAll(pageIds)} />
              </Table.Th>
              <Table.Th w={48} visibleFrom={PHOTO_VISIBLE_FROM} />
              <SortableTh
                field="name"
                label={t(SORT_COLUMN_I18N_KEY.name)}
                sortBy={effectiveSortBy}
                order={effectiveOrder}
                onSort={onSort}
                w={columnWidth("name")}
                resizeHandle={getResizeHandleProps("name")}
              />
              <ResizableTh w={columnWidth("gender")} resizeHandle={getResizeHandleProps("gender")}>
                {t("browse.person.gender")}
              </ResizableTh>
              {SORTABLE_COLUMNS.filter((f) => f !== "name").map((field) => (
                <SortableTh
                  key={field}
                  field={field}
                  label={t(SORT_COLUMN_I18N_KEY[field])}
                  sortBy={effectiveSortBy}
                  order={effectiveOrder}
                  onSort={onSort}
                  w={columnWidth(field)}
                  visibleFrom={COLUMN_VISIBLE_FROM[field]}
                  resizeHandle={getResizeHandleProps(field)}
                />
              ))}
              <Table.Th ta="right" className={classes.actionsColumn}>
                {t("columns.actions")}
              </Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {items.map((actor) => (
              <ActorTableRow
                key={actor.id}
                actor={actor}
                selected={selected.has(actor.id)}
                selectedSet={selected}
                favoritePending={favoritePendingIds.has(actor.id)}
                mergePending={identity.mergePending}
                clearing={batchClearing}
                onToggleOne={toggleOne}
                onToggleFavorite={toggleFavorite}
                onRenameActor={renameActor}
                onMergeActor={mergeActor}
                onClearPerson={clearPersonRow}
                onDeleteActor={deleteActor}
              />
            ))}
            {isLoading &&
              items.length === 0 &&
              Array.from({ length: 8 }, (_, i) => (
                <Table.Tr key={`sk-${i}`}>
                  <Table.Td>
                    <Skeleton h={16} w={16} />
                  </Table.Td>
                  <Table.Td visibleFrom={PHOTO_VISIBLE_FROM}>
                    <Skeleton h={40} w={40} radius="sm" />
                  </Table.Td>
                  <Table.Td>
                    <Skeleton h={14} w="80%" />
                  </Table.Td>
                  <Table.Td>
                    <Skeleton h={14} w={48} />
                  </Table.Td>
                  {SORTABLE_COLUMNS.filter((f) => f !== "name").map((field) => (
                    <Table.Td key={field} visibleFrom={COLUMN_VISIBLE_FROM[field]}>
                      <Skeleton h={14} w="60%" />
                    </Table.Td>
                  ))}
                  <Table.Td />
                </Table.Tr>
              ))}
          </Table.Tbody>
        </Table>

        {!isLoading && items.length === 0 && (
          <Text c="dimmed" size="sm" ta="center" py="xl">
            {t("common:status.empty")}
          </Text>
        )}
      </ListToolbar>

      <Modal
        opened={tagModalOpen}
        onClose={() => setTagModalOpen(false)}
        title={t("detail.userTags")}
        centered
      >
        <Stack gap="md">
          <MultiSelect
            data={tagOptions}
            value={tagIds}
            onChange={setTagIds}
            searchable
            placeholder={t("detail.selectUserTag")}
          />
          <Group justify="flex-end">
            <Button
              variant="light"
              disabled={tagIds.length === 0}
              loading={batchTags.isPending}
              onClick={() =>
                batchTags.mutate({
                  body: {
                    ids: selectedIds,
                    user_tag_ids: tagIds.map(Number),
                    action: "attach",
                  },
                })
              }
            >
              {t("common:actions.add")}
            </Button>
            <Button
              variant="light"
              color="red"
              disabled={tagIds.length === 0}
              loading={batchTags.isPending}
              onClick={() =>
                batchTags.mutate({
                  body: {
                    ids: selectedIds,
                    user_tag_ids: tagIds.map(Number),
                    action: "detach",
                  },
                })
              }
            >
              {t("common:actions.remove")}
            </Button>
          </Group>
        </Stack>
      </Modal>

      <Modal
        opened={identity.renameTarget != null}
        onClose={identity.closeRename}
        title={t("common:actions.edit")}
        centered
      >
        <Stack>
          <TextInput
            value={identity.renameValue}
            onChange={(e) => identity.setRenameValue(e.currentTarget.value)}
          />
          <Button loading={identity.renamePending} onClick={identity.submitRename}>
            {t("common:actions.save")}
          </Button>
        </Stack>
      </Modal>
    </>
  );
}
