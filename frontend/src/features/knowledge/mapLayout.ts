/** 全体の地図の配置（サーバーが決めた「まとまり」ごとに塊を作る。Cytoscape の cose を 1,500 点に流さない＝開いて 1 秒以内に絵が出るように）。
 *  - まとまり（community）を大きい順に、らせん（黄金角）の上へ、重ならない位置に置く。まとまり 0（どれにも入らない）は最後。
 *  - 塊の中は次数の多い順にひまわりの種の並び（中心ほど次数が大きい）。
 *  - あとから増えた点（検索・まとまりを開く）は、つながる点の近く（無ければ塊の外側）へ置く。
 *  純粋な関数（ブラウザに依存しない）。同じ入力は同じ結果。 */
export interface LayoutNode { id: number; community: number; degree: number }
export interface Pos { x: number; y: number }
const GOLDEN = 2.399963229728653;
const SPACING = 24;

export const groupRadius = (n: number) => SPACING * Math.sqrt(Math.max(1, n)) + 24;

export function layoutOverview(nodes: LayoutNode[]): { pos: Map<number, Pos>; centers: Map<number, Pos & { r: number }> } {
  const groups = new Map<number, LayoutNode[]>();
  for (const n of nodes) {
    const key = n.community || 0;
    (groups.get(key) ?? groups.set(key, []).get(key)!).push(n);
  }
  const order = [...groups.keys()].sort((a, b) => (a === 0 ? 1 : b === 0 ? -1 : groups.get(b)!.length - groups.get(a)!.length || a - b));
  const centers = new Map<number, Pos & { r: number }>();
  const placed: (Pos & { r: number })[] = [];
  for (const key of order) {
    const r = groupRadius(groups.get(key)!.length);
    let c: Pos = { x: 0, y: 0 };
    if (placed.length) {
      for (let t = 1; t < 4000; t += 1) {
        const rad = 12 * Math.sqrt(t) * 3, ang = t * GOLDEN;
        c = { x: rad * Math.cos(ang), y: rad * Math.sin(ang) };
        if (placed.every((p) => Math.hypot(p.x - c.x, p.y - c.y) >= p.r + r + 30)) break;
      }
    }
    const entry = { ...c, r };
    centers.set(key, entry);
    placed.push(entry);
  }
  const pos = new Map<number, Pos>();
  for (const [key, members] of groups) {
    const c = centers.get(key)!;
    members.sort((a, b) => b.degree - a.degree || a.id - b.id).forEach((n, i) => {
      const rad = SPACING * Math.sqrt(i + 0.5), ang = i * GOLDEN;
      pos.set(n.id, { x: c.x + rad * Math.cos(ang), y: c.y + rad * Math.sin(ang) });
    });
  }
  return { pos, centers };
}

/** あとから増えた点の置き場所: つながる点（pos にある）の重心の近く。無ければ塊の中心の外側、それも無ければ原点の周り。 */
export function placeNear(id: number, neighbors: number[], pos: Map<number, Pos>, fallback?: Pos): Pos {
  const near = neighbors.map((n) => pos.get(n)).filter((p): p is Pos => !!p);
  const base = near.length ? { x: near.reduce((s, p) => s + p.x, 0) / near.length, y: near.reduce((s, p) => s + p.y, 0) / near.length } : fallback ?? { x: 0, y: 0 };
  const ang = ((id * 2654435761) % 360) * (Math.PI / 180), rad = 30 + (id % 7) * 6;
  return { x: base.x + rad * Math.cos(ang), y: base.y + rad * Math.sin(ang) };
}

/** 孤立した点（表示を選んだときだけ出る）は、全体の外側へ散らす（円には並べない。Obsidian の孤立ノードのように、周りにばらまく）。決まった式（同じ入力は同じ位置）。 */
export function scatterOutside(ids: number[], reach: number): Map<number, Pos> {
  const out = new Map<number, Pos>();
  ids.forEach((id) => {
    const h = Math.imul(id, 2654435761) >>> 0;
    const ang = ((h % 3600) / 3600) * Math.PI * 2;
    const u = ((Math.imul(id, 40503) >>> 0) % 1000) / 1000;
    const r = reach * (1.08 + 0.45 * u * u);
    out.set(id, { x: r * Math.cos(ang), y: r * Math.sin(ang) });
  });
  return out;
}

