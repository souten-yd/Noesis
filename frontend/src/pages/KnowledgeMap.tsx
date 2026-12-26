import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type Graph from "graphology";
import type Sigma from "sigma";
import { REL_COLOR, REL_LABEL, REL_TYPES, exportZip, neighbors, type GraphEdge, type GraphNode, type RelType } from "../api/kg";
import { Sheet } from "../components/ui";
import { IconSettings } from "../layouts/nav";
import { useExpertOn } from "../features/ui/useUiPrefs";
import { useMapSearch } from "../stores";
import { useDebounced } from "../lib/useDebounced";
import { ENTITY_TYPE_COLOR, ENTITY_TYPE_COLOR_DARK, ENTITY_TYPE_LABEL, useEntities, type EntityType } from "../api/news";
import { communityMembers, useOverview, useOverviewFirst, type OverviewNode } from "../api/things";
import { CLUSTER_DARK, CLUSTER_LIGHT, NO_CLUSTER, fallbackImportance, layoutMilkyway, layoutOverview, placeNear, radiusOf, scatterOutside, separateCircles, countOverlaps, sizeCap, degreeTiers, makeFreeSpace, tierDim, tierRadius, frameScale, zoomSize, RADIUS_MAX, TOP_GLOW, type Pos } from "../features/knowledge/mapLayout";
import { Card, field, ghost, primary } from "../features/news/settingsUi";

/** 知識の地図（/map）。Obsidian のグラフビューのように、**最初に全体**（サーバーが返す主要な点＝上限は設定 map.limits・既定は docs/ARCHITECTURE.md「地図の上限」と、まとまりの代表）を出し、近づく（拡大・まとまりを押す）と中を開く。
 *  - 配置は重力のように: 夜にサーバーが ForceAtlas2 で計算して保存した座標（x・y）で出す（毎回形が変わらない）。大きな点は離れ、小さな点は重い点の周りに集まる。
 *    保存が無い（まだ夜の計算が済んでいない）ときは、まとまりごとの塊（mapLayout.layoutOverview）で出す。あとから足す点は、つながる点の近くへ置く。
 *  - 銀河の見た目（2026-11-25）: 点の半径は 2〜9（重要度を平方根で縮め上位 5% で頭打ち）。色＝既定はまとまりごと（Nebula のパレット）・設定で種類ごと。背景はダークが深い紺・ライトが白に近い灰。
 *    線は 1 色の灰青・半透明で細く、背景の canvas に描く（sigma は透明度を無視するため）。触れた点（ホバー・タップ）と選んだ点は、つながる点と線を明るく（線は関係の型の色）・ほかを薄く。
 *    重要度の高い点はやわらかく光る（canvas・加算の合成）。右上の歯車の板（段 5。地図の上に残るのは歯車だけ）: 見え方（銀河・星座・恒星系の絵つきカード・自分で保存）・表示・色・絞り込み・力（変えると画面で短く再配置）。型・設定は端末の localStorage。
 *  - 検索: 殻の下の入力欄「地図で探す」（FindBox・useMapSearch）に語を入れると「強調」（一致は大きく・ほかは薄く）か「絞る」（一致と近傍だけ）を選べ、一致した点へ寄る。全体に無い一致は近傍ごと足す。
 *  - ローカル: 選んだ点の周りを、深さ 1〜3 のつまみで（点を押す → 「ローカルで見る」）。小さな絵なので、画面側で ForceAtlas2 を回して置く。「全体へ戻る」で最初の絵へ。
 *  - 名前の出し方: 重要度の大きい 24 点はいつも、ほかは大きな点から順に、拡大するほど細かく（sigma の名前の間引き）。
 *  軽さ（2026-12-02）: 背景の線は世界の座標の Path2D（edgePaths）を覚え、カメラの移動では変換だけ変える。見た目・点と線の数は同じ（画素の差は最大 8/255・0.3% 以下）。
 *  描画は sigma.js（WebGL）＋ graphology を地図を開いたときに遅延読み込み（版固定）。 */
const PERIODS: [number, string][] = [[0, "全期間"], [30, "30 日"], [90, "90 日"], [365, "1 年"]];
const CONFS: [number, string][] = [[0, "すべて"], [0.3, "0.3 以上"], [0.5, "0.5 以上"], [0.7, "0.7 以上"]];
const NODE_COLOR = ENTITY_TYPE_COLOR, NODE_COLOR_DARK = ENTITY_TYPE_COLOR_DARK;      // 種類の色は Things の札と同じ（api/news.ts）
const LOCAL_LIMIT = [200, 400, 700, 900, 1000];      // ローカルの深さ 1〜5 ごとの辺の上限（サーバーの上限は 1000。点の数は辺の数を超えない）
const LOCAL_HUB_K = 20;      // 深さ 3 以上は、点 1 つにつき読む辺をこの数までに絞る（ハブで広がりすぎない）
const LOCAL_FADE = [1, 1, 0.82, 0.64, 0.46, 0.35];      // 深さ（始めの点 0・1 段目 1…）ごとの濃さ。深いほど薄く
/** 点がこの数を超えたら重い所を省く（点が数万でも固まらないように。ARCHITECTURE「地図の上限」）: 動かしている間は線と名前を描かない・触れた点の強調は選んだときだけ・
 *  名前のしきい値を上げる・力による再配置はしない。線は強い順に EDGE_DRAW_MAX 本まで（静止したときだけ）。 */
const BIG_N = 4000;
const MAX_RATIO = 1.5;      // 引いて見られる最大（sigma の maxCameraRatio）。丸が重ならない倍率 m の計算に使う（autoFit）
const EDGE_DRAW_MAX = 60000;
const MOVE_IDLE_MS = 140;
const maxOf = (a: number[], init = -Infinity) => a.reduce((m, v) => (v > m ? v : m), init);      // Math.max(...a) は点が十万近いと引数の上限で落ちる
const minOf = (a: number[], init = Infinity) => a.reduce((m, v) => (v < m ? v : m), init);
const BIG_LABELS = 16;      // 名前をいつも出す点の上限（「名前の量」で増減）
const SELECT_COLOR = "#f59e0b";

type Mode = "highlight" | "filter";
/** 表示の設定（左上の枠）。型（プリセット）として端末に保存する。 */
interface MapCfg { nodeScale: number; edgeAlpha: number; labels: number; color: "cluster" | "kind"; glow: boolean; center: number; repel: number; linkDist: number; layout: "galaxy" | "meteor" | "milkyway" }
/** layout は配置の型（銀河＝重要度が主・恒星系＝関係の数が主＝どちらも夜に計算して保存した座標。天の川＝銀河の座標を画面で帯へ写す＝保存なし）。座標は型ごとに別（backend の map_layout / map_layout_meteor）。 */
const GALAXY: MapCfg = { nodeScale: 1, edgeAlpha: 0.22, labels: 0.5, color: "cluster", glow: true, center: 0.3, repel: 4, linkDist: 1, layout: "galaxy" };
const READING: MapCfg = { nodeScale: 1.15, edgeAlpha: 0.35, labels: 0.85, color: "kind", glow: false, center: 0.3, repel: 2.5, linkDist: 1, layout: "galaxy" };
const METEOR: MapCfg = { ...GALAXY, layout: "meteor" };
const MILKY: MapCfg = { ...GALAXY, edgeAlpha: 0.04, layout: "milkyway" };
const BUILTIN: [string, MapCfg][] = [["銀河", GALAXY], ["星座", READING], ["恒星系", METEOR], ["天の川", MILKY]];
/** 見え方の 1 行の説明。中身（MapCfg・mapgrav の meteor_layout）と合わせる: 銀河＝重要度が主・まとまりの色、星座＝線を関係の型で色分け・名前を多く、恒星系＝関係の数が主（多い点が中心・小さい点は親の周り）。 */
const PRESET_NOTE: Record<string, string> = { "銀河": "大事なものが中心に。まとまりごとの色", "星座": "線の色で関係の種類を読む", "恒星系": "つながりの多いものが中心、周りに集まる", "天の川": "帯のように広く散らばる。まとまりが川の流れに並ぶ" };
/** 見え方の小さな絵（点と線だけの SVG。外の画像は使わない）。 */
const PresetArt = ({ name }: { name: string }) => (
  <svg viewBox="0 0 48 32" aria-hidden="true" className="h-8 w-full">
    {name === "銀河" && (<g>
      {[[24,16,3.2],[30,12,1.6],[35,8,1.2],[40,5,1],[18,20,1.6],[13,24,1.2],[8,27,1],[27,22,1.4],[33,26,1.1],[21,10,1.4],[15,6,1.1],[37,16,1]].map(([x,y,r],i) => <circle key={i} cx={x} cy={y} r={r} className={i % 3 === 0 ? "fill-accent-600" : i % 3 === 1 ? "fill-sky-500" : "fill-amber-500"} />)}
    </g>)}
    {name === "星座" && (<g strokeWidth="1.4" strokeLinecap="round">
      <line x1="8" y1="22" x2="20" y2="9" stroke="#0ea5e9" /><line x1="20" y1="9" x2="34" y2="14" stroke="#f59e0b" /><line x1="34" y1="14" x2="40" y2="26" stroke="#10b981" /><line x1="20" y1="9" x2="26" y2="26" stroke="#ec4899" />
      {[[8,22],[20,9],[34,14],[40,26],[26,26]].map(([x,y],i) => <circle key={i} cx={x} cy={y} r="2.2" className="fill-zinc-700 dark:fill-zinc-200" stroke="none" />)}
      <line x1="2" y1="29" x2="5" y2="29" className="stroke-zinc-400" strokeWidth="1" /><line x1="43" y1="6" x2="46" y2="6" className="stroke-zinc-400" strokeWidth="1" />
    </g>)}
    {name === "天の川" && (<g>
      <path d="M2 27 C14 24 20 18 28 15 C36 12 41 8 46 5" fill="none" strokeLinecap="round" className="stroke-accent-600/25" strokeWidth="9" />
      <path d="M2 27 C14 24 20 18 28 15 C36 12 41 8 46 5" fill="none" strokeLinecap="round" className="stroke-sky-500/30" strokeWidth="4" />
      {[[24,17,2],[29,14,1.6],[18,21,1.5],[34,11,1.3],[12,24,1.2],[40,8,1.1],[22,13,1],[27,19,1],[31,16,0.9],[16,18,0.9],[37,9,0.8],[8,26,0.9],[43,6,0.8],[26,16,1.2]].map(([x,y,r],i) => <circle key={i} cx={x} cy={y} r={r} className={i % 3 === 0 ? "fill-amber-500" : i % 3 === 1 ? "fill-sky-500" : "fill-accent-600"} />)}
    </g>)}
    {name === "恒星系" && (<g fill="none">
      <circle cx="24" cy="16" r="7" className="stroke-zinc-400" strokeWidth="0.8" /><circle cx="24" cy="16" r="13" className="stroke-zinc-400" strokeWidth="0.8" />
      <circle cx="24" cy="16" r="4" className="fill-amber-500" stroke="none" /><circle cx="31" cy="16" r="1.5" className="fill-sky-500" stroke="none" /><circle cx="15" cy="9" r="1.6" className="fill-accent-600" stroke="none" /><circle cx="35" cy="24" r="1.4" className="fill-sky-500" stroke="none" />
    </g>)}
  </svg>
);
const LS_CFG = "noesis.map.cfg", LS_PRESETS = "noesis.map.presets";
const loadJson = <T,>(key: string, fallback: T): T => { try { const v = localStorage.getItem(key); return v ? (JSON.parse(v) as T) : fallback; } catch { return fallback; } };
const saveJson = (key: string, v: unknown) => { try { localStorage.setItem(key, JSON.stringify(v)); } catch { /* 保存できなくても動く */ } };
const clampNum = (v: unknown, lo: number, hi: number, d: number) => (typeof v === "number" && Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : d);
const sanitizeCfg = (c: Partial<MapCfg> | null | undefined): MapCfg => ({ nodeScale: clampNum(c?.nodeScale, 0.5, 2.5, 1), edgeAlpha: clampNum(c?.edgeAlpha, 0.03, 0.6, GALAXY.edgeAlpha), labels: clampNum(c?.labels, 0, 1, 0.5),
  color: c?.color === "kind" ? "kind" : "cluster", glow: c?.glow !== false, center: clampNum(c?.center, 0.05, 2, 0.3), repel: clampNum(c?.repel, 0.5, 12, 4), linkDist: clampNum(c?.linkDist, 0.5, 3, 1), layout: c?.layout === "meteor" || c?.layout === "milkyway" ? c.layout : "galaxy" });
interface NodeRec { id: number; name: string; type: EntityType; degree: number; article_count: number; community: number; isolated?: boolean; importance?: number; lvl?: number; x?: number; y?: number }
interface EdgeRec { id: number; source: number; target: number; type: RelType; directed: boolean; confidence: number; status: string; evidence_count: number; last_at: string }
interface NodeFlag { off: boolean; hit: boolean; dim: boolean }
interface EdgeFlag { off: boolean; dim: boolean }
/** 背景の canvas に描く線の束（世界の座標で作る。カメラが動くだけなら作り直さず、変換だけ変えて描く）。 */
/** draw の追加の指定。frame: 見える範囲を外から決める・keepCamera: カメラを戻さない・allDegrees: 丸の大きさの段を、この degree の分布（全体）で決める。 */
interface DrawOpts { frame?: { x: [number, number]; y: [number, number] } | null; keepCamera?: boolean; allDegrees?: number[] }
interface EdgePaths { norm: Path2D; faint: Path2D; drawn: number }

