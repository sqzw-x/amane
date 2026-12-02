import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import {
  createPresetMutation,
  deletePresetMutation,
  getConfigQueryKey,
  listPresetKindsOptions,
  listPresetsOptions,
  updatePresetMutation,
} from "@/client/@tanstack/react-query.gen";
import { useAppMutation } from "@/hooks/use-app-mutation";

/** hey-api 的 key 带 baseUrl; 按 `_id` 匹配, 列表与失效才能对上. */
const presetListKey = [{ _id: "listPresets" }];
const presetDependents = [presetListKey, [{ _id: "listLibraries" }], getConfigQueryKey({})];

export function usePresets() {
  return useQuery(listPresetsOptions());
}

export function usePresetKinds() {
  return useQuery(listPresetKindsOptions());
}

export function useCreatePreset() {
  const { t } = useTranslation("presets");
  return useAppMutation({
    mutationOptions: createPresetMutation(),
    invalidates: presetDependents,
    successToast: t("toast.created"),
  });
}

export function useUpdatePreset() {
  const { t } = useTranslation("presets");
  return useAppMutation({
    mutationOptions: updatePresetMutation(),
    invalidates: presetDependents,
    successToast: t("toast.saved"),
  });
}

export function useDeletePreset() {
  const { t } = useTranslation("presets");
  return useAppMutation({
    mutationOptions: deletePresetMutation(),
    invalidates: presetDependents,
    successToast: t("toast.deleted"),
  });
}