/** 点の半径（世界の単位。夜の配置の座標と同じ単位）。幅は 2〜9（最大は最小の約 4.5 倍）。重要度を cap（上位 5% の値）で割って平方根で縮め、cap 以上は頭打ち。
 *  backend/noesis/mapgrav.py の radius と同じ式（式を変えたら両方を直す。試験が文字列で確かめる）。 */
export const RADIUS_MIN = 2;
export const RADIUS_MAX = 9;
export const radiusOf = (importance: number, cap = 1) => RADIUS_MIN + (RADIUS_MAX - RADIUS_MIN) * Math.min(1, cap > 0 ? Math.sqrt(Math.max(0, importance) / cap) : 0);

/** 重要度の上位 5% の値（頭打ちの基準）。 */
export const sizeCap = (imps: number[]) => {
  const v = imps.filter((x) => x > 0).sort((a, b) => a - b);
  return v.length ? v[Math.min(v.length - 1, Math.floor(v.length * 0.95))] : 1;
};

/** 関係の数（degree）の段。上位 TOP_N 位（点が少ないときは 5%）は「主役」（半径を約 TOP_SCALE 倍・強い光・名前は常に出す）。残りは degree の分位で TIERS 段（同じ数は同じ段・段は 0〜TIERS-1）。
 *  段ごとに半径（TIER_R_MIN→TIER_R_MAX）と明るさ（TIER_DIM_MIN→1）が段階的に変わる。式と境目はここ 1 か所（News の地図の写しも同じ値）。
 *  degree が 0 の点（孤立）は主役にも段にも数えず、段 0。 */
export const TOP_N = 20, TOP_FRAC = 0.05, TOP_SCALE = 3, TIERS = 20;      // 主役の数は min(TOP_N, 点の 5%)＝点が少ない地図で全部が主役にならない
export const TIER_R_MIN = 1.6, TIER_R_MAX = 7, TIER_DIM_MIN = 0.45;
export const TOP_GLOW = { radius: 6.5, alpha: 0.55, alphaLight: 0.4 };      // 主役の光: 半径は丸の半径の倍率（ふつうは 3.2）・中心の濃さ
export interface DegreeTiers { tier: Int8Array; top: Int16Array }      // top[i]: 主役の順位 0〜TOP_N-1・主役でなければ -1
/** 見える範囲 bb（世界の座標）を幅 w・高さ h の画面に出したとき、世界の 1 単位が画面の何 px になるか（拡大しない＝ratio 1）。
 *  sigma 3.0.2 の座標の変換（normalization の createNormalizationFunction・getCorrectionRatio・matrixFromCamera）と同じ式。グラフを sigma につなぐ前に丸の倍率を決めるのに使う
 *  （つないでから測ると、全部の点・線をもう 1 回計算し直すことになる）。sigma の版を上げたら、e2e/map-first.spec.ts の「測り直した値と同じ」が食い違いを見つける。 */
