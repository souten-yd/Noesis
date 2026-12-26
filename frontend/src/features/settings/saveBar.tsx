import { useEffect, useRef, type MutableRefObject } from "react";
import { create } from "zustand";
import { useToasts } from "../../stores";
import { ghost, primary } from "../news/settingsUi";

/** 保存の帯。下書きを持つ欄は useSaveEntry で名乗り、変えた所があるときだけ画面の下に 1 つの帯（元に戻す・変更を保存）が出る。
 *  保存は order の順（実行時の設定 → AI のモデル名。後者は 3 つの用途へ上書きするので後）。 */
export interface SaveEntry { dirty: boolean; busy?: boolean; blocked?: string; save: () => Promise<unknown>; reset: () => void }
interface Slot { order: number; dirty: boolean; busy: boolean; blocked: string; ref: MutableRefObject<SaveEntry> }
const useSlots = create<{ slots: Record<string, Slot> }>(() => ({ slots: {} }));

export function useSaveEntry(id: string, order: number, entry: SaveEntry) {
  const ref = useRef(entry);
  ref.current = entry;
  const { dirty, busy = false, blocked = "" } = entry;
  useEffect(() => { useSlots.setState((s) => ({ slots: { ...s.slots, [id]: { order, dirty, busy, blocked, ref } } })); }, [id, order, dirty, busy, blocked]);
  useEffect(() => () => { useSlots.setState((s) => { const { [id]: _gone, ...slots } = s.slots; return { slots }; }); }, [id]);
}

export function SaveBar() {
  const slots = useSlots((s) => s.slots);
  const toast = useToasts((s) => s.show);
  const dirty = Object.values(slots).filter((x) => x.dirty).sort((a, b) => a.order - b.order);
  if (dirty.length === 0) return null;
  const busy = dirty.some((x) => x.busy);
  const blocked = dirty.find((x) => x.blocked)?.blocked;
  const save = async () => {
    try {
      for (const x of dirty) await x.ref.current.save();
      toast("保存しました", "success");
    } catch (e) { toast(e instanceof Error ? e.message : "保存できませんでした", "error"); }
  };
  return (
    <div data-testid="save-bar" role="region" aria-label="未保存の変更"
      className="nh-savebar sticky bottom-3 z-20 flex flex-wrap items-center gap-2 rounded-2xl border border-zinc-300 bg-white px-3 py-2.5 shadow-lg dark:border-zinc-700 dark:bg-zinc-900">
      <p role="status" className={`min-w-0 flex-1 basis-16 text-xs ${blocked ? "font-medium text-red-700 dark:text-red-400" : "text-zinc-500"}`}>{blocked || "未保存の変更"}</p>
      <button type="button" className={ghost} disabled={busy} onClick={() => dirty.forEach((x) => x.ref.current.reset())}>元に戻す</button>
      <button type="button" className={primary} disabled={busy || !!blocked} onClick={() => void save()}>{busy ? "保存中…" : "変更を保存"}</button>
    </div>
  );
}
