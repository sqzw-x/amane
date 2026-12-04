import { Checkbox, Group, Input, Text, TextInput } from "@mantine/core";
import { IconId, IconUser } from "@tabler/icons-react";
import { Fragment, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ActorGender } from "@/client/types.gen";
import { BrowseFilterPanel, BrowseFilterSection } from "@/components/common/browse-filter-panel";
import { TriStateSegment } from "@/components/common/tri-state-segment";
import { useResettingState } from "@/hooks/use-resetting-state";
import {
  ACTOR_GENDERS,
  ACTOR_RANGE_FILTERS,
  type ActorFilterPatch,
  type ActorFilterValues,
  type ActorRangeFilter,
  birthdayBoundsFromAge,
  parseActorRangeInput,
} from "@/lib/actors/browse";
import { BrowseFacetPicker } from "./browse-facet-picker";
import classes from "./actor-filter-controls.module.css";

type ActorFilterControlsProps = {
  opened: boolean;
  filters: ActorFilterValues;
  onChange: (patch: ActorFilterPatch) => void;
};

const rangeEnds: readonly ("min" | "max")[] = ["min", "max"];
type RangeInput = { min?: string; max?: string };

function RangeInputs({
  label,
  kind,
  values,
  resetKey,
  onCommit,
}: {
  label: string;
  kind: ActorRangeFilter["kind"] | "age";
  values: RangeInput;
  resetKey?: string;
  onCommit: (values: RangeInput) => void;
}) {
  const { t } = useTranslation("metadata");
  const initial = { min: values.min ?? "", max: values.max ?? "" };
  const [fields, setFields] = useResettingState(() => initial, resetKey ?? JSON.stringify(initial));
  const result =
    fields.min === initial.min && fields.max === initial.max
      ? undefined
      : parseActorRangeInput(kind, fields.min, fields.max);
  const issue = result && "error" in result ? result.error : undefined;
  const numeric = kind === "int" || kind === "age";
  const width = kind === "date" ? 118 : kind === "cup" ? 56 : 72;
  const minLabel = t(
    kind === "date"
      ? "actors.dateMinPlaceholder"
      : kind === "cup"
        ? "actors.cupMinPlaceholder"
        : "actors.rangeMin",
  );
  const maxLabel = t(
    kind === "date"
      ? "actors.dateMaxPlaceholder"
      : kind === "cup"
        ? "actors.cupMaxPlaceholder"
        : "actors.rangeMax",
  );
  const error =
    issue === "date"
      ? t("actors.rangeInvalidDate")
      : issue === "int"
        ? t(kind === "age" ? "actors.rangeInvalidAge" : "actors.rangeInvalidInteger")
        : issue === "order"
          ? t("actors.rangeInverted")
          : undefined;

  function commit() {
    if (result == null || "error" in result) return;
    setFields({ min: result.min ?? "", max: result.max ?? "" });
    if (result.min !== values.min || result.max !== values.max) onCommit(result);
  }

  return (
    <Input.Wrapper
      label={label}
      size="sm"
      error={error}
      style={{ width: width * 2 + 15 }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) commit();
      }}
      onKeyDown={(event) => {
        if (
          event.key !== "Enter" ||
          event.nativeEvent.isComposing ||
          event.nativeEvent.keyCode === 229
        )
          return;
        event.preventDefault();
        commit();
      }}
    >
      <Group gap={4} wrap="nowrap">
        {rangeEnds.map((key) => (
          <Fragment key={key}>
            {key === "max" && (
              <Text size="sm" c="dimmed" aria-hidden>
                –
              </Text>
            )}
            <TextInput
              size="sm"
              w={width}
              aria-label={label + ": " + (key === "min" ? minLabel : maxLabel)}
              placeholder={key === "min" ? minLabel : maxLabel}
              inputMode={numeric ? "numeric" : undefined}
              error={error != null}
              value={fields[key]}
              onChange={(event) => setFields({ ...fields, [key]: event.currentTarget.value })}
            />
          </Fragment>
        ))}
      </Group>
    </Input.Wrapper>
  );
}

