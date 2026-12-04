import { useTranslation } from "react-i18next";
import { EnumToggle } from "./enum-toggle";

export function FilterMatchToggle({
  any,
  label,
  onChange,
}: {
  any: boolean;
  label: string;
  onChange: (any: boolean) => void;
}) {
  const { t } = useTranslation("metadata");
  return (
    <EnumToggle
      ariaLabel={label}
      options={["all", "any"]}
      value={any ? "any" : "all"}
      onChange={(value) => onChange(value === "any")}
      getLabel={(value) => (value === "all" ? t("search.matchAll") : t("search.matchAny"))}
    />
  );
}
