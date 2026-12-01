/** 別の Noesis を追う（follower）の設定画面と、診断の「相手の負荷」・「この Noesis の負荷の記録」の E2E。
 *  目的: つなぐ（URL＋番号）→ 状態（つながっている・最後の同期・遅れ・自分の取得を止めている）・止める・再開・つなぎを解く（確認つき）・エキスパート（分野・取得の停止の切替・履歴）と、
 *  相手の負荷の要約（今日の CPU・メモリ・書き込み・遅い問い合わせ）・折れ線・日ごとの表・処理の表・計測の重さが、320 と 1280・ライト／ダークではみ出さず、操作が API へ正しく送られること。
 *  根拠: 2026-11-30 利用者の依頼（QNAP を primary・推論 PC を follower に。相手の負荷を診断で見る。普段は要約・詳細はエキスパート）、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { PEER_PAIRED, mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`追う側 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("つなぐ → 状態 → エキスパート → 止める・再開 → つなぎを解く", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await openSetting(page, "peer");
        const card = page.locator("section", { has: page.locator("#peer-follow") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("peer-pair-form")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-form-${vp.name}-${scheme}`);
        await expect(card.getByRole("button", { name: "つなぐ", exact: true })).toBeDisabled();
        await card.getByTestId("peer-url").fill("http://qnap.example.test:8790");
        await card.getByTestId("peer-code").fill("482913");
        await card.getByRole("button", { name: "つなぐ", exact: true }).click();
        await expect(card.getByTestId("peer-state")).toContainText("つながっています");
        await expect(card.getByTestId("peer-platform")).toHaveText(/この Noesis: Linux · 相手: QNAP/);
        const call = state.calls.find((c) => c.method === "POST" && c.path === "/peer/pair");
        expect(call?.body).toMatchObject({ url: "http://qnap.example.test:8790", code: "482913" });
        await expect(card.getByTestId("peer-fetch")).toContainText("自分の取得（ニュース・connector）は止めています");
        await expect(card.getByTestId("peer-last")).toContainText("遅れ 12 件");
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-status-${vp.name}-${scheme}`);
        await expect(card.getByTestId("peer-expert")).toBeVisible();
        await expect(card.getByTestId("peer-history")).toContainText("403");
        await expect(card.getByTestId("peer-shards")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-expert-${vp.name}-${scheme}`);
        await card.getByTestId("peer-stop-fetch").click();
        await expect.poll(() => (state.calls.filter((c) => c.method === "PUT" && c.path === "/news/settings").pop()?.body as { peer?: { stop_own_fetch?: boolean } } | undefined)?.peer?.stop_own_fetch).toBe(false);
        await card.getByRole("button", { name: "止める" }).click();
        await expect(card.getByTestId("peer-state")).toContainText("止めています");
        await card.getByRole("button", { name: "再開する" }).click();
        await expect(card.getByTestId("peer-state")).toContainText("つながっています");
        await card.getByRole("button", { name: "つなぎを解く" }).click();
        await expect(page.getByTestId("peer-confirm")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-unpair-${vp.name}-${scheme}`);
        await page.getByTestId("peer-confirm").getByRole("button", { name: "解く" }).click();
        await expect(card.getByTestId("peer-pair-form")).toBeVisible();
      });

      test("診断に相手の負荷（要約→詳細）と自分の負荷の記録が出る", async ({ page }) => {
        const state = newState({ peer: structuredClone(PEER_PAIRED) });
        await mockApi(page, state);
        await page.goto("/diagnostics");
        const card = page.locator("section", { has: page.locator("#diag-peer-load") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("peer-load-line")).toContainText("CPU 平均 4.1%");
        await expect(card.getByTestId("peer-load-cpu")).toBeVisible();
        await expect(card.getByTestId("peer-load-slow-top")).toContainText("SELECT news_items.id");
        await expect(card.getByTestId("peer-load-daily")).toHaveCount(0);      // 詳細はエキスパートのときだけ
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-load-${vp.name}-${scheme}`);
        await expertOn(page);
        await page.goto("/diagnostics");
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("peer-load-daily")).toBeVisible();
        await expect(card.getByTestId("peer-load-ops")).toContainText("fetch");
        await expect(card.getByTestId("peer-load-cost")).toContainText("計測の重さ");
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-load-expert-${vp.name}-${scheme}`);
        const own = page.locator("section", { has: page.locator("#diag-own-load") });
        await own.scrollIntoViewIfNeeded();
        await expect(own.getByTestId("own-load-line")).toBeVisible();
        await expectNoHorizontalOverflow(page);
      });

      test("つないでいなければ診断に相手の負荷は出ない", async ({ page }) => {
        await mockApi(page, newState());
        await page.goto("/diagnostics");
        await expect(page.getByTestId("diag-page")).toBeVisible();
        await expect(page.locator("#diag-peer-load")).toHaveCount(0);
      });
    });
  }
}