function BirthplaceInput({
  value,
  onCommit,
}: {
  value: string | undefined;
  onCommit: (value: string | undefined) => void;
}) {
  const { t } = useTranslation("metadata");
  const [text, setText] = useResettingState(() => value ?? "", value);
  function commit() {
    const next = text.trim() || undefined;
    setText(next ?? "");
    if (next !== value) onCommit(next);
  }
  return (
    <TextInput
      label={t("browse.person.birthplace")}
      size="sm"
      value={text}
      placeholder={t("actors.birthplacePlaceholder")}
      onChange={(event) => setText(event.currentTarget.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (
          event.key !== "Enter" ||
          event.nativeEvent.isComposing ||
          event.nativeEvent.keyCode === 229
        )
          return;
        event.preventDefault();
        commit();
      }}
      w={160}
    />
  );
}

const GENDER_I18N = {
  female: "browse.person.genderFemale",
  male: "browse.person.genderMale",
  unknown: "browse.person.genderUnknown",
} as const;

export function ActorFilterControls({ opened, filters, onChange }: ActorFilterControlsProps) {
  const { t } = useTranslation("metadata");
  const [ageInput, setAgeInput] = useState<RangeInput & { birthdays: string }>();
  const birthdays = JSON.stringify([filters.birthday_min, filters.birthday_max]);

  return (
    <BrowseFilterPanel opened={opened}>
      <BrowseFilterSection label={t("actors.filterBasics")} icon={<IconUser size={16} />}>
        <div className={classes.basics}>
          <Checkbox.Group
            label={t("browse.person.gender")}
            size="sm"
            value={filters.gender}
            onChange={(values) =>
              onChange({
                gender: values.filter((value): value is ActorGender =>
                  ACTOR_GENDERS.some((gender) => gender === value),
                ),
              })
            }
          >
            <Group gap="sm" className={classes.genderOptions}>
              {ACTOR_GENDERS.map((gender) => (
                <Checkbox key={gender} value={gender} label={t(GENDER_I18N[gender])} />
              ))}
            </Group>
          </Checkbox.Group>
          <TriStateSegment
            label={t("actors.filterPerson")}
            value={filters.has_person}
            anyLabel={t("search.hasFilesAny")}
            yesLabel={t("actors.filterHasPerson")}
            noLabel={t("actors.filterNoPerson")}
            onChange={(has_person) => onChange({ has_person })}
          />
          <TriStateSegment
            label={t("actors.filterImage")}
            value={filters.has_image}
            anyLabel={t("search.hasFilesAny")}
            yesLabel={t("actors.filterHasImage")}
            noLabel={t("actors.filterNoImage")}
            onChange={(has_image) => onChange({ has_image })}
          />
          <div className={classes.userTags}>
            <BrowseFacetPicker
              kind="user_tag"
              label={t("detail.userTags")}
              ids={filters.user_tag_id ?? []}
              enabled={opened}
              match={{
                any: filters.user_tag_match === "any",
                onChange: (any) => onChange({ user_tag_match: any ? "any" : undefined }),
              }}
              onChange={(user_tag_id) => onChange({ user_tag_id })}
            />
          </div>
        </div>
      </BrowseFilterSection>
      <BrowseFilterSection label={t("actors.filterProfile")} icon={<IconId size={16} />}>
        <Group gap="md" align="flex-start" wrap="wrap">
          <RangeInputs
            label={t("actors.age")}
            kind="age"
            resetKey={birthdays}
            values={ageInput?.birthdays === birthdays ? ageInput : {}}
            onCommit={(values) => {
              const patch = birthdayBoundsFromAge(values.min, values.max);
              setAgeInput({
                ...values,
                birthdays: JSON.stringify([patch.birthday_min, patch.birthday_max]),
              });
              onChange(patch);
            }}
          />
          {ACTOR_RANGE_FILTERS.map((range) => (
            <RangeInputs
              key={range.min}
              label={t(range.labelKey)}
              kind={range.kind}
              values={{ min: filters[range.min]?.toString(), max: filters[range.max]?.toString() }}
              onCommit={({ min, max }) => {
                if (range.kind === "date") setAgeInput(undefined);
                onChange({
                  [range.min]: range.kind === "int" && min != null ? Number(min) : min,
                  [range.max]: range.kind === "int" && max != null ? Number(max) : max,
                });
              }}
            />
          ))}
          <BirthplaceInput
            value={filters.birthplace}
            onCommit={(birthplace) => onChange({ birthplace })}
          />
        </Group>
      </BrowseFilterSection>
    </BrowseFilterPanel>
  );
}