export function frameScale(bb: { x: [number, number]; y: [number, number] }, w: number, h: number, pad: number): number {
  const bw = bb.x[1] - bb.x[0] || 1, bh = bb.y[1] - bb.y[0] || 1, vr = h / w, gr = bh / bw;
  const corr = (vr < 1 && gr > 1) || (vr > 1 && gr < 1) ? 1 : Math.min(Math.max(gr, 1 / gr), Math.max(1 / vr, vr));
  return ((Math.min(w, h) - 2 * pad) * corr) / Math.max(bw, bh);
}
/** all: 地図の全体の degree（渡した点がその上位の一部のとき。最初の 1 枚）。段の境目と主役の数を全体で決めるので、あとから全体が届いても丸の大きさが変わらない。 */
export function degreeTiers(degrees: ArrayLike<number>, ids: ArrayLike<number>, all?: ArrayLike<number>): DegreeTiers {
  const n = degrees.length, tier = new Int8Array(n), top = new Int16Array(n).fill(-1);
  const order = Array.from({ length: n }, (_, i) => i).filter((i) => degrees[i] > 0).sort((a, b) => degrees[b] - degrees[a] || ids[a] - ids[b]);
  const whole = all ? Array.from(all).filter((d) => d > 0).sort((a, b) => a - b) : null;      // 小さい順
  const nt = Math.min(TOP_N, Math.max(1, Math.ceil((whole ? whole.length : order.length) * TOP_FRAC)));
  order.slice(0, nt).forEach((i, k) => { top[i] = k; tier[i] = TIERS - 1; });
  const rest = whole ? whole.slice(0, Math.max(0, whole.length - nt)) : order.slice(nt).map((i) => degrees[i]).reverse();      // 小さい順
  const first = new Map<number, number>();      // degree → それより小さい点の数（同じ数は同じ段）
  rest.forEach((d, k) => { if (!first.has(d)) first.set(d, k); });
  for (const i of order.slice(nt)) tier[i] = rest.length ? Math.min(TIERS - 1, Math.floor((TIERS * (first.get(degrees[i]) ?? rest.length)) / rest.length)) : 0;
  return { tier, top };
}
/** 拡大・縮小と丸・線の画面上の大きさ（sigma の zoomToSizeRatioFunction。画面の大きさ＝大きさ ÷ この値。ratio は 1 より大きいと縮小・小さいと拡大）。
 *  縮小（ratio > 1）: 縮小の倍率どおりに小さくする（間隔と同じ率。利用者 2026-12-04「縮小したときに、丸のサイズがそれに応じて縮小してほしい」。以前は √ で、1.5 倍引いても丸は 1.22 分の 1 にしかならなかった）。
 *  拡大（ratio < 1）: √ のまま（ゆっくり大きくなる。間隔の方が速く広がるので、拡大しても丸が画面を埋めない）。ratio 1 でつながる。線の太さも同じ率。 */
export const zoomSize = (ratio: number) => (ratio > 1 ? ratio : Math.sqrt(ratio));
/** 段の半径（世界の単位）。主役は RADIUS_MAX の TOP_SCALE 倍から順位で 2 割まで細る（21.6〜27。利用者 2026-12-04「5 倍は大きすぎる。3 倍くらいでよかった」で 5 → 3）。 */
export const tierRadius = (tier: number, top: number) => (top >= 0 ? RADIUS_MAX * TOP_SCALE * (1 - (0.2 * top) / (TOP_N - 1)) : TIER_R_MIN + ((TIER_R_MAX - TIER_R_MIN) * tier) / (TIERS - 1));
/** 段の明るさ（背景との混ぜ率 0〜1。主役は 1）。 */
export const tierDim = (tier: number, top: number) => (top >= 0 ? 1 : TIER_DIM_MIN + ((1 - TIER_DIM_MIN) * tier) / (TIERS - 1));

/** 格子のマスの鍵（数。文字列の鍵「x,y」は 1 万点 × 40 回の作り直しで遅い）。マスの番号が ±2^20 の範囲なら 1 対 1。 */
const cellKey = (gx: number, gy: number) => gx * 2097152 + gy;

/** 空いた場所へ置く（夜の座標が無い点用）。置きたい位置から黄金角のらせんで外へ探し、すでにある丸（固定の丸・先に置いた点）と縁の間が gap 以上になる最初の場所に置く。
 *  同じ出発点から来た点は、前の点のつづきから探す（原点に何千点も積んでも 1 点あたり数回の比較）。格子は 1 マス＝最大の丸の直径＋gap。同じ入力は同じ結果。 */
