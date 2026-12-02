import { useCallback, useState } from "react";

/**
 * 行内收藏提交的 loading 归属.
 *
 * mutation 的 `isPending` 由实例共享, 直接用会让同页所有星标一起进入 loading. 这里按条目 id 记录
 * 正在提交的目标, 只有被点的那一行进入 loading; 批量动作应使用独立的 mutation 实例.
 */
export function useFavoritePending() {
  const [pendingIds, setPendingIds] = useState<ReadonlySet<number>>(() => new Set());

  const run = useCallback(async (id: number, task: () => Promise<unknown>) => {
    setPendingIds((prev) => new Set(prev).add(id));
    try {
      await task();
    } catch {
      // 调用方的 onError 已提示, 这里只负责撤销 loading.
    } finally {
      setPendingIds((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  }, []);

  return { pendingIds, run };
}
