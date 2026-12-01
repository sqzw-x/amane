import { useQuery } from "@tanstack/react-query";
import type { AnyFieldApi } from "@tanstack/react-form";
import { useMemo } from "react";
import { getPathTemplateSchemaOptions } from "@/client/@tanstack/react-query.gen";
import {
  templateCatalogFromPlaceholders,
  type TemplateCatalog,
} from "@/components/library/template-highlight";
import { TemplateInput } from "@/components/library/template-input";
import type { FieldProps, JSONSchemaObject } from "../schema";
import { isNullable } from "../schema";
import { useFieldDomId } from "./dict-entry-form";
import { FieldChrome } from "./field-chrome";
import { fieldError } from "./field-error";

export const TEMPLATE_WIDGET = "TemplateInput" as const;

/** 模板文本字段: 与路径模板同一套 `x-widget` 分发, 保留占位符着色. */
export function isTemplateField(schema: JSONSchemaObject): boolean {
  if ("x-widget" in schema && schema["x-widget"] === TEMPLATE_WIDGET) return true;
  const branches = schema.anyOf;
  if (!Array.isArray(branches)) return false;
  return branches.some(
    (branch) =>
      typeof branch === "object" &&
      branch !== null &&
      "x-widget" in branch &&
      branch["x-widget"] === TEMPLATE_WIDGET,
  );
}

/** 占位符目录与默认值都来自接口: 与媒体库页同一份, 不在前端另存. */
export function useTemplateCatalog(): {
  catalog: TemplateCatalog;
  defaults: Record<string, string | null>;
} {
  const { data } = useQuery(getPathTemplateSchemaOptions());
  const catalog = useMemo(
    () => templateCatalogFromPlaceholders(data?.placeholders ?? []),
    [data?.placeholders],
  );
  return { catalog, defaults: data?.templates_default ?? {} };
}

export function TemplateField({
  name,
  label,
  description,
  schema,
  form,
  variant,
}: FieldProps<JSONSchemaObject>) {
  const id = useFieldDomId(name);
  const { catalog, defaults } = useTemplateCatalog();
  const nullable = isNullable(schema);
  // 字段名末段即模板键; 预设页面板与媒体库页对同一键取同一默认值.
  const fieldKey = name.slice(name.lastIndexOf(".") + 1);
  const fallback = defaults[fieldKey] ?? undefined;

  return (
    <form.Field name={name}>
      {(field: AnyFieldApi) => (
        <FieldChrome
          variant={variant}
          htmlFor={id}
          label={label}
          description={description}
          error={fieldError(field)}
        >
          <TemplateInput
            id={id}
            catalog={catalog}
            placeholder={fallback}
            value={typeof field.state.value === "string" ? field.state.value : ""}
            onChange={(event) =>
              field.handleChange(event.currentTarget.value || (nullable ? null : ""))
            }
          />
        </FieldChrome>
      )}
    </form.Field>
  );
}
