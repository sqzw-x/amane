import { Badge, Button, Checkbox, Group, Modal, Stack, Table, Text } from "@mantine/core";
import { IconListCheck, IconTrash } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { listFacetRulesOptions } from "@/client/@tanstack/react-query.gen";
import type { FacetKind } from "@/client/types.gen";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { useIdSelection } from "@/hooks/use-id-selection";
import { confirm } from "@/lib/confirm";

export interface FacetRulesPanelProps {
  kind: FacetKind;
  /** 批量撤销 (来自 useFacetIdentityActions 的 deleteRules); 单行按钮传单元素数组. */
  onDeleteRules: (ruleIds: number[]) => void;
  /** 删除进行中. */
  deleting?: boolean;
  /** 删除成功; 由调用方在删除 mutation 成功后触发, 用于清空勾选. */
  deletedTick?: number;
}

/**
 * 爬取侧分类的用户规则 (别名 / 黑名单) 入口 + 弹窗.
 * 按钮位于列表壳顶栏 (不随表体滚动), 弹窗内展示规则表; 删除只有批量入口, 单行按钮提交单元素数组.
 * user_tag 无规则, 由调用方自行不渲染.
 */
export function FacetRulesPanel({
  kind,
  onDeleteRules,
  deleting = false,
  deletedTick,
}: FacetRulesPanelProps) {
  const { t } = useTranslation(["metadata", "common"]);
  const [opened, setOpened] = useState(false);
  const { data: rulesData } = useQuery(listFacetRulesOptions({ path: { kind } }));
  const rules = rulesData?.items ?? [];
  const ruleIds = rules.map((rule) => rule.id);
  // 不传 scope: 规则表无筛选与排序, 可见集合恒等于全集; 也因此不会被父表的筛选动作清空.
  const { selected, selectedIds, toggleOne, toggleAll, isAllSelected, clear } = useIdSelection();

  // 删除成功才清空勾选; 失败时保留, 用户不必重挑.
  useEffect(() => {
    if (deletedTick !== undefined) clear();
  }, [deletedTick, clear]);

  /** 规则删除不可撤销 (不回填历史影片), 但仍是小操作; 只做一次不带选项的确认. */
  async function handleDelete(ids: number[]) {
    if (ids.length === 0) return;
    const ok = await confirm({
      title: t("common:actions.delete"),
      message:
        ids.length === 1
          ? t("manage.ruleDeleteBody", {
              name: rules.find((rule) => rule.id === ids[0])?.source_name ?? "",
            })
          : t("manage.ruleDeleteBodyBatch", { count: ids.length }),
      confirmLabel: t("common:actions.delete"),
    });
    if (!ok) return;
    // 选中态等刷新后再清: 请求失败时保留勾选, 用户不必重新挑一遍.
    onDeleteRules(ids);
  }

  return (
    <>
      <Button
        variant="default"
        size="sm"
        leftSection={<IconListCheck size={16} />}
        onClick={() => setOpened(true)}
      >
        {t("manage.rulesTitle")}
        {rules.length > 0 ? ` (${rules.length})` : ""}
      </Button>

      <Modal
        opened={opened}
        onClose={() => {
          clear();
          setOpened(false);
        }}
        title={t("manage.rulesTitle")}
        size="xl"
        centered
      >
        <Stack gap="sm">
          <Text size="sm" c="dimmed">
            {t("manage.rulesHint")}
          </Text>
          {rules.length === 0 ? (
            <Text size="sm" c="dimmed">
              {t("manage.rulesEmpty")}
            </Text>
          ) : (
            <>
              <Group gap="xs">
                <Button
                  size="xs"
                  variant="light"
                  color="red"
                  leftSection={<IconTrash size={14} />}
                  loading={deleting}
                  disabled={selected.size === 0}
                  onClick={() => void handleDelete(selectedIds)}
                >
                  {t("manage.ruleRemoveSelected", { count: selected.size })}
                </Button>
              </Group>
              {/* 四列宽度之和超过 375px 视口下的弹窗内容区; 交由滚动容器承担横向滚动, 避免列被压窄后逐字换行. */}
              <Table.ScrollContainer minWidth={320}>
                <Table highlightOnHover verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th w={36}>
                        <Checkbox
                          checked={isAllSelected(ruleIds)}
                          onChange={() => toggleAll(ruleIds)}
                        />
                      </Table.Th>
                      <Table.Th>{t("manage.ruleSource")}</Table.Th>
                      <Table.Th>{t("manage.ruleAction")}</Table.Th>
                      <Table.Th>{t("manage.ruleTarget")}</Table.Th>
                      <Table.Th ta="right" w={80}>
                        {t("columns.actions")}
                      </Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {rules.map((rule) => (
                      <Table.Tr key={rule.id}>
                        <Table.Td>
                          <Checkbox
                            checked={selected.has(rule.id)}
                            onChange={() => toggleOne(rule.id)}
                          />
                        </Table.Td>
                        <Table.Td>{rule.source_name}</Table.Td>
                        <Table.Td>
                          <Badge variant="light" color={rule.action === "block" ? "red" : "blue"}>
                            {rule.action === "block"
                              ? t("manage.ruleBlock")
                              : t("manage.ruleAlias")}
                          </Badge>
                        </Table.Td>
                        <Table.Td>{rule.target_name ?? "—"}</Table.Td>
                        <Table.Td>
                          <Group justify="flex-end">
                            <HintedActionIcon
                              variant="subtle"
                              color="red"
                              disabled={deleting}
                              label={t("manage.ruleRemove")}
                              onClick={() => void handleDelete([rule.id])}
                            >
                              <IconTrash size={16} />
                            </HintedActionIcon>
                          </Group>
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            </>
          )}
        </Stack>
      </Modal>
    </>
  );
}
