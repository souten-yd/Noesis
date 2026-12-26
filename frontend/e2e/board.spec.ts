/** 掲示板の画面（/board）。E2E の目的: 普段は「要対応」と仕事・スレッドの一覧だけが出て、人の答え・仕事を閉じる・延長するが画面から送れ、
 *  エキスパートで機械・板の健康が開き、320・390・1280 のライト／ダークではみ出さないこと。根拠: AGENTS.md の UI の決まり（普段は要対応だけ・細部はエキスパート）・docs/PLAN-board.md。 */
import { expect, test } from "@playwright/test";
import { BOARD_BASE, mockApi, newState } from "./mock";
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
        await expect.poll(() => state.calls.some((c) => c.path === "/board/view/tasks/t-work0001/extend")).toBe(true);
        await page.getByTestId("board-close-cancel").click();
        await expect.poll(() => state.calls.some((c) => c.path === "/board/view/tasks/t-work0001/close")).toBe(true);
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

      test("開発ごとに 1 行で並び、開くと機械どうしの会話が人の言葉で読める（JSON はエキスパートだけ）", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/board");
        await expect(page.getByTestId("board-thread")).toHaveCount(5);
        await expect(page.getByTestId("board-thread").filter({ hasText: "PR #964" })).toContainText("関門で待ち");
        await expect(page.getByTestId("board-thread").filter({ hasText: "PR #964" })).toContainText("関門: 不合格（揺れ 2 件）");
        await expect(page.getByTestId("board-thread").filter({ hasText: "PR #958" })).toContainText("マージ済み");
        await expectNoHorizontalOverflow(page);
        await page.getByTestId("board-cats").scrollIntoViewIfNeeded();
        await shot(page, `board-threads-${vp.name}-${scheme}`);

        await page.getByTestId("board-thread").filter({ hasText: "PR #964" }).click();
        const conv = page.getByTestId("board-conversation");
        await expect(conv).toContainText("関門: 不合格（揺れ 2 件）");
        await expect(conv).toContainText("つまずき: ぶつかり");
        await expect(conv).toContainText("答え: 再実行してよい");
        await expect(page.getByTestId("board-post").first()).toContainText("仕事を作りました");
        await expect(page.getByTestId("board-post-raw")).toHaveCount(0);      // JSON は普段は出さない
        await expect(page.getByTestId("board-folded")).toHaveCount(1);      // スキルの使用・延長は畳む
        await expect(conv).not.toContainText("スキルを使いました");
        await page.getByTestId("board-folded").click();
        await expect(conv).toContainText("スキルを使いました");
        await expectNoHorizontalOverflow(page);
        await shot(page, `board-conversation-${vp.name}-${scheme}`);
      });

      test("機械の権限を切り替えられる（確認で何ができるようになるかが出る・外部の機械には付けられない）", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await page.goto("/board");
        await expect(page.getByTestId("board-external-note")).toContainText("外部の機械には");
        await expect(page.getByTestId("board-role-ext-c-gate")).toBeDisabled();
        await expect(page.getByTestId("board-role-mac-b-gate")).toBeEnabled();
        await page.getByTestId("board-role-mac-b-gate").click();
        await page.getByTestId("board-role-mac-b-skills").click();
        const c = page.getByTestId("board-role-confirm");
        await expect(c).toContainText("付ける: gate ＝ 関門・マージの出来事を書けます");
        await expect(c).toContainText("付ける: skills ＝ スキルの台帳に書けます");
        await c.scrollIntoViewIfNeeded();
        await expectNoHorizontalOverflow(page);
        await shot(page, `board-roles-confirm-${vp.name}-${scheme}`);
        await page.getByTestId("board-role-apply").click();
        // 押した直後は、まだ問い合わせが届いていないことがある（機械が重いときに 1 度落ちた）。届くまで待つ
        await expect.poll(() => state.calls.some((x) => x.method === "PUT" && x.path === "/board/machines/mac-b" && (x.body as { roles: string[] }).roles.includes("gate"))).toBe(true);
        await expect(page.getByTestId("board-role-mac-b-gate")).toHaveAttribute("aria-pressed", "true");
        await expect(page.getByTestId("board-role-confirm")).toHaveCount(0);
      });

      test("写しでは権限を変えられない（画面は押せず、API は 409 を返す）", async ({ page }) => {
        const state = newState({ boardPutReplica: true });
        await mockApi(page, state);
        await expertOn(page);
        await page.goto("/board");
        await page.getByTestId("board-role-mac-b-gate").click();
        await page.getByTestId("board-role-apply").click();
        await expect(page.getByText("写し（または切り替え中）です").first()).toBeVisible();      // 409 の文言をそのまま出す
      });

      test("写しの画面では権限の切り替えが押せない", async ({ page }) => {
        const state = newState({ board: { ...structuredClone(BOARD_BASE), primary: false } });
        await mockApi(page, state);
        await expertOn(page);
        await page.goto("/board");
        await expect(page.getByTestId("board-machine-readonly")).toBeVisible();
        await expect(page.getByTestId("board-role-mac-b-gate")).toBeDisabled();
      });

      test("絞り込み（進行中・終わった・つまずきあり）と、エキスパートでだけ JSON が開く", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/board");
        const cats = page.getByTestId("board-cats");
        await cats.getByRole("radio", { name: /^進行中/ }).click();
        await expect(page.getByTestId("board-thread")).toHaveCount(2);
        await cats.getByRole("radio", { name: /^終わった/ }).click();
        await expect(page.getByTestId("board-thread")).toHaveCount(3);
        await cats.getByRole("radio", { name: /^つまずきあり/ }).click();
        await expect(page.getByTestId("board-thread")).toHaveCount(2);
        await expect(page.getByTestId("board-thread").filter({ hasText: "その他" })).toBeVisible();
        await expertOn(page);
        await page.goto("/board");
        await page.getByTestId("board-thread").filter({ hasText: "PR #964" }).click();
        await expect(page.getByTestId("board-post-raw").first()).toContainText("uid");
        await expectNoHorizontalOverflow(page);
      });
    });
  }
}