function useDark(): boolean {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  useEffect(() => {
    const ob = new MutationObserver(() => setDark(document.documentElement.classList.contains("dark")));
    ob.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => ob.disconnect();
  }, []);
  return dark;
}

const sinceIso = (days: number) => (days ? new Date(Date.now() - days * 86_400_000).toISOString() : null);
/** layout が流星のときは、流星の座標・大きさの元（mx・my・mimportance）を使う（保存が無い点は座標なし＝近くに置く）。 */
const toRec = (n: OverviewNode | GraphNode, iso = false, layout: MapCfg["layout"] = "galaxy"): NodeRec => {
  const o = n as OverviewNode, meteor = layout === "meteor";
  const num = (v: unknown) => (typeof v === "number" ? v : undefined);
  return { id: n.id, name: n.name, type: n.type, degree: "degree" in n ? (n.degree ?? 0) : 0, article_count: n.article_count, community: "community" in n ? n.community : 0, isolated: iso,
    importance: num(meteor ? o.mimportance : o.importance), x: num(meteor ? o.mx : o.x), y: num(meteor ? o.my : o.y) };
};
const fadeCache = new Map<string, string>();
/** 色を背景へ混ぜる（量子化して覚える。点が数千でも 1 コマで文字列を作り直さない）。 */
const fadeColor = (hex: string, a: number, bg: string) => { const key = `${hex}|${Math.round(a * 8)}|${bg}`; let v = fadeCache.get(key); if (!v) { v = mixOnBg(hex, Math.round(a * 8) / 8, bg); fadeCache.set(key, v); } return v; };
const tierCache = new Map<string, string>();
/** 段の明るさ（20 段階）。色×段×背景ごとに 1 度だけ混ぜる（毎コマ 1 万点の文字列を作らない）。 */
const tierColor = (hex: string, tier: number, bg: string) => { const key = `${hex}|${tier}|${bg}`; let v = tierCache.get(key); if (!v) { v = mixOnBg(hex, tierDim(tier, -1), bg); tierCache.set(key, v); } return v; };
const rgba = (hex: string, a: number) => { const v = parseInt(hex.slice(1), 16); return `rgba(${(v >> 16) & 255},${(v >> 8) & 255},${v & 255},${a})`; };
const edgeWeight = (e: EdgeRec) => Math.max(0.05, e.confidence) * (1 + Math.log1p(e.evidence_count));

type Theme = { label: string; dimNode: string; dimEdge: number; bg: string; edge: string; dark: boolean };
/** sigma の線は rgba の透明度を無視して不透明に塗る（実測）。透明に見せるには、背景と混ぜた不透明の色を渡す。 */
const mixOnBg = (fg: string, a: number, bg: string) => {
  const f = fg.startsWith("#") ? [parseInt(fg.slice(1, 3), 16), parseInt(fg.slice(3, 5), 16), parseInt(fg.slice(5, 7), 16)] : fg.split(",").map(Number);
  const b = [parseInt(bg.slice(1, 3), 16), parseInt(bg.slice(3, 5), 16), parseInt(bg.slice(5, 7), 16)];
  return `#${f.map((v, i) => Math.round(b[i] + (v - b[i]) * Math.max(0, Math.min(1, a))).toString(16).padStart(2, "0")).join("")}`;
};
/** 背景: ダークは深い紺・ライトは白に近い灰。線は 1 色の灰青（関係の型の色は、触れた点・選んだ点の線だけ）。名前は小さく淡く。 */
const themeOf = (dark: boolean): Theme => (dark
  ? { label: "#aeb4d6", dimNode: "#1a1c3a", dimEdge: 0.04, bg: "#0b0b1e", edge: "150,165,215", dark }
  : { label: "#4a5070", dimNode: "#e1e3ee", dimEdge: 0.06, bg: "#f3f4f8", edge: "90,100,135", dark });

function addEdge(g: Graph, e: EdgeRec, local: boolean, lvl = 0) {
  const solid = REL_COLOR[e.type] ?? REL_COLOR.other;
  const weak = e.status === "inferred" || e.status === "statistical";      // 推測・集計は薄く（sigma は破線を持たないので、色の濃さで区別する）
  const attrs = { size: 0.55 + Math.min(e.evidence_count, 12) * 0.04, color: rgba(solid, 0.5), baseColor: solid, weak, local, type: local && e.directed ? "arrow" : "line",
    rel: e.type, confidence: e.confidence, evidence: e.evidence_count, last_at: e.last_at, weight: edgeWeight(e), lvl };
  const key = `e${e.id}`;
  if (local && e.directed) g.addDirectedEdgeWithKey(key, String(e.source), String(e.target), attrs);
  else g.addUndirectedEdgeWithKey(key, String(e.source), String(e.target), attrs);
}

