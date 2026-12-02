import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Checkbox,
  Group,
  Menu,
  Modal,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import {
  IconArrowMerge,
  IconDots,
  IconPencil,
  IconPlus,
  IconStar,
  IconTrash,
} from "@tabler/icons-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { memo, useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  batchFacetsMutation,
  createUserTagsMutation,
  getFacetQueryKey,
  listFacetsQueryKey,
} from "@/client/@tanstack/react-query.gen";
import type { FacetKind, FacetResponse, FacetSortField, SortOrder } from "@/client/types.gen";
import { FacetFavoriteStar } from "./facet-favorite-star";
import { FacetRulesPanel } from "./facet-rules-panel";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { ListToolbar } from "@/components/common/list-toolbar";
import { SelectionBar } from "@/components/common/selection-bar";
import { SortableTh } from "@/components/common/sortable-th";
import { useFacetIdentityActions } from "@/hooks/use-facet-identity-actions";
import { useLatestRef } from "@/hooks/use-latest-ref";
import { useIdSelection } from "@/hooks/use-id-selection";
import { extractErrorMessage } from "@/lib/api-error";
import { isOneOf } from "@/lib/exhaustive";
import { FAVORITE_FACET_KINDS } from "@/lib/exhaustive-maps";
import { useUIStore } from "@/stores/ui";
import classes from "./catalog-facet-table.module.css";

/**
 * 单行. 收藏切换后列表重新取数, 未变行因 structuralSharing 保持对象引用, memo 后只重绘被点的那行.
 */
interface CatalogFacetRowProps {
  facet: FacetResponse;
  kind: FacetKind;
  isFavoriteKind: boolean;
  selected: boolean;
  selectedSet: Set<number>;
  onToggleOne: (id: number) => void;
  onRename: (facet: FacetResponse) => void;
  onMerge: (facet: FacetResponse, ids: Set<number>) => void;
  onDelete: (facet: FacetResponse) => void;
}

