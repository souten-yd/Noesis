import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** ControlDeck との連携（backend/noesis/link_router.py）。管理者だけ。鍵の値は出てこない（名前と時刻だけ）。 */
export interface LinkPeer { id: number; name: string; fingerprint: string; created_at: string; last_seen_at: string; revoked: boolean; kind?: "controldeck" | "noesis" }
export interface LinkSecret { name: string; received_at: string; peer_id: number; peer: string; present: boolean }
export interface LinkJobs { queued: number; leased: number; expired: number; dead: number; done_24h: number; queued_by_kind: Record<string, number> }
/** この機器の LAN の URL の候補と、発見の応答（UDP）の状態。127.0.0.1 待ち受けなら urls は空。 */
export interface LinkLan { lan: boolean; discovery_port: number; answering: boolean; urls: string[] }
export interface LinkStatus {
  fingerprint: string; peers: LinkPeer[]; secrets: LinkSecret[]; pairing: { expires_at: string; wrong: number } | null; jobs: LinkJobs; allowed_secrets: string[];
  lan: LinkLan;
}
export interface PairingStart { code: string; expires_at: string; expires_in: number; fingerprint: string; public_key: string }

export type Platform = "qnap" | "linux";
/** 「QNAP」「Linux」の表示（相手や自分の platform。空・知らない値は出さない）。 */
export const platformLabel = (p: string | undefined): string => (p === "qnap" ? "QNAP" : p === "linux" ? "Linux" : "");
/** 「QNAP『名前』」「Linux『名前』」。種類が分からなければ名前だけ。殻の帯（ReplicaBanner）も使うので、設定のカードではなくここに置く（カードごと入口の束に入れない）。 */
export const machine = (platform: string | undefined, name: string | undefined) => [platformLabel(platform), name ? `「${name}」` : ""].filter(Boolean).join("") || "相手";
/** この Noesis が動いている場所（/health。認証なし）。 */
export const useOwnPlatform = () => useQuery({ queryKey: ["health"], queryFn: () => api<{ platform?: string }>("/health"), staleTime: 300_000 });

const KEY = ["link"] as const;

/** つなぐ番号を出している間・相手が来るのを待つ間は 3 秒ごとに読む（つながったら一覧に出る）。 */
export const useLink = (poll: boolean) => useQuery({ queryKey: KEY, queryFn: () => api<LinkStatus>("/link"), refetchInterval: poll ? 3000 : false });

export function useStartPairing() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: () => api<PairingStart>("/link/pairing", { method: "POST" }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}
export function useCancelPairing() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: () => api<{ ok: boolean }>("/link/pairing", { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}
export function useRevokePeer() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (id: number) => api<{ ok: boolean }>(`/link/peers/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}

/** 「たずねる」の行き先（つないだ ControlDeck の画面の URL）。つないでいない・知らせていないときは空文字。管理者でなくても読める。 */
export const useAskTarget = () => useQuery({ queryKey: ["ask-target"], queryFn: () => api<{ url: string }>("/link/ask-target"), staleTime: 60_000 });
