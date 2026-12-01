/** 動き（段 7）。見張り（/watch）と話題の動き（/analytics）を 1 つの行き先にまとめた形。
 *  目的: (1) 動きの上に選ぶ並び（見張り｜話題の動き）があり、押すと行き来できる（道は変えない）。
 *        (2) 今週（トップ）に、見張りに変化があるときだけ「動き」の行が出て、押すと /watch へ行く。
 *        (3) 取得先の分析（sec-sources・heatmap）はエキスパートが入のときだけ出る。切のときは取得もしない。
 *        (4) 320・390・1280px × ライト・ダーク × エキスパート切・入で、横にはみ出さない。
 *  根拠: docs/UI-REDESIGN.md 3.5・6 章の段 7・7 章 5。AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。API は模擬。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, shot } from "./helpers";

const WATCHED = [{ id: 1, entity: { id: 1, name: "llama.cpp", type: "software" as const }, created_at: "2026-11-20T00:00:00Z", seen_at: "2026-11-20T00:00:00Z" }];

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    for (const expert of [false, true]) {
      test.describe(`動き ${vp.name}px ${scheme} エキスパート${expert ? "入" : "切"}`, () => {
        test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

        test("選ぶ並び・今週の「動き」の行・取得先の分析の出し分け", async ({ page }) => {
          const state = newState({ watch: structuredClone(WATCHED) });
          await mockApi(page, state);
          if (expert) await expertOn(page);
          const tag = `${vp.name}-${scheme}-${expert ? "on" : "off"}`;

          // 今週: 変化のある見張りがあれば「動き」の行
          await page.goto("/");
          await expect(page.getByTestId("week-moves")).toBeVisible();
          await expect(page.getByTestId("week-moves")).toContainText("動き 1 件");
          await expect(page.getByTestId("week-moves")).toContainText("llama.cpp");
          await page.getByTestId("week-moves").scrollIntoViewIfNeeded();
          await expectNoHorizontalOverflow(page);
          await shot(page, `stage7-week-moves-${tag}`);
          await page.getByTestId("week-moves").click();
          await expect(page).toHaveURL(/\/watch$/);

          // 見張り: 選ぶ並びで「見張り」が選ばれている
          const sw = page.getByTestId("section-switch");
          await expect(sw.getByRole("link", { name: "見張り" })).toHaveAttribute("aria-current", "page");
          await expect(page.getByTestId("watch-row")).toHaveCount(1);
          await expect(page.getByTestId("watch-change")).toHaveCount(1);
          await expectNoHorizontalOverflow(page);
          await shot(page, `stage7-watch-${tag}`);

          // 話題の動き: 並びで行き来できる。取得先の分析はエキスパートだけ
          await sw.getByRole("link", { name: "話題の動き" }).click();
          await expect(page).toHaveURL(/\/analytics$/);
          await expect(sw.getByRole("link", { name: "話題の動き" })).toHaveAttribute("aria-current", "page");
          await expect(page.getByTestId("trend-chart")).toHaveAttribute("data-ready", "true");
          await expect(page.getByTestId("sec-hot")).toBeVisible();
          if (expert) {
            await expect(page.getByTestId("sec-sources")).toBeVisible();
            await expect(page.getByTestId("sources-table")).toBeVisible();
            await expect(page.getByTestId("heatmap")).toHaveAttribute("data-ready", "true");
          } else {
            await expect(page.getByTestId("sec-sources")).toHaveCount(0);
            expect(state.calls.some((c) => c.path.startsWith("/analytics/sources")), "切のときは取得先の分析を取りに行かない").toBe(false);
          }
          await expectNoHorizontalOverflow(page);
          await shot(page, `stage7-analytics-${tag}`);
          expect(state.unhandled).toEqual([]);
        });
      });
    }
  }
}

test.describe("動き 変化が無いとき", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test("見張りが空なら今週に「動き」の行は出ない", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/");
    await expect(page.getByTestId("station")).toBeVisible();
    await expect(page.getByTestId("week-moves")).toHaveCount(0);
  });
});
