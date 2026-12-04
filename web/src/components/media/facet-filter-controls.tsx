import { Input } from "@mantine/core";
import { IconMovie, IconTags } from "@tabler/icons-react";
import { useTranslation } from "react-i18next";
import type {
  ContentType,
  FacetKind,
  LibraryResponse,
  MetadataMatchGroup,
  Mosaic,
} from "@/client/types.gen";
import { BrowseFilterPanel, BrowseFilterSection } from "@/components/common/browse-filter-panel";
import { EnumToggle } from "@/components/common/enum-toggle";
import { TriStateSegment } from "@/components/common/tri-state-segment";
import { CONTENT_TYPES, FACET_KINDS, FILE_DEFINITIONS, MOSAICS } from "@/lib/exhaustive-maps";
import { facetIdsOf, type FacetFilters } from "@/lib/facets";
import { isMetadataMatchKind } from "@/lib/media/browse";
import { BrowseFacetPicker } from "./browse-facet-picker";
import classes from "./facet-filter-controls.module.css";

/** URL / 控件用的三态; null = 不限. */
export type HasFilesFilter = boolean | null;

export type FilePhaseFilters = {
  has_subtitle: HasFilesFilter;
  uncensored: HasFilesFilter;
  mosaic: Mosaic | null;
  definition: (typeof FILE_DEFINITIONS)[number] | null;
  content_type: ContentType | null;
};

interface FacetFilterControlsProps {
  /** 是否展开高级筛选表单. */
  opened: boolean;
  /** 当前已激活的过滤参数; 已选同一实体时禁用对应选项. */
  filters: FacetFilters;
  matchAny: MetadataMatchGroup[] | undefined;
  onMatchChange: (kind: MetadataMatchGroup, matchAny: boolean) => void;
  onFacetChange: (kind: FacetKind, ids: number[]) => void;
  /** 当前媒体库筛选; 空数组 = 全部. */
  libraryIds: number[];
  libraries: LibraryResponse[];
  onLibrariesChange: (ids: number[]) => void;
  /** 当前关联文件筛选; null = 不限. */
  hasFiles: HasFilesFilter;
  onHasFilesChange: (value: HasFilesFilter) => void;
  /** 片库级 VR 判定 (来自标签), 与文件相位无关. */
  vr: HasFilesFilter;
  onVrChange: (value: HasFilesFilter) => void;
  filePhase: FilePhaseFilters;
  onFilePhaseChange: (value: FilePhaseFilters) => void;
}

function BooleanFilter({
  label,
  value,
  onChange,
}: {
  label: string;
  value: HasFilesFilter;
  onChange: (value: HasFilesFilter) => void;
}) {
  const { t } = useTranslation("metadata");
  return (
    <TriStateSegment
      label={label}
      value={value === null ? undefined : value ? "true" : "false"}
      anyLabel={t("search.any")}
      yesLabel={t("search.yes")}
      noLabel={t("search.no")}
      onChange={(next) => onChange(next === undefined ? null : next === "true")}
    />
  );
}

function EnumFilter<T extends string>({
  label,
  options,
  getLabel,
  value,
  onChange,
}: {
  label: string;
  options: readonly T[];
  getLabel: (option: T) => string;
  value: T | null;
  onChange: (value: T | null) => void;
}) {
  const { t } = useTranslation("metadata");
  return (
    <Input.Wrapper label={label} size="sm" maw="100%">
      <EnumToggle<T | "any">
        ariaLabel={label}
        options={["any", ...options]}
        value={value ?? "any"}
        getLabel={(option) => (option === "any" ? t("search.any") : getLabel(option))}
        onChange={(option) => onChange(option === "any" ? null : option)}
      />
    </Input.Wrapper>
  );
}

export function FacetFilterControls({
  opened,
  filters,
  matchAny,
  onMatchChange,
  onFacetChange,
  libraryIds,
  libraries,
  onLibrariesChange,
  hasFiles,
  onHasFilesChange,
  vr,
  onVrChange,
  filePhase,
  onFilePhaseChange,
}: FacetFilterControlsProps) {
  const { t } = useTranslation("metadata");

  return (
    <BrowseFilterPanel opened={opened}>
      <BrowseFilterSection label={t("search.facetSection")} icon={<IconTags size={16} />}>
        <div className={classes.facetGrid}>
          {FACET_KINDS.map((kind) => (
            <BrowseFacetPicker
              key={kind}
              kind={kind}
              label={t(`browse.kinds.${kind}`)}
              ids={facetIdsOf(filters, kind)}
              enabled={opened}
              onChange={(ids) => onFacetChange(kind, ids)}
              match={
                isMetadataMatchKind(kind)
                  ? {
                      any: matchAny?.includes(kind) ?? false,
                      onChange: (any) => onMatchChange(kind, any),
                    }
                  : undefined
              }
            />
          ))}
          <BrowseFacetPicker
            options={libraries}
            label={t("search.library")}
            ids={libraryIds}
            enabled={opened}
            onChange={onLibrariesChange}
          />
        </div>
      </BrowseFilterSection>
      <BrowseFilterSection label={t("search.filmFilesSection")} icon={<IconMovie size={16} />}>
        <div className={classes.compactFields}>
          <BooleanFilter
            label={t("search.hasFiles")}
            value={hasFiles}
            onChange={onHasFilesChange}
          />
          <BooleanFilter label={t("search.vr")} value={vr} onChange={onVrChange} />
          <BooleanFilter
            label={t("search.hasSubtitle")}
            value={filePhase.has_subtitle}
            onChange={(has_subtitle) => onFilePhaseChange({ ...filePhase, has_subtitle })}
          />
          <BooleanFilter
            label={t("search.uncensored")}
            value={filePhase.uncensored}
            onChange={(uncensored) => onFilePhaseChange({ ...filePhase, uncensored })}
          />
        </div>
        <div className={classes.compactFields}>
          <EnumFilter
            label={t("search.contentType")}
            options={CONTENT_TYPES}
            getLabel={(contentType) => t(`search.contentTypes.${contentType}`)}
            value={filePhase.content_type}
            onChange={(content_type) => onFilePhaseChange({ ...filePhase, content_type })}
          />
          <EnumFilter
            label={t("search.mosaic")}
            options={MOSAICS}
            getLabel={(mosaic) => t(`search.mosaics.${mosaic}`)}
            value={filePhase.mosaic}
            onChange={(mosaic) => onFilePhaseChange({ ...filePhase, mosaic })}
          />
          <EnumFilter
            label={t("search.definition")}
            options={FILE_DEFINITIONS}
            getLabel={(definition) => definition}
            value={filePhase.definition}
            onChange={(definition) => onFilePhaseChange({ ...filePhase, definition })}
          />
        </div>
      </BrowseFilterSection>
    </BrowseFilterPanel>
  );
}
