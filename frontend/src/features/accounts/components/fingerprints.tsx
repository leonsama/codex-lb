import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Fingerprint } from "lucide-react";
import { createContext, useContext, useState } from "react";
import { useTranslation } from "react-i18next";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { AccountSummary } from "@/features/accounts/schemas";
import { usePrivacyStore } from "@/hooks/use-privacy";
import { get, post } from "@/lib/api-client";

const base = "/api/accounts/fingerprints";
const path = (id: string) =>
  "/api/accounts/" + encodeURIComponent(id) + "/fingerprints";
const options = z.object({
  revision: z.string(),
  models: z.record(z.string(), z.array(z.string())),
  references: z.array(z.string()),
});
const result = z.object({
  accountId: z.string(),
  model: z.string(),
  effort: z.string(),
  revision: z.string(),
  testedAt: z.string(),
  status: z.enum([
    "match",
    "mismatch",
    "uncertain",
    "failed",
    "skipped",
    "unsupported",
  ]),
  score: z.number().nullable(),
  candidate: z.string().nullable(),
  samples: z.number(),
  reason: z.string().nullable(),
});
type Result = z.infer<typeof result>;
const latestKey = ["fingerprints", "latest"];
const pref = "codex-lb.fingerprint.settings";
function preferences() {
  try {
    return z
      .object({ model: z.string(), effort: z.string() })
      .parse(JSON.parse(localStorage.getItem(pref) || "{}"));
  } catch {
    return { model: "", effort: "medium" };
  }
}
function useOptions() {
  return useQuery({
    queryKey: ["fingerprints", "options"],
    queryFn: () => get(base + "/options", options),
    retry: false,
  });
}
function useText() {
  const { i18n } = useTranslation();
  const zh = i18n.language?.startsWith("zh");
  return (cn: string, en: string) => (zh ? cn : en);
}
const labels = {
  match: ["指纹一致", "Match"],
  mismatch: ["疑似不符", "Possible mismatch"],
  uncertain: ["证据不足", "Inconclusive"],
  failed: ["请求失败", "Failed"],
  skipped: ["已跳过", "Skipped"],
  unsupported: ["不支持", "Unsupported"],
} as const;
function Verdict({ item }: { item: Result }) {
  const t = useText();
  const [cn, en] = labels[item.status];
  return (
    <span
      className={
        item.status === "match"
          ? "text-emerald-600 dark:text-emerald-400"
          : item.status === "mismatch"
            ? "text-destructive"
            : "text-muted-foreground"
      }
    >
      {t(cn, en)}
    </span>
  );
}
export const FingerprintContext = createContext<{
  open: (id: string) => void;
  latest: Map<string, Result>;
} | null>(null);
export function useFingerprintPage(enabled: boolean) {
  const [target, setTarget] = useState<string | null>(null);
  const { data } = useQuery({
    queryKey: latestKey,
    queryFn: () => get(base + "/latest", result.array()),
    enabled,
    retry: false,
  });
  return {
    target,
    setTarget,
    value: {
      open: setTarget,
      latest: new Map(data?.map((item) => [item.accountId, item])),
    },
  };
}
export function FingerprintAction({
  id,
  disabled,
}: {
  id: string;
  disabled: boolean;
}) {
  const ctx = useContext(FingerprintContext);
  const t = useText();
  return (
    ctx && (
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-8 gap-1.5 text-xs"
        disabled={disabled}
        onClick={() => ctx.open(id)}
      >
        <Fingerprint className="size-4" />
        {t("指纹检测", "Fingerprint")}
      </Button>
    )
  );
}
export function FingerprintBadge({ id }: { id: string }) {
  const item = useContext(FingerprintContext)?.latest.get(id);
  if (!item) return null;
  return (
    <span className="block truncate text-[11px] text-muted-foreground">
      <Verdict item={item} /> · {item.model} ·{" "}
      {new Date(item.testedAt).toLocaleDateString()}
    </span>
  );
}
function Details({ item }: { item: Result }) {
  const t = useText();
  return (
    <div className="text-xs leading-5">
      <Verdict item={item} /> · {item.model} · {item.effort} · {item.samples}{" "}
      {t("次", "samples")}
      {item.candidate && (
        <>
          {" "}
          · {t("候选", "Candidate")} {item.candidate}{" "}
          {((item.score ?? 0) * 100).toFixed(1)}%
        </>
      )}
      <div className="break-words text-muted-foreground">
        {new Date(item.testedAt).toLocaleString()} · {item.revision.slice(0, 8)}{" "}
        {item.reason}
      </div>
    </div>
  );
}

