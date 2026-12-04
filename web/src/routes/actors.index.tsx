import { type MantineColor, SegmentedControl, Text, TextInput, Title } from "@mantine/core";
import { IconFilter, IconSearch } from "@tabler/icons-react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import type { ParseKeys } from "i18next";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { listActorsInfiniteOptions, listActorsOptions } from "@/client/@tanstack/react-query.gen";
import type { ActorGender, ActorSortField } from "@/client/types.gen";
import { BrowseFilterChip, BrowseFilterSummary } from "@/components/common/browse-filter-summary";
import { BrowsePageShell } from "@/components/common/browse-page-shell";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { InfiniteScrollSentinel } from "@/components/common/infinite-scroll-sentinel";
import { ListDefaultActions } from "@/components/common/list-default-actions";
import { PageSizeSelect } from "@/components/common/page-size-select";
import { SortMenu } from "@/components/common/sort-menu";
import { ActorFilterControls } from "@/components/media/actor-filter-controls";
import { ActorGrid } from "@/components/media/actor-grid";
import { ActorTable } from "@/components/media/actor-table";
import { BrowseAppliedFacetGroup } from "@/components/media/browse-applied-facet-group";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";
import { useResettingState } from "@/hooks/use-resetting-state";
import {
  ACTOR_GENDERS,
  ACTOR_RANGE_FILTERS,
  type ActorFilterKey,
  type ActorFilterPatch,
  type ActorRangeFilter,
  actorFilterValuesFromSearch,
  actorListQueryFromSearch,
  actorsBrowseSearchSchema,
  clearActorBrowseFilters,
  clearActorFilterKeys,
  DEFAULT_ACTOR_GENDER_FILTER,
  formatActorRangeChip,
  hasActiveActorFilters,
  hasNonDefaultActorFilters,
  mergeActorFilterPatch,
  normalizeActorUserTagFilter,
  rangeValue,
} from "@/lib/actors/browse";
import { exhaustiveRecord } from "@/lib/exhaustive";
import { ACTOR_SORT_FIELDS } from "@/lib/exhaustive-maps";
import { BROWSE_GC_TIME, GRID_PREFETCH_MARGIN, nextOffsetPageParam } from "@/lib/infinite-list";
import { actorListDefaults } from "@/lib/nav-defaults";
import { useUIStore } from "@/stores/ui";

const ACTOR_SORT_I18N_KEY = exhaustiveRecord<ActorSortField>()({
  name: "manage.name",
  count: "manage.count",
  updated_at: "columns.updated",
  has_image: "actors.hasImage",
  birthday: "browse.person.birthday",
  height: "browse.person.height",
  bust: "browse.person.bust",
  waist: "browse.person.waist",
  hip: "browse.person.hip",
  cup: "browse.person.cup",
} as const satisfies Record<ActorSortField, ParseKeys<"metadata">>);

const GENDER_I18N = {
  female: "browse.person.genderFemale",
  male: "browse.person.genderMale",
  unknown: "browse.person.genderUnknown",
} as const satisfies Record<ActorGender, ParseKeys<"metadata">>;

const ACTOR_RANGE_COLOR = {
  birthday_min: "gray",
  height_min: "indigo",
  cup_min: "violet",
  bust_min: "pink",
  waist_min: "teal",
  hip_min: "lime",
} satisfies Record<ActorRangeFilter["min"], MantineColor>;

export const Route = createFileRoute("/actors/")({
  validateSearch: actorsBrowseSearchSchema.transform(normalizeActorUserTagFilter),
  search: {
    middlewares: [
      ({ search, next }) => normalizeActorUserTagFilter(next(search)),
      stripSearchParams({
        view: "grid",
        page: 1,
        sort_by: "count",
        order: "desc",
        gender: [...DEFAULT_ACTOR_GENDER_FILTER],
      }),
    ],
  },
  component: ActorsIndexPage,
});

/** 头像墙每批条数 - 与片库 grid 一样固定 chunk, 不暴露页大小控件. */
const GRID_CHUNK = 30;

