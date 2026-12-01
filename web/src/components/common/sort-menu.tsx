import { Button, Menu } from "@mantine/core";
import { IconArrowDown, IconArrowUp, IconArrowsSort } from "@tabler/icons-react";

export interface SortMenuOption<T extends string> {
  value: T;
  label: string;
}

export interface SortMenuProps<T extends string> {
  options: readonly SortMenuOption<T>[];
  sortBy: T | undefined;
  order: "asc" | "desc" | undefined;
  defaultSortBy: T;
  defaultOrder?: "asc" | "desc";
  onChange: (sortBy: T, order: "asc" | "desc") => void;
  /** 无序字段: 选中后不显示也不翻转升降序, 例如随机排序. */
  unorderedValues?: readonly T[];
}

/**
 * 合并"排序字段 + 升降序"为单一菜单按钮.
 * 选中新字段用 defaultOrder; 再点同一字段则翻转升降序.
 */
export function SortMenu<T extends string>({
  options,
  sortBy,
  order,
  defaultSortBy,
  defaultOrder = "desc",
  onChange,
  unorderedValues = [],
}: SortMenuProps<T>) {
  const active = sortBy ?? defaultSortBy;
  const activeOrder = order ?? defaultOrder;
  const activeLabel = options.find((o) => o.value === active)?.label ?? active;
  const OrderIcon = activeOrder === "asc" ? IconArrowUp : IconArrowDown;
  const isUnordered = (value: T) => unorderedValues.includes(value);

  return (
    <Menu shadow="md" width={200} position="bottom-end">
      <Menu.Target>
        <Button
          variant="default"
          size="sm"
          leftSection={<IconArrowsSort size={16} />}
          rightSection={isUnordered(active) ? undefined : <OrderIcon size={14} />}
        >
          {activeLabel}
        </Button>
      </Menu.Target>
      <Menu.Dropdown>
        {options.map((opt) => {
          const selected = opt.value === active;
          return (
            <Menu.Item
              key={opt.value}
              rightSection={
                selected && !isUnordered(opt.value) ? (
                  activeOrder === "asc" ? (
                    <IconArrowUp size={14} />
                  ) : (
                    <IconArrowDown size={14} />
                  )
                ) : undefined
              }
              fw={selected ? 600 : undefined}
              onClick={() => {
                // 无序字段的方向没有意义: 再次点击不触发变更, 也不写入地址.
                if (selected && isUnordered(opt.value)) return;
                if (selected) {
                  onChange(opt.value, activeOrder === "asc" ? "desc" : "asc");
                } else {
                  onChange(opt.value, defaultOrder);
                }
              }}
            >
              {opt.label}
            </Menu.Item>
          );
        })}
      </Menu.Dropdown>
    </Menu>
  );
}
