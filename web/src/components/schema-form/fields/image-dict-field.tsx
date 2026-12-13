import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Checkbox,
  FileButton,
  Group,
  Paper,
  Stack,
  Tabs,
  Text,
  TextInput,
  UnstyledButton,
} from "@mantine/core";
import { IconPhotoOff, IconPlus, IconTrash, IconUpload } from "@tabler/icons-react";
import type { AnyFieldApi } from "@tanstack/react-form";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { FanartLightbox } from "@/components/media/fanart-lightbox";
import { ProxyImage } from "@/components/media/proxy-image";
import { useUploadImage } from "@/hooks/use-upload-image";
import { proxyImageUrl } from "@/lib/utils";
import type { DictFieldProps, JSONSchemaObject } from "../schema";
import { useFieldDomId } from "./dict-entry-form";
import { FieldChrome } from "./field-chrome";

/** 与后端 `media/images.py::detect_upload_image` 收的格式一致; 其余格式未必走得完裁剪 / 水印. */
const IMAGE_ACCEPT = "image/jpeg,image/png,image/webp";

const THUMB: { width: number; height: number } = { width: 80, height: 108 };

/**
 * 本地上传的剧照落在这个桶里. 站点桶由刮削维护, 整理时站点桶仍按「有结果即停」,
 * 该桶与之并列追加 (见 `src/amane/media/resource_store.py::acquire_extrafanart`).
 */
const LOCAL_SITE = "upload";

type ImageDict = Record<string, string[]>;

function asImageDict(value: unknown): ImageDict {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return {};
  const out: ImageDict = {};
  for (const [site, urls] of Object.entries(value as Record<string, unknown>)) {
    if (!Array.isArray(urls)) continue;
    const list = urls.filter((url): url is string => typeof url === "string" && url.length > 0);
    if (list.length > 0) out[site] = list;
  }
  return out;
}

interface ImageEntry {
  site: string;
  url: string;
}

/**
 * 剧照字段 (x-image-upload 的字典形态): 按刮削源分页, 每张图带勾选.
 *
 * 勾选状态存在同级的 `extrafanart_selected` 列 (勾中 = 精选, 详情页只显示它, 整理也只写它);
 * 该列未设置时视为「全部勾中」, 与引入精选之前的展示规则一致.
 * 上传进 `upload` 页并自动勾中. 上传只落 Resource, 字段由表单保存时提交.
 */
export function ImageDictField({
  name,
  label,
  description,
  form,
  variant,
}: DictFieldProps<JSONSchemaObject>) {
  const id = useFieldDomId(name);
  const selectedName = name.replace(/extrafanart_urls$/, "extrafanart_selected");

  return (
    <form.Field name={name}>
      {(field: AnyFieldApi) => {
        const value = asImageDict(field.state.value);
        if (selectedName === name) {
          return (
            <FieldChrome variant={variant} htmlFor={id} label={label} description={description}>
              <ImageDictBody
                id={id}
                value={value}
                onChange={(next) => field.handleChange(next)}
                selected={null}
                onSelectedChange={() => undefined}
              />
            </FieldChrome>
          );
        }
        return (
          <form.Field name={selectedName}>
            {(selectedField: AnyFieldApi) => {
              const raw = selectedField.state.value;
              const selected = Array.isArray(raw)
                ? raw.filter((url): url is string => typeof url === "string")
                : null;
              return (
                <FieldChrome variant={variant} htmlFor={id} label={label} description={description}>
                  <ImageDictBody
                    id={id}
                    value={value}
                    onChange={(next) => field.handleChange(next)}
                    selected={selected}
                    onSelectedChange={(next) => selectedField.handleChange(next)}
                  />
                </FieldChrome>
              );
            }}
          </form.Field>
        );
      }}
    </form.Field>
  );
}

interface ImageDictBodyProps {
  id: string;
  value: ImageDict;
  onChange: (value: ImageDict) => void;
  /** null = 精选列未设置 (视为全部勾中). */
  selected: string[] | null;
  onSelectedChange: (selected: string[]) => void;
}

