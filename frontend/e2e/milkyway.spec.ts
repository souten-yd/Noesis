/** 知識の地図の見え方「天の川」（docs/UI-REDESIGN.md 8 章）: 銀河の座標を、斜めに伸びた細長い帯へ画面で写す配置（features/knowledge/mapLayout.layoutMilkyway）。
 *  目的: ①配置の関数の単体（点 5,000: 円形にならない＝横の広がり／縦の広がり ≥ 2・丸が重ならない・同じ入力は同じ結果・重要な点ほど中心線に近い・時間が画面で毎回計算できる軽さ）
 *  ②点が多い地図で天の川を選ぶと、点の数は変わらず・重なりが 1% 未満・はみ出さない（320・390・1280px × ライト・ダーク）。撮影は NOESIS_SHOTS_DIR（あれば）へ。
 *  根拠: 利用者の依頼 2026-12-01「もっと広く散らばる感じ。円じゃなくて天の川みたいな」。計算を画面に置く条件＝点 5,000 で 50ms 級（夜の仕事を増やさない）。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, shot } from "./helpers";
import { countOverlaps, layoutMilkyway, radiusOf, sizeCap } from "../src/features/knowledge/mapLayout";

/** 決まった乱数で、銀河の座標の見本を作る（円形に散らばる 14 のまとまり・重要度は少数が大きい）。 */
function galaxySample(n: number) {
  let s = 12345;
  const rnd = () => (s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 4294967296;
  const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-12)) * Math.cos(2 * Math.PI * rnd());
  const K = 14, cen = Array.from({ length: K }, (_, k) => [(60 + 330 * Math.sqrt(k / K)) * Math.cos(k * 2.4), (60 + 330 * Math.sqrt(k / K)) * Math.sin(k * 2.4)]);
  const raw = Array.from({ length: n }, (_, i) => { const k = Math.floor(rnd() ** 1.6 * K); return { id: i + 1, x: cen[k][0] + gauss() * 55, y: cen[k][1] + gauss() * 55, importance: Math.min(1, rnd() ** 3.2) }; });
  const cap = sizeCap(raw.map((r) => r.importance));
  return raw.map((r) => ({ ...r, r: radiusOf(r.importance, cap) }));
}
const spread = (ps: { x: number; y: number }[]) => {      // 主軸の広がり／副軸の広がり（共分散の固有値の平方根の比）
  const n = ps.length, mx = ps.reduce((a, p) => a + p.x, 0) / n, my = ps.reduce((a, p) => a + p.y, 0) / n;
  let sxx = 0, syy = 0, sxy = 0;
  for (const p of ps) { sxx += (p.x - mx) ** 2; syy += (p.y - my) ** 2; sxy += (p.x - mx) * (p.y - my); }
  sxx /= n; syy /= n; sxy /= n;
  const tr = sxx + syy, det = sxx * syy - sxy * sxy, l1 = tr / 2 + Math.sqrt(tr * tr / 4 - det), l2 = tr / 2 - Math.sqrt(tr * tr / 4 - det);
  return { axis: Math.sqrt(l1 / l2), xy: Math.sqrt(sxx / syy) };
};

test.describe("天の川の配置の関数（単体）", () => {
  test("点 5,000: 帯になる（円形でない）・重ならない・50ms 級・同じ入力は同じ結果", () => {
    const ns = galaxySample(5000);
    layoutMilkyway(ns);      // 暖機（JIT）
    const t0 = performance.now();
    const { pos, core } = layoutMilkyway(ns);
    const ms = performance.now() - t0;
    console.log(`PERF 天の川 5,000 点: ${ms.toFixed(0)}ms`);
    expect(pos.size).toBe(5000);
    expect(core.size).toBe(5000);
    const ps = ns.map((n) => pos.get(n.id)!);
    const sp = spread(ps);
    expect(sp.xy, `横／縦の広がり ${sp.xy}`).toBeGreaterThanOrEqual(2);
    expect(sp.axis, `主軸／副軸 ${sp.axis}`).toBeGreaterThanOrEqual(2);
    const overlaps = countOverlaps(ns.map((n, i) => ({ ...ps[i], r: n.r })), 0);
    expect(overlaps / 5000, `重なる組の割合 ${overlaps}`).toBeLessThan(0.001);
    expect(ms, `${ms}ms`).toBeLessThan(150);      // 目標は 50ms 級（実測は数十 ms）。機械の負荷でぶれるので試験の上限は緩く見る
    const again = layoutMilkyway(ns).pos;
    expect(ns.every((n) => again.get(n.id)!.x === pos.get(n.id)!.x && again.get(n.id)!.y === pos.get(n.id)!.y)).toBe(true);
  });

  test("重要な点ほど中心線に近い（core が大きい）・少ない点・空でも落ちない", () => {
    const ns = galaxySample(3000), { core } = layoutMilkyway(ns, { separate: false });
    const top = ns.filter((n) => n.importance > 0.6).map((n) => core.get(n.id)!), rest = ns.filter((n) => n.importance < 0.05).map((n) => core.get(n.id)!);
    const avg = (a: number[]) => a.reduce((x, y) => x + y, 0) / a.length;
    expect(top.length).toBeGreaterThan(20);
    expect(avg(top)).toBeGreaterThan(avg(rest) + 0.05);
    expect(layoutMilkyway([]).pos.size).toBe(0);
    const few = layoutMilkyway(galaxySample(3)).pos;
    expect([...few.values()].every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true);
  });
});

const N = 3000;
for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`天の川の地図 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test(`点 ${N}: 4 つのカード・天の川を選ぶと帯で出て、札の名前が変わり、はみ出さず重ならない`, async ({ page }: { page: Page }) => {
        await mockApi(page, newState({ bigMap: N }));
        await page.goto("/map");
        const cv = page.getByTestId("map-canvas");
        await expect(cv).toHaveAttribute("data-nodes", String(N), { timeout: 15_000 });
        await page.getByTestId("map-settings-toggle").click();
        const radios = page.getByTestId("map-preset").getByRole("radio");
        await expect(radios).toHaveCount(4);
        await expect(radios.nth(3)).toContainText("天の川");
        await expect(page.getByTestId("map-preset-note").nth(3)).toContainText("帯のように広く散らばる");
        await radios.nth(3).click();
        await expect(page.getByTestId("map-count")).toContainText("天の川 · 点");
        await expect(cv).toHaveAttribute("data-nodes", String(N));
        await expectNoHorizontalOverflow(page);
        await shot(page, `milkyway-panel-${vp.name}-${scheme}`);
        await page.getByTestId("map-settings-toggle").click();
        await expect(page.getByTestId("map-settings")).toHaveCount(0);
        await page.waitForTimeout(600);
        await expectNoHorizontalOverflow(page);
        const st = await page.evaluate(() => (document.querySelector("[data-testid=map-canvas]") as unknown as { __stat(): Record<string, number> }).__stat());
        expect(st.overlap, `重なり ${st.overlap}`).toBeLessThan(0.01);
        await shot(page, `milkyway-map-${vp.name}-${scheme}`);
      });
    });
  }
}
