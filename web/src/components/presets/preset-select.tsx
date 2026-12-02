import { Anchor, Select, Stack, Text } from "@mantine/core";
import { Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { PresetResponse } from "@/client/types.gen";
import { usePresets } from "@/hooks/use-presets";

export interface PresetOption {
  value: string;
  label: string;
}

/** 某类预设的可选项; 名称只用于展示, 提交的是 ID. */
export function usePresetOptions(kind: string): PresetOption[] {
  const { data } = usePresets();
  return useMemo(() => {
    const items = data?.items ?? [];
    return items
      .filter((preset: PresetResponse) => preset.kind === kind)
      .map((preset) => ({ value: preset.id, label: preset.name }));
  }, [data, kind]);
}

interface PresetSelectProps {
  kind: string;
  value: string | null;
  onChange: (presetId: string | null) => void;
  /** 外层已渲染标题时留空, 避免重复. */
  label?: string;
  description?: string;
  disabled?: boolean;
}

/**
 * 统一的预设候选组件. 选择即建立引用, 引用期间对应字段由调用方置为只读.
 * 没有可选预设时给出前往预设页的入口, 而不是留一个空下拉.
 */
export function PresetSelect({
  kind,
  value,
  onChange,
  label,
  description,
  disabled = false,
}: PresetSelectProps) {
  const { t } = useTranslation("presets");
  const options = usePresetOptions(kind);

  return (
    <Stack gap={4}>
      <Select
        label={label}
        description={description}
        placeholder={t("select.placeholder")}
        data={options}
        value={value}
        onChange={onChange}
        clearable
        searchable
        disabled={disabled || options.length === 0}
        nothingFoundMessage={t("select.empty")}
      />
      {options.length === 0 && (
        <Text size="xs" c="dimmed">
          {t("select.none")}{" "}
          <Anchor component={Link} to="/presets" size="xs">
            {t("select.manage")}
          </Anchor>
        </Text>
      )}
    </Stack>
  );
}
