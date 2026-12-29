import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import AddonInstallButton from "./AddonInstallButton";

/** Shown when the GPU add-on is installed without its models: only Install downloads them. */
export default function GpuModelsNotice({ onInstalled }: { onInstalled: () => void }) {
  const { data } = useQuery({ queryKey: ["system", "addons", "gpu"], queryFn: () => api.addon("gpu") });
  if (!data?.note) return null;
  return (
    <div className="mt-2 rounded-xl border border-amber-400/25 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
      <div>{data.note}</div>
      <AddonInstallButton addon="gpu" onInstalled={onInstalled} />
    </div>
  );
}
