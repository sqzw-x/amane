/**
 * 收藏星标: 列表与详情共用的外观与 loading 归属.
 *
 * 只管显示与提交中状态, 提交动作由调用方给 — 三种目标的端点与失效范围都不同 (分类走
 * `POST /api/facets/{kind}/batch`, 影片与演员各走自己的批量端点). 取值只来自查询结果, 不预置乐观值;
 * 提交期间按钮进入 loading, 不阻塞同页其它行.
 */

import { IconStar } from "@tabler/icons-react";
import { useTranslation } from "react-i18next";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";

export interface FavoriteStarButtonProps {
  /** 列表与详情的响应字段为可选, 缺省按未收藏处理. */
  isFavorite: boolean | undefined;
  /** 提交中; 列表按行归属, 详情取该页 mutation 的 isPending. */
  loading: boolean;
  onToggle: () => void;
  /** 图标边长, 列表 16、详情 20. 按钮尺寸随默认 md (28px), 与图标大小无关. */
  iconSize: number;
  disabled?: boolean;
}

export function FavoriteStarButton({
  isFavorite,
  loading,
  onToggle,
  iconSize,
  disabled,
}: FavoriteStarButtonProps) {
  const { t } = useTranslation(["metadata", "common"]);
  return (
    <HintedActionIcon
      variant="subtle"
      color={isFavorite ? "yellow" : "gray"}
      loading={loading}
      disabled={disabled}
      aria-pressed={isFavorite}
      label={isFavorite ? t("favorite.remove") : t("favorite.add")}
      onClick={onToggle}
    >
      {isFavorite ? <IconStar size={iconSize} fill="currentColor" /> : <IconStar size={iconSize} />}
    </HintedActionIcon>
  );
}
