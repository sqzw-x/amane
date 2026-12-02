import { Alert, Anchor, Box, Group, Stack, Text } from "@mantine/core";
import type { AnyFieldApi } from "@tanstack/react-form";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { PresetSelect } from "@/components/presets/preset-select";
import { isRecord } from "@/lib/utils";
import type { ComposedJSONSchema, FieldProps, JSONSchemaObject } from "../schema";
import { FieldChrome } from "./field-chrome";
import { FieldRouter } from "./field-router";

export const PRESET_KIND_KEY = "x-preset-kind" as const;
export const PRESET_REF_KEY = "x-preset-ref" as const;
/** 只提供预设选择, 不提供直接填写的入口. */
export const PRESET_ONLY_KEY = "x-preset-only" as const;

/** 可换引用字段的 schema: 组合类型, 标记都是后端加的. */
export type PresetFieldSchema = ComposedJSONSchema & {
  "x-preset-kind"?: string;
  "x-preset-only"?: boolean;
};

/** 可直接换成预设引用的字段: 由后端 schema 标记, 前端不猜联合形状. */
export function isPresetField(schema: JSONSchemaObject): schema is PresetFieldSchema {
  return typeof (schema as PresetFieldSchema)[PRESET_KIND_KEY] === "string";
}

/** 是否只接受预设: 该字段不渲染任何直接填写的控件. */
export function isPresetOnly(schema: JSONSchemaObject): boolean {
  return (schema as PresetFieldSchema)[PRESET_ONLY_KEY] === true;
}

/** 引用形态本身; 判别用的是后端给的分支标记, 不看属性名. */
function refId(value: unknown): string | null {
  if (!isRecord(value)) return null;
  if (typeof value.kind !== "string" || typeof value.id !== "string") return null;
  return value.id;
}

/** 联合里"具体值"那一支, 本地模式下照常渲染它的子字段. */
function literalBranch(schema: PresetFieldSchema): JSONSchemaObject | undefined {
  const branches = schema.anyOf;
  if (!Array.isArray(branches)) return undefined;
  for (const branch of branches) {
    if (!isRecord(branch)) continue;
    if (branch[PRESET_REF_KEY] === true) continue;
    if (typeof branch.properties === "object") return branch as JSONSchemaObject;
  }
  return undefined;
}

/**
 * 预设字段: 选一个预设即建立引用, 清空回到本地编辑.
 *
 * `x-preset-only` 的字段没有本地编辑: 它存在的前提就是"整组由预设决定", 暴露逐字段输入
 * 会多出一条与预设并行的维护路径.
 */
export function PresetField({
  name,
  label,
  description,
  schema,
  form,
  i18nPath,
  i18nPrefix,
  variant,
}: FieldProps<PresetFieldSchema>) {
  const { t } = useTranslation("presets");
  const kind = schema[PRESET_KIND_KEY] as string;
  const only = isPresetOnly(schema);
  const literal = only ? undefined : literalBranch(schema);

  return (
    <form.Field name={name}>
      {(field: AnyFieldApi) => {
        const current = refId(field.state.value);
        return (
          <FieldChrome variant={variant} label={label} description={description}>
            <Stack gap="xs">
              <PresetSelect
                kind={kind}
                // 只接受预设时, 标题与说明已由 FieldChrome 渲染, 这里不再重复.
                label={only ? undefined : t("field.usePreset")}
                description={only ? undefined : t("field.usePresetHint")}
                value={current}
                onChange={(next) => field.handleChange(next === null ? {} : { kind, id: next })}
              />
              {current === null ? (
                only ? null : (
                  literal?.properties != null && (
                    <Box
                      pl="sm"
                      style={{ borderLeft: "2px solid var(--mantine-color-default-border)" }}
                    >
                      {Object.entries(literal.properties).map(([key, childSchema]) => (
                        <FieldRouter
                          key={key}
                          name={`${name}.${key}`}
                          schema={childSchema}
                          form={form}
                          i18nPath={`${i18nPath}.${key}`}
                          i18nPrefix={i18nPrefix}
                        />
                      ))}
                    </Box>
                  )
                )
              ) : (
                <Alert variant="light" color="gray" py={6}>
                  <Group gap={6} wrap="nowrap">
                    <Text size="xs">{t("field.lockedByPreset")}</Text>
                    <Anchor component={Link} to="/presets" size="xs">
                      {t("field.editPreset")}
                    </Anchor>
                  </Group>
                </Alert>
              )}
            </Stack>
          </FieldChrome>
        );
      }}
    </form.Field>
  );
}