export function makeFreeSpace(fixed: Disc[], gap = OVERLAP_GAP, maxR = RADIUS_MAX) {
  const cell = 2 * maxR + gap, grid = new Map<number, Disc[]>(), next = new Map<string, number>();
  const put = (d: Disc) => { const k = cellKey(Math.floor(d.x / cell), Math.floor(d.y / cell)); const c = grid.get(k); if (c) c.push(d); else grid.set(k, [d]); };
  for (const d of fixed) put(d);
  const free = (x: number, y: number, r: number) => {
    const cx = Math.floor(x / cell), cy = Math.floor(y / cell);
    for (let gx = cx - 1; gx <= cx + 1; gx += 1) for (let gy = cy - 1; gy <= cy + 1; gy += 1) {
      const c = grid.get(cellKey(gx, gy));
      if (c) for (const d of c) { const dx = d.x - x, dy = d.y - y, need = d.r + r + gap; if (dx * dx + dy * dy < need * need) return false; }
    }
    return true;
  };
  return (p: Pos, r: number): Pos => {
    const key = `${Math.round(p.x / 40)},${Math.round(p.y / 40)}`;
    let t = next.get(key) ?? 0, q = p;
    for (; t < 100000; t += 1) {
      q = t === 0 ? p : { x: p.x + 5 * Math.sqrt(t) * Math.cos(t * GOLDEN), y: p.y + 5 * Math.sqrt(t) * Math.sin(t * GOLDEN) };
      if (free(q.x, q.y, r)) break;
    }
    next.set(key, t + 1);
    put({ x: q.x, y: q.y, r });
    return q;
  };
}

/** 重要度が保存されていない点（夜の計算の前・あとから足した点）の代わり: 関係の数を log で縮めた 0〜0.6。 */
export const fallbackImportance = (degree: number, maxDegree: number) => (maxDegree > 0 ? (0.6 * Math.log1p(Math.max(0, degree))) / Math.log1p(maxDegree) : 0);

/** 色の分け方（まとまり／種類）。まとまりの色は、大きいまとまりから順にパレットを割り当てる。Advanced Graph View の Nebula のような青・紫・桃・金・水色。 */
export const CLUSTER_DARK = ["#6ea8ff", "#a78bfa", "#f472b6", "#fbbf24", "#22d3ee", "#fb7185", "#34d399", "#c4b5fd"];
export const CLUSTER_LIGHT = ["#2563eb", "#7c3aed", "#db2777", "#d97706", "#0891b2", "#e11d48", "#059669", "#6d28d9"];
export const NO_CLUSTER = { dark: "#8a8fb0", light: "#7c819b" };

/** 丸の縁の最小の間隔（世界の単位）。backend/noesis/mapgrav.py の OVERLAP_GAP と同じ値（試験が文字列で確かめる）。 */
export const OVERLAP_GAP = 3;
export interface Disc { x: number; y: number; r: number }

/** 近すぎる丸の組の数（縁の間が gap 未満）。格子（1 マス＝最大の丸の直径＋gap）で近い組だけ見る。 */
export function countOverlaps(discs: Disc[], gap = 0): number {
  if (discs.length < 2) return 0;
  const cell = 2 * discs.reduce((m, d) => (d.r > m ? d.r : m), 0) + gap + 1e-6, grid = new Map<number, number[]>();
  discs.forEach((d, i) => { const k = cellKey(Math.floor(d.x / cell), Math.floor(d.y / cell)); const c = grid.get(k); if (c) c.push(i); else grid.set(k, [i]); });
  let n = 0;
  discs.forEach((d, i) => {
    const cx = Math.floor(d.x / cell), cy = Math.floor(d.y / cell);
    for (let gx = cx - 1; gx <= cx + 1; gx += 1) for (let gy = cy - 1; gy <= cy + 1; gy += 1) {
      const c = grid.get(cellKey(gx, gy));
      if (c) for (const j of c) if (j > i && Math.hypot(d.x - discs[j].x, d.y - discs[j].y) < d.r + discs[j].r + gap) n += 1;
    }
  });
  return n;
}

/** 丸が重ならないことの保証（backend の mapgrav.separate と同じ考え）。近すぎる組を離し（大きい丸ほど動かさない・40 回）、重なりが残れば全体を重心から 8% 広げてまた離す（最大 40 回）。
 *  画面で点を足した・再配置した・ローカルの絵を作ったあとに通す。discs の x・y を書き換える。返すのは広げた回数。 */
