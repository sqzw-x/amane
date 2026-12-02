import {
  Accordion,
  Anchor,
  Badge,
  Checkbox,
  Group,
  Input,
  NumberInput,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  Textarea,
  TextInput,
  Tooltip,
} from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { useMemo, useState } from "react";
import { notifications } from "@mantine/notifications";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { getPathTemplateSchemaOptions } from "@/client/@tanstack/react-query.gen";
import { LibraryCreateRequestSchema, LibraryResponseSchema } from "@/client/schemas.gen";
import type {
  DownloadableResource,
  LibraryAutomation,
  LibraryCreateRequest,
  LibraryIngest,
  LibraryResponse,
  LibraryUpdateRequest,
  OutputTemplates,
  PathTemplateSchemaResponse,
} from "@/client/types.gen";
import { PathPicker } from "@/components/path-picker";
import { PresetSelect } from "@/components/presets/preset-select";
import { usePresets } from "@/hooks/use-presets";
import { copyText } from "@/lib/clipboard";
import { encodeFormBody } from "@/components/schema-form/encode";
import { EnumToggle } from "@/components/common/enum-toggle";
import { FieldChrome } from "@/components/schema-form/fields/field-chrome";
import {
  DOWNLOADABLE_RESOURCES,
  LIBRARY_AUTOMATIONS,
  LIBRARY_INGESTS,
  LINK_MODES,
} from "@/lib/exhaustive-maps";
import classes from "./library-form.module.css";
import { templateCatalogFromPlaceholders } from "./template-highlight";
import { TemplateInput } from "./template-input";

/** 创建/编辑共用: 宽屏两列, 窄屏仍单列. */
export const LIBRARY_FORM_MODAL_SIZE = "min(64rem, 94vw)";

function isCopyResource(v: string): v is DownloadableResource {
  return DOWNLOADABLE_RESOURCES.some((item) => item === v);
}

function parseCopyResources(values: string[]): DownloadableResource[] {
  return values.filter(isCopyResource);
}

const OPTIONAL_TEMPLATE_KEYS = [
  "thumb",
  "poster",
  "fanart",
  "extrafanart",
  "extrafanart_name",
  "nfo",
  "trailer",
  "subtitle",
] as const satisfies readonly (keyof OutputTemplates)[];

const MOVE_MODES: readonly LibraryResponse["move_mode"][] = ["move", "copy", "hardlink", "symlink"];

const BYTES_PER_MB = 1024 * 1024;

function bytesToMb(bytes: number): number {
  return bytes <= 0 ? 0 : bytes / BYTES_PER_MB;
}

function mbToBytes(mb: number): number {
  return mb <= 0 ? 0 : Math.round(mb * BYTES_PER_MB);
}

export const LIBRARY_AUTOMATION_BADGE_COLOR = {
  none: "gray",
  watch: "blue",
  scrape: "teal",
} as const satisfies Record<LibraryAutomation, string>;

export interface LibraryFormState {
  name: string;
  path: string;
  recursive: boolean;
  patterns: string;
  move_mode: LibraryResponse["move_mode"];
  link_template: string;
  link_mode: LibraryResponse["link_mode"];
  strm_content_template: string;
  write_nfo: boolean;
  copy_resources: DownloadableResource[];
  trailer_pattern: string;
  blacklist_patterns: string;
  min_file_size: number;
  subtitle_extensions: string;
  /** 模板组的字面量取值; `templates_preset` 非空时只读. */
  templates: OutputTemplatesForm;
  /** 引用的预设 ID; 非空表示该库跟随预设, 本地取值不参与提交. */
  templates_preset: string | null;
  automation: LibraryAutomation;
  auto_organize: boolean;
  ingest: LibraryIngest;
  cloud_path: string;
  scan: boolean;
}

export interface OutputTemplatesForm {
  video: string;
  thumb: string;
  poster: string;
  fanart: string;
  extrafanart: string;
  extrafanart_name: string;
  nfo: string;
  trailer: string;
  subtitle: string;
}

