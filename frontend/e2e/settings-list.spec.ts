/** 設定の一覧（普段／エキスパート）と、項目の画面（/settings/<項目>）の E2E（画面の作り直し 段 6）。
 *  目的: 設定を「普段」と「エキスパート」の 2 段にし、行を押すと項目の画面へ行けて、戻れること。普段の行は 11 行ほどで、エキスパートを入にしたときだけ細かい行が増えること。
 *  320・390・1280px × ライト・ダーク × エキスパート切・入で、横にはみ出さないこと。
 *  根拠: docs/UI-REDESIGN.md 2.3（エキスパート）・3.6（設定）・6 章の段 6・利用者の決定（2026-12-01）。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const NORMAL_ROWS = ["display", "channels", "sources", "taste", "translate", "link", "peer", "assistant", "update"];
const EXPERT_ROWS = ["key", "llm", "budget", "analysis", "schedule", "rest", "body", "kinds", "connectors", "archive", "shards", "measure", "migration", "listen", "diagnostics", "qnap", "map"];

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`設定の一覧 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("エキスパート切: 普段の行だけ。はみ出さない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/settings");
        await expect(page.getByTestId("settings-list")).toBeVisible();
        for (const id of NORMAL_ROWS) await expect(page.getByTestId(`setting-${id}`)).toBeVisible();
        for (const id of EXPERT_ROWS) await expect(page.getByTestId(`setting-${id}`)).toHaveCount(0);
        // 普段の行: 色・動きを減らす（一覧の中の操作）＋ 9 行 ＝ 11 行
        await expect(page.locator('[data-testid^="settings-group-"] .nh-row')).toHaveCount(11);
        await expect(page.getByRole("radiogroup", { name: "テーマ" })).toBeVisible();
        await expect(page.getByTestId("expert-mode").getByRole("radio", { name: "切" })).toHaveAttribute("aria-checked", "true");
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-list-off-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("エキスパート入: 細かい行が出る。押すと項目の画面へ行き、戻れる", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        for (const id of [...NORMAL_ROWS, ...EXPERT_ROWS]) await expect(page.getByTestId(`setting-${id}`)).toBeVisible();
        await expect(page.locator('[data-testid^="settings-group-"] .nh-row')).toHaveCount(11 + EXPERT_ROWS.length);
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-list-on-${vp.name}-${scheme}`);
        // 行を押す → 項目の画面（見出しと戻る）→ 戻る → 一覧
        await page.getByTestId("setting-key").click();
        await expect(page).toHaveURL(/\/settings\/key$/);
        await expect(page.getByTestId("setting-title")).toHaveText("鍵");
        await expect(page.getByTestId("key-status")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-item-key-${vp.name}-${scheme}`);
        await page.getByRole("link", { name: "設定", exact: true }).filter({ hasText: "←" }).click();
        await expect(page.getByTestId("settings-list")).toBeVisible();
        // 診断・取得先へ行く行
        await page.getByTestId("setting-diagnostics").click();
        await expect(page.getByTestId("diag-page")).toBeVisible();
      });

      test("エキスパートが切でも、道を直接開けば項目の画面は開く（要対応から来るため）", async ({ page }) => {
        await mockApi(page, newState());
        await openSetting(page, "migration");
        await expect(page.getByTestId("setting-title")).toHaveText("データの移行");
        await expect(page.locator("#data-migration")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-item-migration-${vp.name}-${scheme}`);
      });
    });
  }
}

test.describe("設定の道", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  // 目的: 前の道 /settings#app-update は /settings/update へ送る。知らない項目は一覧へ。アシスタントは準備中の表示だけ。
  test("#app-update は更新へ送る・知らない項目は一覧へ・アシスタントは準備中", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/settings#app-update");
    await expect(page).toHaveURL(/\/settings\/update$/);
    await expect(page.locator("#app-update")).toBeVisible();
    await page.goto("/settings/nothing-here");
    await expect(page).toHaveURL(/\/settings$/);
    const row = page.getByTestId("setting-assistant");
    await expect(row).toContainText("準備中");
    await expect(row.locator("a")).toHaveCount(0);      // 押しても行き先は無い
  });

  // 目的: 設定の一覧の「色」と「動きを減らす」は、その場で効く（項目の画面へ行かない）。
  test("色と動きを減らすは一覧の中で変えられる", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/settings");
    await page.getByRole("radiogroup", { name: "テーマ" }).getByRole("radio", { name: "ダーク" }).click();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.getByTestId("reduce-motion").check();
    await expect.poll(() => state.prefs.display.reduce_motion).toBe(true);
    await expect(page).toHaveURL(/\/settings$/);
  });
});
