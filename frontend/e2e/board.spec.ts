/** 掲示板の画面（/board）。E2E の目的: 普段は「要対応」と仕事・スレッドの一覧だけが出て、人の答え・仕事を閉じる・延長するが画面から送れ、
 *  エキスパートで機械・板の健康が開き、320・390・1280 のライト／ダークではみ出さないこと。根拠: AGENTS.md の UI の決まり（普段は要対応だけ・細部はエキスパート）・docs/PLAN-board.md。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, shot } from "./helpers";

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`掲示板 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("要対応に答えられ、仕事を操作でき、細部はエキスパートだけ", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/board");
        await expect(page.getByTestId("board-page")).toBeVisible();
        await expect(page.getByTestId("board-question")).toContainText("本番の再起動を今夜してよいですか");
        await expect(page.getByTestId("board-problems")).toContainText("隔離された仕事が 1 件");
        await expect(page.getByTestId("board-task")).toHaveCount(3);
        await expect(page.getByTestId("board-expert")).toHaveCount(0);      // 普段は出さない
        await expectNoHorizontalOverflow(page);
        await shot(page, `board-top-${vp.name}-${scheme}`);

        await page.getByTestId("board-answer-text").fill("今夜でよい");
        await page.getByTestId("board-answer-send").click();
        await expect(page.getByTestId("board-question")).toHaveCount(0);
        expect(state.calls.some((c) => c.path === "/board/view/answer" && (c.body as { text: string }).text === "今夜でよい")).toBe(true);

        await page.getByTestId("board-task").first().click();
        await expect(page.getByTestId("board-task-panel")).toContainText("掲示板の画面を作る");
        await shot(page, `board-task-${vp.name}-${scheme}`);
        await page.getByTestId("board-extend").click();
        expect(state.calls.some((c) => c.path === "/board/view/tasks/t-work0001/extend")).toBe(true);
        await page.getByTestId("board-close-cancel").click();
        expect(state.calls.some((c) => c.path === "/board/view/tasks/t-work0001/close")).toBe(true);
      });

      test("エキスパートで機械と板の健康が開く", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await page.goto("/board");
        await expect(page.getByTestId("board-machines")).toContainText("mac-b");
        await expect(page.getByTestId("board-health")).toContainText("断った書き込み");
        await expectNoHorizontalOverflow(page);
        await page.getByTestId("board-expert").scrollIntoViewIfNeeded();
        await shot(page, `board-expert-${vp.name}-${scheme}`);
      });
    });
  }
}
