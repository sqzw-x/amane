import { Collapse, Group, Text } from "@mantine/core";
import type { ReactNode } from "react";
import classes from "./browse-filter-panel.module.css";

export function BrowseFilterPanel({ opened, children }: { opened: boolean; children: ReactNode }) {
  return (
    <Collapse expanded={opened}>
      <div className={classes.panel}>{children}</div>
    </Collapse>
  );
}

export function BrowseFilterSection({
  label,
  icon,
  children,
}: {
  label: string;
  icon: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className={classes.section} aria-label={label}>
      <Group gap={8} className={classes.heading} wrap="nowrap">
        <span aria-hidden>{icon}</span>
        <Text component="h3" size="sm" fw={600}>
          {label}
        </Text>
      </Group>
      {children}
    </section>
  );
}
