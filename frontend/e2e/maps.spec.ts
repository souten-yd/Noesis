/** 診断の「ルートマップ」「機能マップ」。E2E の目的: 診断の中に 2 つの札が要約から始まり、押すと一覧と検査の結果（合格・新しい不合格・既知の不合格・作成中のルート）が見え、
 *  機能を絞り込め、320 と 1280・ライト／ダークではみ出さないこと。根拠: 2026-11-30 利用者「ルートマップ・機能マップを Noesis にも入れる」（段 1）、AGENTS.md「実画面」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`地図 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("開くまでは読み込まず、開くとルートと検査の結果が見える", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/diagnostics");
        await expect(page.getByTestId("diag-page")).toBeVisible();
        expect(state.calls.some((c) => c.path === "/route-map")).toBe(false);
        await page.getByTestId("routemap-fold").locator("summary").click();
        await expect(page.getByTestId("routemap-verdict")).toContainText("関所の検査は合格です");
        await expect(page.getByTestId("routemap-count")).toContainText("3 本（作成中 1）");
        await expect(page.getByTestId("route-peer-link")).toContainText("作成中");
        await expect(page.getByTestId("route-llm-openrouter")).toContainText("ssrf_guard");
        await expect(page.getByTestId("routemap-known")).toContainText("既知の不合格");
        await page.getByTestId("routemap-fold").scrollIntoViewIfNeeded();
        await expectNoHorizontalOverflow(page);
        await shot(page, `routemap-${vp.name}-${scheme}`);
      });

      test("新しい不合格は赤で出る", async ({ page }) => {
        await mockApi(page, newState({ diagProblems: true }));
        await page.goto("/diagnostics");
        await page.getByTestId("routemap-fold").locator("summary").click();
        await expect(page.getByTestId("routemap-verdict")).toContainText("新しい不合格 1 件");
        await expect(page.getByTestId("routemap-failed")).toContainText("httpx.AsyncClient を直に呼んでいる");
        await expectNoHorizontalOverflow(page);
      });

      test("機能マップは一覧を絞り込める", async ({ page }) => {
        await mockApi(page, newState());
        await page.goto("/diagnostics");
        await page.getByTestId("featuremap-fold").locator("summary").click();
        await expect(page.getByTestId("featuremap-verdict")).toContainText("機能 2 件");
        await expect(page.getByTestId("feature-news")).toBeVisible();
        await page.getByTestId("featuremap-filter").fill("llm");
        await expect(page.getByTestId("feature-news")).toHaveCount(0);
        await expect(page.getByTestId("feature-llm")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `featuremap-${vp.name}-${scheme}`);
      });
    });
  }
}
