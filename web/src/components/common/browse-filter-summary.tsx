import {
  ActionIcon,
  Box,
  Button,
  type MantineColor,
  Popover,
  Tooltip,
  UnstyledButton,
} from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import { IconChevronDown, IconFilterOff, IconTable, IconX } from "@tabler/icons-react";
import { createContext, type ReactNode, useContext, useEffect, useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import classes from "./browse-filter-summary.module.css";
import { HintedActionIcon } from "./hinted-action-icon";

const FilterPopoverPortal = createContext<string | undefined>(undefined);
const escapeGuard = "data-mantine-stop-propagation";

export type FilterMatchMode = "all" | "any";

function indicatorPalette(color: MantineColor) {
  return {
    "--indicator-hue": `var(--mantine-color-${color}-filled)`,
    "--indicator-light-ink": `var(--mantine-color-${color}-9)`,
    "--indicator-dark-ink": `var(--mantine-color-${color}-3)`,
    "--indicator-background": `var(--mantine-color-${color}-light)`,
    "--indicator-hover": `color-mix(in srgb, var(--mantine-color-${color}-filled) 18%, var(--mantine-color-body))`,
  };
}

export function BrowseFilterClearAction({ onClear }: { onClear: () => void }) {
  const { t } = useTranslation("metadata");
  return (
    <Button
      type="button"
      size="compact-sm"
      variant="subtle"
      color="gray"
      leftSection={<IconFilterOff size={14} />}
      onClick={onClear}
      className={classes.toolbarAction}
    >
      {t("search.clearFilters")}
    </Button>
  );
}

export function BrowseFilterSummary({
  children,
  onClear,
}: {
  children: ReactNode;
  onClear: () => void;
}) {
  const { t } = useTranslation("metadata");
  const id = useId();
  return (
    <div id={id} role="group" aria-label={t("search.appliedFilters")} className={classes.summary}>
      <BrowseFilterClearAction onClear={onClear} />
      <FilterPopoverPortal.Provider value={`[id="${id}"]`}>
        <div className={classes.items}>{children}</div>
      </FilterPopoverPortal.Provider>
    </div>
  );
}

export function BrowseFilterGroup({
  label,
  color,
  match,
  preview,
  count,
  onRemove,
  children,
}: {
  label: string;
  color: MantineColor;
  match?: FilterMatchMode;
  preview: string;
  count: number;
  onRemove?: () => void;
  children: ReactNode;
}) {
  const { t } = useTranslation("metadata");
  const portalSelector = useContext(FilterPopoverPortal);
  const [opened, { toggle, close }] = useDisclosure(false);
  const dropdown = useRef<HTMLDivElement>(null);
  const guardedElement = useRef<HTMLElement | null>(null);
  const more = count - 1;
  const matchLabel =
    match == null ? undefined : t(match === "any" ? "search.matchAny" : "search.matchAll");
  const matchBadge = matchLabel != null && (
    <Box
      component="span"
      className={classes.match}
      style={indicatorPalette(match === "any" ? "violet" : "green")}
    >
      {matchLabel}
    </Box>
  );
  const groupName = matchLabel ? `${label} · ${matchLabel}` : label;
  const summary = more > 0 ? `${groupName}: ${preview} +${more}` : `${groupName}: ${preview}`;

  useEffect(() => {
    if (opened && count > 0 && document.activeElement === document.body) {
      dropdown.current?.focus({ preventScroll: true });
    }
  }, [count, opened]);

  return (
    <Box
      className={classes.filter}
      style={indicatorPalette(color)}
      data-opened={opened || undefined}
    >
      <Popover
        opened={opened}
        onDismiss={close}
        position="bottom-start"
        offset={5}
        shadow="md"
        width="max-content"
        floatingStrategy="fixed"
        portalProps={{ target: portalSelector }}
        middlewares={{
          size: {
            padding: 6,
            apply({ availableHeight, elements }) {
              elements.floating.style.setProperty(
                "--filter-dropdown-room",
                `${Math.max(0, availableHeight)}px`,
              );
            },
          },
        }}
        preventPositionChangeWhenVisible={false}
        trapFocus
        returnFocus
      >
        <Popover.Target>
          <UnstyledButton
            type="button"
            className={classes.trigger}
            aria-label={summary}
            data-mantine-stop-propagation={opened || undefined}
            onClick={(event) => {
              event.currentTarget.focus({ preventScroll: true });
              toggle();
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") close();
            }}
          >
            <span className={classes.groupLabel}>{label}</span>
            {matchBadge}
            <span className={classes.preview}>{preview}</span>
            {more > 0 && <span className={classes.count}>+{more}</span>}
            <IconChevronDown size={13} className={classes.chevron} aria-hidden />
          </UnstyledButton>
        </Popover.Target>
        <Popover.Dropdown
          ref={dropdown}
          className={classes.dropdown}
          onFocusCapture={({ target }) => {
            if (!target.hasAttribute(escapeGuard)) {
              target.setAttribute(escapeGuard, "true");
              guardedElement.current = target;
            }
          }}
          onBlurCapture={({ target }) => {
            if (guardedElement.current === target) {
              target.removeAttribute(escapeGuard);
              guardedElement.current = null;
            }
          }}
        >
          <div className={classes.dropdownLabel}>
            <span>{label}</span>
            {matchBadge}
          </div>
          {children}
        </Popover.Dropdown>
      </Popover>
      {onRemove != null && <RemoveFilterAction label={label} onRemove={onRemove} />}
    </Box>
  );
}

function RemoveFilterAction({ label, onRemove }: { label: string; onRemove: () => void }) {
  const { t } = useTranslation("common");
  return (
    <HintedActionIcon
      type="button"
      size="sm"
      variant="subtle"
      color="gray"
      className={classes.action}
      label={t("actions.remove")}
      aria-label={t("actions.remove") + ": " + label}
      onClick={onRemove}
    >
      <IconX size={14} aria-hidden />
    </HintedActionIcon>
  );
}

export function BrowseFilterChip({
  label,
  color = "gray",
  badge,
  onRemove,
  href,
  linkLabel,
}: {
  label: string;
  color?: MantineColor;
  badge?: ReactNode;
  onRemove?: () => void;
  href?: string;
  linkLabel?: string;
}) {
  return (
    <Box className={classes.filter} style={indicatorPalette(color)}>
      {badge != null ? (
        <div className={classes.badge}>{badge}</div>
      ) : (
        <span className={classes.label}>{label}</span>
      )}
      {href != null && linkLabel != null && (
        <Tooltip label={linkLabel} events={{ hover: true, focus: true, touch: false }}>
          <ActionIcon
            component="a"
            href={href}
            target="_blank"
            rel="noreferrer"
            aria-label={linkLabel}
            className={classes.action}
            size="sm"
            variant="subtle"
            color="gray"
          >
            <IconTable size={14} aria-hidden />
          </ActionIcon>
        </Tooltip>
      )}
      {onRemove != null && <RemoveFilterAction label={label} onRemove={onRemove} />}
    </Box>
  );
}