export function separateCircles(discs: Disc[], gap = OVERLAP_GAP, passes = 40, rounds = 40): number {
  const n = discs.length;
  if (n < 2) return 0;
  const cell = 2 * discs.reduce((m, d) => (d.r > m ? d.r : m), 0) + gap + 1e-6;
  // 動いた丸の周りだけを見直す: 前の回から両方とも動いていない組は、前の回に「足りている」と確かめたままなので飛ばす（結果は全部の組を毎回見るのと同じ。
  // 1 万点で重なりが数組のとき、40 回 × 全部の組を見ていたのが、最初の 1 回と動いた所だけになる）。
  let prev = new Uint8Array(n).fill(1), cur = new Uint8Array(n);      // prev: 前の回に動いた（最初は全部）・cur: この回に動いた
  const relax = (pn: number) => {
    prev.fill(1);      // 広げたあと（全部が動いた）・最初は、全部の組を見る
    for (let pass = 0; pass < pn; pass += 1) {
      const grid = new Map<number, number[]>(), hot = new Set<number>(), keys = new Float64Array(n);      // hot: 動いた丸のいるマス
      for (let i = 0; i < n; i += 1) {
        const d = discs[i], k = cellKey(Math.floor(d.x / cell), Math.floor(d.y / cell));
        keys[i] = k;
        const c = grid.get(k); if (c) c.push(i); else grid.set(k, [i]);
        if (prev[i]) hot.add(k);
      }
      cur.fill(0);
      let moved = 0;
      for (let i = 0; i < n; i += 1) {
        const a = discs[i], cx = Math.floor(a.x / cell), cy = Math.floor(a.y / cell);
        for (let gx = cx - 1; gx <= cx + 1; gx += 1) for (let gy = cy - 1; gy <= cy + 1; gy += 1) {
          const ck = cellKey(gx, gy);
          if (!(prev[i] || cur[i]) && !hot.has(ck)) continue;      // 自分も、このマスの丸も動いていない
          const c = grid.get(ck);
          if (!c) continue;
          for (const j of c) {
            if (j <= i || !(prev[i] || cur[i] || prev[j] || cur[j])) continue;
            const b = discs[j];
            let dx = a.x - b.x, dy = a.y - b.y, d = Math.hypot(dx, dy);
            const need = a.r + b.r + gap;
            if (d >= need) continue;
            if (d < 1e-6) { const ang = ((i * 2654435761 + j) % 3600) / 3600 * 2 * Math.PI; dx = Math.cos(ang); dy = Math.sin(ang); d = 1; }
            const wa = b.r * b.r, wb = a.r * a.r, mv = ((need - d) * 1.02) / (wa + wb);
            a.x += (dx / d) * mv * wa; a.y += (dy / d) * mv * wa;
            b.x -= (dx / d) * mv * wb; b.y -= (dy / d) * mv * wb;
            if (!cur[i]) { cur[i] = 1; hot.add(keys[i]); }
            if (!cur[j]) { cur[j] = 1; hot.add(keys[j]); }
            moved += 1;
          }
        }
      }
      if (!moved) break;
      const t = prev; prev = cur; cur = t;
    }
  };
  let grown = 0;
  for (let r = 0; r <= rounds; r += 1) {
    relax(r === 0 ? passes : 20);
    if (countOverlaps(discs, gap * 0.5) === 0) return grown;
    const mx = discs.reduce((s, d) => s + d.x, 0) / n, my = discs.reduce((s, d) => s + d.y, 0) / n;
    for (const d of discs) { d.x = mx + (d.x - mx) * 1.08; d.y = my + (d.y - my) * 1.08; }
    grown += 1;
  }
  return grown;
}

