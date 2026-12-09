import { ActionIcon, Tooltip } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconLanguage } from "@tabler/icons-react";
import { useMutation } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { translateMetadataFieldMutation } from "@/client/@tanstack/react-query.gen";
import type { MetadataField } from "@/client/types.gen";
import type { FieldRightSectionContext } from "@/components/schema-form/schema";
import { extractErrorMessage } from "@/lib/api-error";

interface TranslatableFieldSpec {
  field: MetadataField;
  isArray: boolean;
}

const TRANSLATABLE_FIELD_MAP: Partial<Record<string, TranslatableFieldSpec>> = {
  title: { field: "title", isArray: false },
  plot: { field: "plot", isArray: false },
  studio: { field: "studio", isArray: false },
  publisher: { field: "publisher", isArray: false },
  series: { field: "series", isArray: false },
  actors: { field: "actors", isArray: true },
  directors: { field: "directors", isArray: true },
  tags: { field: "tags", isArray: true },
};

function extractStringItems(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function FieldTranslateButton({
  field,
  isArray,
  value,
  onChange,
}: {
  field: MetadataField;
  isArray: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const { t } = useTranslation(["metadata", "common"]);

  const mutation = useMutation({
    ...translateMetadataFieldMutation(),
    onSuccess: (res) => {
      if (!res.changed) {
        notifications.show({ message: t("edit.translateUnchanged"), color: "blue" });
        return;
      }
      if (isArray) {
        if (res.items != null) onChange(res.items);
      } else if (res.text != null) {
        onChange(res.text);
      }
    },
    onError: (err) => {
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      });
    },
  });

  const items = isArray ? extractStringItems(value) : [];
  const text = !isArray && typeof value === "string" ? value : "";
  const hasContent = isArray
    ? items.some((item) => item.trim().length > 0)
    : text.trim().length > 0;

  function handleTranslate() {
    if (!hasContent || mutation.isPending) return;
    mutation.mutate({
      body: isArray ? { field, items } : { field, text },
    });
  }

  return (
    <Tooltip label={t("edit.translateField")} withArrow>
      <span style={{ display: "inline-flex" }}>
        <ActionIcon
          type="button"
          variant="subtle"
          color="gray"
          size="sm"
          aria-label={t("edit.translateField")}
          loading={mutation.isPending}
          disabled={!hasContent}
          onClick={handleTranslate}
        >
          <IconLanguage size={16} />
        </ActionIcon>
      </span>
    </Tooltip>
  );
}

/** 为编辑影片表单中的可翻译字段提供输入框右侧翻译按钮. */
export function renderMetadataFieldRightSection({
  name,
  value,
  onChange,
}: FieldRightSectionContext): ReactNode {
  const dot = name.indexOf(".");
  const fieldKey = dot >= 0 ? name.slice(dot + 1) : name;
  const spec = TRANSLATABLE_FIELD_MAP[fieldKey];
  if (!spec) return undefined;
  return (
    <FieldTranslateButton
      field={spec.field}
      isArray={spec.isArray}
      value={value}
      onChange={onChange}
    />
  );
}