type Props = { accounts: AccountSummary[]; target: string; close: () => void };
export function FingerprintDialog({ accounts, target, close }: Props) {
  const t = useText();
  const blurred = usePrivacyStore((s) => s.blurred);
  const client = useQueryClient();
  const { data, error } = useOptions();
  const batch = target === "";
  const [settings, setSettings] = useState(preferences);
  const [include, setInclude] = useState(false);
  const [busy, setBusy] = useState(false);
  const [rows, setRows] = useState<{ name: string; item?: Result }[]>([]);
  const history = useQuery({
    queryKey: ["fingerprints", "history", target],
    queryFn: () => get(path(target), result.array()),
    enabled: !batch,
    retry: false,
  });
  const names = Object.keys(data?.models ?? {});
  const model = settings.model || names[0] || "";
  const levels = data?.models[model] ?? [];
  const effort = levels.includes(settings.effort)
    ? settings.effort
    : levels.includes("medium")
      ? "medium"
      : (levels[Math.max(0, levels.indexOf("low") + 1)] ?? levels[0]);
  const selected = accounts.filter((a) =>
    batch ? include || a.status !== "paused" : a.accountId === target,
  );
  const run = async () => {
    if (!data || busy || !effort) return;
    setBusy(true);
    setRows([]);
    try {
      try {
        localStorage.setItem(pref, JSON.stringify({ model, effort }));
      } catch {
        /* Storage may be disabled. */
      }
      for (const account of selected) {
        const name = account.displayName || account.email;
        try {
          const item = await post(path(account.accountId), result, {
            body: {
              model,
              effort,
              revision: data.revision,
              includePaused: batch ? include : account.status === "paused",
            },
            timeoutMs: 390000,
          });
          setRows((prev) => [...prev, { name, item }]);
          if (["match", "mismatch", "uncertain"].includes(item.status)) {
            client.setQueryData<Result[]>(latestKey, (prev) => [
              item,
              ...(prev ?? []).filter((x) => x.accountId !== item.accountId),
            ]);
          }
        } catch {
          setRows((prev) => [...prev, { name }]);
        }
      }
      if (!batch) void history.refetch();
    } finally {
      setBusy(false);
    }
  };
  const selectStyle = "mt-1 w-full rounded-md border bg-background p-2 text-sm";
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) close();
      }}
    >
      <DialogContent className="max-h-[88vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>
            {batch
              ? t("批量指纹检测", "Batch fingerprints")
              : t("指纹检测", "Fingerprint check")}
          </DialogTitle>
          <DialogDescription>
            {t(
              "每个账户发送 1 至 3 次真实请求，消耗订阅额度。匹配分数仅表示行为相似度。检测期间请保持此页面打开。",
              "Uses 1–3 real requests per account. Scores indicate behavioral similarity only. Keep this page open.",
            )}
          </DialogDescription>
        </DialogHeader>
        {!batch && (
          <span className={blurred ? "privacy-blur" : ""}>
            {selected[0]?.displayName}
          </span>
        )}
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label>
            {t("检测模型", "Model")}
            <select
              className={selectStyle}
              disabled={busy}
              value={model}
              onChange={(e) =>
                setSettings({ ...settings, model: e.target.value })
              }
            >
              {model && !names.includes(model) && (
                <option value={model} disabled>
                  {t("请重新选择", "Reselect model")}
                </option>
              )}
              {names.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <label>
            {t("推理强度", "Reasoning effort")}
            <select
              className={selectStyle}
              disabled={busy}
              value={effort ?? ""}
              onChange={(e) =>
                setSettings({ ...settings, effort: e.target.value })
              }
            >
              {levels.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
        </div>
        {batch && (
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={include}
              disabled={busy}
              onChange={(e) => setInclude(e.target.checked)}
            />
            {t("包含已暂停账户", "Include paused accounts")}
          </label>
        )}
        {(error || (data && !names.length)) && (
          <p role="alert">
            {t("无法获取可检测模型", "No supported models available")}
          </p>
        )}
        <Button
          disabled={busy || !selected.length || !effort}
          onClick={() => void run()}
        >
          {busy
            ? t("检测中", "Checking") +
              " " +
              rows.length +
              "/" +
              selected.length
            : t("开始检测", "Run check") + " (" + selected.length + ")"}
        </Button>
        {rows.map(({ name, item }, i) => (
          <div key={i} className="border-t pt-2">
            <b className={blurred ? "privacy-blur text-xs" : "text-xs"}>
              {name}
            </b>
            {item ? (
              <Details item={item} />
            ) : (
              <p role="alert">{t("请求失败", "Request failed")}</p>
            )}
          </div>
        ))}
        {!batch && (
          <details>
            <summary className="cursor-pointer text-sm">
              {t("近 30 天记录", "30-day history")} ({history.data?.length ?? 0}
              )
            </summary>
            {history.isError && (
              <p>{t("历史记录加载失败", "Could not load history")}</p>
            )}
            {history.data?.map((item) => (
              <div className="mt-2 border-t pt-2" key={item.testedAt}>
                <Details item={item} />
              </div>
            ))}
          </details>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function FingerprintSettings() {
  const t = useText();
  const info = useOptions();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const update = async () => {
    setBusy(true);
    try {
      const next = await post(base + "/update", options, { timeoutMs: 100000 });
      setMessage(
        next.revision === info.data?.revision
          ? t("已是最新版本", "Already current")
          : t("已更新", "Updated"),
      );
      await info.refetch();
    } catch {
      setMessage(
        t(
          "更新失败，请检查网络及兼容性",
          "Update failed. Check connectivity and compatibility.",
        ),
      );
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="space-y-3 rounded-xl border p-4">
      <h3 className="font-semibold">
        {t("模型指纹库", "Model fingerprints")} · ModelTrace
      </h3>
      <p className="text-xs text-muted-foreground">
        {info.data?.revision.slice(0, 12)} · {info.data?.references.join(", ")}
      </p>
      <Button variant="outline" disabled={busy} onClick={() => void update()}>
        {busy
          ? t("检查中…", "Checking…")
          : t("检查并更新指纹库", "Check and update references")}
      </Button>
      <p role="status" className="text-sm">
        {message}
      </p>
    </section>
  );
}