function ActorsIndexPage() {
  const search = Route.useSearch();
  const navigate = Route.useNavigate();
  const { t } = useTranslation(["metadata", "common", "savedQueries"]);
  const listLimit = useUIStore((s) => s.pageSizes.actorsList);

  const filters = actorFilterValuesFromSearch(search);
  const hasActorFilters = hasActiveActorFilters(filters);
  const hasActiveFilters = hasActorFilters || search.saved_query_id != null || Boolean(search.q);
  const hasNonDefaultFilters =
    (hasActorFilters && hasNonDefaultActorFilters(filters)) || search.saved_query_id != null;

  const [filterReset, setFilterReset] = useState(0);
  const [searchInput, setSearchInput] = useResettingState(() => search.q ?? "", search.q);
  const hasFiltersToClear = hasActiveFilters || Boolean(searchInput);
  const [initialAdvancedOpen] = useState(hasNonDefaultFilters);
  const advancedOpen = useUIStore((s) => s.browseFilterOpen.actors) ?? initialAdvancedOpen;
  const setBrowseFilterOpen = useUIStore((s) => s.setBrowseFilterOpen);
  const narrowViewport = useNarrowViewport("md");
  const debounceRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(debounceRef.current), []);

  const isList = search.view === "list";
  const offset = (search.page - 1) * listLimit;
  const listQueryParams = actorListQueryFromSearch(search);

  // list 仅 list 视图订阅; grid 不再并行预热, 避免和无限滚动/头像抢连接.
  const listQuery = useQuery({
    ...listActorsOptions({
      query: {
        ...listQueryParams,
        offset,
        limit: listLimit,
      },
    }),
    enabled: isList,
  });

  const gridQuery = useInfiniteQuery({
    ...listActorsInfiniteOptions({
      query: {
        ...listQueryParams,
        limit: GRID_CHUNK,
      },
    }),
    enabled: !isList,
    initialPageParam: 0,
    getNextPageParam: nextOffsetPageParam,
    gcTime: BROWSE_GC_TIME,
  });

  const listItems = listQuery.data?.items ?? [];
  const listTotal = listQuery.data?.total ?? 0;
  const gridItems = useMemo(
    () => gridQuery.data?.pages.flatMap((p) => p.items) ?? [],
    [gridQuery.data],
  );
  const gridTotal = gridQuery.data?.pages[0]?.total ?? 0;
  const total = isList ? listTotal : gridTotal;

  function handleSearchChange(v: string) {
    setSearchInput(v);
    clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      debounceRef.current = undefined;
      void navigate({
        search: (prev) => ({ ...prev, q: v || undefined, page: 1 }),
      });
    }, 300);
  }

  function resetSearchInput() {
    clearTimeout(debounceRef.current);
    debounceRef.current = undefined;
    setSearchInput("");
  }

  function clearSearch() {
    resetSearchInput();
    void navigate({ search: (prev) => ({ ...prev, q: undefined, page: 1 }) });
  }

  function clearFilters() {
    resetSearchInput();
    setFilterReset((key) => key + 1);
    void navigate({ search: clearActorBrowseFilters });
  }

  function onSort(field: ActorSortField) {
    void navigate({
      search: (prev) => {
        if (prev.sort_by === field) {
          const nextOrder = prev.order === "asc" ? "desc" : "asc";
          return { ...prev, sort_by: field, order: nextOrder, page: 1 };
        }
        return {
          ...prev,
          sort_by: field,
          order:
            field === "count" || field === "has_image" || field === "updated_at" ? "desc" : "asc",
          page: 1,
        };
      },
    });
  }

  function applyFilterPatch(patch: ActorFilterPatch) {
    void navigate({
      search: (prev) => mergeActorFilterPatch(prev, patch),
    });
  }

  function clearFilterKeys(keys: readonly ActorFilterKey[]) {
    void navigate({
      search: (prev) => clearActorFilterKeys(prev, keys),
    });
  }

  return (
    <BrowsePageShell
      fill={isList}
      title={<Title order={2}>{t("actors.title")}</Title>}
      actions={<ListDefaultActions update={{ key: "actors", value: actorListDefaults(search) }} />}
      viewSwitch={
        <SegmentedControl
          value={search.view}
          onChange={(v) =>
            void navigate({
              search: (prev) => ({
                ...prev,
                view: v === "list" ? "list" : "grid",
                page: 1,
              }),
            })
          }
          data={[
            { value: "grid", label: t("view.grid") },
            { value: "list", label: t("view.list") },
          ]}
        />
      }
      summary={
        <Text size="sm" c="dimmed">
          {t("common:pagination.totalItems", { count: total })}
        </Text>
      }
      search={
        <TextInput
          value={searchInput}
          onChange={(e) => handleSearchChange(e.currentTarget.value)}
          placeholder={t("actors.searchPlaceholder")}
          leftSection={<IconSearch size={16} />}
          w="100%"
        />
      }
      extras={
        <>
          {/* 窄屏的筛选在底部面板里常驻展开, 该开关只在宽屏有意义. */}
          {narrowViewport ? null : (
            <HintedActionIcon
              variant={advancedOpen || hasNonDefaultFilters ? "filled" : "default"}
              size={36}
              aria-expanded={advancedOpen}
              onClick={() => setBrowseFilterOpen("actors", !advancedOpen)}
              label={t("search.advanced")}
            >
              <IconFilter size={16} />
            </HintedActionIcon>
          )}
          {!isList && (
            <SortMenu
              options={ACTOR_SORT_FIELDS.map((f) => ({
                value: f,
                label: t(ACTOR_SORT_I18N_KEY[f]),
              }))}
              sortBy={search.sort_by}
              order={search.order}
              defaultSortBy="count"
              defaultOrder="desc"
              onChange={(nextSortBy, nextOrder) =>
                void navigate({
                  search: (prev) => ({
                    ...prev,
                    sort_by: nextSortBy,
                    order: nextOrder,
                    page: 1,
                  }),
                })
              }
            />
          )}
        </>
      }
      pageSize={
        isList ? (
          <PageSizeSelect
            sizeKey="actorsList"
            onChanged={() => void navigate({ search: (prev) => ({ ...prev, page: 1 }) })}
          />
        ) : undefined
      }
      filterPanel={
        <ActorFilterControls
          key={filterReset}
          opened={narrowViewport || advancedOpen}
          filters={filters}
          onChange={applyFilterPatch}
        />
      }
      onClearFilters={hasFiltersToClear ? clearFilters : undefined}
    >
      {hasFiltersToClear && (
        <BrowseFilterSummary onClear={clearFilters}>
          {search.q && (
            <BrowseFilterChip
              label={`${t("search.keyword")}: ${search.q}`}
              onRemove={clearSearch}
            />
          )}
          {search.saved_query_id != null && (
            <BrowseFilterChip
              color="violet"
              label={`${t("common:nav.savedQueries")}: #${search.saved_query_id}`}
              onRemove={() =>
                void navigate({
                  search: (prev) => ({ ...prev, saved_query_id: undefined, page: 1 }),
                })
              }
              href={`/saved-queries/${search.saved_query_id}`}
              linkLabel={t("savedQueries:openData")}
            />
          )}
          {ACTOR_GENDERS.filter((g) => filters.gender.includes(g)).map((g) => (
            <BrowseFilterChip
              key={g}
              color="grape"
              label={t(GENDER_I18N[g])}
              onRemove={() => applyFilterPatch({ gender: filters.gender.filter((x) => x !== g) })}
            />
          ))}
          {filters.has_person != null && (
            <BrowseFilterChip
              color="cyan"
              label={
                filters.has_person === "true"
                  ? t("actors.filterHasPerson")
                  : t("actors.filterNoPerson")
              }
              onRemove={() => applyFilterPatch({ has_person: undefined })}
            />
          )}
          {filters.has_image != null && (
            <BrowseFilterChip
              color="blue"
              label={
                filters.has_image === "true"
                  ? t("actors.filterHasImage")
                  : t("actors.filterNoImage")
              }
              onRemove={() => applyFilterPatch({ has_image: undefined })}
            />
          )}
          {!!filters.user_tag_id?.length && (
            <BrowseAppliedFacetGroup
              kind="user_tag"
              ids={filters.user_tag_id}
              label={t("detail.userTags")}
              match={filters.user_tag_id.length > 1 ? (filters.user_tag_match ?? "all") : undefined}
              onRemoveAll={() => applyFilterPatch({ user_tag_id: undefined })}
              onRemove={(id) =>
                void navigate({
                  search: (prev) =>
                    mergeActorFilterPatch(prev, {
                      user_tag_id: prev.user_tag_id?.filter((tagId) => tagId !== id),
                    }),
                })
              }
            />
          )}
          {ACTOR_RANGE_FILTERS.map((range) => {
            const min = rangeValue(filters, range.min);
            const max = rangeValue(filters, range.max);
            if (min == null && max == null) return null;
            return (
              <BrowseFilterChip
                key={range.min}
                color={ACTOR_RANGE_COLOR[range.min]}
                label={formatActorRangeChip(t(range.labelKey), min, max)}
                onRemove={() => clearFilterKeys([range.min, range.max])}
              />
            );
          })}
          {filters.birthplace != null && (
            <BrowseFilterChip
              color="orange"
              label={`${t("browse.person.birthplace")}: ${filters.birthplace}`}
              onRemove={() => clearFilterKeys(["birthplace"])}
            />
          )}
        </BrowseFilterSummary>
      )}
      {isList ? (
        <ActorTable
          selectionScope={JSON.stringify(listQueryParams)}
          items={listItems}
          isLoading={listQuery.isLoading}
          total={listTotal}
          page={search.page}
          sortBy={search.sort_by}
          order={search.order}
          onPageChange={(page) => void navigate({ search: (prev) => ({ ...prev, page }) })}
          onSort={onSort}
        />
      ) : (
        <>
          <ActorGrid
            items={gridItems}
            loading={gridQuery.isLoading && gridItems.length === 0}
            emptyMessage={t("actors.empty")}
          />
          {gridItems.length > 0 && (
            <InfiniteScrollSentinel
              hasNextPage={Boolean(gridQuery.hasNextPage)}
              isFetchingNextPage={gridQuery.isFetchingNextPage}
              fetchNextPage={gridQuery.fetchNextPage}
              prefetchMargin={GRID_PREFETCH_MARGIN}
              loadedCount={gridItems.length}
              loadedLabel={t("common:pagination.loadedOfTotal", {
                loaded: gridItems.length,
                total: gridTotal,
              })}
            />
          )}
        </>
      )}
    </BrowsePageShell>
  );
}
