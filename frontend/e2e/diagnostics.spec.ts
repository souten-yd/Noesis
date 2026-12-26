/** 診断の画面・お休みモードの設定。E2E の目的: 診断の 4 区分と自己点検・診断の束・ディスクを休ませる時間の節が、320 と 1280・ライト／ダークではみ出さず、
 *  お休みの説明（停電で消えうる）・未保存の件数・要対応の印が出ること。根拠: ARCHITECTURE 9・9.5、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`診断・お休み ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("診断の画面が開き、自己点検ができ、はみ出さない", async ({ page }) => {
        const state = newState({ diagProblems: true });
        await mockApi(page, state);
        await page.goto("/diagnostics");
        await expect(page.getByTestId("diag-page")).toBeVisible();
        await expect(page.getByTestId("diag-problems")).toContainText("取得が止まった可能性");
        await expect(page.getByTestId("fetch-stalled")).toContainText("1 件");
        await expect(page.getByTestId("fetch-budget-blocked")).toContainText("1 件");
        await expect(page.getByTestId("budget-problem")).toContainText("予算の上限で");
        await expect(page.getByTestId("llm-total")).toContainText("14 / 800");
        await expect(page.getByTestId("unsaved")).toContainText("記事 12 件");
        await expect(page.getByTestId("io-write")).toContainText("1.0 MB");
        await expectNoHorizontalOverflow(page);
        await shot(page, `diag-top-${vp.name}-${scheme}`);
        await expect(page.getByTestId("search-index")).toContainText("日本語 4210 件");
        await expect(page.getByTestId("body-today")).toContainText("38 / 200 件");
        await expect(page.getByTestId("body-reasons")).toContainText("robots.txt が許していません 12");
        await expect(page.getByTestId("body-pack")).toContainText("29%");
        await page.getByTestId("rebuild-search").click();
        expect(state.calls.some((c) => c.path === "/diagnostics/search/rebuild")).toBe(true);
        await page.locator("#diag-search").scrollIntoViewIfNeeded();
        await shot(page, `diag-search-${vp.name}-${scheme}`);
        await page.getByRole("button", { name: "点検する" }).click();
        await expect(page.getByTestId("selfcheck")).toContainText("LLM の鍵");
        await expect(page.getByTestId("selfcheck")).toContainText("直し方");
        await page.getByTestId("selfcheck").scrollIntoViewIfNeeded();
        await expectNoHorizontalOverflow(page);
        await shot(page, `diag-selfcheck-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("収集の漏斗: 普段は 1 行・詳細はエキスパートを入にすると出る（理由・connector ごと・取得先ごと）", async ({ page }) => {
        const state = newState({ diagProblems: true });
        await mockApi(page, state);
        await page.goto("/diagnostics");
        await expect(page.getByTestId("funnel-line")).toContainText("発見 1,200 → 落とした 900 → 保存 300");
        await expect(page.getByTestId("funnel-no-new")).toContainText("gdelt");
        await expect(page.getByTestId("funnel-days")).toHaveCount(0);
        await page.locator("#diag-funnel").scrollIntoViewIfNeeded();
        await shot(page, `diag-funnel-${vp.name}-${scheme}`);
        await expertOn(page);
        await page.goto("/diagnostics");
        await expect(page.getByTestId("funnel-days").locator("tbody tr")).toHaveCount(7);
        await expect(page.getByTestId("funnel-connectors")).toContainText("github_discover");
        await expect(page.getByTestId("funnel-sources")).toContainText("feed1.example.test");
        await expect(page.getByTestId("funnel-hosts")).toContainText("Crawl-delay 5");
        await expect(page.getByTestId("funnel-reasons")).toContainText("すでに保存済み");
        await expect(page.getByTestId("funnel-reasons")).toContainText("有料の記事です");
        await expectNoHorizontalOverflow(page);
        await page.getByTestId("funnel-expert").scrollIntoViewIfNeeded();
        await shot(page, `diag-funnel-open-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("ディスクを休ませる時間の節: 入れると時刻と 3 つの動きと停電の説明が出て、保存できる", async ({ page }) => {
        const state = newState({ restActive: true });
        await mockApi(page, state);
        await openSetting(page, "rest");
        await expect(page.getByTestId("rest-active")).toBeVisible();
        const card = page.locator("section", { has: page.locator("#news-rest") });
        await card.getByText("ディスクを休ませる時間を使う").click();
        await expect(card.getByTestId("rest-warning")).toContainText("停電");
        await expect(card.getByRole("radio")).toHaveCount(3);
        await card.getByLabel("休ませる開始").fill("23:00");
        await card.getByLabel("休ませる終わり").fill("05:30");
        await card.getByRole("radio", { name: "集める・分析・保存をすべて休む" }).check();
        await card.scrollIntoViewIfNeeded();
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-rest-${vp.name}-${scheme}`);
        await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
        await expect(page.getByText("保存しました").first()).toBeVisible();
        const put = state.calls.find((c) => c.method === "PUT" && c.path === "/news/settings")?.body as { rest: unknown };
        expect(put.rest).toEqual({ enabled: true, start: "23:00", end: "05:30", mode: "stop_all" });
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("要対応の印（診断の知らせ）", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  // 目的: ニュースの上の帯 diag-notice をやめ、どの画面でも上の行の「要対応 N」に集めた（docs/UI-REDESIGN.md 2.4・段 1）。
  // 問題があるときだけ印が出て、押すと板、項目を押すとその画面へ行く。無ければ出ない。
  test("問題のあるときだけ出て、板の項目を押すとその画面へ行く。無ければ出ない", async ({ page }) => {
    const quiet = newState({ noSkipped: true });
    await mockApi(page, quiet);
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    await expect(page.getByTestId("attention")).toHaveCount(0);
    await expect(page.getByTestId("diag-notice")).toHaveCount(0);      // 古い帯は無い
    const bad = newState({ diagProblems: true, noSkipped: true });
    const p2 = await page.context().newPage();
    await mockApi(p2, bad);
    await p2.goto("/");
    await expect(p2.getByTestId("attention")).toBeVisible();
    await expect(p2.getByTestId("attention")).toContainText("要対応");
    await expectNoHorizontalOverflow(p2);
    await p2.getByTestId("attention").click();
    await expect(p2.getByTestId("attention-item").first()).toContainText("止まった可能性");
    await shot(p2, "attention-sheet-390");
    await p2.getByTestId("attention-item").first().click();
    await expect(p2).toHaveURL(/\/sources$/);      // 取得先の問題は取得先の管理へ
    await expect(p2.getByTestId("attention")).toBeVisible();      // どの画面でも出る
  });

  test("設定の「診断」へは、選ぶ並びから行ける", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/settings");
    await page.getByTestId("section-switch").getByRole("link", { name: "診断" }).click();
    await expect(page.getByTestId("diag-page")).toBeVisible();
  });
});