function ImageDictBody({ id, value, onChange, selected, onSelectedChange }: ImageDictBodyProps) {
  const { t } = useTranslation("common");
  const upload = useUploadImage();
  const resetRef = useRef<() => void>(null);
  const [activeTab, setActiveTab] = useState(LOCAL_SITE);
  const [newUrl, setNewUrl] = useState("");
  const [lightbox, setLightbox] = useState<{ urls: string[]; index: number } | null>(null);

  // 站点页来自刮削的键序; 本地上传页始终存在, 即使还没有图.
  const buckets = Object.keys(value);
  if (!buckets.includes(LOCAL_SITE)) buckets.push(LOCAL_SITE);
  const current = buckets.includes(activeTab) ? activeTab : LOCAL_SITE;

  const candidates = buckets.flatMap((site) => value[site] ?? []);
  // 精选列未设置时, 勾选态要与详情页的既有展示一致: 站点首桶 + 本地桶, 而不是全部候选.
  const firstSite = buckets.find((site) => site !== LOCAL_SITE);
  const legacy = [
    ...(firstSite === undefined ? [] : (value[firstSite] ?? [])),
    ...(value[LOCAL_SITE] ?? []),
  ];
  const checked = new Set(selected ?? legacy);
  // 覆盖全部候选的勾选状态只保存在精选列里, 顺序沿用候选顺序.
  const nextSelected = (set: Set<string>) =>
    onSelectedChange(candidates.filter((url) => set.has(url)));

  const labelOf = (site: string) => (site === LOCAL_SITE ? t("imageField.localSite") : site);

  const toggle = (url: string) => {
    const next = new Set(checked);
    if (next.has(url)) next.delete(url);
    else next.add(url);
    nextSelected(next);
  };

  const toggleGroup = (urls: string[]) => {
    const next = new Set(checked);
    const all = urls.every((url) => next.has(url));
    for (const url of urls) {
      if (all) next.delete(url);
      else next.add(url);
    }
    nextSelected(next);
  };

  const remove = (entry: ImageEntry) => {
    const rest = value[entry.site].filter((url) => url !== entry.url);
    const next = { ...value };
    if (rest.length === 0) delete next[entry.site];
    else next[entry.site] = rest;
    onChange(next);
    if (checked.has(entry.url)) {
      const kept = new Set(checked);
      kept.delete(entry.url);
      onSelectedChange(candidates.filter((url) => url !== entry.url && kept.has(url)));
    }
  };

  const appendLocal = (urls: string[]) => {
    const known = new Set(candidates);
    const bucket = [...(value[LOCAL_SITE] ?? [])];
    const added: string[] = [];
    for (const url of urls) {
      if (known.has(url) || bucket.includes(url)) continue;
      bucket.push(url);
      added.push(url);
    }
    if (added.length === 0) return;
    onChange({ ...value, [LOCAL_SITE]: bucket });
    // 新上传的图默认勾中; 未设置精选时本来就是「全选」, 不必写列.
    if (selected !== null) onSelectedChange([...selected, ...added]);
    setActiveTab(LOCAL_SITE);
  };

  const uploadFiles = async (files: File[]) => {
    resetRef.current?.();
    const urls: string[] = [];
    for (const file of files) {
      try {
        urls.push((await upload.mutateAsync({ body: { file } })).url);
      } catch {
        // useAppMutation 已提示失败原因; 单个文件失败不影响其余文件.
      }
    }
    if (urls.length > 0) appendLocal(urls);
  };

  const addUrl = () => {
    const url = newUrl.trim();
    if (!url) return;
    appendLocal([url]);
    setNewUrl("");
  };

  return (
    <Stack gap="xs">
      <Text size="xs" c="dimmed">
        {t("imageField.selectedHint")}
      </Text>
      <Tabs value={current} onChange={(val) => setActiveTab(val ?? LOCAL_SITE)}>
        <Tabs.List style={{ overflowX: "auto", flexWrap: "nowrap" }}>
          {buckets.map((site) => (
            <Tabs.Tab key={site} value={site}>
              {labelOf(site)}{" "}
              <Badge size="xs" variant="light" ml={4}>
                {value[site]?.length ?? 0}
              </Badge>
            </Tabs.Tab>
          ))}
        </Tabs.List>

        {buckets.map((site) => {
          const urls = value[site] ?? [];
          return (
            <Tabs.Panel key={site} value={site} pt="sm">
              <Paper withBorder radius="md" p="sm">
                <Stack gap="xs">
                  {urls.length === 0 ? (
                    <Group gap="sm" align="center" wrap="nowrap">
                      <Box
                        style={{
                          width: THUMB.width,
                          height: THUMB.height,
                          display: "grid",
                          placeItems: "center",
                          border: "1px dashed var(--mantine-color-default-border)",
                          borderRadius: "var(--mantine-radius-sm)",
                        }}
                      >
                        <Stack gap={2} align="center">
                          <IconPhotoOff size={16} opacity={0.5} />
                          <Text size="xs" c="dimmed">
                            {t("imageField.empty")}
                          </Text>
                        </Stack>
                      </Box>
                    </Group>
                  ) : (
                    <Group gap="sm" wrap="wrap">
                      {urls.map((url, index) => (
                        <Box
                          key={`${site}-${url}`}
                          style={{
                            position: "relative",
                            lineHeight: 0,
                            overflow: "hidden",
                            borderRadius: "var(--mantine-radius-sm)",
                            border: `1px solid ${
                              checked.has(url)
                                ? "var(--mantine-primary-color-filled)"
                                : "var(--mantine-color-default-border)"
                            }`,
                          }}
                        >
                          <UnstyledButton
                            onClick={() => setLightbox({ urls, index })}
                            aria-label={t("imageField.preview")}
                            style={{ lineHeight: 0, display: "block" }}
                          >
                            <ProxyImage
                              src={proxyImageUrl(url) ?? url}
                              alt=""
                              referrerPolicy="no-referrer"
                              style={{
                                display: "block",
                                width: THUMB.width,
                                height: THUMB.height,
                                objectFit: "cover",
                                opacity: checked.has(url) ? 1 : 0.45,
                              }}
                              placeholder={
                                <span
                                  style={{
                                    display: "block",
                                    width: THUMB.width,
                                    height: THUMB.height,
                                  }}
                                  aria-hidden
                                />
                              }
                            />
                          </UnstyledButton>
                          <Checkbox
                            size="xs"
                            pos="absolute"
                            top={4}
                            left={4}
                            checked={checked.has(url)}
                            aria-label={t("imageField.pick")}
                            onChange={() => toggle(url)}
                            styles={{ input: { cursor: "pointer" } }}
                          />
                          <ActionIcon
                            variant="filled"
                            color="red"
                            size="xs"
                            pos="absolute"
                            top={4}
                            right={4}
                            aria-label={t("imageField.remove")}
                            onClick={() => remove({ site, url })}
                          >
                            <IconTrash size={12} />
                          </ActionIcon>
                        </Box>
                      ))}
                    </Group>
                  )}

                  {urls.length > 0 && (
                    <Group justify="space-between" gap="sm">
                      <Button size="compact-xs" variant="subtle" onClick={() => toggleGroup(urls)}>
                        {urls.every((url) => checked.has(url))
                          ? t("imageField.clearGroup")
                          : t("imageField.selectGroup")}
                      </Button>
                    </Group>
                  )}

                  {site === LOCAL_SITE && (
                    <Group gap={6} wrap="nowrap">
                      <TextInput
                        id={id}
                        size="xs"
                        style={{ flex: 1 }}
                        value={newUrl}
                        onChange={(e) => setNewUrl(e.currentTarget.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            addUrl();
                          }
                        }}
                        placeholder={t("imageField.urlPlaceholder")}
                      />
                      <ActionIcon
                        variant="default"
                        size="md"
                        aria-label={t("imageField.addUrl")}
                        disabled={!newUrl.trim()}
                        onClick={addUrl}
                      >
                        <IconPlus size={14} />
                      </ActionIcon>
                      <FileButton
                        resetRef={resetRef}
                        onChange={(files) => void uploadFiles(Array.isArray(files) ? files : [])}
                        accept={IMAGE_ACCEPT}
                        multiple
                      >
                        {(props) => (
                          <ActionIcon
                            {...props}
                            variant="light"
                            size="md"
                            aria-label={t("imageField.upload")}
                            disabled={upload.isPending}
                          >
                            <IconUpload size={14} />
                          </ActionIcon>
                        )}
                      </FileButton>
                    </Group>
                  )}
                </Stack>
              </Paper>
            </Tabs.Panel>
          );
        })}

        {lightbox !== null && lightbox.urls.length > 0 && (
          <FanartLightbox
            images={lightbox.urls}
            initialIndex={lightbox.index}
            onClose={() => setLightbox(null)}
          />
        )}
      </Tabs>
    </Stack>
  );
}