const CatalogFacetRow = memo(function CatalogFacetRow({
  facet,
  kind,
  isFavoriteKind,
  selected,
  selectedSet,
  onToggleOne,
  onRename,
  onMerge,
  onDelete,
}: CatalogFacetRowProps) {
  const { t } = useTranslation(["metadata", "common"]);
  return (
    <Table.Tr key={facet.id}>
      <Table.Td>
        <Checkbox checked={selected} onChange={() => onToggleOne(facet.id)} />
      </Table.Td>
      <Table.Td>
        <Link
          to="/catalog/$kind/$facetId"
          params={{ kind, facetId: String(facet.id) }}
          style={{ textDecoration: "none", color: "inherit" }}
        >
          <Text span c="brand" style={{ cursor: "pointer" }}>
            {facet.name}
          </Text>
        </Link>
      </Table.Td>
      <Table.Td>
        <Badge variant="light">{facet.count}</Badge>
      </Table.Td>
      <Table.Td>
        {/* 窄屏动作列只容得下一个按钮, 其余动作移入菜单. */}
        <Group gap={4} justify="flex-end" wrap="nowrap" visibleFrom="sm">
          {isFavoriteKind && (
            <FacetFavoriteStar kind={kind} facetId={facet.id} isFavorite={facet.is_favorite} />
          )}
          <HintedActionIcon
            variant="subtle"
            label={t("common:actions.edit")}
            onClick={() => onRename(facet)}
          >
            <IconPencil size={16} />
          </HintedActionIcon>
          <HintedActionIcon
            variant="subtle"
            label={t("manage.merge")}
            onClick={() => void onMerge(facet, selectedSet)}
          >
            <IconArrowMerge size={16} />
          </HintedActionIcon>
          <HintedActionIcon
            variant="subtle"
            color="red"
            label={t("common:actions.delete")}
            onClick={() => void onDelete(facet)}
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
              <Menu.Item leftSection={<IconPencil size={14} />} onClick={() => onRename(facet)}>
                {t("common:actions.edit")}
              </Menu.Item>
              <Menu.Item
                leftSection={<IconArrowMerge size={14} />}
                onClick={() => void onMerge(facet, selectedSet)}
              >
                {t("manage.merge")}
              </Menu.Item>
              <Menu.Divider />
              <Menu.Item
                color="red"
                leftSection={<IconTrash size={14} />}
                onClick={() => void onDelete(facet)}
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

export interface CatalogFacetTableProps {
  kind: FacetKind;
  items: FacetResponse[];
  isLoading: boolean;
  total: number;
  page: number;
  sortBy: FacetSortField | undefined;
  order: SortOrder | undefined;
  /** 可见集合的标识; 变化时清空多选. 见 useIdSelection. */
  selectionScope: string;
  onPageChange: (page: number) => void;
  onSort: (field: FacetSortField) => void;
}

export function CatalogFacetTable({
  kind,
  items,
  isLoading,
  total,
  page,
  sortBy,
  order,
  selectionScope,
  onPageChange,
  onSort,
}: CatalogFacetTableProps) {
  const { t } = useTranslation(["metadata", "common", "library"]);
  const limit = useUIStore((s) => s.pageSizes.catalogList);
  const queryClient = useQueryClient();
  const pageIds = items.map((i) => i.id);

  const { selected, selectedIds, toggleOne, toggleAll, isAllSelected, clear } = useIdSelection(
    `${selectionScope}:${limit}`,
  );
  const identity = useFacetIdentityActions({
    kind,
    listQueryKey: listFacetsQueryKey({ path: { kind } }),
    onMerged: clear,
    onDeleted: clear,
  });
  const { isUserTag } = identity;
  // 收藏只在支持该分类的 kind 上渲染; 窄屏动作列只容得下一个按钮, 收藏改在详情页标题行.
  const isFavoriteKind = isOneOf(FAVORITE_FACET_KINDS, kind);

  const [newTagName, setNewTagName] = useState("");

  const createMutation = useMutation({
    ...createUserTagsMutation(),
    onSuccess: (res) => {
      // 名称已存在时端点复用原行而不报错, 说「已创建」不成立
      notifications.show({
        message:
          res.created > 0 ? t("common:toast.userTagCreated") : t("common:toast.userTagExists"),
        color: "blue",
      });
      setNewTagName("");
      identity.invalidate();
    },
    onError: (err) =>
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      }),
  });

  // 批量收藏是整体赋值: 已处于目标取值的条目不动, 界面因此不做逐项取反.
  const favoriteMutation = useMutation({
    ...batchFacetsMutation(),
    onSuccess: (res, variables) => {
      notifications.show({
        message: t("favorite.batchUpdated", { count: res.changed }),
        color: "blue",
      });
      // 前缀失效覆盖该 kind 的任意筛选组合; 详情页读单个分类, 只失效列表会让自身不刷新.
      void queryClient.invalidateQueries({ queryKey: [{ _id: "listFacets" }] });
      for (const facetId of variables.body.facet_ids) {
        void queryClient.invalidateQueries({
          queryKey: getFacetQueryKey({ path: { kind, facet_id: facetId } }),
        });
      }
      clear();
    },
    onError: (err) =>
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      }),
  });

  const totalPages = Math.max(1, Math.ceil(total / limit));
  /** 行组件只拿得到分类本身, 这里转成身份动作要求的目标对象. identity 的方法随 mutation 换新, 经 ref 取最新值才能让行回调稳定. */
  const identityRef = useLatestRef(identity);
  const renameFacet = useCallback(
    (facet: FacetResponse) => identityRef.current.openRename({ id: facet.id, name: facet.name }),
    [identityRef],
  );
  const deleteFacet = useCallback(
    (facet: FacetResponse) =>
      void identityRef.current.openDelete([{ id: facet.id, name: facet.name }]),
    [identityRef],
  );
  const mergeFacet = useCallback(
    (facet: FacetResponse, ids: Set<number>) =>
      void identityRef.current.openMerge({ id: facet.id, name: facet.name }, ids),
    [identityRef],
  );

  const effectiveSortBy = sortBy ?? "name";
  const effectiveOrder = order ?? "asc";
  const allSelected = isAllSelected(pageIds);

  function handlePageChange(p: number) {
    clear();
    onPageChange(p);
  }

  return (
    <>
      <ListToolbar
        totalPages={totalPages}
        page={page}
        onChange={handlePageChange}
        header={
          <Stack gap="sm">
            {isUserTag && (
              <Group gap="xs">
                <TextInput
                  value={newTagName}
                  onChange={(e) => setNewTagName(e.currentTarget.value)}
                  placeholder={t("detail.newUserTagPlaceholder")}
                  size="sm"
                  maw={280}
                />
                <Button
                  size="sm"
                  leftSection={<IconPlus size={14} />}
                  disabled={!newTagName.trim()}
                  loading={createMutation.isPending}
                  onClick={() => createMutation.mutate({ body: { names: [newTagName.trim()] } })}
                >
                  {t("common:actions.add")}
                </Button>
              </Group>
            )}
            <SelectionBar count={selected.size} hint={t("manage.mergeGuide")}>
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
                      .filter((facet) => selected.has(facet.id))
                      .map(({ id, name }) => ({ id, name })),
                  )
                }
              >
                {t("common:actions.delete")}
              </Button>
              {/* 不支持收藏的 kind 不渲染这两个动作: 端点对它们一律返回 400. */}
              {isFavoriteKind && (
                <>
                  <Button
                    size="xs"
                    variant="light"
                    leftSection={<IconStar size={14} />}
                    loading={favoriteMutation.isPending}
                    disabled={selected.size === 0}
                    onClick={() =>
                      favoriteMutation.mutate({
                        path: { kind },
                        body: { facet_ids: selectedIds, action: "favorite" },
                      })
                    }
                  >
                    {t("favorite.add")}
                  </Button>
                  <Button
                    size="xs"
                    variant="light"
                    leftSection={<IconStar size={14} />}
                    loading={favoriteMutation.isPending}
                    disabled={selected.size === 0}
                    onClick={() =>
                      favoriteMutation.mutate({
                        path: { kind },
                        body: { facet_ids: selectedIds, action: "unfavorite" },
                      })
                    }
                  >
                    {t("favorite.remove")}
                  </Button>
                </>
              )}
            </SelectionBar>
          </Stack>
        }
        trailing={
          !isUserTag ? (
            <FacetRulesPanel
              kind={kind}
              onDeleteRules={identity.deleteRules}
              deleting={identity.deleteRulePending}
              deletedTick={identity.rulesDeletedTick}
            />
          ) : undefined
        }
      >
        <Table stickyHeader highlightOnHover verticalSpacing="sm" className={classes.table}>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={36}>
                <Checkbox checked={allSelected} onChange={() => toggleAll(pageIds)} />
              </Table.Th>
              <SortableTh
                field="name"
                label={t("manage.name")}
                sortBy={effectiveSortBy}
                order={effectiveOrder}
                onSort={onSort}
              />
              <SortableTh
                field="count"
                label={t("manage.count")}
                sortBy={effectiveSortBy}
                order={effectiveOrder}
                onSort={onSort}
                w={100}
              />
              <Table.Th ta="right" className={classes.actionsColumn}>
                {t("columns.actions")}
              </Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {items.map((facet) => (
              <CatalogFacetRow
                key={facet.id}
                facet={facet}
                kind={kind}
                isFavoriteKind={isFavoriteKind}
                selected={selected.has(facet.id)}
                selectedSet={selected}
                onToggleOne={toggleOne}
                onRename={renameFacet}
                onMerge={mergeFacet}
                onDelete={deleteFacet}
              />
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
        opened={identity.renameTarget != null}
        onClose={identity.closeRename}
        title={t("common:actions.edit")}
        centered
      >
        <Stack gap="md">
          <TextInput
            value={identity.renameValue}
            onChange={(e) => identity.setRenameValue(e.currentTarget.value)}
          />
          <Group justify="flex-end">
            <Button variant="default" onClick={identity.closeRename}>
              {t("common:actions.cancel")}
            </Button>
            <Button
              loading={identity.renamePending}
              disabled={!identity.renameValue.trim()}
              onClick={identity.submitRename}
            >
              {t("common:actions.save")}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}
