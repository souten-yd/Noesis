/** 知識の地図: 拡大・縮小と丸の大きさ。
 *  目的: (1) 縮小（ratio > 1）すると、丸と線は縮小の倍率どおりに小さくなる（間隔と同じ率）。拡大（ratio < 1）は √ でゆっくり大きくなるだけ。
 *        (2) 主役（関係の数の上位 20）の丸は、ほかの最大の約 3 倍（以前は約 5 倍）。3 倍に拡大しても丸が画面を埋めない・重ならない。
 *        (3) 縮小・等倍・3 倍を 1280px と 390px で撮る（架空のデータ 1,500 点）。
 *  根拠: 利用者 2026-12-04「地図ですが、5 倍は大きすぎる。3 倍くらいでよかったかも。あと、縮小したときに、丸のサイズがそれに応じて縮小してほしい」。
 *        それまでは縮小しても丸は √ でしか縮まず（1.5 倍引いて 1.22 分の 1）、引くほど丸が相対的に大きく見えた。API は模擬。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { shot } from "./helpers";

interface Probe { __sigma: { getCamera(): { setState(s: { x?: number; y?: number; ratio: number }): void }; scaleSize(size: number): number }; __stat(): Record<string, number> }
const SIZES = [{ name: "390", width: 390, height: 844 }, { name: "1280", width: 1280, height: 800 }] as const;
const ZOOMS = [["out", 1.5], ["x1", 1], ["x3", 1 / 3]] as const;

for (const vp of SIZES) {
  test.describe(`地図の拡大・縮小 ${vp.name}px`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: "dark", hasTouch: vp.width < 768 });

    test("縮小で丸と線が同じ率で縮む・拡大は √・主役は約 3 倍", async ({ page }) => {
      await mockApi(page, newState({ bigMap: 1500 }));
      await page.goto("/map");
      const cv = page.getByTestId("map-canvas");
      await expect(cv).toHaveAttribute("data-ready", "true");
      await expect(cv).toHaveAttribute("data-nodes", "1500", { timeout: 10_000 });
      await page.waitForTimeout(500);
      const seen: Record<string, { unit: number; overlap: number; top: number; other: number }> = {};
      for (const [name, ratio] of ZOOMS) {
        seen[name] = await page.evaluate(async (r) => {
          const el = document.querySelector("[data-testid=map-canvas]") as unknown as Probe;
          el.__sigma.getCamera().setState({ x: 0.5, y: 0.5, ratio: r });
          await new Promise((done) => setTimeout(done, 400));
          const st = el.__stat();
          return { unit: el.__sigma.scaleSize(10), overlap: st.overlap, top: el.__sigma.scaleSize(st.topMax), other: el.__sigma.scaleSize(st.sizeMax) };
        }, ratio);
        await shot(page, `map-zoom-${vp.name}-${name}`);
      }
      // 縮小: 1.5 倍引くと、丸も線も 1.5 分の 1（以前は √1.5 ＝ 1.22 分の 1）
      expect(seen.out.unit).toBeCloseTo(seen.x1.unit / 1.5, 3);
      // 拡大: 3 倍に寄っても丸は √3 ＝ 1.73 倍まで（間隔は 3 倍に広がる）
      expect(seen.x3.unit).toBeCloseTo(seen.x1.unit * Math.sqrt(3), 3);
      // 主役は、ほかの最大の約 3 倍（21.6〜27 ÷ 7）
      expect(seen.x1.top / seen.x1.other).toBeGreaterThan(3);
      expect(seen.x1.top / seen.x1.other).toBeLessThan(4.2);
      // 3 倍に拡大したとき、いちばん大きな丸の直径が画面の短い辺の 1/4 を超えない
      expect(seen.x3.top * 2).toBeLessThan(Math.min(vp.width, vp.height) / 4);
      // 縮小しても拡大しても、丸どうしの重なりは増えない
      expect(seen.out.overlap).toBeLessThanOrEqual(seen.x1.overlap + 1e-9);
      expect(seen.x3.overlap).toBeLessThanOrEqual(seen.x1.overlap + 1e-9);
    });
  });
}