/** 天の川（2026-12-01 改・霧のように溶ける帯）: 銀河の座標（夜に計算して保存した配置）を、斜めに伸びた細長い帯へ写す。画面で毎回計算する（夜の仕事は増やさない）。
 *  ① 帯の形: 中央が膨らみ（バルジ）両端が細い。長さ方向にゆるいうねり（2 つの波）と少しの傾き。
 *  ② 厚みの方向の密度はガウス型: 帯の中心線の近くは濃く、縁ほどまばらに溶ける。さらに中心線の脇に暗い筋（点の少ない帯）が 2 本（片方はちぎれる）。密度の式は p(z|u) = N(z) × (1 − d1(u)·g(z−z1) − d2(u)·g(z−z2))。z は厚み方向の位置（σ 単位）・u は長さ方向（−0.5〜0.5）。
 *  ③ 席の格子は作らない。長さ方向は「銀河の x の順位」で細い列に分け（近い点は同じ列・隣の列＝まとまりが帯に沿って並ぶ）、列の中は「銀河の y の順位」を保ったまま、上の密度の逆累積で厚み方向へ置く（層化＝重なりにくい）。位置には点ごとの小さなゆらぎ（id から決まる。同じ入力は同じ結果）。
 *  ④ 帯の厚みの大きさ S は、中心の点の詰まり（面積の充填率）が一定になるように式で決める（点が多いほど太る）。残った重なりだけ separateCircles で離す。点 5,000 で数十 ms（試験が測る）。
 *  ⑤ 返す core（0〜1）は中心線への近さ・z は厚み方向の位置（σ 単位）・scale は S（画面が「近い点どうしの線だけ出す」長さの基準に使う）。 */
