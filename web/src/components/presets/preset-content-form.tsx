import { Stack } from "@mantine/core";
import { useMemo } from "react";
import type { PresetKindResponse, PresetResponse } from "@/client/types.gen";
import { resolveSchema, type JSONSchemaObject } from "@/components/schema-form/schema";
import { SchemaForm } from "@/components/schema-form/schema-form";
import { useUpdatePreset } from "@/hooks/use-presets";

interface PresetContentFormProps {
  kind: PresetKindResponse;
  preset: PresetResponse;
}

/**
 * 预设内容编辑区. 字段清单取自该类型的 schema, 不为某一类预设写死.
 *
 * 文案按字段名取 (`presets:field.<key>`), 与预设页其它位置共用一份翻译.
 * 保存是一次提交: 每次改动都会让引用方重建运行时.
 */
export function PresetContentForm({ kind, preset }: PresetContentFormProps) {
  const updatePreset = useUpdatePreset();
  const schema = useMemo(
    () =>
      resolveSchema(
        kind.content_schema as JSONSchemaObject,
        kind.content_schema as JSONSchemaObject,
      ),
    [kind.content_schema],
  );

  return (
    <Stack gap="sm">
      <SchemaForm
        key={preset.updated_at}
        schema={schema}
        prefix="content"
        i18nPrefix="presets:field"
        i18nPathPrefix=""
        values={preset.content}
        saving={updatePreset.isPending}
        onSave={(patch) => {
          void updatePreset.mutateAsync({
            path: { preset_id: preset.id },
            body: { content: { ...preset.content, ...patch } },
          });
        }}
      />
    </Stack>
  );
}
