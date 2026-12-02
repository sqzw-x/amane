import {
  ActionIcon,
  Box,
  Group,
  Input,
  Loader,
  Paper,
  ScrollArea,
  Stack,
  Text,
  Tooltip,
  UnstyledButton,
} from "@mantine/core";
import {
  IconCheck,
  IconChevronRight,
  IconChevronsDown,
  IconChevronsUp,
  IconCopy,
  IconPencil,
  IconPlus,
  IconTrash,
  IconX,
} from "@tabler/icons-react";
import { notifications } from "@mantine/notifications";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import i18n from "@/i18n";
import type { TFunction } from "i18next";
import type { PresetKindResponse, PresetResponse, PresetUsageResponse } from "@/client/types.gen";
import { useCreatePreset, useDeletePreset, useUpdatePreset } from "@/hooks/use-presets";
import { extractErrorMessage } from "@/lib/api-error";
import { confirm } from "@/lib/confirm";
import { PresetContentForm } from "./preset-content-form";
import classes from "./preset-section.module.css";

/** 条目行与添加行共用的上下内边距; 分头写会让两行差出几像素. */
const ROW_PADDING_Y = 6;

/** 展开后的内容区限高; 超出改为框内滚动, 页面高度不随字段数增长. */
const CONTENT_MAX_HEIGHT = 420;

interface PresetSectionProps {
  kind: PresetKindResponse;
  presets: PresetResponse[];
}