export const MW_TILT = -0.26;        // 傾き（rad。右上がり）
export const MW_LANES = [{ z: -0.75, w: 0.26 }, { z: 1.15, w: 0.2 }] as const;      // 暗い筋の位置（σ 単位）と幅
const MW_K = 24;                     // 帯の長さ / 厚みの単位 S
const MW_FILL = 0.32;                // 中心の充填率（丸の面積の合計 / 面積）
const MW_ZMAX = 3;
const MW_SIGMA = (u: number) => 0.45 + 0.95 * Math.exp(-((u / 0.2) ** 2));      // 帯の厚み（σ の倍率）。中央が膨らむ
const MW_DENS = (u: number) => 0.55 + 0.45 * Math.exp(-((u / 0.22) ** 2));      // 面積の濃さ（バルジは濃い）
const mwDepth1 = (u: number) => 0.97 * Math.min(1, Math.max(0, 1.5 * (0.5 + 0.5 * Math.sin(u * 2 * Math.PI * 2.3 + 0.8)) - 0.15));      // 1 本目はちぎれる
const mwDepth2 = (u: number) => 0.55 + 0.25 * Math.sin(u * 2 * Math.PI * 1.7 + 2.1);
const mwWave = (u: number) => 0.9 * Math.sin(u * 2 * Math.PI * 1.25 + 0.6) + 0.35 * Math.sin(u * 2 * Math.PI * 3.1 + 1.9);      // 中心線のうねり（S 単位）
export interface MilkyNode { id: number; x: number; y: number; r: number; importance?: number }
export function layoutMilkyway(nodes: MilkyNode[], opts: { gap?: number; separate?: boolean } = {}): { pos: Map<number, Pos>; core: Map<number, number>; z: Map<number, number>; scale: number } {
  const out = new Map<number, Pos>(), core = new Map<number, number>(), zmap = new Map<number, number>();
  const n = nodes.length;
  if (n === 0) return { pos: out, core, z: zmap, scale: 1 };
  const gap = opts.gap ?? OVERLAP_GAP;
  const nc = Math.min(200, Math.max(1, Math.round(n / 14)));
  const us = Array.from({ length: nc }, (_, i) => (i + 0.5) / nc - 0.5);
  const lam = us.map((u) => MW_SIGMA(u) * MW_DENS(u)), Lam = lam.reduce((a, b) => a + b, 0) / nc;      // Λ = ∫λ du
  // 厚みの単位 S: 中心（z≈0・バルジ）の丸の面積の合計が面積の MW_FILL になるように
  const rs = nodes.map((d) => d.r).sort((a, b) => a - b), rr = rs[Math.min(n - 1, Math.floor(n * 0.9))] + gap / 2;
  const A = Math.PI * rr * rr * 0.8;
  const S = Math.sqrt((n * A) / (MW_FILL * Lam * MW_K * Math.sqrt(2 * Math.PI)));
  const W = MW_K * S;
  const NB = 96, zs = Array.from({ length: NB + 1 }, (_, k) => -MW_ZMAX + (2 * MW_ZMAX * k) / NB);
  const cdfOf = (u: number) => {      // 列ごとの厚み方向の累積分布（表）
    const d1 = mwDepth1(u), d2 = mwDepth2(u), cum = new Float64Array(NB + 1);
    for (let k = 0; k < NB; k += 1) {
      const z = (zs[k] + zs[k + 1]) / 2;
      const p = Math.exp(-0.5 * z * z) * (1 - d1 * Math.exp(-(((z - MW_LANES[0].z) / MW_LANES[0].w) ** 2)) - d2 * Math.exp(-(((z - MW_LANES[1].z) / MW_LANES[1].w) ** 2)));
      cum[k + 1] = cum[k] + Math.max(0.002, p);
    }
    for (let k = 1; k <= NB; k += 1) cum[k] /= cum[NB];
    return cum;
  };
  const invCdf = (cum: Float64Array, q: number) => {
    let lo = 0, hi = NB;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (cum[mid] <= q) lo = mid; else hi = mid; }
    const f = (q - cum[lo]) / Math.max(1e-12, cum[hi] - cum[lo]);
    return zs[lo] + f * (zs[hi] - zs[lo]);
  };
  const rankOf = (key: (d: MilkyNode) => number) => {
    const idx = nodes.map((_, i) => i).sort((a, b) => key(nodes[a]) - key(nodes[b]) || nodes[a].id - nodes[b].id);
    const rk = new Float64Array(n);
    idx.forEach((i, k) => { rk[i] = (k + 0.5) / n; });
    return { idx, rk };
  };
  const { idx: byX } = rankOf((d) => d.x), { rk: ry } = rankOf((d) => d.y);
  const key = nodes.map((d, i) => ry[i] + (d.id % 997) * 1e-9);
  const cs = Math.cos(MW_TILT), sn = Math.sin(MW_TILT);
  let from = 0, acc = 0;
  for (let i = 0; i < nc; i += 1) {
    acc += (lam[i] * n) / (Lam * nc);
    const to = i === nc - 1 ? n : Math.min(n, Math.round(acc)), chunk = byX.slice(from, to).sort((a, b) => key[a] - key[b] || nodes[a].id - nodes[b].id);
    from = to;
    const u = us[i], c = chunk.length, cum = cdfOf(u), sg = S * MW_SIGMA(u), wave = S * mwWave(u);
    chunk.forEach((ni, j) => {
      const d = nodes[ni], h = Math.imul(d.id, 2654435761) >>> 0, h2 = Math.imul(d.id ^ 0x9e3779b9, 2246822519) >>> 0;
      const imp = Math.min(1, Math.max(0, d.importance ?? 0));
      let z = invCdf(cum, (j + 0.5 + (((h2 >>> 8) % 1000) / 1000 - 0.5) * 0.95) / c);      // 層の中でも位置をゆらす（縁の点が線状に並ばない）
      z *= 1 - 0.35 * Math.sqrt(imp);      // 重要な点ほど中心線へ寄る
      const px = (u + (((h % 1000) / 1000 - 0.5) / nc)) * W, py = z * sg + wave;
      out.set(d.id, { x: px * cs - py * sn, y: px * sn + py * cs });
      core.set(d.id, Math.max(0, 1 - Math.abs(z) / 2.6));      // 1＝帯の中心線・0＝縁
      zmap.set(d.id, z);
    });
  }
  if (opts.separate === false) return { pos: out, core, z: zmap, scale: S };
  const discs = nodes.map((d) => ({ ...out.get(d.id)!, r: d.r }));
  if (countOverlaps(discs, 0) > 0) separateCircles(discs, gap, 5, 2);      // 残りの重なりだけ離す（全体の再配置はしない）
  nodes.forEach((d, i) => out.set(d.id, { x: discs[i].x, y: discs[i].y }));
  return { pos: out, core, z: zmap, scale: S };
}