/** schema 未就绪时表单的占位: 全空, 由路由层保证 schema 到达后才建表单. */
const EMPTY_TEMPLATES: OutputTemplatesForm = {
  video: "",
  thumb: "",
  poster: "",
  fanart: "",
  extrafanart: "",
  extrafanart_name: "",
  nfo: "",
  trailer: "",
  subtitle: "",
};

/** 后端给出的模板组已含全部九项: 直接映射, 不在前端补默认值. */
function templatesFormFrom(source: OutputTemplates): OutputTemplatesForm {
  return {
    video: source.video ?? "",
    thumb: source.thumb ?? "",
    poster: source.poster ?? "",
    fanart: source.fanart ?? "",
    extrafanart: source.extrafanart ?? "",
    extrafanart_name: source.extrafanart_name ?? "",
    nfo: source.nfo ?? "",
    trailer: source.trailer ?? "",
    subtitle: source.subtitle ?? "",
  };
}

/**
 * 新建表单的初值.
 *
 * schema 必须已就绪: 模板组与字幕扩展名的初值都由后端给出, 前端不另存一份默认值.
 * 调用方须等 `getPathTemplateSchema` 返回后再建表单, 否则会填进空值.
 */
export function emptyLibraryForm(schema: PathTemplateSchemaResponse): LibraryFormState {
  return {
    name: "",
    path: "",
    recursive: true,
    patterns: "",
    move_mode: "move",
    link_template: "",
    link_mode: "strm",
    strm_content_template: "",
    write_nfo: true,
    copy_resources: DOWNLOADABLE_RESOURCES.filter((r) => r !== "trailer"),
    trailer_pattern: "(?i)trailer",
    blacklist_patterns: "",
    min_file_size: 0,
    subtitle_extensions: schema.subtitle_extensions_default.join(", "),
    templates: templatesFormFrom(schema.templates_default),
    templates_preset: null,
    automation: "scrape",
    auto_organize: false,
    ingest: "native",
    cloud_path: "",
    scan: true,
  };
}

export function libraryFormFromResponse(lib: LibraryResponse): LibraryFormState {
  return {
    name: lib.name,
    path: lib.path,
    recursive: lib.recursive,
    patterns: lib.patterns?.join(", ") ?? "",
    move_mode: lib.move_mode,
    link_template: lib.link_template ?? "",
    link_mode: lib.link_mode,
    strm_content_template: lib.strm_content_template ?? "",
    write_nfo: lib.write_nfo,
    copy_resources: parseCopyResources(lib.copy_resources),
    trailer_pattern: lib.trailer_pattern,
    blacklist_patterns: lib.blacklist_patterns?.join("\n") ?? "",
    min_file_size: lib.min_file_size ?? 0,
    subtitle_extensions: lib.subtitle_extensions?.join(", ") ?? "",
    // 引用形态只保留 ID; 字面量形态才填充本地取值, 两者互斥.
    // 引用形态下本地取值为空, 显示由 presetTemplates 提供; 回退只用于尚未加载 schema 的瞬间.
    templates: lib.templates?.templates
      ? templatesFormFrom(lib.templates.templates)
      : EMPTY_TEMPLATES,
    templates_preset: lib.templates?.preset?.id ?? null,
    automation: lib.automation,
    auto_organize: lib.auto_organize,
    ingest: lib.ingest,
    cloud_path: lib.cloud_path ?? "",
    scan: false,
  };
}

export function parseLibraryPatterns(s: string): string[] {
  return s
    .split(",")
    .map((p) => p.trim())
    .filter(Boolean);
}

/** 黑名单正则按行分隔: 正则本身可含逗号 (如量词 {2,3}), 不能按逗号分隔. */
export function parseBlacklistPatterns(s: string): string[] {
  return s
    .split(/\r?\n/)
    .map((p) => p.trim())
    .filter(Boolean);
}

/** 模板组已就绪: 引用预设时不需要本地视频模板. */
export function templatesReady(form: LibraryFormState): boolean {
  return form.templates_preset !== null || form.templates.video.trim() !== "";
}

