import { Alert, Box, Center, Group, Loader, NavLink, Paper, Stack, Title } from "@mantine/core";
import { IconAlertCircle } from "@tabler/icons-react";
import { createFileRoute } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { PresetResponse } from "@/client/types.gen";
import { PresetSection } from "@/components/presets/preset-section";
import { usePresetKinds, usePresets } from "@/hooks/use-presets";
import { extractErrorMessage } from "@/lib/api-error";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";

export const Route = createFileRoute("/presets")({
  component: PresetsPage,
});

/** 有左侧类型目录, 正文比其它设置页多占一列宽度. */
const PAGE_MAX_WIDTH = 1280;

/**
 * 页面整体略微左偏.
 *
 * 严格居中时左目录很窄, 占满宽度的正文会被推得看起来偏右. 余量只给左侧三分之一:
 * 偏移随可用宽度自动缩放, 窄屏没有余量, max() 使其退化为 0 而不是负值.
 */
const PAGE_LEFT_MARGIN = `max(0px, calc((100% - ${PAGE_MAX_WIDTH}px) / 3))`;

/** 页面底部留白: 约三分之一视口. 滚到底时最后的输入框落在视口中部而非贴着下沿. */
const PAGE_BOTTOM_PADDING = "calc(var(--amane-vh) / 3)";

/** 左侧是类型目录 (锚点跳转), 右侧按类型分组纵向排列. */
function PresetsPage() {
  const { t } = useTranslation("presets");
  const presets = usePresets();
  const kinds = usePresetKinds();
  const narrow = useNarrowViewport("md");
  const [active, setActive] = useState<string | null>(null);

  const grouped = useMemo(() => {
    const map = new Map<string, PresetResponse[]>();
    for (const kind of kinds.data ?? []) map.set(kind.key, []);
    for (const preset of presets.data?.items ?? []) {
      const list = map.get(preset.kind);
      if (list) list.push(preset);
      else map.set(preset.kind, [preset]);
    }
    return map;
  }, [kinds.data, presets.data]);

  const error = presets.error ?? kinds.error;
  const loading = presets.isLoading || kinds.isLoading;
  const kindList = kinds.data ?? [];
  const current = active ?? kindList[0]?.key ?? null;

  const jump = (key: string) => {
    setActive(key);
    document
      .getElementById(`preset-kind-${key}`)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <Stack
      gap="md"
      pb={PAGE_BOTTOM_PADDING}
      style={{
        // 宽度受上限约束, 余量按 1:2 分给左右: 正文因此落在偏左的位置而不是几何中心.
        maxWidth: PAGE_MAX_WIDTH,
        marginInlineStart: PAGE_LEFT_MARGIN,
        marginInlineEnd: "auto",
      }}
    >
      <Title order={2}>{t("title")}</Title>

      {loading && (
        <Center py="xl">
          <Loader size="sm" />
        </Center>
      )}

      {error && (
        <Alert icon={<IconAlertCircle size={18} />} color="red" variant="light">
          {extractErrorMessage(error, t("loadError"))}
        </Alert>
      )}

      {!loading && !error && kindList.length > 0 && (
        <Group align="flex-start" gap="lg" wrap={narrow ? "wrap" : "nowrap"}>
          {narrow ? (
            <Box w="100%">
              <Group gap={4} wrap="wrap">
                {kindList.map((kind) => (
                  <NavLink
                    key={kind.key}
                    label={t(`kind.${kind.key}` as never, { defaultValue: kind.key })}
                    active={current === kind.key}
                    onClick={() => jump(kind.key)}
                    variant="light"
                    style={{ borderRadius: "var(--mantine-radius-md)", width: "auto" }}
                  />
                ))}
              </Group>
            </Box>
          ) : (
            <Paper withBorder p="xs" w={200} style={{ position: "sticky", top: 12, flexShrink: 0 }}>
              <Stack gap={2}>
                {kindList.map((kind) => (
                  <NavLink
                    key={kind.key}
                    label={t(`kind.${kind.key}` as never, { defaultValue: kind.key })}
                    active={current === kind.key}
                    onClick={() => jump(kind.key)}
                    variant="light"
                    style={{ borderRadius: "var(--mantine-radius-md)" }}
                  />
                ))}
              </Stack>
            </Paper>
          )}

          <Stack gap="xl" style={{ flex: 1, minWidth: 0 }}>
            {kindList.map((kind) => (
              <PresetSection key={kind.key} kind={kind} presets={grouped.get(kind.key) ?? []} />
            ))}
          </Stack>
        </Group>
      )}
    </Stack>
  );
}
