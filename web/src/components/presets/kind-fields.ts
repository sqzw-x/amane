import type { PresetKindResponse } from "@/client/types.gen";
import { FieldRouter } from "@/components/schema-form/fields";
import {
  isArray,
  isBool,
  isDict,
  isEnum,
  isNumeric,
  isObject,
  isPath,
  isText,
  resolveSchema,
  type JSONSchemaObject,
} from "@/components/schema-form/schema";

/** 预设页的表单实例类型; 内容编辑区只用 FieldRouter 需要的绑定能力. */
export type PresetFormInstance = Parameters<typeof FieldRouter>[0]["form"];

/**
 * 一个 preset kind 的字段清单, 由后端 schema 推出.
 *
 * 顺序按 schema 声明, 不在这里另维护一份: 新增 kind 时界面自动跟上, 也不需要为它补前端代码.
 */
export function kindFields(kind: PresetKindResponse): { key: string; schema: JSONSchemaObject }[] {
  const resolved = resolveSchema(
    kind.content_schema as JSONSchemaObject,
    kind.content_schema as JSONSchemaObject,
  );
  const properties = resolved.properties ?? {};
  return Object.entries(properties).map(([key, schema]) => ({ key, schema }));
}

/** 该 kind 是否只有标量字段: 决定内容区用表格还是表单渲染. */
export function isScalarKind(kind: PresetKindResponse): boolean {
  return kindFields(kind).every(({ schema }) => {
    if (isText(schema) || isNumeric(schema) || isBool(schema) || isEnum(schema)) return true;
    if (isPath(schema)) return true;
    if (isArray(schema) || isDict(schema) || isObject(schema)) return false;
    // 组合类型 (可空标量) 递归看具体值分支.
    const branches = schema.anyOf;
    if (Array.isArray(branches)) {
      return branches.some((branch) => typeof branch === "object" && branch.type === "string");
    }
    return false;
  });
}
