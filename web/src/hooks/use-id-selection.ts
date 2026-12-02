import { useCallback } from "react";
import { useResettingState } from "@/hooks/use-resetting-state";

/**
 * 列表多选 - Meta / Actor / Catalog / 库文件 / 订阅源表共用.
 * `toggleAll` / `isAllSelected` 接收当前页 id, 避免把 pageIds 列入 hook 依赖.
 *
 * `scopeKey` 必须覆盖决定可见行的全部状态 (page 除外), 它一变就清空选择 — 不可见的行
 * 无法被看到, 替用户守着这些选择只会让下一次批量操作作用到屏幕外的条目. 表格自己的页大小
 * 由表格拼进 scope, 调用方无需重复. 翻页不清空, 由调用方 `clear()`: 分页是交叠的, 翻走再
 * 翻回来时用户对同一批行的意图通常还在.
 *
 * 可见集合恒等于全集时可以不传 (规则表); 订阅阅读器不传, 它用于跨源多选, 切换来源时不清空.
 */
export function useIdSelection(scopeKey?: string) {
  const [selected, setSelected] = useResettingState(() => new Set<number>(), scopeKey);

  const toggleOne = useCallback(
    (id: number) => {
      setSelected((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
    },
    [setSelected],
  );

  const toggleAll = useCallback(
    (pageIds: readonly number[]) => {
      setSelected((prev) => {
        if (pageIds.length > 0 && pageIds.every((id) => prev.has(id))) {
          return new Set();
        }
        return new Set(pageIds);
      });
    },
    [setSelected],
  );

  const isAllSelected = useCallback(
    (pageIds: readonly number[]) => pageIds.length > 0 && pageIds.every((id) => selected.has(id)),
    [selected],
  );

  const clear = useCallback(() => setSelected(new Set()), [setSelected]);

  const selectedIds = [...selected];

  return {
    selected,
    selectedIds,
    toggleOne,
    toggleAll,
    isAllSelected,
    clear,
  };
}