export default function KnowledgeMapPage() {
  const dark = useDark();
  const [params] = useSearchParams();
  const box = useRef<HTMLDivElement>(null);
  const sigmaRef = useRef<Sigma | null>(null);
  const graphRef = useRef<Graph | null>(null);
  const nodes = useRef(new Map<number, NodeRec>());      // いま描いている点
  const edges = useRef(new Set<number>());
  const nodeSize = (imp: number) => radiusOf(imp, sizing.current.cap) * sizing.current.m;
  /** 点の大きさ。全体の絵は関係の数の段（mapLayout の degreeTiers・上位 20 は約 3 倍）。段の無い点（ローカル・あとから足した点・孤立）は重要度の半径。 */
  const sizeOfAttr = (a: Record<string, unknown>) => (a.tier !== undefined ? tierRadius(a.tier as number, a.top as number) * sizing.current.m : nodeSize(a.imp as number));
  const pos = useRef(new Map<number, Pos>());
  const centers = useRef(new Map<number, Pos & { r: number }>());
  const home = useRef<{ nodes: NodeRec[]; edges: EdgeRec[]; pos: Map<number, Pos>; world: boolean; opts?: DrawOpts } | null>(null);      // 全体の絵（ローカルから戻るとき）
  const nodeFlags = useRef(new Map<string, NodeFlag>());
  const edgeFlags = useRef(new Map<string, EdgeFlag>());
  const hlEdges = useRef(new Set<string>());
  const selId = useRef<string | null>(null);
  const sizing = useRef({ world: false, m: 0.6, cap: 1, edgeK: 1 });      // 点の大きさの基準（半径は世界の単位で 2〜9。画面のピクセル基準。倍率 m は全体を出したとき近い点と重ならないよう自動で決める（autoFit）。cap＝重要度の上位 5% の値）
  const [cfg, setCfg] = useState<MapCfg>(() => sanitizeCfg(loadJson<Partial<MapCfg> | null>(LS_CFG, null)));
  const cfgRef = useRef(cfg);
  cfgRef.current = cfg;
  const [presets, setPresets] = useState<[string, MapCfg][]>(() => loadJson<[string, Partial<MapCfg>][]>(LS_PRESETS, []).filter((p) => Array.isArray(p) && typeof p[0] === "string").map(([n, c]) => [n, sanitizeCfg(c)]));
  const [presetName, setPresetName] = useState("");
  const [panel, setPanel] = useState(false);
  const rank = useRef(new Map<number, number>());      // まとまり → 色の順番（大きいまとまりから）
  const hover = useRef<string | null>(null);
  const focusCache = useRef<{ key: string | null; nodes: Set<string>; edges: Set<string>; lab: Set<string> }>({ key: null, nodes: new Set(), edges: new Set(), lab: new Set() });
  const baseMeta = useRef({ pos: new Map<string, Pos>() });      // 夜の配置（「配置を戻す」用）
  const glowKeys = useRef<string[]>([]);
  const topKeys = useRef<string[]>([]);      // 主役（関係の数の上位 20）。順位の順
  const edgePaths = useRef(new Map<string, EdgePaths>());      // 背景の線の Path2D（世界の座標）。点・線・旗が変わるまで使い回す（drawGlow）
  const glowCanvas = useRef<HTMLCanvasElement | null>(null);
  const fitPending = useRef(false);
  const baseBBox = useRef<{ x: [number, number]; y: [number, number] } | null>(null);      // 見える範囲（nodeScale 1 のとき）
  const bboxScale = useRef(1);
  const drawnPending = useRef(false);
  const moving = useRef(false);
  const lastMove = useRef(0);      // 最後にカメラが動いた時刻（動かしている最中に、続きの全体へ入れ替えない）
  const nodes0 = useRef(0);      // 全体の絵を描いたときの点の数（あとから足した点があるかを見る）
  const moveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const perf = useRef({ frame: 0, glow: 0, frameMax: 0, glowMax: 0, n: 0, edges: 0 });
  const relayoutTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const theme = useRef(themeOf(dark));
  theme.current = themeOf(dark);
  const [counts, setCounts] = useState({ n: 0, e: 0, hidden: 0 });
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<NodeRec | null>(null);
  const [msg, setMsg] = useState("");
  const [view, setView] = useState<"overview" | "local">("overview");
  const [depth, setDepth] = useState(1);
  const q = useMapSearch((s) => s.q);      // 探す欄は殻の下の入力欄（layouts/FindBox.tsx）。語はここで共有する
  const setQ = useMapSearch((s) => s.setQ);
  const expert = useExpertOn();
  const [sheet, setSheet] = useState(false);      // 選んだ物の板
  useEffect(() => { if (q.trim()) setPanel(false); }, [q]);      // 探し始めたら、つまみは閉じて地図と結果を見せる
  useEffect(() => () => setQ(""), [setQ]);      // 地図を離れたら探す語を空に
  useEffect(() => { if (!expert) { setMinConf(0); setShowIso(false); } }, [expert]);      // エキスパートを切ったら、見えなくなる絞り込みも外す
  const [mode, setMode] = useState<Mode>("highlight");
  const [hits, setHits] = useState<Set<number>>(new Set());
  const [group, setGroup] = useState<number | null>(null);
  const [period, setPeriod] = useState(0);
  const [kind, setKind] = useState("");
  const [minConf, setMinConf] = useState(0);
  const [showIso, setShowIso] = useState(false);
  const [active, setActive] = useState<Set<RelType>>(new Set(REL_TYPES));
  const [ready, setReady] = useState(false);
  const localRoot = useRef(0);
  const newGraph = useRef<(() => Graph) | null>(null);      // 空のグラフを作る（sigma につながない。draw が組み立ててから 1 回でつなぐ）
  // 最初の 1 枚（上位の点だけ）を先に描き、描けたら全体を取りに行く（docs/design-map-performance.md）。銀河（既定の型）だけ: ほかの型は座標が別なので、今までどおり全体を 1 回で描く。
  // サーバーが first を知らない（古い版）・全体が少ないときは、最初の応答がそのまま全体（first の印が無い）。
  const twoPhase = useRef(cfg.layout === "galaxy").current;
  const [wantFull, setWantFull] = useState(!twoPhase);
  const firstQ = useOverviewFirst(twoPhase);
  const firstIsFull = !!firstQ.data && !firstQ.data.first;
  const fullQ = useOverview((wantFull || firstQ.isError) && !firstIsFull);
  const overview = { data: (firstIsFull ? firstQ.data : fullQ.data) ?? firstQ.data, isLoading: twoPhase && !firstQ.isError ? firstQ.isLoading : fullQ.isLoading, isError: fullQ.isError || (firstQ.isError && fullQ.isError) };
  const stageDrawn = useRef<"first" | "full" | null>(null);      // いま全体の絵として持っているのは、最初の 1 枚か・全体か
  const firstFrame = useRef<{ x: [number, number]; y: [number, number] } | null>(null);
  const [retry, setRetry] = useState(0);
  const dq = useDebounced(q);      // 打っている間は間引く（1 打ごとに探して地図を動かさない）。空のあいだは呼ばない
  const found = useEntities({ q: dq, type: "", days: 0, sort: "count" }, false, dq.trim() !== "");
  const searching = found.isFetching || q.trim() !== dq.trim();
  const filters = useRef({ period, kind, minConf, active, showIso });
  filters.current = { period, kind, minConf, active, showIso };
  const marks = useRef({ q: "", mode, hits, group, view });
  marks.current = { q, mode, hits, group, view };

  /** 絞り込み（種類・確かさ・期間・型・孤立）と、検索・まとまりの強調／絞りの印を、点・線の旗に反映して描き直す。 */
  const apply = useCallback(() => {
    const g = graphRef.current, sg = sigmaRef.current;
    if (!g || !sg) return;
    const f = filters.current, m = marks.current;
    const since = f.period ? Date.now() - f.period * 86_400_000 : 0;
    const focus = m.hits.size > 0 ? m.hits : null;
    let hidden = 0, shownEdges = 0;
    edgeFlags.current.clear();
    nodeFlags.current.clear();
    edgePaths.current.clear();
    g.forEachEdge((key, a) => {
      const ok = f.active.has(a.rel as RelType) && a.confidence >= f.minConf && (!since || !a.last_at || new Date(a.last_at as string).getTime() >= since);
      if (!ok) hidden += 1; else shownEdges += 1;
      edgeFlags.current.set(key, { off: !ok, dim: false });
    });
    const near = new Set<number>();
    if (focus && m.mode === "filter") focus.forEach((id) => { if (!g.hasNode(String(id))) return; near.add(id); g.forEachNeighbor(String(id), (nb) => { near.add(Number(nb)); }); });
    let visible = 0;
    g.forEachNode((key, a) => {
      const id = Number(key);
      const off = (!!f.kind && a.kind !== f.kind) || (!!a.iso && !f.showIso) || (!!focus && m.mode === "filter" && !near.has(id));
      if (!off) visible += 1;
      nodeFlags.current.set(key, { off, hit: !!focus && focus.has(id), dim: !!focus && m.view === "overview" && m.mode === "highlight" && !focus.has(id) });
    });
    if (focus && m.view === "overview" && m.mode === "highlight") g.forEachEdge((key, _a, s, t) => { if (!(focus.has(Number(s)) && focus.has(Number(t)))) edgeFlags.current.get(key)!.dim = true; });
    setCounts({ n: visible, e: shownEdges + hidden, hidden });
    sg.refresh();
  }, []);

  /** 点の色（まとまりごと／種類ごと）。まとまりの色は、大きいまとまりから順に Nebula のパレットを割り当てる。 */
  const colorOf = (a: Record<string, unknown>) => {
    const dark = theme.current.dark;
    if (a.iso) return dark ? NO_CLUSTER.dark : NO_CLUSTER.light;
    if (cfgRef.current.color === "kind") return (dark ? NODE_COLOR_DARK : NODE_COLOR)[a.kind as EntityType] ?? (dark ? NODE_COLOR_DARK.other : NODE_COLOR.other);
    const c = (a.cc as number | undefined) ?? (a.community as number);
    if (!c) return dark ? NO_CLUSTER.dark : NO_CLUSTER.light;
    const pal = dark ? CLUSTER_DARK : CLUSTER_LIGHT;
    return pal[(rank.current.get(c) ?? Math.abs(c) * 5) % pal.length];      // 大きいまとまりは順に別の色・小さなまとまりは番号から
  };

  /** 触れた点（ホバー）か選んだ点の、つながる点と線。ほかを薄くするのに使う。 */
  const getFocus = () => {
    const key = hover.current ?? selId.current;
    const fc = focusCache.current;
    const g = graphRef.current;
    if (fc.key === key) return fc;
    const next = { key, nodes: new Set<string>(), edges: new Set<string>(), lab: new Set<string>() };
    if (key && g && g.hasNode(key)) {
      next.nodes.add(key);
      g.forEachNeighbor(key, (nb) => { next.nodes.add(nb); });
      g.forEachEdge(key, (e) => { next.edges.add(e); });
      next.lab = new Set([key, ...[...next.nodes].filter((k) => k !== key).sort((x, y) => (g.getNodeAttribute(y, "imp") as number) - (g.getNodeAttribute(x, "imp") as number)).slice(0, 3)]);      // 名前は、触れた点と重要なつながり 3 点だけ（重ならない）
    }
    focusCache.current = next;
    return next;
  };

  /** いつも名前を出す点（「名前の量」の分だけ重要度の上位。全体のときだけ）と、光らせる点（重要度の上位 10%・最大 100）を決める。 */
  const markBig = (local: boolean) => {
    const g = graphRef.current;
    if (!g) return;
    const arr: [string, number][] = [];
    g.forEachNode((k, a) => { if (!a.iso) arr.push([k, a.imp as number]); });
    arr.sort((x, y) => y[1] - x[1] || Number(x[0]) - Number(y[0]));
    const big = new Set(local ? [] : arr.slice(0, Math.round(BIG_LABELS * cfgRef.current.labels)).map(([k]) => k));
    const tops: [string, number][] = [];
    g.forEachNode((k, a) => { if (((a.top as number | undefined) ?? -1) >= 0) tops.push([k, a.top as number]); });
    tops.sort((x, y) => x[1] - y[1]);
    topKeys.current = local ? [] : tops.map(([k]) => k);
    for (const k of topKeys.current) big.add(k);      // 主役（関係の数の上位 20）の名前は、重なりの間引きより優先していつも出す
    g.forEachNode((k) => g.setNodeAttribute(k, "forceLabel", big.has(k)));
    if (!local && cfgRef.current.layout === "milkyway") {      // 天の川: 帯の中心に近い重要な点ほど強く光らせる（数も多め）
      const w = arr.map(([k, v]) => [k, v * (0.3 + 0.7 * ((g.getNodeAttribute(k, "core") as number | undefined) ?? 1))] as [string, number]).sort((x, y) => y[1] - x[1] || Number(x[0]) - Number(y[0]));
      glowKeys.current = w.slice(0, Math.min(220, Math.ceil(arr.length * 0.05))).filter(([, v]) => v > 0).map(([k]) => k);
    } else glowKeys.current = arr.slice(0, Math.min(100, Math.ceil(arr.length * 0.1))).filter(([, v]) => v > 0).map(([k]) => k);
  };

  /** 光（グロー）: 重要度の高い点のうしろに、やわらかい円を 2D の canvas で重ねる（sigma の描画の下）。ダークは加算の合成・ライトは薄い色の暈し。1 コマの時間を perf に残す。 */
  const drawGlow = () => {
    const sg = sigmaRef.current, g = graphRef.current, cv = glowCanvas.current, host = box.current;
    if (!sg || !g || !cv || !host) return;
    const t0 = performance.now();
    const dpr = window.devicePixelRatio || 1;
    const w = host.clientWidth, h = host.clientHeight;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const c = cfgRef.current;
    const fo = getFocus();
    // 線（全体）: 1 色の灰青・半透明・細い。触れた点・選んだ点がある間は、つながらない線をさらに薄く（つながる線は sigma が型の色で描く）
    // 線の束は世界の座標の Path2D に作って覚え、カメラが動くときは変換（行列）だけ変えて描く（毎コマ全線の座標変換・旗の引き直し・Path2D の作り直しをしない）。
    // 線が EDGE_DRAW_MAX を超える地図だけは、画面の内側の線を数えて従来どおり毎コマ作る。
    const heavy = g.order > BIG_N, link = cfgRef.current.layout === "milkyway" ? milkyLink.current : 0;
    const skipEdges = heavy && moving.current;      // 動かしている間は線を描かない（止まったら描く）
    const keep = g.size <= EDGE_DRAW_MAX;
    let paths: EdgePaths | undefined;
    if (!skipEdges) {
      const ck = `${fo.key ?? ""}|${link}`;
      paths = keep ? edgePaths.current.get(ck) : undefined;
      if (!paths) {
        const vp = new Map<string, [number, number]>();
        const at = (k: string): [number, number] => { let v = vp.get(k); if (!v) { const na = g.getNodeAttributes(k); const p = keep ? { x: na.x as number, y: na.y as number } : sg.graphToViewport({ x: na.x as number, y: na.y as number }); v = [p.x, p.y]; vp.set(k, v); } return v; };
        const norm = new Path2D(), faint = new Path2D();
        let drawn = 0;
        g.forEachEdge((key, a, s, t) => {
          if (a.local || drawn >= EDGE_DRAW_MAX) return;
          const f = edgeFlags.current.get(key);
          if (f?.off || nodeFlags.current.get(s)?.off || nodeFlags.current.get(t)?.off) return;
          if (fo.key && fo.edges.has(key)) return;
          if (link > 0) { const sa = g.getNodeAttributes(s), ta = g.getNodeAttributes(t); if (Math.hypot((sa.x as number) - (ta.x as number), (sa.y as number) - (ta.y as number)) > link) return; }      // 天の川: 近い点どうしの線だけ（長い線は点に触れたときに sigma が描く）
          const path = fo.key || f?.dim ? faint : norm;
          const [x1, y1] = at(s), [x2, y2] = at(t);
          if (!keep && heavy && ((x1 < 0 && x2 < 0) || (y1 < 0 && y2 < 0) || (x1 > w && x2 > w) || (y1 > h && y2 > h))) return;      // 画面の外の線は描かない
          path.moveTo(x1, y1);
          path.lineTo(x2, y2);
          drawn += 1;
        });
        paths = { norm, faint, drawn };
        if (keep) {      // 覚えるのは「何も触れていない」と「いま触れている点」の 2 つだけ
          if (fo.key) for (const k of [...edgePaths.current.keys()]) if (!k.startsWith("|")) edgePaths.current.delete(k);
          edgePaths.current.set(ck, paths);
        }
      }
      perf.current.edges = paths.drawn;
    } else perf.current.edges = 0;
    ctx.globalCompositeOperation = "source-over";
    ctx.strokeStyle = `rgba(${theme.current.edge},${c.edgeAlpha})`;
    if (paths) {
      if (keep) {      // 世界の座標の線を、いまのカメラの行列で画面へ（線の太さは画面で 0.8px のまま）
        const o = sg.graphToViewport({ x: 0, y: 0 }), ux = sg.graphToViewport({ x: 1, y: 0 }), uy = sg.graphToViewport({ x: 0, y: 1 });
        const ma = ux.x - o.x, mb = ux.y - o.y;
        ctx.setTransform(dpr * ma, dpr * mb, dpr * (uy.x - o.x), dpr * (uy.y - o.y), dpr * o.x, dpr * o.y);
        ctx.lineWidth = 0.8 / Math.hypot(ma, mb);
      } else ctx.lineWidth = 0.8;
      ctx.stroke(paths.norm);
      ctx.strokeStyle = `rgba(${theme.current.edge},${theme.current.dimEdge})`;
      ctx.stroke(paths.faint);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    if (c.glow) {
      const dark = theme.current.dark;
      ctx.globalCompositeOperation = dark ? "lighter" : "source-over";
      for (const k of glowKeys.current) {
        if (!g.hasNode(k) || nodeFlags.current.get(k)?.off) continue;
        if (fo.key && !fo.nodes.has(k)) continue;
        const a = g.getNodeAttributes(k);
        const p = sg.graphToViewport({ x: a.x as number, y: a.y as number });
        if (p.x < -60 || p.y < -60 || p.x > w + 60 || p.y > h + 60) continue;
        const r = sg.scaleSize((a.size as number) * c.nodeScale) * 3.2 + 5;
        const gr = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, r);
        const col = colorOf(a);
        gr.addColorStop(0, rgba(col, dark ? 0.26 : 0.2));
        gr.addColorStop(1, rgba(col, 0));
        ctx.fillStyle = gr;
        ctx.fillRect(p.x - r, p.y - r, 2 * r, 2 * r);
      }
    }
    if (topKeys.current.length) {      // 主役の強い光（プリセットの「光らせる」に関わらず）。大きく 2 段の円
      const dark = theme.current.dark;
      ctx.globalCompositeOperation = dark ? "lighter" : "source-over";
      for (const k of topKeys.current) {
        if (!g.hasNode(k) || nodeFlags.current.get(k)?.off) continue;
        if (fo.key && !fo.nodes.has(k)) continue;
        const a = g.getNodeAttributes(k);
        const p = sg.graphToViewport({ x: a.x as number, y: a.y as number });
        const r = sg.scaleSize((a.size as number) * c.nodeScale) * TOP_GLOW.radius + 8;
        if (p.x < -r || p.y < -r || p.x > w + r || p.y > h + r) continue;
        const gr = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, r), col = colorOf(a), al = dark ? TOP_GLOW.alpha : TOP_GLOW.alphaLight;
        gr.addColorStop(0, rgba(col, al)); gr.addColorStop(0.3, rgba(col, al * 0.45)); gr.addColorStop(1, rgba(col, 0));
        ctx.fillStyle = gr;
        ctx.fillRect(p.x - r, p.y - r, 2 * r, 2 * r);
      }
    }
    const dt = performance.now() - t0;
    perf.current.glow = dt;
    perf.current.glowMax = Math.max(perf.current.glowMax, dt);
  };

  /** いま画面に見えている点のうち、ほかの点と丸が重なっている点の割合（0〜1）。丸の画面上の半径は sigma の scaleSize（拡大でゆっくり大きくなる分を含む）。 */
  const overlapFraction = (sizeMul = 1, atM: number | null = null) => {
    const g = graphRef.current, sg = sigmaRef.current, host = box.current;
    if (!g || !sg || !host) return 0;
    const w = host.clientWidth, h = host.clientHeight, c = cfgRef.current;
    const pts: { x: number; y: number; r: number }[] = [];
    g.forEachNode((k, a) => {
      if (nodeFlags.current.get(k)?.off || ((a.top as number | undefined) ?? -1) >= 0) return;      // 主役（上位 20）は大きな丸で他を覆うのが仕様なので数えない
      const p = sg.graphToViewport({ x: a.x as number, y: a.y as number });
      if (p.x < 0 || p.y < 0 || p.x > w || p.y > h) return;
      const size = atM === null ? (a.size as number) : (a.tier !== undefined ? tierRadius(a.tier as number, -1) : radiusOf(a.imp as number, sizing.current.cap)) * atM;
      pts.push({ x: p.x, y: p.y, r: sg.scaleSize(size * c.nodeScale * sizeMul) });
    });
    // 近い点の組だけを比べる格子。1 マスは丸の直径の最大（これより遠い組は重ならない）。点が数万でも 1 点あたり数点の比較で済む（マスを 40px 固定にすると数万点で 1 回数秒かかった）
    const cell = Math.max(4, 2 * maxOf(pts.map((p) => p.r), 0)), grid = new Map<number, number[]>();
    const keyOf = (cx: number, cy: number) => cx * 100003 + cy;
    pts.forEach((p, i) => { const key = keyOf(Math.floor(p.x / cell), Math.floor(p.y / cell)); (grid.get(key) ?? grid.set(key, []).get(key)!).push(i); });
    const hit = new Set<number>();
    pts.forEach((p, i) => {
      const cx = Math.floor(p.x / cell), cy = Math.floor(p.y / cell);
      for (let dx = -1; dx <= 1; dx += 1) for (let dy = -1; dy <= 1; dy += 1) for (const j of grid.get(keyOf(cx + dx, cy + dy)) ?? []) {
        if (j <= i) continue;
        const q = pts[j];
        if (Math.hypot(p.x - q.x, p.y - q.y) < p.r + q.r) { hit.add(i); hit.add(j); }
      }
    });
    return pts.length ? hit.size / pts.length : 0;
  };
  /** 丸の倍率 m を、丸が重ならない最大に決める（計算で。探索しない）。配置は丸の縁の間が OVERLAP_GAP 以上（世界の単位）なので、画面の 1 世界単位 s px のとき、
   *  半径 r・倍率 m の丸は、拡大しない（ratio 1）ときの縁の間が d·s − (ra+rb)·m ≥ 0 ⇔ m ≤ s。引いた（ratio > 1）ときは丸も間隔と同じ率で縮む（mapLayout の zoomSize）ので重ならないまま。1/√MAX_RATIO は以前（丸が √ でしか縮まなかった頃）の条件で、今はゆとりとして残している（等倍の丸の大きさを変えないため）。
   *  拡大する（ratio < 1）と間隔は 1/ratio・丸は 1/√ratio で、間隔の方が速く広がるので重ならないまま。上限 1.1。点の大きさ nodeScale を上げたときは、見える範囲を 1/nodeScale に絞る（applyView）＝座標を広げたのと同じ。 */
  const mOf = (s1: number) => { const m = Math.min(1.1, Math.max(0.05, s1 / Math.sqrt(MAX_RATIO))); return Number.isFinite(m) ? m : 0.3; };
  /** 描いたあとの画面で測る（見える範囲が決まっていない小さな地図・試験の照合）。 */
  const fitScale = () => {
    const sg = sigmaRef.current;
    if (!sg) return 0.3;
    const ratio = sg.getCamera().ratio, o = sg.graphToViewport({ x: 0, y: 0 }), p = sg.graphToViewport({ x: 100, y: 0 });
    return mOf((Math.hypot(p.x - o.x, p.y - o.y) / 100) * ratio / bboxScale.current);      // 1 世界単位あたりの画面の px（拡大しない・nodeScale 1 のとき）
  };
  /** 見える範囲（baseBBox）から計算で決める（グラフを sigma につなぐ前。描かずに済む）。 */
  const fitScaleOf = (bb: { x: [number, number]; y: [number, number] }) => {
    const sg = sigmaRef.current;
    if (!sg) return 0.3;
    const d = sg.getDimensions();
    return mOf(frameScale(bb, d.width, d.height, sg.getStagePadding()));
  };
  const autoFit = () => {
    const g = graphRef.current, sg = sigmaRef.current;
    if (!g || !sg || g.order === 0) return;
    sizing.current = { ...sizing.current, m: fitScale() };
    g.forEachNode((_k, a) => { a.size = sizeOfAttr(a); });      // 1 点ずつ出来事を出さず、まとめて 1 回だけ描き直す
    edgePaths.current.clear();
    sg.refresh();
  };
  /** 全体の見える範囲（customBBox）を、点の大きさ nodeScale（1 以上）で 1/nodeScale に絞る。丸が nodeScale 倍になっても間隔が同じ倍になるので重ならない。 */
  const applyView = () => {
    const sg = sigmaRef.current, bb = baseBBox.current;
    if (!sg) return;
    const k = Math.max(1, cfgRef.current.nodeScale);
    if (!bb) { bboxScale.current = 1; sg.setCustomBBox(null); return; }
    bboxScale.current = k;
    const cx = (bb.x[0] + bb.x[1]) / 2, cy = (bb.y[0] + bb.y[1]) / 2, hx = (bb.x[1] - bb.x[0]) / 2 / k, hy = (bb.y[1] - bb.y[0]) / 2 / k;
    sg.setCustomBBox({ x: [cx - hx, cx + hx], y: [cy - hy, cy + hy] });
  };
  /** 画面で動かした・足した点のあと、丸が重ならないことを保証する（座標は世界の単位。半径は radiusOf と同じ式）。全体の夜の配置はすでに保証済みなので、足りない点だけが動く。 */
  const separateGraph = () => {
    const g = graphRef.current;
    if (!g || g.order < 2) return;
    const keys: string[] = [], discs: { x: number; y: number; r: number }[] = [];
    g.forEachNode((k, a) => { keys.push(k); discs.push({ x: a.x as number, y: a.y as number, r: a.tier !== undefined ? ((a.top as number) >= 0 ? RADIUS_MAX : tierRadius(a.tier as number, -1)) : radiusOf(a.imp as number, sizing.current.cap) }); });      // 主役は大きな丸で押し出さない（ふつうの半径で全体を整え、主役どうしだけ下で離す）
    if (countOverlaps(discs, 0) > 0) separateCircles(discs);      // 重なりが無ければ何もしない（全体の再配置の重さを避ける）
    const tops = keys.map((_k, i) => i).filter((i) => ((g.getNodeAttribute(keys[i], "top") as number | undefined) ?? -1) >= 0);
    if (tops.length > 1) {      // 主役（上位 20）が大きな丸で重なるときは、主役どうしだけ少しずらす（光は重ねたまま）
      const big = tops.map((i) => ({ x: discs[i].x, y: discs[i].y, r: tierRadius(0, g.getNodeAttribute(keys[i], "top") as number) * 0.5 }));
      separateCircles(big, 0, 40, 0);
      tops.forEach((i, j) => { discs[i].x = big[j].x; discs[i].y = big[j].y; });
    }
    keys.forEach((k, i) => { g.setNodeAttribute(k, "x", discs[i].x); g.setNodeAttribute(k, "y", discs[i].y); });
    pos.current = new Map(keys.map((k, i) => [Number(k), { x: discs[i].x, y: discs[i].y }] as [number, Pos]));
  };

  /** 力（中心・反発・リンクの距離）を変えたら、いまの位置から画面で短く再配置する（夜の配置は変えない。「配置を戻す」で夜の配置へ）。 */
  const relayout = useCallback(async () => {
    const g = graphRef.current, sg = sigmaRef.current;
    if (!g || !sg || g.order < 2) return;
    if (g.order > BIG_N) { setMsg(`点が ${BIG_N} を超えているので、画面での再配置はしません（夜に計算した配置を使います）。`); return; }
    const { default: fa2 } = await import("graphology-layout-forceatlas2");
    const c = cfgRef.current;
    fa2.assign(g, { iterations: g.order > 600 ? 40 : 70, settings: { ...fa2.inferSettings(g), linLogMode: false, outboundAttractionDistribution: true, gravity: c.center, scalingRatio: c.repel, edgeWeightInfluence: 1 / c.linkDist, slowDown: 2, barnesHutOptimize: g.order > 200 }, getEdgeWeight: "weight" });
    separateGraph();      // 力で動かしたあとも、丸が重ならないことを保証する
    sg.refresh();
  }, []);
  const scheduleRelayout = () => { if (relayoutTimer.current) clearTimeout(relayoutTimer.current); relayoutTimer.current = setTimeout(() => { void relayout(); }, 350); };
  const resetLayout = () => {
    const g = graphRef.current;
    if (!g) return;
    for (const [k, p] of baseMeta.current.pos) if (g.hasNode(k)) { g.setNodeAttribute(k, "x", p.x); g.setNodeAttribute(k, "y", p.y); }
    pos.current = new Map([...baseMeta.current.pos].map(([k, p]) => [Number(k), p]));
    sigmaRef.current?.refresh();
  };

  /** 絵を丸ごと入れ替える（全体 ⇄ ローカル）。local のときは、画面側で ForceAtlas2 を回して置く（点が少ないので短い）。 */
  const draw = useCallback(async (ns: NodeRec[], es: EdgeRec[], where: Map<number, Pos> | null, local: boolean, world: boolean, opts: DrawOpts = {}) => {
    const sg = sigmaRef.current;
    if (!graphRef.current || !sg || !newGraph.current) return;
    try { performance.mark("map:draw0"); } catch { /* 測定の印だけ */ }
    // 新しいグラフを sigma につながずに組み立て、最後に 1 回だけつなぐ（sg.setGraph）。つないだまま 1 点ずつ足すと、sigma が点・線ごとに計算し直し（点は 8 回・線は 3 回）、
    // 1 万点・3 万本で携帯の初期表示の大半を占めていた（docs/design-map-performance.md 2 章）。
    const g = newGraph.current();
    graphRef.current = g;
    fitPending.current = false;      // 組み立てている間の（空のグラフの）描画で、測り直し・描き終わりの印を出さない
    drawnPending.current = false;
    nodes.current = new Map(ns.map((n) => [n.id, n]));
    edges.current = new Set();
    const maxDeg = maxOf(ns.map((n) => n.degree), 0);
    sizing.current = { world, m: 0.6, cap: sizeCap(ns.filter((n) => !n.isolated).map((n) => n.importance ?? fallbackImportance(n.degree, maxDeg))), edgeK: 1 };
    focusCache.current = { key: "#", nodes: new Set(), edges: new Set(), lab: new Set() };
    selId.current = null;
    hlEdges.current = new Set();
    const order = [...ns].sort((a, b) => b.degree - a.degree || a.id - b.id);
    const seed = new Map(order.map((n, i) => [n.id, { x: Math.sqrt(i + 0.5) * 30 * Math.cos(i * 2.39996), y: Math.sqrt(i + 0.5) * 30 * Math.sin(i * 2.39996) }]));
    for (const n of ns) {
      const p = where?.get(n.id) ?? seed.get(n.id)!;
      const imp = n.importance ?? fallbackImportance(n.degree, maxDeg);
      g.addNode(String(n.id), { x: p.x, y: p.y, imp: n.isolated ? 0 : imp, size: 1, label: n.name, color: "#888", kind: n.type, community: n.community, iso: !!n.isolated, core: local ? 1 : core.current.get(n.id) ?? 1, degree: n.degree, lvl: local ? (n.lvl ?? 0) : 0, forceLabel: false });
    }
    for (const e of es) {
      if (!nodes.current.has(e.source) || !nodes.current.has(e.target) || edges.current.has(e.id)) continue;
      edges.current.add(e.id);
      addEdge(g, e, local, local ? Math.max(nodes.current.get(e.source)?.lvl ?? 0, nodes.current.get(e.target)?.lvl ?? 0) : 0);
    }
    if (!local) {      // 関係の数の段と主役（上位 20）。孤立した点は段なし
      const real = ns.filter((n) => !n.isolated), tt = degreeTiers(real.map((n) => n.degree), real.map((n) => n.id), opts.allDegrees);
      real.forEach((n, i) => { g.setNodeAttribute(String(n.id), "tier", tt.tier[i]); g.setNodeAttribute(String(n.id), "top", tt.top[i]); });
    }
    g.forEachNode((k, a) => {      // まとまりに入らなかった点は、つながる点のまとまりの色（無ければ、つながる最も関係の多い点の番号から）。すべての点に色がつく
      if (a.community) return;
      let best = -(Number(k)), bd = a.degree as number;
      g.forEachNeighbor(k, (nb, na) => { if (na.community) { if (best < 0 || (na.degree as number) > bd) { best = na.community as number; bd = na.degree as number; } } else if (best < 0 && (na.degree as number) > bd) { best = -Number(nb); bd = na.degree as number; } });
      g.setNodeAttribute(k, "cc", best);
    });
    if (local) {
      const { default: fa2 } = await import("graphology-layout-forceatlas2");
      const n = g.order;
      fa2.assign(g, { iterations: n > 300 ? 120 : 250, settings: { ...fa2.inferSettings(g), linLogMode: true, outboundAttractionDistribution: true, gravity: 1, scalingRatio: 6, slowDown: 2, barnesHutOptimize: n > 200 }, getEdgeWeight: "weight" });
      separateGraph();
    } else separateGraph();      // 全体: 夜の配置は保証済み。あとから増えた点・孤立した点・夜の前の仮の配置の重なりだけがここで動く
    // 点の大きさ: 画面のピクセル基準（sigma の itemSizesReference "screen"）。拡大しても丸の画面の大きさはほぼ同じで、間隔だけが広がる（Obsidian と同じ）。
    // 倍率 m は、全体を出したときの画面上の近い点との距離から自動で決める（afterRender で autoFit）。線の太さも px
    sizing.current = { ...sizing.current, world, m: 0.6, edgeK: 1 };
    baseMeta.current = { pos: new Map(g.mapNodes((k, a) => [k, { x: a.x as number, y: a.y as number }] as [string, Pos])) };
    markBig(local);
    const heavy = g.order > BIG_N, lb = cfgRef.current.labels;      // 点が多いときは名前を絞る（cfg の効果と同じ式）
    sg.setSetting("labelRenderedSizeThreshold", 9 - 7 * lb + (heavy ? 3 : 0));
    sg.setSetting("labelDensity", (0.4 + 0.6 * lb) * (heavy ? 0.5 : 1));
    sg.setSetting("hideLabelsOnMove", heavy);
    // 最初に見える範囲: 中心から 97% の点が入る範囲（遠くに散らばった少数の点で、全体が小さくならない。外側へは動かして見に行ける）
    const live = g.filterNodes((_k, a) => !a.iso);
    const rs = live.map((k) => Math.hypot(g.getNodeAttribute(k, "x") as number, g.getNodeAttribute(k, "y") as number)).sort((a, b) => a - b);
    const lim = rs.length > 30 ? rs[Math.floor(rs.length * 0.97)] : Infinity;
    const inner = live.filter((k) => Math.hypot(g.getNodeAttribute(k, "x") as number, g.getNodeAttribute(k, "y") as number) <= lim);
    if (opts.frame) baseBBox.current = opts.frame;      // 最初の 1 枚と、その続きの全体: サーバーが全体で決めた範囲（続きが届いても絵が動かない）
    else if (world && inner.length > 30) {
      const ix = inner.map((k) => g.getNodeAttribute(k, "x") as number), iy = inner.map((k) => g.getNodeAttribute(k, "y") as number);
      const pad = 20;
      baseBBox.current = { x: [minOf(ix) - pad, maxOf(ix) + pad], y: [minOf(iy) - pad, maxOf(iy) + pad] };
    } else baseBBox.current = null;
    // 見える範囲が決まっている（baseBBox）ときは、つなぐ前に丸の倍率 m を計算で決める（fitScaleOf）。
    // 決まっていない（点が少ない・夜の配置が無い）ときは、今までどおり最初の描画のあとに測る（fitPending）。
    const cam = sg.getCamera().getState();
    sg.setGraph(newGraph.current());
    sg.getCamera().setState({ x: 0.5, y: 0.5, ratio: 1, angle: 0 });
    applyView();
    apply();      // 旗（絞り込み・強調）は新しいグラフで数える。ここの描き直しは空のグラフなので軽い
    const pre = baseBBox.current !== null;
    if (pre) sizing.current = { ...sizing.current, m: fitScaleOf(baseBBox.current!) };
    g.forEachNode((_k, a) => { a.size = sizeOfAttr(a); });      // まだつないでいないので、属性へ直接入れる（出来事を出さない）
    fitPending.current = !pre;
    drawnPending.current = pre;
    try { performance.mark("map:attach0"); } catch { /* 測定の印だけ */ }
    if (opts.keepCamera) sg.getCamera().setState(cam);      // 続きの全体: 見ていた場所・倍率のまま
    sg.setGraph(g);      // ここで 1 回だけ、全部の点・線を sigma が計算して描く
    try { performance.mark("map:attach1"); } catch { /* 測定の印だけ */ }
  }, [apply]);

  // sigma と graphology は地図を開いたときだけ読む（遅延読み込み）
  useEffect(() => {
    let dead = false;
    let sg: Sigma | null = null;
    void Promise.all([import("sigma"), import("graphology")]).then(([sm, gm]) => {
      if (dead || !box.current) return;
      newGraph.current = () => {
        const fresh = new gm.default({ multi: true, type: "mixed" });
        for (const ev of ["nodeAdded", "nodeDropped", "edgeAdded", "edgeDropped", "cleared", "edgesCleared", "nodeAttributesUpdated", "eachNodeAttributesUpdated"] as const) fresh.on(ev, () => edgePaths.current.clear());      // 点・線・座標が変わったら、覚えた線の束を捨てる
        return fresh;
      };
      const g = newGraph.current();
      graphRef.current = g;
      sg = new sm.default(g, box.current, {
        renderEdgeLabels: false, hideLabelsOnMove: false, labelRenderedSizeThreshold: 9 - 7 * cfgRef.current.labels, labelDensity: 0.4 + 0.6 * cfgRef.current.labels, labelGridCellSize: 120, labelSize: 11, labelFont: "system-ui, sans-serif", labelColor: { color: theme.current.label },
        zIndex: true, minCameraRatio: 0.02, maxCameraRatio: MAX_RATIO, itemSizesReference: "screen", zoomToSizeRatioFunction: zoomSize, defaultEdgeType: "line", enableEdgeEvents: false,
        nodeReducer: (key, a) => {
          const f = nodeFlags.current.get(key);
          const out = a;      // sigma は属性の写しを渡すので、そのまま書き換えてよい
          if (f?.off) { out.hidden = true; return out; }
          out.color = colorOf(a);
          const cr = a.core as number | undefined;
          if (cr !== undefined && cr < 1 && cfgRef.current.layout === "milkyway") out.color = fadeColor(out.color, 0.42 + 0.58 * cr, theme.current.bg);      // 天の川: 帯の中心は明るく、縁ほど淡く
          const lvl = (a.lvl as number | undefined) ?? 0;
          if (lvl > 1) out.color = mixOnBg(out.color, LOCAL_FADE[Math.min(lvl, 5)], theme.current.bg);      // ローカルの深い点は薄く
          out.size = (a.size as number) * cfgRef.current.nodeScale;
          if (a.tier !== undefined) {      // 関係の数の段: 段が低いほど暗く（背景へ寄せる）・主役は後ろへ（大きな丸が他の点を覆わない）
            if ((a.top as number) >= 0) out.zIndex = -1;
            else out.color = tierColor(out.color, a.tier as number, theme.current.bg);
          }
          if (f?.dim) { out.color = theme.current.dimNode; out.label = ""; out.forceLabel = false; out.zIndex = 0; return out; }
          const fo = getFocus();
          if (fo.key) {      // 触れた点・選んだ点: つながる点を明るく、ほかを薄く
            if (!fo.nodes.has(key)) { out.color = theme.current.dimNode; out.label = ""; out.forceLabel = false; out.zIndex = 0; }
            else { out.zIndex = 2; if (fo.lab.has(key)) out.forceLabel = true; else out.label = ""; }
          }
          if (f?.hit) { out.size = out.size * 1.5; out.zIndex = 2; out.forceLabel = true; }
          if (key === selId.current) { out.color = SELECT_COLOR; out.size = out.size * 1.5 + 1; out.zIndex = 3; out.forceLabel = true; }
          return out;
        },
        edgeReducer: (key, a) => {
          const f = edgeFlags.current.get(key);
          const out = a;
          if (f?.off) { out.hidden = true; return out; }
          out.size = (a.size as number) * sizing.current.edgeK;
          const fo = getFocus();
          if (a.local) {      // ローカルの線（矢印あり）は sigma で描く
            if (f?.dim) { out.color = mixOnBg(theme.current.edge, theme.current.dimEdge, theme.current.bg); return out; }
            if (fo.key && fo.edges.has(key)) { out.color = mixOnBg(a.baseColor as string, 0.9, theme.current.bg); out.size = out.size * 1.8; out.zIndex = 1; return out; }
            out.color = mixOnBg(theme.current.edge, (fo.key ? theme.current.dimEdge : Math.min(0.9, cfgRef.current.edgeAlpha * 3)) * LOCAL_FADE[Math.min((a.lvl as number | undefined) ?? 0, 5)], theme.current.bg);
            return out;
          }
          // 全体の線: sigma は透明度を無視するので、既定の線は背景の canvas に半透明で描く（drawGlow）。sigma に残すのは、触れた点・選んだ点の線（関係の型の色）だけ
          if (fo.key && fo.edges.has(key)) { out.color = mixOnBg(a.baseColor as string, 0.9, theme.current.bg); out.size = out.size * 1.8; out.zIndex = 1; } else out.hidden = true;
          return out;
        },
      });
      sigmaRef.current = sg;
      const el = box.current as unknown as { __sigma?: Sigma; __graph?: Graph; __tap?: (id: number) => void };
      el.__sigma = sg;
      Object.defineProperty(el, "__graph", { configurable: true, get: () => graphRef.current });      // グラフは描くたびに作り直すので、いまのものを返す
      const pick = (key: string | null) => {
        selId.current = key;
        hlEdges.current = new Set(key && graphRef.current!.hasNode(key) ? graphRef.current!.edges(key) : []);
        focusCache.current = { key: "#", nodes: new Set(), edges: new Set(), lab: new Set() };
        setSelected(key ? nodes.current.get(Number(key)) ?? null : null);
        setSheet(!!key);
        sg!.refresh();
      };
      el.__tap = (id: number) => pick(String(id));
      (el as { __stat?: () => Record<string, number> }).__stat = () => {      // 試験用: 旗の数（一致・薄く・隠す）と、いつも名前を出す点の数
        const c = { hit: 0, dim: 0, off: 0, big: 0, sizeMax: 0, sizeMin: 1e9, topCount: 0, topMax: 0, topMin: 1e9, tiers: 0, edgeColors: 0, isoShown: 0, overlap: overlapFraction(), m: sizing.current.m, glowNodes: glowKeys.current.length };
        const er = sigmaRef.current?.getSetting("edgeReducer");
        if (er && !selId.current && !hover.current) { const cs = new Set<string>(); graphRef.current!.forEachEdge((k, a) => { const o = er(k, { ...a }); if (!o.hidden) cs.add(String(o.color)); }); if (perf.current.edges > 0) cs.add("canvas"); c.edgeColors = cs.size; }      // sigma が描く線の色の数＋背景の canvas（1 色）
        graphRef.current!.forEachNode((k, a) => { if (a.iso && !nodeFlags.current.get(k)?.off) c.isoShown += 1; });
        for (const f of nodeFlags.current.values()) { if (f.hit) c.hit += 1; if (f.dim) c.dim += 1; if (f.off) c.off += 1; }
        const tiers = new Set<number>();
        graphRef.current!.forEachNode((_k, a) => {
          if (a.forceLabel) c.big += 1;
          if (a.iso) return;
          if (((a.top as number | undefined) ?? -1) >= 0) { c.topCount += 1; c.topMax = Math.max(c.topMax, a.size as number); c.topMin = Math.min(c.topMin, a.size as number); return; }      // 主役（上位 20）は別に数える
          if (a.tier !== undefined) tiers.add(a.tier as number);
          c.sizeMax = Math.max(c.sizeMax, a.size as number); c.sizeMin = Math.min(c.sizeMin, a.size as number);
        });
        c.tiers = tiers.size;
        return c;
      };
      const gl = document.createElement("canvas");
      gl.setAttribute("data-testid", "map-glow");
      gl.style.cssText = "position:absolute;inset:0;width:100%;height:100%;pointer-events:none";
      box.current.insertBefore(gl, box.current.firstChild);
      glowCanvas.current = gl;
      let tFrame = 0;
      sg.on("beforeRender", () => { tFrame = performance.now(); });
      sg.on("afterRender", () => {
        const markDrawn = () => { if (drawnPending.current && box.current) { drawnPending.current = false; box.current.setAttribute("data-drawn", String(Math.round(performance.now()))); } };      // 描き終わり（map-bench が待つ）
        if (fitPending.current) { fitPending.current = false; autoFit(); drawnPending.current = true; setTimeout(markDrawn, 400); return; }      // 次の描画が来ない（タブが隠れている等）ときの保険の 400ms
        drawGlow();
        markDrawn();
        const dt = performance.now() - tFrame;
        perf.current.frame = dt;
        perf.current.frameMax = Math.max(perf.current.frameMax, dt);
        perf.current.n += 1;
      });
      (el as { __perf?: () => Record<string, number> }).__perf = () => ({ ...perf.current });
      (el as { __fit?: () => number }).__fit = () => fitScale();      // 試験用: いまの画面で測り直した丸の倍率（つなぐ前に決めた値と同じはず）
      sg.on("clickNode", ({ node }) => pick(node));
      sg.on("clickStage", () => pick(null));
      sg.on("enterNode", ({ node }) => { if (box.current) box.current.style.cursor = "pointer"; if (graphRef.current!.order > BIG_N) return; hover.current = node; sg!.refresh(); });      // 点が多いときは触れただけでは全点を計算し直さない（押したときだけ）
      sg.on("leaveNode", () => { if (box.current) box.current.style.cursor = ""; if (hover.current === null) return; hover.current = null; sg!.refresh(); });
      sg.getCamera().on("updated", () => {      // 動かしている間（拡大・ドラッグ）と止まったとき: 点が多いときだけ、線を止まってから描く
        lastMove.current = performance.now();
        if (graphRef.current!.order <= BIG_N) return;
        moving.current = true;
        if (moveTimer.current) clearTimeout(moveTimer.current);
        moveTimer.current = setTimeout(() => { moving.current = false; sg!.scheduleRender(); }, MOVE_IDLE_MS);
      });
      box.current.setAttribute("data-ready", "true");
      setReady(true);
    });
    return () => { dead = true; sg?.kill(); sigmaRef.current = null; graphRef.current = null; };
  }, []);
  useEffect(() => {
    const sg = sigmaRef.current;
    if (!sg) return;
    sg.setSetting("labelColor", { color: theme.current.label });
    sg.refresh();
  }, [dark, ready]);
  // 表示の設定: 端末に保存し、名前の量（しきい値・密度・いつも出す点の数）と色・線・光を反映する
  useEffect(() => {
    saveJson(LS_CFG, cfg);
    const sg = sigmaRef.current;
    if (!sg) return;
    const heavy = (graphRef.current?.order ?? 0) > BIG_N;
    sg.setSetting("labelRenderedSizeThreshold", 9 - 7 * cfg.labels + (heavy ? 3 : 0));      // 点が多いときは小さな点の名前を出さない（拡大すると出る）
    sg.setSetting("labelDensity", (0.4 + 0.6 * cfg.labels) * (heavy ? 0.5 : 1));
    sg.setSetting("hideLabelsOnMove", heavy);
    markBig(marks.current.view === "local");
    applyView();      // 点の大きさを上げたら、見える範囲を絞る（丸が大きくなっても間隔が同じ倍に広がる）
    sg.refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfg, ready]);
  useEffect(() => { apply(); }, [period, kind, minConf, active, showIso, hits, mode, apply]);

  // 全体の地図: サーバーの応答が来て sigma の準備ができたら、保存した配置（無ければまとまりごとの塊）で描く。型（銀河・流星）を切り替えたら、その型の座標で描き直す
  const drawn = useRef<MapCfg["layout"] | null>(null);
  const milkyLink = useRef(0);      // 天の川: この長さ（世界の座標）より長い線は、点に触れたときだけ出す（0＝制限なし）
  const core = useRef(new Map<number, number>());      // 天の川: 帯の中心線への近さ（1＝中心・0＝縁。明るさと光に使う）
  const buildWorld = (o: NonNullable<typeof overview.data>, layout: MapCfg["layout"]) => {
    const ns = o.nodes.map((n) => toRec(n, false, layout));
    const iso = o.isolated.map((n) => toRec(n, true, layout));
    const saved = ns.filter((n) => n.x !== undefined && n.y !== undefined);
    const all = new Map<number, Pos>();
    core.current = new Map();
    milkyLink.current = 0;
    if (saved.length > 0) {
      for (const n of saved) all.set(n.id, { x: n.x!, y: n.y! });
      centers.current = new Map();
      const adj = new Map<number, number[]>();
      for (const e of o.edges) { (adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push(e.target); (adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push(e.source); }
      const tt = degreeTiers(ns.map((n) => n.degree), ns.map((n) => n.id), o.first?.degrees), rOf = (i: number) => (tt.top[i] >= 0 ? RADIUS_MAX : tierRadius(tt.tier[i], -1));
      const place = makeFreeSpace(ns.flatMap((n, i) => (all.has(n.id) ? [{ ...all.get(n.id)!, r: rOf(i) }] : [])));
      ns.map((_n, i) => i).filter((i) => !all.has(ns[i].id)).sort((a, b) => ns[b].degree - ns[a].degree || ns[a].id - ns[b].id)
        .forEach((i) => { const n = ns[i]; all.set(n.id, place(placeNear(n.id, adj.get(n.id) ?? [], all), rOf(i))); });      // 夜のあとに増えた点は、つながる点の近くの空いた場所へ（原点に積まない・丸が重ならない）
      const reach = maxOf([...all.values()].map((p) => Math.hypot(p.x, p.y)), 200);
      for (const [id, p] of scatterOutside(iso.map((n) => n.id), reach)) all.set(id, p);
    } else {
      const lay = layoutOverview(ns);
      centers.current = lay.centers;
      for (const [id, p] of lay.pos) all.set(id, p);
      for (const [id, p] of scatterOutside(iso.map((n) => n.id), maxOf([...lay.centers.values()].map((c) => Math.hypot(c.x, c.y) + c.r), 200))) all.set(id, p);
    }
    if (layout === "milkyway") {      // 銀河の座標（保存が無ければ塊の配置）を、画面で帯へ写す。画面で毎回計算する（点 5,000 で数十 ms）
      const maxDeg = maxOf(ns.map((n) => n.degree), 0), imps = ns.map((n) => n.importance ?? fallbackImportance(n.degree, maxDeg)), cap = sizeCap(imps);
      const band = layoutMilkyway(ns.map((n, i) => ({ id: n.id, x: all.get(n.id)!.x, y: all.get(n.id)!.y, r: radiusOf(imps[i], cap), importance: imps[i] })));
      for (const [id, p] of band.pos) all.set(id, p);
      core.current = band.core;
      milkyLink.current = band.scale * 0.9;
      const reach = maxOf([...band.pos.values()].map((p) => Math.hypot(p.x, p.y)), 200);
      for (const [id, p] of scatterOutside(iso.map((n) => n.id), reach)) all.set(id, p);
    }
    return { ns, iso, all, world: saved.length > 0 };
  };
  useEffect(() => {
    const o = overview.data, layout = cfg.layout;
    if (!ready || !o) return;
    const stage = o.first ? "first" : "full";
    if (stage === "first" && layout !== "galaxy") { setWantFull(true); return; }      // 最初の 1 枚は銀河の座標だけ。ほかの型は全体が届いてから描く
    if (drawn.current === layout && (stageDrawn.current === stage || stage === "first")) return;
    // 続き（最初の 1 枚 → 全体）: 同じ型のまま全体が届いた。見ている場所・倍率・範囲はそのまま、点と線だけ増やす。
    const more = drawn.current === layout && stageDrawn.current === "first";
    const g0 = graphRef.current;
    // 触っている最中（選んだ点・検索の一致・まとまり・足した点・動かしている間）は入れ替えない。離したら（下の依存が変わる・少し待つ）入れ替える。ローカルの絵からは、戻ったときに全体で描く。
    const busyNow = more && marks.current.view !== "local" && (selId.current !== null || marks.current.hits.size > 0 || marks.current.group !== null || performance.now() - lastMove.current < 400 || (g0 ? g0.order !== nodes0.current : false));
    if (busyNow) { if (performance.now() - lastMove.current < 400) { const t = setTimeout(() => setRetry((n) => n + 1), 400); return () => clearTimeout(t); } return; }
    const first = drawn.current === null;
    drawn.current = layout;
    stageDrawn.current = stage;
    if (first) rank.current = new Map([...o.communities].sort((a, b) => b.size - a.size).map((c, i) => [c.id, i]));
    const mk = (n: string) => { try { performance.mark(n); } catch { /* 測定の印だけ */ } };
    mk(more ? "map:more0" : "map:build0");
    const w = buildWorld(o, layout);
    mk(more ? "map:more1" : "map:build1");
    if (stage === "first") firstFrame.current = o.first?.frame ?? null;
    else if (!more) firstFrame.current = null;
    const opts: DrawOpts = { frame: layout === "galaxy" ? firstFrame.current : null, keepCamera: more, allDegrees: o.first?.degrees };
    home.current = { nodes: [...w.ns, ...w.iso], edges: o.edges, pos: w.all, world: w.world, opts: { frame: opts.frame, allDegrees: opts.allDegrees } };
    if (marks.current.view === "local") return;      // ローカルの絵を見ている間は、戻ったときに新しい型で描く
    pos.current = w.all;
    nodes0.current = w.ns.length + w.iso.length;
    void draw([...w.ns, ...w.iso], o.edges, w.all, false, w.world, opts).then(() => {
      if (more) { box.current?.setAttribute("data-full", String(Math.round(performance.now()))); return; }
      if (stage === "first") setWantFull(true);      // 描けたので、全体を取りに行く
      else box.current?.setAttribute("data-full", String(Math.round(performance.now())));
      if (!first) return;
      const focus = Number(params.get("focus"));
      const comm = Number(params.get("community"));
      if (Number.isFinite(focus) && focus > 0) void enterLocal(focus, 1);
      else if (Number.isFinite(comm) && comm > 0) void openGroup(comm);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, overview.data, cfg.layout, selected, hits, group, view, retry]);

  /** 全体の絵に点・線を足す（検索の一致・まとまりの中・「周りを広げる」）。足した点は、保存した座標があればそこへ、無ければつながる点の近くへ置く。 */
  const merge = useCallback((ns: NodeRec[], es: EdgeRec[], local: boolean) => {
    const g = graphRef.current;
    if (!g) return 0;
    const adj = new Map<number, number[]>();
    for (const e of es) { (adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push(e.target); (adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push(e.source); }
    const fresh = ns.filter((n) => !nodes.current.has(n.id));
    const maxDeg = maxOf([...[...nodes.current.values()].map((n) => n.degree), ...ns.map((n) => n.degree)], 0);
    for (const n of fresh) {
      nodes.current.set(n.id, n);
      const c = n.community ? centers.current.get(n.community) : undefined;
      const p = n.x !== undefined && n.y !== undefined && !local ? { x: n.x, y: n.y } : placeNear(n.id, adj.get(n.id) ?? [], pos.current, c);
      pos.current.set(n.id, p);
      const imp = n.importance ?? fallbackImportance(n.degree, maxDeg);
      g.addNode(String(n.id), { x: p.x, y: p.y, imp, size: nodeSize(imp), label: n.name, color: NODE_COLOR[n.type] ?? NODE_COLOR.other, kind: n.type, community: n.community, iso: false, degree: n.degree, forceLabel: false });
    }
    for (const e of es) if (nodes.current.has(e.source) && nodes.current.has(e.target) && !edges.current.has(e.id)) { edges.current.add(e.id); addEdge(g, e, local); }
    if (fresh.length) separateGraph();      // 足した点も、丸が重ならないように
    return fresh.length;
  }, []);

  const guard = async (job: () => Promise<void>) => {
    setBusy(true);
    setMsg("");
    try { await job(); } catch { setMsg("地図を読み込めませんでした。"); } finally { setBusy(false); }
  };
  /** 一致した点へカメラを寄せる（枠に収まる大きさまで。寄りすぎない）。 */
  const fitTo = (ids: Set<number>) => {
    const sg = sigmaRef.current, g = graphRef.current;
    if (!sg || !g || ids.size === 0) return;
    const pts: Pos[] = [];
    for (const id of ids) {
      const key = String(id);
      if (!g.hasNode(key) || nodeFlags.current.get(key)?.off) continue;
      const a = g.getNodeAttributes(key);
      pts.push(sg.viewportToFramedGraph(sg.graphToViewport({ x: a.x as number, y: a.y as number })));
    }
    if (pts.length === 0) return;
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    const w = maxOf(xs) - minOf(xs), h = maxOf(ys) - minOf(ys);
    void sg.getCamera().animate({ x: (maxOf(xs) + minOf(xs)) / 2, y: (maxOf(ys) + minOf(ys)) / 2, ratio: Math.min(1, Math.max(0.06, Math.max(w, h) * 1.35 + 0.04)) }, { duration: 250 });
  };

  /** 携帯: 板が下から出ると選んだ点が板に隠れるので、板の上の見える領域の中央へ地図を寄せる（カメラの動かし方は fitTo と同じ・250ms。描画の間隔は変えない）。 */
  useEffect(() => {
    if (!sheet || !selected || window.innerWidth >= 768) return;
    const raf = requestAnimationFrame(() => {
      const sg = sigmaRef.current, g = graphRef.current, panel = document.querySelector<HTMLElement>('[data-testid="map-sheet"]'), canvas = box.current;
      const key = String(selected.id);
      if (!sg || !g || !panel || !canvas || !g.hasNode(key)) return;
      const c = canvas.getBoundingClientRect();
      const visibleH = Math.min(c.height, window.innerHeight - panel.offsetHeight - c.top);
      if (visibleH < 60) return;      // 見える所がほとんど無いときは動かさない
      const a = g.getNodeAttributes(key);
      const now = sg.graphToViewport({ x: a.x as number, y: a.y as number });
      const want = { x: c.width / 2, y: visibleH / 2 };
      const from = sg.viewportToFramedGraph(now), to = sg.viewportToFramedGraph(want);
      const cam = sg.getCamera().getState();
      void sg.getCamera().animate({ x: cam.x + (from.x - to.x), y: cam.y + (from.y - to.y) }, { duration: 250 });
    });
    return () => cancelAnimationFrame(raf);
  }, [sheet, selected]);

  const fromNeighbors = (res: Awaited<ReturnType<typeof neighbors>>): { ns: NodeRec[]; es: GraphEdge[] } => ({
    ns: [...res.seeds.map((n) => toRec(n, false, cfgRef.current.layout)), ...res.levels.flatMap((l) => l.nodes.map((n) => ({ ...toRec(n, false, cfgRef.current.layout), lvl: l.depth })))], es: res.levels.flatMap((l) => l.edges) });

  /** ローカル: 選んだ点の周りを深さ 1〜5 で。深いほど薄く・上限の本数は LOCAL_LIMIT。全体の絵とは別に、その周りだけを描く。 */
  const enterLocal = useCallback((id: number, d: number) => guard(async () => {
    const f = filters.current;
    const res = await neighbors({ ids: [id], depth: d, limit: LOCAL_LIMIT[d - 1], hub_k: d >= 3 ? LOCAL_HUB_K : undefined, types: f.active.size === REL_TYPES.length ? [] : [...f.active], min_confidence: f.minConf, since: sinceIso(f.period) });
    const { ns, es } = fromNeighbors(res);
    if (res.seeds.length === 0) { setMsg("見つからないThingsか、読めない区分のThingsです。"); return; }
    localRoot.current = id;
    setView("local");
    setDepth(d);
    setHits(new Set([id]));
    setMode("highlight");
    setGroup(null);
    await draw(ns, es, null, true, false);
    setSelected(nodes.current.get(id) ?? null);
    setSheet(false);      // ローカルの絵が見えるよう、板は閉じる（選んだ点は残る）
    selId.current = String(id);      // 始めの点を選んだ印（色と、つながる線の強調）
    hlEdges.current = new Set(graphRef.current?.hasNode(String(id)) ? graphRef.current.edges(String(id)) : []);
    sigmaRef.current?.refresh();
    if (res.truncated) setMsg(`上限（${LOCAL_LIMIT[d - 1]} 本）で切りました。深さを下げるか、絞り込んでください。`);
    else if (es.length === 0) setMsg("この条件で、つながるThingsはありません。");
  }), [draw]);

  const backToOverview = () => {
    if (!home.current) return;
    setView("overview");
    setHits(new Set());
    setGroup(null);
    setMsg("");
    setSelected(null);
    setSheet(false);
    pos.current = new Map(home.current.pos);
    nodes0.current = home.current.nodes.length;
    void draw(home.current.nodes, home.current.edges, home.current.pos, false, home.current.world, home.current.opts);
  };

  /** まとまりを押す → 中を開く（全体に無い点を足して、その塊へ寄る。ほかは薄く）。 */
  const openGroup = useCallback((id: number) => guard(async () => {
    if (marks.current.view === "local") backToOverview();
    const res = await communityMembers(id);
    merge(res.nodes.map((n) => toRec(n, false, cfgRef.current.layout)), res.edges, false);
    setGroup(id);
    setHits(new Set(res.nodes.map((n) => n.id)));
    setMode("highlight");
    setQ("");
    apply();
    fitTo(new Set(res.nodes.map((n) => n.id)));
  }), [merge, apply]);

  // 検索: 一致した点を強調／絞り、寄る。全体に無い一致は近傍ごと足す
  useEffect(() => {
    const items = found.data?.items ?? [];
    if (!dq.trim()) { if (marks.current.group === null && marks.current.view === "overview") { setHits(new Set()); } return; }
    if (!ready || found.isFetching) return;
    const ids = items.map((i) => i.id);
    void guard(async () => {
      const missing = ids.filter((i) => !nodes.current.has(i)).slice(0, 30);
      if (missing.length) {
        const res = await neighbors({ ids: missing, depth: 1, limit: 200 });
        const { ns, es } = fromNeighbors(res);
        merge(ns, es, marks.current.view === "local");
      }
      const present = new Set(ids.filter((i) => nodes.current.has(i)));
      setGroup(null);
      setHits(present);
      apply();
      fitTo(present);
      if (items.length === 0) setMsg("見つかりません。");
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dq, found.data, found.isFetching, ready]);

  const expand = useCallback((id: number) => guard(async () => {
    const f = filters.current;
    const res = await neighbors({ ids: [id], depth: 1, limit: 80, types: f.active.size === REL_TYPES.length ? [] : [...f.active], min_confidence: f.minConf, since: sinceIso(f.period) });
    const { ns, es } = fromNeighbors(res);
    merge(ns, es, marks.current.view === "local");
    apply();
    if (res.truncated) setMsg("上限（80 本）で切りました。絞り込むか、ローカルで見てください。");
    else if (es.length === 0) setMsg("この条件で、つながるThingsはありません。");
  }), [merge, apply]);

  const applyCfg = (c: MapCfg) => {
    const cur = cfgRef.current;
    setCfg(c);
    if (c.center !== cur.center || c.repel !== cur.repel || c.linkDist !== cur.linkDist) scheduleRelayout();
  };
  const savePreset = () => {
    const name = presetName.trim();
    if (!name || BUILTIN.some(([n]) => n === name)) return;
    const next: [string, MapCfg][] = [...presets.filter(([n]) => n !== name), [name, cfg]].slice(-8) as [string, MapCfg][];
    setPresets(next);
    saveJson(LS_PRESETS, next);
    setPresetName("");
  };
  const toggle = (t: RelType) => setActive((s) => { const n = new Set(s); if (n.has(t)) n.delete(t); else n.add(t); return n; });
  const results = (found.data?.items ?? []).slice(0, 6);
  const o = overview.data;
  const used = useMemo(() => [...new Set([...nodes.current.values()].map((n) => n.type))], [counts.n, view]);

  const sameCfg = (a: MapCfg, b: MapCfg) => (Object.keys(a) as (keyof MapCfg)[]).every((k) => a[k] === b[k]);
  const curName = [...BUILTIN, ...presets].find(([, c]) => sameCfg(cfg, c))?.[0];
  const knob = "grid size-9 place-items-center rounded-full border border-zinc-300 bg-white/90 text-zinc-700 backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/90 dark:text-zinc-200";
  const sideTop = useMemo(() => (overview.data ? [...overview.data.nodes].sort((a, b) => b.degree - a.degree).slice(0, 7) : []), [overview.data]);
  const pill = "pointer-events-auto max-w-full rounded-xl border border-zinc-300 bg-white/90 px-2.5 py-1.5 text-[11px] leading-snug text-zinc-700 backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/90 dark:text-zinc-200";

  return (
    <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden border-t border-zinc-200/80 dark:border-zinc-800/80" style={{ background: theme.current.bg }} data-testid="map-page">
      <h1 className="sr-only">知識の地図</h1>      {/* 見える題は選ぶ並びの「地図」。読み上げ用に残す */}
      <div ref={box} data-testid="map-canvas" data-no-swipe data-nodes={counts.n} data-edges={counts.e} data-view={view} data-big={BIG_LABELS} data-hits={hits.size} data-mode={mode} role="img" aria-label={`知識の地図（点 ${counts.n}・線 ${counts.e}）`} className="absolute inset-0 touch-none" />

      {/* 上: つまみ（歯車の丸いボタンだけ）。見え方の 3 つは歯車の板の中。地図の上に浮かべる（押せる所だけ pointer-events を受ける） */}
      <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex items-start gap-2 p-1.5">
        <span className="flex-1" />
        <button type="button" data-testid="map-settings-toggle" aria-label="地図の設定" aria-expanded={panel} onClick={() => setPanel((v) => !v)} className={`pointer-events-auto relative shrink-0 after:absolute after:-inset-1 after:content-[''] ${knob} ${panel ? "border-accent-600 text-accent-700 dark:text-accent-300" : ""}`}><IconSettings /></button>
      </div>

      {panel && (
        <div data-testid="map-settings" className="absolute left-2 right-2 top-[3.25rem] z-20 max-h-[calc(100%-4rem)] space-y-3 overflow-y-auto overscroll-contain rounded-2xl border border-zinc-300 bg-white/95 p-3 text-xs text-zinc-800 shadow-float backdrop-blur dark:border-zinc-700 dark:bg-zinc-900/95 dark:text-zinc-200 md:left-auto md:w-96">
          <div className="space-y-1.5"><p className="font-semibold">見え方</p>
            <div role="radiogroup" aria-label="見え方" data-testid="map-preset" className="grid grid-cols-2 gap-1.5">
              {BUILTIN.map(([n, c]) => {
                const on = sameCfg(cfg, c);
                return (
                  <button key={n} type="button" role="radio" aria-checked={on} aria-label={n} onClick={() => applyCfg(c)}
                    className={`nh-press flex min-w-0 flex-col items-center gap-1 rounded-xl border p-1.5 text-center ${on ? "border-accent-600 bg-accent-600/10" : "border-zinc-300 dark:border-zinc-700"}`}>
                    <PresetArt name={n} />
                    <span className={`text-[13px] ${on ? "font-semibold text-accent-700 dark:text-accent-300" : ""}`}>{n}</span>
                    <span className="text-[10.5px] leading-tight text-zinc-500 dark:text-zinc-400" data-testid="map-preset-note">{PRESET_NOTE[n]}</span>
                  </button>
                );
              })}
            </div>
          </div>
          {/* 長い説明は畳む。最初に開いたときの案内はここ（見かた） */}
          <details className="text-xs text-zinc-500" data-testid="map-howto">
            <summary className="inline-flex min-h-11 cursor-pointer items-center rounded-xl px-1 font-medium text-accent-700 dark:text-accent-300">地図の見かた</summary>
            <p className="leading-relaxed">銀河のように、関係のある物が広がります（配置は夜に計算して保存。大きな点は離れ、関係の薄い点は外側へ、点が 1 つだけつながる点はつながる点の周りに放射状に付きます）。色はまとまりごと（下の「色」で種類ごとにも）・点の大きさは重要度（検索・カードを開いた回数・最近の記事・関係の中心。上限あり）・光る点ほど重要です。点に触れる（押す）とつながる点と線が明るくなり、線の色は関係の型になります。下の入力欄「地図で探す」に語を入れると一致を強調するか絞り込み、まとまりや点を押すと中を開きます。</p>
            <p className="mt-1 leading-relaxed" data-testid="map-howto-meteor">丸と丸は重ならず、間が空きます（点が多いと全体では小さく見えるので、拡げて見てください）。見え方で「恒星系」を選ぶと、関係の数が多い点ほど大きく中心に近く、大きい点どうしは離れ、小さい点はつながる大きい点の周りに集まります（「銀河」は重要度が主、「星座」は線の色で関係の種類を読みます）。「天の川」は、銀河の並びを斜めの細長い帯に広げます（中心線に近い・重要な点ほど明るく、縁は淡く）。</p>
          </details>
          {view === "overview" && (o?.communities.length ?? 0) > 0 && (
            <div className="space-y-1" data-testid="map-groups"><p className="font-semibold">まとまりで見る</p>
              <div className="flex flex-wrap gap-1.5">
                {o!.communities.slice(0, 14).map((c) => (
                  <button key={c.id} type="button" data-testid="map-group" aria-pressed={group === c.id} onClick={() => { setPanel(false); void openGroup(c.id); }}
                    className={`inline-flex min-h-11 items-center gap-1.5 whitespace-nowrap rounded-lg border px-3 text-xs hover:border-accent-600 ${group === c.id ? "border-accent-600 bg-accent-600/10 font-semibold" : "border-zinc-300 dark:border-zinc-700"}`}>{c.name}<span className="num text-zinc-500">{c.size}</span></button>
                ))}
                <Link to="/moc" className="inline-flex min-h-11 items-center whitespace-nowrap px-2 text-xs text-accent-700 underline dark:text-accent-300">主題の入口へ</Link>
              </div>
            </div>
          )}
          <fieldset className="space-y-1.5"><legend className="font-semibold">自分の型</legend>
            {presets.length > 0 && (
              <div className="flex flex-wrap gap-1">{presets.map(([n, c]) => (
                <span key={n} className="inline-flex gap-1">
                  <button type="button" data-testid="map-preset-apply" aria-pressed={sameCfg(cfg, c)} onClick={() => applyCfg(c)} className="min-h-11 rounded-md border border-zinc-300 px-2 aria-pressed:border-accent-600 aria-pressed:font-semibold dark:border-zinc-700">{n}</button>
                  <button type="button" data-testid="map-preset-delete" aria-label={`${n} を消す`} onClick={() => { const next = presets.filter(([m]) => m !== n); setPresets(next); saveJson(LS_PRESETS, next); }} className="min-h-11 rounded-md border border-zinc-300 px-2 dark:border-zinc-700">消す</button>
                </span>))}
              </div>
            )}
            <div className="flex gap-1.5">
              <input aria-label="型の名前" data-testid="map-preset-name" value={presetName} maxLength={20} onChange={(e) => setPresetName(e.target.value)} placeholder="いまの見え方に名前をつけて保存" className={`${field} min-w-0 flex-1`} />
              <button type="button" data-testid="map-preset-save" disabled={!presetName.trim() || BUILTIN.some(([n]) => n === presetName.trim())} onClick={savePreset} className={ghost}>保存</button>
            </div>
            <p className="text-[11px] text-zinc-500">端末に保存します（ほかの端末へは行きません）。</p>
          </fieldset>
          <fieldset className="space-y-1.5"><legend className="font-semibold">表示</legend>
            <Slide label="点の大きさ" value={cfg.nodeScale} min={0.5} max={2.5} step={0.05} testid="map-set-size" onChange={(v) => setCfg((c) => ({ ...c, nodeScale: v }))} />
            <Slide label="線の透明度" value={cfg.edgeAlpha} min={0.03} max={0.6} step={0.01} testid="map-set-edge" onChange={(v) => setCfg((c) => ({ ...c, edgeAlpha: v }))} />
            <Slide label="名前の量" value={cfg.labels} min={0} max={1} step={0.05} testid="map-set-labels" onChange={(v) => setCfg((c) => ({ ...c, labels: v }))} />
            {expert && <label className="flex min-h-11 items-center gap-2"><input type="checkbox" data-testid="map-set-glow" checked={cfg.glow} onChange={(e) => setCfg((c) => ({ ...c, glow: e.target.checked }))} />重要な点を光らせる</label>}
          </fieldset>
          <fieldset className="space-y-1.5"><legend className="font-semibold">色</legend>
            <div role="radiogroup" aria-label="色の分け方" className="flex gap-1.5">
              {([["cluster", "まとまりごと"], ["kind", "種類ごと"]] as const).map(([id, label]) => (
                <button key={id} type="button" role="radio" aria-checked={cfg.color === id} data-testid={`map-color-${id}`} onClick={() => setCfg((c) => ({ ...c, color: id }))}
                  className={`min-h-11 flex-1 rounded-lg border px-2 ${cfg.color === id ? "border-accent-600 bg-accent-600/10 font-semibold" : "border-zinc-300 dark:border-zinc-700"}`}>{label}</button>
              ))}
            </div>
          </fieldset>
          <fieldset className="space-y-1.5"><legend className="font-semibold">絞り込み・凡例</legend>
            <section className="space-y-2" aria-label="絞り込みと凡例" data-testid="map-filters">
              <div className="grid gap-2 sm:grid-cols-3">
                <label className="text-[11px] text-zinc-500">期間（線の最後の記事）<select aria-label="期間" value={period} onChange={(e) => setPeriod(Number(e.target.value))} className={`${field} mt-0.5 w-full`}>{PERIODS.map(([n, l]) => <option key={n} value={n}>{l}</option>)}</select></label>
                <label className="text-[11px] text-zinc-500">物の種類<select aria-label="物の種類" value={kind} onChange={(e) => setKind(e.target.value)} className={`${field} mt-0.5 w-full`}><option value="">すべて</option>{(Object.keys(ENTITY_TYPE_LABEL) as EntityType[]).map((t) => <option key={t} value={t}>{ENTITY_TYPE_LABEL[t]}</option>)}</select></label>
                {expert && <label className="text-[11px] text-zinc-500">確かさ<select aria-label="確かさ" value={minConf} onChange={(e) => setMinConf(Number(e.target.value))} className={`${field} mt-0.5 w-full`}>{CONFS.map(([n, l]) => <option key={n} value={n}>{l}</option>)}</select></label>}
              </div>
              <div className="flex flex-wrap gap-1.5" role="group" aria-label="関係の型" data-testid="map-legend">
                {REL_TYPES.map((t) => (
                  <button key={t} type="button" aria-pressed={active.has(t)} data-testid={`legend-${t}`} onClick={() => toggle(t)}
                    className={`inline-flex min-h-11 items-center gap-1.5 rounded-lg border px-2.5 text-xs ${active.has(t) ? "border-zinc-400 font-semibold dark:border-zinc-500" : "border-zinc-200 text-zinc-400 line-through dark:border-zinc-800"}`}>
                    <span aria-hidden className="inline-block h-0.5 w-4" style={{ backgroundColor: REL_COLOR[t], borderTop: t === "co_occurs" ? "2px dashed" : undefined }} />{REL_LABEL[t]}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1" data-testid="map-node-legend" aria-label="点の色（種類）">
                {used.map((t) => <span key={t} className="inline-flex items-center gap-1 text-[11px] text-zinc-600 dark:text-zinc-300"><span aria-hidden className="inline-block h-2.5 w-2.5 rounded-full" style={{ backgroundColor: (dark ? NODE_COLOR_DARK : NODE_COLOR)[t] }} />{ENTITY_TYPE_LABEL[t] ?? t}</span>)}
                {expert && <label className="ml-auto inline-flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" data-testid="map-iso" checked={showIso} onChange={(e) => setShowIso(e.target.checked)} />孤立した点も表示（{o?.isolated.length ?? 0}）</label>}
              </div>
            </section>
          </fieldset>
          {expert && (
            <fieldset className="space-y-1.5"><legend className="font-semibold">力（変えると、画面で短く並べ直します）</legend>
              <Slide label="中心へ引く力" value={cfg.center} min={0.05} max={2} step={0.05} testid="map-set-center" onChange={(v) => { setCfg((c) => ({ ...c, center: v })); scheduleRelayout(); }} />
              <Slide label="反発する力" value={cfg.repel} min={0.5} max={12} step={0.5} testid="map-set-repel" onChange={(v) => { setCfg((c) => ({ ...c, repel: v })); scheduleRelayout(); }} />
              <Slide label="リンクの距離" value={cfg.linkDist} min={0.5} max={3} step={0.1} testid="map-set-dist" onChange={(v) => { setCfg((c) => ({ ...c, linkDist: v })); scheduleRelayout(); }} />
              <button type="button" data-testid="map-set-reset" onClick={resetLayout} className={ghost}>夜の配置へ戻す</button>
            </fieldset>
          )}
          {expert && <ExportPanel ids={() => [...nodes.current.keys()]} hasMap={counts.n > 0} />}
        </div>
      )}

      {overview.isLoading && <p className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-zinc-500" data-testid="map-loading">全体の地図を読み込み中…</p>}
      {o && o.nodes.length === 0 && <p className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-zinc-500" data-testid="map-empty">{o.totals.edges > 0
        ? `関係は ${o.totals.edges} 件ありますが、いまの範囲（機密の設定など）で見られる点がありません。`
        : "まだ関係がありません。記事から物と関係が取り出されると、ここに全体の地図が出ます。"}</p>}
      {o && o.nodes.length > 0 && view === "overview" && counts.n === 0 && ready && <p className="pointer-events-none absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-zinc-500" data-testid="map-filtered-empty">いまの絞り込み（期間・種類・確かさ）に合う点がありません。条件をゆるめてください。</p>}
      {overview.isError && <p role="alert" className="absolute inset-0 flex items-center justify-center p-6 text-center text-sm" data-testid="map-error">全体の地図を読み込めませんでした。</p>}
      {busy && <span role="status" className="absolute right-3 top-14 rounded-md bg-zinc-100 px-2 py-1 text-[11px] dark:bg-zinc-800">読み込み中…</span>}

      {/* 下: 探した結果・ローカルの戻る／深さ・件数。地図の上に浮かべる */}
      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex flex-col items-start gap-1.5 p-2">
        {msg && <p role="status" className={`${pill} text-amber-700 dark:text-amber-400`} data-testid="map-msg">{msg}</p>}
        {q.trim() && (
          <div className={`${pill} space-y-1.5`}>
            <div className="flex flex-wrap items-center gap-2">
              <p className="num min-w-0 flex-1" data-testid="map-hits" role="status">{searching ? "探しています…" : `一致 ${found.data?.total ?? 0} 件${(found.data?.total ?? 0) > 100 ? "（上位 100 件を表示）" : ""}${mode === "filter" ? "・一致と近傍だけを表示" : "・一致を強調"}`}</p>
              <div role="radiogroup" aria-label="探し方" className="flex gap-1" data-testid="map-mode">
                {([["highlight", "強調"], ["filter", "絞る"]] as const).map(([id, label]) => (
                  <button key={id} type="button" role="radio" aria-checked={mode === id} data-testid={`mode-${id}`} onClick={() => setMode(id)}
                    className={`min-h-11 rounded-lg border px-3 text-xs ${mode === id ? "border-accent-600 bg-accent-600/10 font-semibold" : "border-zinc-300 dark:border-zinc-700"}`}>{label}</button>
                ))}
              </div>
            </div>
            {results.length > 0 && (
              <ul className="flex flex-wrap gap-1.5" data-testid="map-results">
                {results.map((r) => <li key={r.id}><button type="button" data-testid="map-result" onClick={() => void enterLocal(r.id, 1)} className="inline-flex min-h-11 items-center gap-1.5 rounded-lg border border-zinc-300 px-3 text-xs hover:border-accent-600 dark:border-zinc-700">{r.name}<span className="num text-zinc-500">{r.article_count}</span></button></li>)}
              </ul>
            )}
          </div>
        )}
        {view === "local" && (
          <div className={`${pill} flex flex-wrap items-center gap-3`} data-testid="map-local">
            <button type="button" data-testid="map-back" onClick={backToOverview} className={ghost}>全体へ戻る</button>
            <label className="flex items-center gap-2 text-xs">深さ <input type="range" min={1} max={5} step={1} value={depth} data-testid="map-depth" aria-label="ローカルの深さ" disabled={busy}
              onChange={(e) => { const d = Number(e.target.value); void enterLocal(localRoot.current, d); }} className="w-28" /><span className="num w-4">{depth}</span></label>
          </div>
        )}
        <p className={`num ${pill}`} data-testid="map-count" role="status">{curName && <span data-testid="map-preset-current" className="font-semibold text-zinc-500 dark:text-zinc-400">{curName} · </span>}点 {counts.n} · 線 {counts.e}{counts.hidden ? `（絞り込みで ${counts.hidden} 本を隠しています）` : ""}
          {view === "overview" && o ? ` · 関係のある物 ${o.totals.with_relations} 件のうち、主要な ${o.totals.shown_nodes} 点${o.truncated ? "（上限で切っています。まとまり・検索で中を開けます）" : ""}` : ""}</p>
      </div>

      {/* PC の広い幅だけ: 何も選んでいないときの脇の案内（すでに読んだ全体の地図から作る。問い合わせは足さない）。地図の大きさは変えず、上に載せる */}
      {o && o.nodes.length > 0 && view === "overview" && !(sheet && selected) && !panel && (
        <aside className="nh-map-side" data-testid="map-side" aria-label="地図の案内">
          <p className="lx-eyebrow">知識の地図</p>
          <p className="nh-map-side-t">物と物のつながりを、夜空として眺める。</p>
          <dl className="nh-map-side-stats num">
            <div><dt>関係のある物</dt><dd>{o.totals.with_relations.toLocaleString()}</dd></div>
            <div><dt>関係</dt><dd>{o.totals.edges.toLocaleString()}</dd></div>
            <div><dt>まとまり</dt><dd>{o.communities.length.toLocaleString()}</dd></div>
          </dl>
          {o.communities.length > 0 && <section><h2 className="lx-section-h">大きなまとまり</h2>
            <ul>{o.communities.slice(0, 7).map((c) => (
              <li key={c.id}><button type="button" data-testid="map-side-group" onClick={() => void openGroup(c.id)}><span>{c.name}</span><span className="num">{c.size}</span></button></li>
            ))}</ul></section>}
          <section><h2 className="lx-section-h">つながりの多い物</h2>
            <ul>{sideTop.map((n) => (
              <li key={n.id}><button type="button" data-testid="map-side-node" onClick={() => void enterLocal(n.id, 1)}><span>{n.name}</span><span className="num">{n.degree}</span></button></li>
            ))}</ul></section>
          <p className="nh-map-side-note">点を押すと、ここにその物の詳細が出ます。</p>
        </aside>
      )}

      {/* 選んだ物の板（携帯は下・PC は右）。地図を操作できるよう、背景で覆わない */}
      <Sheet open={sheet && !!selected} onClose={() => setSheet(false)} modal={false} testId="map-sheet" title={selected?.name ?? ""}>
        {selected && (
          <div className="space-y-3 pb-1" data-testid="map-selected">
            <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-zinc-500">
              <span className="rounded-md bg-zinc-100 px-1.5 py-0.5 text-[11px] font-medium text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">{ENTITY_TYPE_LABEL[selected.type] ?? selected.type}</span>
              <span className="num">記事 {selected.article_count} 件 · 関係 {selected.degree}</span></p>
            <div className="flex flex-wrap gap-2">
              <Link to={`/entities/${selected.id}`} data-testid="map-open-card" className={`${primary} inline-flex items-center`}>知識カードを開く</Link>
              <button type="button" data-testid="map-local-open" disabled={busy} onClick={() => { void enterLocal(selected.id, view === "local" ? depth : 1); }} className={ghost}>周りだけ見る</button>
              <button type="button" data-testid="map-expand" disabled={busy} onClick={() => void expand(selected.id)} className={ghost}>周りを広げる</button>
            </div>
          </div>
        )}
      </Sheet>
    </div>
  );
}

function Slide({ label, value, min, max, step, onChange, testid }: { label: string; value: number; min: number; max: number; step: number; onChange: (v: number) => void; testid: string }) {
  return (
    <label className="flex items-center gap-2"><span className="w-20 shrink-0">{label}</span>
      <input type="range" min={min} max={max} step={step} value={value} data-testid={testid} aria-label={label} onChange={(e) => onChange(Number(e.target.value))} className="min-w-0 flex-1" />
      <span className="num w-10 shrink-0 text-right text-[11px] text-zinc-500">{value.toFixed(step < 0.1 ? 2 : 1)}</span></label>
  );
}

function ExportPanel({ ids, hasMap }: { ids: () => number[]; hasMap: boolean }) {
  const [scope, setScope] = useState<"map" | "range">("range");
  const [kind, setKind] = useState("");
  const [days, setDays] = useState(0);
  const [minArticles, setMin] = useState(3);
  const [conf, setConf] = useState(false);
  const [notes, setNotes] = useState(true);
  const [state, setState] = useState<{ busy: boolean; text: string; err: boolean }>({ busy: false, text: "", err: false });
  const run = async () => {
    setState({ busy: true, text: "", err: false });
    try {
      const { blob, files } = await exportZip({ ids: scope === "map" ? ids() : [], types: kind ? [kind] : [], since: sinceIso(days), min_articles: scope === "map" ? 0 : minArticles, limit: 500, include_notes: notes, confidential: conf });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = "knowledge.zip";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      setState({ busy: false, text: `${files} 件の物を書き出しました（Things ごとの .md と _MOC/・README.md を zip にまとめています）。`, err: false });
    } catch {
      setState({ busy: false, text: "書き出せませんでした。", err: true });
    }
  };
  return (
    <Card id="map-export" title="Obsidian へ書き出す（脳の vault）" hint="押したときだけ、範囲の物を 1 つずつの .md（front matter・[[関係する物]]・根拠の URL つき）にして zip で受け取ります。常には書き出しません。">
      <div className="grid gap-2 sm:grid-cols-2" data-testid="export-form">
        <fieldset className="space-y-1 text-xs"><legend className="text-[11px] text-zinc-500">範囲</legend>
          <label className="flex min-h-11 items-center gap-2"><input type="radio" name="scope" checked={scope === "range"} onChange={() => setScope("range")} />条件で選ぶ</label>
          <label className="flex min-h-11 items-center gap-2"><input type="radio" name="scope" checked={scope === "map"} disabled={!hasMap} onChange={() => setScope("map")} />いま地図にある物</label>
        </fieldset>
        {scope === "range" && (
          <div className="grid gap-2">
            <select aria-label="書き出す種類" value={kind} onChange={(e) => setKind(e.target.value)} className={field}><option value="">すべての種類</option>{(Object.keys(ENTITY_TYPE_LABEL) as EntityType[]).map((t) => <option key={t} value={t}>{ENTITY_TYPE_LABEL[t]}</option>)}</select>
            <select aria-label="書き出す期間" value={days} onChange={(e) => setDays(Number(e.target.value))} className={field}>{PERIODS.map(([n, l]) => <option key={n} value={n}>{n ? `最近 ${l}に出た物` : "全期間"}</option>)}</select>
            <select aria-label="記事の数" value={minArticles} onChange={(e) => setMin(Number(e.target.value))} className={field}>{[[0, "記事の数を問わない"], [3, "記事 3 件以上"], [10, "記事 10 件以上"]].map(([n, l]) => <option key={n} value={n}>{l}</option>)}</select>
          </div>
        )}
      </div>
      <label className="flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" checked={notes} onChange={(e) => setNotes(e.target.checked)} />自分のメモも含める</label>
      <label className="flex min-h-11 items-center gap-2 text-xs"><input type="checkbox" data-testid="export-confidential" checked={conf} onChange={(e) => setConf(e.target.checked)} />機密の区分（confidential）も含める（既定は公開だけ）</label>
      <button type="button" data-testid="export-button" disabled={state.busy} onClick={() => void run()} className={primary}>{state.busy ? "書き出し中…" : "zip で書き出す"}</button>
      {state.text && <p role={state.err ? "alert" : "status"} data-testid="export-state" className="text-xs">{state.text}</p>}
    </Card>
  );
}