/**
 * 模板组字段的展示值: 引用预设时整组都取预设的值, 否则取本地草稿.
 *
 * 引用与本地取值互斥, 因此不存在"部分字段来自预设、部分来自本地"的中间态;
 * 表单只需按 `templates_preset` 决定显示哪一份与是否只读.
 */
export function templatesValue(
  form: LibraryFormState,
  presetTemplates: OutputTemplates | null,
  key: keyof OutputTemplates,
): string {
  const source =
    form.templates_preset === null ? form.templates : (presetTemplates ?? form.templates);
  const value = source[key];
  return typeof value === "string" ? value : "";
}

/** 引用状态下提交引用对象; 字面量状态下提交结构体. 两者的判别交给后端. */
export function templatesFormToBody(
  form: LibraryFormState,
): OutputTemplates | { kind: "output_templates"; id: string } {
  if (form.templates_preset !== null) {
    return { kind: "output_templates", id: form.templates_preset };
  }
  const filled = Object.fromEntries(
    Object.entries(form.templates)
      .map(([key, value]) => [key, value.trim()])
      .filter(([, value]) => value !== ""),
  );
  return filled as unknown as OutputTemplates;
}

function libraryFormValues(form: LibraryFormState): Record<string, unknown> {
  return {
    name: form.name.trim(),
    path: form.path.trim(),
    recursive: form.recursive,
    patterns: parseLibraryPatterns(form.patterns),
    move_mode: form.move_mode,
    link_template: form.link_template.trim(),
    link_mode: form.link_mode,
    strm_content_template: form.strm_content_template.trim(),
    write_nfo: form.write_nfo,
    copy_resources: form.copy_resources,
    trailer_pattern: form.trailer_pattern,
    blacklist_patterns: parseBlacklistPatterns(form.blacklist_patterns),
    min_file_size: form.min_file_size,
    subtitle_extensions: parseLibraryPatterns(form.subtitle_extensions),
    templates: templatesFormToBody(form),
    automation: form.automation,
    auto_organize: form.auto_organize,
    ingest: form.ingest,
    cloud_path: form.ingest === "clouddrive" ? form.cloud_path.trim() : "",
  };
}

/** 创建体: 空值按 LibraryCreateRequest schema 编码 (name 可空 → null; patterns → []). */
export function libraryFormToCreateBody(form: LibraryFormState): LibraryCreateRequest {
  // encodeFormBody 按 OpenAPI 列契约编码, 与生成的 CreateRequest 字段集一致.
  return encodeFormBody(LibraryCreateRequestSchema, {
    ...libraryFormValues(form),
    scan: form.scan,
  }) as LibraryCreateRequest;
}

/** 更新体: 空值按 LibraryResponse / 列契约编码 (name/path 非空; patterns → []). 不用 Update schema. */
export function libraryFormToUpdateBody(form: LibraryFormState): LibraryUpdateRequest {
  // 故意不用 LibraryUpdateRequestSchema: partial 把非空列标成 T|null, 空 glob 会编成 JSON null.
  return encodeFormBody(LibraryResponseSchema, libraryFormValues(form)) as LibraryUpdateRequest;
}

const TPL_I18N = {
  video: "tpl.video",
  thumb: "tpl.thumb",
  poster: "tpl.poster",
  fanart: "tpl.fanart",
  extrafanart: "tpl.extrafanart",
  extrafanart_name: "tpl.extrafanartName",
  nfo: "tpl.nfo",
  trailer: "tpl.trailer",
  subtitle: "tpl.subtitle",
} as const satisfies Record<keyof OutputTemplates, string>;

interface LibraryFormFieldsProps {
  value: LibraryFormState;
  onChange: (v: LibraryFormState) => void;
  /** true: 创建表单 (显示 automation + 创建后扫描开关); false: 编辑表单 (仅 automation). */
  showCreateOnly: boolean;
}