/** 一个预设类型的分组. 空分组照常渲染, 否则该类型没有添加入口. */
export function PresetSection({ kind, presets }: PresetSectionProps) {
  const { t } = useTranslation("presets");
  const createPreset = useCreatePreset();
  const [openIds, setOpenIds] = useState<ReadonlySet<string>>(() => new Set());

  const toggle = (id: string, open: boolean) => {
    setOpenIds((current) => {
      const next = new Set(current);
      if (open) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const allOpen = presets.length > 0 && presets.every((preset) => openIds.has(preset.id));

  const toggleAll = () => {
    setOpenIds(allOpen ? new Set() : new Set(presets.map((preset) => preset.id)));
  };

  const add = async () => {
    // 同名预设会让选择器无法区分, 按该类型现有数量取下一个序号.
    const base = t("newName", { index: presets.length + 1 });
    const taken = new Set(presets.map((preset) => preset.name));
    let name = base;
    let sequence = presets.length + 1;
    while (taken.has(name)) {
      sequence += 1;
      name = t("newName", { index: sequence });
    }
    // 从内置默认值起步: 空对象会让用户在空白表单里从零填, 而默认值本来就是可用的起点.
    await createPreset.mutateAsync({ body: { kind: kind.key, name, content: kind.defaults } });
  };

  return (
    <Paper withBorder id={`preset-kind-${kind.key}`} radius="md" style={{ scrollMarginTop: 16 }}>
      <Stack gap={0}>
        <Group
          px="md"
          py="xs"
          gap="xs"
          wrap="nowrap"
          style={{ borderBottom: "1px solid var(--mantine-color-default-border)" }}
        >
          <Text fw={600} style={{ flex: 1, minWidth: 0 }}>
            {t(`kind.${kind.key}` as never, { defaultValue: kind.key })}
          </Text>
          {presets.length > 0 && (
            <Tooltip label={t(allOpen ? "collapseAll" : "expandAll")}>
              <ActionIcon
                variant="subtle"
                size="sm"
                color="gray"
                aria-label={t(allOpen ? "collapseAll" : "expandAll")}
                onClick={toggleAll}
              >
                {allOpen ? <IconChevronsUp size={16} /> : <IconChevronsDown size={16} />}
              </ActionIcon>
            </Tooltip>
          )}
        </Group>
        <Stack gap={0} px="xs" py={4}>
          {presets.map((preset) => (
            <PresetItem
              key={`${preset.id}:${preset.updated_at}`}
              kind={kind}
              preset={preset}
              open={openIds.has(preset.id)}
              onToggle={(open) => toggle(preset.id, open)}
            />
          ))}
          {/* 与预设标题行同一套字号与内边距: 行高不一致会让两行看起来没对齐. */}
          <UnstyledButton
            px="xs"
            py={ROW_PADDING_Y}
            className={classes.head}
            onClick={() => void add()}
            disabled={createPreset.isPending}
          >
            <Group gap="xs" wrap="nowrap">
              <IconPlus size={16} style={{ flexShrink: 0, color: "var(--mantine-color-dimmed)" }} />
              <Text c="dimmed">{t("add")}</Text>
              {createPreset.isPending && <Loader size={12} />}
            </Group>
          </UnstyledButton>
        </Stack>
      </Stack>
    </Paper>
  );
}

interface PresetItemProps {
  kind: PresetKindResponse;
  preset: PresetResponse;
  open: boolean;
  onToggle: (open: boolean) => void;
}

function PresetItem({ kind, preset, open, onToggle }: PresetItemProps) {
  const { t } = useTranslation("presets");
  const updatePreset = useUpdatePreset();
  const createPreset = useCreatePreset();
  const deletePreset = useDeletePreset();

  // 草稿随条目重挂载初始化: 保存成功后服务端时间戳变化, 组件重建即拿到新值, 不需要在 effect 里同步.
  const [renaming, setRenaming] = useState(false);
  const [draftName, setDraftName] = useState(preset.name);

  const usage = preset.usage ?? [];
  const commitName = async () => {
    const name = draftName.trim();
    setRenaming(false);
    if (!name || name === preset.name) {
      setDraftName(preset.name);
      return;
    }
    await updatePreset.mutateAsync({ path: { preset_id: preset.id }, body: { name } });
  };

  const duplicate = async () => {
    await createPreset.mutateAsync({
      body: {
        kind: preset.kind,
        name: t("copyName", { name: preset.name }),
        content: preset.content,
      },
    });
  };

  const remove = async () => {
    if (usage.length > 0) {
      // 引用失效一律报错, 删除在此直接拦住并说明谁还在用, 不必再走后端.
      notifications.show({
        color: "red",
        message: t("deleteBlocked", {
          usages: usage.map((item) => usageText(t, item)).join("、"),
        }),
      });
      return;
    }
    const ok = await confirm({
      title: t("deleteTitle"),
      message: t("deleteConfirm", { name: preset.name }),
      confirmLabel: t("delete"),
      danger: true,
    });
    if (!ok) return;
    try {
      await deletePreset.mutateAsync({ path: { preset_id: preset.id } });
    } catch (error) {
      notifications.show({ color: "red", message: extractErrorMessage(error, t("loadError")) });
    }
  };

  return (
    <Box
      style={{
        borderBottom: "1px solid var(--mantine-color-default-border)",
      }}
    >
      <Group
        gap="xs"
        wrap="nowrap"
        px="xs"
        py={ROW_PADDING_Y}
        className={classes.head}
        style={{ cursor: "pointer" }}
        onClick={() => !renaming && onToggle(!open)}
      >
        <IconChevronRight
          size={16}
          style={{
            flexShrink: 0,
            color: "var(--mantine-color-dimmed)",
            transform: open ? "rotate(90deg)" : undefined,
            transition: "transform 120ms",
          }}
        />

        {renaming ? (
          <Group gap={4} wrap="nowrap" flex={1} onClick={(event) => event.stopPropagation()}>
            <Input
              value={draftName}
              autoFocus
              w={220}
              onChange={(event) => setDraftName(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") void commitName();
                if (event.key === "Escape") {
                  setDraftName(preset.name);
                  setRenaming(false);
                }
              }}
            />
            <ActionIcon variant="subtle" aria-label={t("save")} onClick={() => void commitName()}>
              <IconCheck size={16} />
            </ActionIcon>
            <ActionIcon
              variant="subtle"
              color="gray"
              aria-label={t("cancel")}
              onClick={() => {
                setDraftName(preset.name);
                setRenaming(false);
              }}
            >
              <IconX size={16} />
            </ActionIcon>
          </Group>
        ) : (
          <>
            <Text fw={600} lineClamp={1} style={{ flex: "0 1 auto" }}>
              {preset.name}
            </Text>
            <ActionIcon
              variant="subtle"
              size="sm"
              color="gray"
              aria-label={t("rename")}
              onClick={(event) => {
                event.stopPropagation();
                setRenaming(true);
              }}
            >
              <IconPencil size={14} />
            </ActionIcon>
            <Box flex={1} />
            <UsageBadge usage={usage} />
            <Group gap={2} wrap="nowrap" onClick={(event) => event.stopPropagation()}>
              <ActionIcon
                variant="subtle"
                size="sm"
                color="gray"
                aria-label={t("duplicate")}
                onClick={() => void duplicate()}
              >
                <IconCopy size={14} />
              </ActionIcon>
              <ActionIcon
                variant="subtle"
                size="sm"
                color="red"
                aria-label={t("delete")}
                onClick={() => void remove()}
              >
                <IconTrash size={14} />
              </ActionIcon>
            </Group>
          </>
        )}
      </Group>

      {/* 内容限高: 字段多的类型展开后会把整页拖得很长, 超出即在框内滚动. */}
      {open && (
        <ScrollArea.Autosize mah={CONTENT_MAX_HEIGHT} type="auto" offsetScrollbars>
          <Stack gap="sm" px="sm" pb="sm" pt={4}>
            <PresetContentForm kind={kind} preset={preset} />
          </Stack>
        </ScrollArea.Autosize>
      )}
    </Box>
  );
}

/** 引用数是列表接口现算出来的, 这里只做展示; 悬停给出引用方名称. */
/** 引用方文案由前端组装: 后端只给位置类别与名称; 动态 key 走 `as never` 的既有约定. */
function usageText(t: TFunction<"presets">, usage: PresetUsageResponse): string {
  if (usage.name) return t(`usage.${usage.target}` as never, { name: usage.name });
  // 配置类引用没有用户可读名称, 按字段区分: 同一个预设可能同时被翻译与智能体引用,
  // 只显示"设置项 (未命名)"会让两条记录看起来一模一样.
  const byField = `usage.configField.${usage.field}`;
  if (i18nExists(byField)) return t(byField as never);
  return t(`usage.${usage.target}Unnamed` as never);
}

/** 文案是否存在; 未知字段回落到通用文案, 新增配置引用位置不必同步改这里. */
function i18nExists(key: string): boolean {
  return i18n.exists(`presets:${key}`);
}

function UsageBadge({ usage }: { usage: PresetUsageResponse[] }) {
  const { t } = useTranslation("presets");
  const label = usage.length > 0 ? t("usageCount", { count: usage.length }) : t("usageNone");
  if (usage.length === 0) {
    return (
      <Text size="xs" c="dimmed">
        {label}
      </Text>
    );
  }
  const detail = usage.map((item) => usageText(t, item)).join("\n");
  return (
    <Tooltip multiline maw={280} label={detail} style={{ whiteSpace: "pre-line" }}>
      <Text size="xs" c="dimmed" td="underline dotted" style={{ cursor: "help" }}>
        {label}
      </Text>
    </Tooltip>
  );
}

/** 只读字符串字段; 结构体当前全是模板字符串. */
