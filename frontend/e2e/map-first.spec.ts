/** 知識の地図の初期表示（docs/design-map-performance.md）。
 *  目的: (1) 点が多いとき、最初は上位の点だけ（最初の 1 枚）を描き、描けてから全体を取りに行って入れ替える。入れ替えても、前からある点は画面の同じ場所・同じ大きさのまま
 *            （見える範囲と丸の大きさの段を全体で決めているので、絵が動かない）。見ていた倍率・場所も変わらない。
 *        (2) 点を選んでいる間は入れ替えない（選択が消えない）。選択を外すと入れ替わる。
 *        (3) first を知らない古いサーバー・点が少ない地図は、今までどおり 1 回で全体を描く（取りに行くのも 1 回）。
 *        (4) 描くのは 1 回（グラフを組み立ててから sigma につなぐ）: 丸の倍率 m が、描いたあとに測り直した値と同じ。
 *  根拠: 利用者 2026-12-04「知識の地図も、抜本的に初期表示を軽量化できないか」。1 万点・3 万本を一度に描くと、携帯（CPU 1/4 の模擬）で 3.1 秒かかった。API は模擬。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { shot } from "./helpers";

interface Probe {
  __sigma: { getCamera(): { getState(): { x: number; y: number; ratio: number }; setState(s: object): void }; getGraph(): { getNodeAttributes(k: string): { x: number; y: number; size: number }; order: number; hasNode(k: string): boolean };
    graphToViewport(p: { x: number; y: number }): { x: number; y: number }; scaleSize(n: number): number };
  __stat(): Record<string, number>;
}
/** 点の画面上の位置と丸の半径（px）。 */
const where = (page: Page, ids: number[]) => page.evaluate((keys) => {
  const sg = (document.querySelector("[data-testid=map-canvas]") as unknown as Probe).__sigma, g = sg.getGraph();
  return keys.map((k) => { const a = g.getNodeAttributes(String(k)), p = sg.graphToViewport({ x: a.x, y: a.y }); return { x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10, r: Math.round(sg.scaleSize(a.size) * 100) / 100 }; });
}, ids);
const IDS = [1000, 1001, 1010, 1100, 1700, 2400];      // 見本の点（上位 1,500 に入る id 1000〜2499）

/** 全体（2 回目）の応答を、合図があるまで止める。 */
async function holdFull(page: Page) {
  let release: () => void = () => {};
  const gate = new Promise<void>((r) => { release = r; });
  let fullCalls = 0;
  await page.route("**/api/v1/things/map/overview", async (route) => { fullCalls += 1; await gate; await route.fallback(); });      // first の付かない方だけ（? の付く道には当たらない）
  return { release, calls: () => fullCalls };
}

