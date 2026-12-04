import { useQuery } from "@tanstack/react-query";
import { getFacetOptions } from "@/client/@tanstack/react-query.gen";
import type { FacetKind } from "@/client/types.gen";
import {
  BrowseFilterChip,
  BrowseFilterGroup,
  type FilterMatchMode,
} from "@/components/common/browse-filter-summary";
import { FACET_KIND_COLOR } from "@/lib/facets";
import { FacetBadge } from "./facet-badge";

function AppliedFacet({
  kind,
  id,
  onRemove,
}: {
  kind: FacetKind;
  id: number;
  onRemove: () => void;
}) {
  const { data } = useQuery(getFacetOptions({ path: { kind, facet_id: id } }));
  const label = data?.name ?? "#" + id;
  return (
    <BrowseFilterChip
      label={label}
      badge={<FacetBadge kind={kind} id={id} name={label} />}
      onRemove={onRemove}
    />
  );
}

export function BrowseAppliedFacetGroup({
  kind,
  ids,
  label,
  match,
  onRemove,
  onRemoveAll,
}: {
  kind: FacetKind;
  ids: readonly number[];
  label: string;
  match?: FilterMatchMode;
  onRemove: (id: number) => void;
  onRemoveAll: () => void;
}) {
  const firstId = ids[0];
  const { data } = useQuery({
    ...getFacetOptions({ path: { kind, facet_id: firstId ?? 0 } }),
    enabled: firstId != null,
  });
  if (firstId == null) return null;
  return (
    <BrowseFilterGroup
      label={label}
      color={FACET_KIND_COLOR[kind]}
      match={match}
      preview={data?.name ?? "#" + firstId}
      count={ids.length}
      onRemove={onRemoveAll}
    >
      {ids.map((id) => (
        <AppliedFacet key={id} kind={kind} id={id} onRemove={() => onRemove(id)} />
      ))}
    </BrowseFilterGroup>
  );
}