export function LibraryFormFields({ value, onChange, showCreateOnly }: LibraryFormFieldsProps) {
  const { t } = useTranslation("library");
  const { data: schema } = useQuery(getPathTemplateSchemaOptions());
  const [sidecarOpen, setSidecarOpen] = useState<string | null>(null);

  const placeholders = schema?.placeholders ?? [];
  const catalog = useMemo(
    () => templateCatalogFromPlaceholders(schema?.placeholders ?? []),
    [schema?.placeholders],
  );
  const presetsQuery = usePresets();
  const presetTemplates = useMemo(() => {
    const selected = presetsQuery.data?.items.find((item) => item.id === value.templates_preset);
    // 后端返回的 content 已补齐缺省值, 直接映射即可.
    return selected ? templatesFormFrom(selected.content as OutputTemplates) : null;
  }, [presetsQuery.data, value.templates_preset]);

  const copyPlaceholder = async (name: string) => {
    const text = `{${name}}`;
    const copied = await copyText(text);
    notifications.show({
      message: copied
        ? t("placeholders.copied", { placeholder: text })
        : t("placeholders.copyFailed"),
      color: copied ? "blue" : "red",
    });
  };

  return (
    <Stack gap="md">
      <Group align="flex-end" grow preventGrowOverflow={false} wrap="wrap">
        <TextInput
          label={t("fieldName")}
          value={value.name}
          onChange={(e) => onChange({ ...value, name: e.currentTarget.value })}
          style={{ flex: "1 1 16rem" }}
        />
        <Switch
          label={t("fieldRecursive")}
          checked={value.recursive}
          onChange={(e) => onChange({ ...value, recursive: e.currentTarget.checked })}
          style={{ flex: "1 1 12rem" }}
        />
      </Group>
      <PathPicker
        label={t("fieldPath")}
        placeholder={t("placeholder")}
        value={value.path}
        onChange={(path) => onChange({ ...value, path })}
        pathType="directory"
      />
      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
        <Input.Wrapper label={t("ingest.label")} description={t("ingest.hint")}>
          <div className={classes.ingestControl}>
            <EnumToggle
              options={LIBRARY_INGESTS}
              value={value.ingest}
              onChange={(ingest) =>
                onChange({
                  ...value,
                  ingest,
                  cloud_path: ingest === "native" ? "" : value.cloud_path,
                })
              }
              getLabel={(kind) => t(`ingest.${kind}`)}
            />
          </div>
        </Input.Wrapper>
        {value.ingest === "clouddrive" && (
          <TextInput
            label={t("ingest.cloudPath")}
            description={t("ingest.cloudPathHint")}
            placeholder="/115open/云下载"
            value={value.cloud_path}
            onChange={(e) => onChange({ ...value, cloud_path: e.currentTarget.value })}
          />
        )}
      </SimpleGrid>
      <Stack gap="sm">
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
          <TextInput
            label={t("fieldPatterns")}
            description={t("fieldPatternsHint")}
            value={value.patterns}
            onChange={(e) => onChange({ ...value, patterns: e.currentTarget.value })}
          />
          <TextInput
            label={t("fieldTrailerPattern")}
            description={t("fieldTrailerPatternHint")}
            value={value.trailer_pattern}
            onChange={(e) => onChange({ ...value, trailer_pattern: e.currentTarget.value })}
          />
          <Textarea
            label={t("fieldBlacklistPatterns")}
            description={t("fieldBlacklistPatternsHint")}
            autosize
            minRows={1}
            maxRows={5}
            value={value.blacklist_patterns}
            onChange={(e) => onChange({ ...value, blacklist_patterns: e.currentTarget.value })}
          />
          <NumberInput
            label={t("fieldMinFileSize")}
            description={t("fieldMinFileSizeHint")}
            min={0}
            allowDecimal={false}
            suffix=" MB"
            value={bytesToMb(value.min_file_size)}
            onChange={(raw) => {
              const mb = typeof raw === "number" ? raw : 0;
              onChange({ ...value, min_file_size: mbToBytes(mb) });
            }}
          />
        </SimpleGrid>
        <div className={classes.alignedRow}>
          <Input.Label className={classes.l1} htmlFor="library-subtitle-extensions">
            {t("fieldSubtitleExtensions")}
          </Input.Label>
          <Input.Label className={classes.l2}>{t("fieldMoveMode")}</Input.Label>
          <Input.Label className={classes.l3} htmlFor="library-write-nfo">
            {t("fieldWriteNfo")}
          </Input.Label>
          <Input.Description className={classes.d1}>
            {t("fieldSubtitleExtensionsHint")}
          </Input.Description>
          <Input.Description className={classes.d2} aria-hidden>
            {"\u00a0"}
          </Input.Description>
          <Input.Description className={classes.d3} aria-hidden>
            {"\u00a0"}
          </Input.Description>
          <TextInput
            id="library-subtitle-extensions"
            className={classes.c1}
            value={value.subtitle_extensions}
            onChange={(e) => onChange({ ...value, subtitle_extensions: e.currentTarget.value })}
          />
          <div className={classes.c2}>
            <EnumToggle
              options={MOVE_MODES}
              value={value.move_mode}
              onChange={(move_mode) => onChange({ ...value, move_mode })}
              getLabel={(mode) => t(`moveMode.${mode}`)}
            />
          </div>
          <div className={classes.c3}>
            <Switch
              id="library-write-nfo"
              checked={value.write_nfo}
              onChange={(e) => onChange({ ...value, write_nfo: e.currentTarget.checked })}
              aria-label={t("fieldWriteNfo")}
            />
          </div>
        </div>
      </Stack>
      <Checkbox.Group
        label={t("fieldCopyResources")}
        description={t("fieldCopyResourcesHint")}
        value={value.copy_resources}
        onChange={(selected) =>
          onChange({ ...value, copy_resources: parseCopyResources(selected) })
        }
      >
        <Group mt="xs">
          {DOWNLOADABLE_RESOURCES.map((kind) => (
            <Checkbox key={kind} value={kind} label={t(`copyResource.${kind}`)} />
          ))}
        </Group>
      </Checkbox.Group>
      {/* 预设管理的整组模板: 选择器与它决定的字段连在一起, 中间不夹别的配置. */}
      <Stack gap="sm" className={classes.section}>
        <Text size="xs" fw={600} c="dimmed">
          {t("templateGroup.title")}
        </Text>
        <PresetSelect
          kind="output_templates"
          label={t("templatesPreset.label")}
          value={value.templates_preset}
          onChange={(presetId) => onChange({ ...value, templates_preset: presetId })}
        />
        {/* 说明带跳转: 没有可用预设时, 用户需要一条去创建的路. */}
        <Text size="xs" c="dimmed">
          {t("templatesPreset.hint")}
          <Anchor component={Link} to="/presets" size="xs">
            {t("templatesPreset.manage")}
          </Anchor>
          {t("templatesPreset.hintSuffix")}
        </Text>
        <TemplateInput
          label={t("fieldVideoTemplate")}
          description={t("fieldVideoTemplateHint")}
          catalog={catalog}
          value={templatesValue(value, presetTemplates, "video")}
          readOnly={value.templates_preset !== null}
          onChange={(e) =>
            onChange({ ...value, templates: { ...value.templates, video: e.currentTarget.value } })
          }
        />
        <Accordion
          variant="contained"
          radius="sm"
          chevronPosition="left"
          disableChevronRotation
          chevron={
            sidecarOpen === "templates" ? (
              <IconChevronDown size={16} />
            ) : (
              <IconChevronRight size={16} />
            )
          }
          value={sidecarOpen}
          onChange={setSidecarOpen}
        >
          <Accordion.Item value="templates">
            <Accordion.Control>{t("advancedTemplates")}</Accordion.Control>
            <Accordion.Panel>
              <Stack gap="sm">
                <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                  {OPTIONAL_TEMPLATE_KEYS.map((key) => (
                    <TemplateInput
                      key={key}
                      label={t(TPL_I18N[key])}
                      catalog={catalog}
                      value={templatesValue(value, presetTemplates, key)}
                      readOnly={value.templates_preset !== null}
                      onChange={(e) =>
                        onChange({
                          ...value,
                          templates: { ...value.templates, [key]: e.currentTarget.value },
                        })
                      }
                    />
                  ))}
                </SimpleGrid>
              </Stack>
            </Accordion.Panel>
          </Accordion.Item>
        </Accordion>
      </Stack>
      {/* 链接配置不属于模板组: 按库单独设定, 与预设无关. */}
      <Stack gap="sm" className={classes.section}>
        <Text size="xs" fw={600} c="dimmed">
          {t("linkGroup.title")}
        </Text>
        <TemplateInput
          label={t("fieldLinkTemplate")}
          description={t("fieldLinkTemplateHint")}
          placeholder={t("fieldLinkTemplatePlaceholder")}
          catalog={catalog}
          value={value.link_template}
          onChange={(e) => onChange({ ...value, link_template: e.currentTarget.value })}
        />
        {value.link_template.trim() !== "" && (
          <FieldChrome label={t("fieldLinkMode")}>
            <EnumToggle
              options={LINK_MODES}
              value={value.link_mode}
              onChange={(link_mode) => onChange({ ...value, link_mode })}
              getLabel={(mode) => t(`linkMode.${mode}`)}
            />
          </FieldChrome>
        )}
        {value.link_template.trim() !== "" && value.link_mode === "strm" && (
          <TemplateInput
            label={t("fieldStrmContentTemplate")}
            description={t("fieldStrmContentTemplateHint")}
            catalog={catalog}
            value={value.strm_content_template}
            onChange={(e) => onChange({ ...value, strm_content_template: e.currentTarget.value })}
          />
        )}
      </Stack>

      {placeholders.length > 0 && (
        <Stack gap={4}>
          <Text size="xs" c="dimmed">
            {t("placeholders.label")} · {t("placeholders.hint")}{" "}
            <Anchor
              href="https://sqzw-x.github.io/amane/user/organize/#placeholders"
              target="_blank"
              rel="noreferrer"
              size="xs"
            >
              {t("placeholders.docs")}
            </Anchor>
          </Text>
          <Group gap={4} wrap="wrap">
            {placeholders.map((p) => {
              const item = t(`placeholders.items.${p.name}`, { defaultValue: p.name });
              const keys = p.map_keys ?? [];
              const label =
                keys.length > 0
                  ? `${item} · ${t("placeholders.mapKeys", { keys: keys.join(", ") })}`
                  : item;
              return (
                <Tooltip key={p.name} label={label} multiline maw={280}>
                  <Badge
                    component="button"
                    type="button"
                    size="sm"
                    variant="light"
                    style={{ cursor: "pointer" }}
                    onClick={() => void copyPlaceholder(p.name)}
                  >
                    {`{${p.name}}`}
                  </Badge>
                </Tooltip>
              );
            })}
          </Group>
        </Stack>
      )}

      <SimpleGrid cols={{ base: 1, sm: showCreateOnly ? 2 : 1 }} spacing="sm">
        <FieldChrome label={t("automation.label")} description={t("automation.hint")}>
          <EnumToggle
            options={LIBRARY_AUTOMATIONS}
            value={value.automation}
            onChange={(automation) => onChange({ ...value, automation })}
            getLabel={(level) => t(`automation.${level}`)}
          />
        </FieldChrome>
        <FieldChrome label={t("autoOrganize.label")} description={t("autoOrganize.hint")}>
          <Switch
            checked={value.auto_organize}
            onChange={(e) => onChange({ ...value, auto_organize: e.currentTarget.checked })}
            aria-label={t("autoOrganize.label")}
          />
        </FieldChrome>
        {showCreateOnly && (
          <FieldChrome label={t("fieldInitialRefresh")}>
            <Switch
              checked={value.scan}
              onChange={(e) => onChange({ ...value, scan: e.currentTarget.checked })}
              aria-label={t("fieldInitialRefresh")}
            />
          </FieldChrome>
        )}
      </SimpleGrid>
    </Stack>
  );
}