for (const vp of [{ name: "390", width: 390, height: 844 }, { name: "1280", width: 1280, height: 800 }] as const) {
  test.describe(`地図の初期表示 ${vp.name}px`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: "dark", hasTouch: vp.width < 768 });

    test("最初の 1 枚 → 全体。前からある点は動かない・大きさも同じ・倍率と場所もそのまま", async ({ page }) => {
      const state = newState({ bigMap: 5000 });
      await mockApi(page, state);
      const full = await holdFull(page);
      await page.goto("/map");
      const cv = page.getByTestId("map-canvas");
      await expect(cv).toHaveAttribute("data-drawn", /\d+/);
      await expect(cv).toHaveAttribute("data-nodes", "1500");      // 最初の 1 枚
      await expect(cv).not.toHaveAttribute("data-full", /\d+/);
      await expect.poll(full.calls).toBe(1);      // 描けてから、全体を取りに行っている
      const st = await page.evaluate(() => (document.querySelector("[data-testid=map-canvas]") as unknown as Probe).__stat());
      expect(st.topCount).toBe(20);      // 主役の数は全体（5,000 点）で決める（1,500 点の 5% ＝ 75 ではなく上限の 20）
      await shot(page, `map-first-${vp.name}-1-first`);
      // 少し寄って、場所もずらしてから全体を入れる
      await page.evaluate(() => (document.querySelector("[data-testid=map-canvas]") as unknown as Probe).__sigma.getCamera().setState({ x: 0.46, y: 0.53, ratio: 0.6 }));
      await page.waitForTimeout(500);
      const before = await where(page, IDS);
      full.release();
      await expect(cv).toHaveAttribute("data-full", /\d+/, { timeout: 15_000 });
      await expect(cv).toHaveAttribute("data-nodes", "5000");
      const cam = await page.evaluate(() => (document.querySelector("[data-testid=map-canvas]") as unknown as Probe).__sigma.getCamera().getState());
      expect(cam.ratio).toBeCloseTo(0.6, 5);
      expect(cam.x).toBeCloseTo(0.46, 5);
      const after = await where(page, IDS);
      for (let i = 0; i < IDS.length; i += 1) {
        expect(Math.abs(after[i].x - before[i].x), `点 ${IDS[i]} の x`).toBeLessThan(1);
        expect(Math.abs(after[i].y - before[i].y), `点 ${IDS[i]} の y`).toBeLessThan(1);
        expect(Math.abs(after[i].r - before[i].r), `点 ${IDS[i]} の半径`).toBeLessThan(0.05);
      }
      await shot(page, `map-first-${vp.name}-2-full`);
      expect(state.unhandled).toEqual([]);
    });

    test("点を選んでいる間は入れ替えない。外すと入れ替わる", async ({ page }) => {
      await mockApi(page, newState({ bigMap: 3000 }));
      const full = await holdFull(page);
      await page.goto("/map");
      const cv = page.getByTestId("map-canvas");
      await expect(cv).toHaveAttribute("data-drawn", /\d+/);
      const p = (await where(page, [1000]))[0], box = (await cv.boundingBox())!;
      await page.mouse.click(box.x + p.x, box.y + p.y);
      await expect(page.getByTestId("map-sheet")).toBeVisible();
      full.release();
      await page.waitForTimeout(1200);
      await expect(cv).toHaveAttribute("data-nodes", "1500");      // まだ最初の 1 枚（選択が消えない）
      await page.keyboard.press("Escape");
      await page.mouse.click(box.x + 8, box.y + box.height - 8);      // 何も無い所を押して選択を外す
      await expect(cv).toHaveAttribute("data-nodes", "3000", { timeout: 15_000 });
    });
  });
}

test.describe("地図の初期表示: 1 回で描く場合", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("first を知らない古いサーバーは、今までどおり全体を 1 回で描く（取りに行くのも 1 回）", async ({ page }) => {
    const state = newState({ bigMap: 3000, noFirst: true });
    await mockApi(page, state);
    await page.goto("/map");
    const cv = page.getByTestId("map-canvas");
    await expect(cv).toHaveAttribute("data-full", /\d+/);
    await expect(cv).toHaveAttribute("data-nodes", "3000");
    await page.waitForTimeout(600);
    expect(state.calls.filter((c) => c.path === "/things/map/overview").length).toBe(1);
  });

  test("丸の倍率は、つなぐ前に決めた値と、描いたあとに測り直した値が同じ", async ({ page }) => {
    await mockApi(page, newState({ bigMap: 1500 }));
    await page.goto("/map");
    const cv = page.getByTestId("map-canvas");
    await expect(cv).toHaveAttribute("data-full", /\d+/);
    const got = await page.evaluate(() => {
      const el = document.querySelector("[data-testid=map-canvas]") as unknown as Probe & { __fit(): number };
      return { m: el.__stat().m, again: el.__fit() };
    });
    expect(got.m).toBeGreaterThan(0.05);
    expect(Math.abs(got.m - got.again)).toBeLessThan(got.m * 0.01);
  });
});
