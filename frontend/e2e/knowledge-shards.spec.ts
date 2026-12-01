/** 設定の「知識の分野」の E2E。
 *  目的: 分野の一覧（件数・状態・守る資料の印）が 320 と 1280・ライト／ダークではみ出さず、状態の切り替えと分野の追加が API へ正しく送られ、細かい数（大きさ・開閉）はエキスパートを開いたときだけ出ること。
 *  根拠: 計画 N2（2026-11-29）、docs/DESIGN.md「知識の分野」、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」・「UI は普段使うものだけ・詳細はエキスパート」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`知識の分野 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("一覧は件数と状態だけ・守る資料に印・状態を切り替えられる", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await openSetting(page, "shards");
        const card = page.locator("section", { has: page.locator("#knowledge-shards") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("shard-list").locator("li")).toHaveCount(9);
        await expect(card.getByTestId("shard-count-papers")).toHaveText("1,200 件");
        await expect(card.getByTestId("shard-count-economy")).toHaveText("休止中");
        await expect(card.getByTestId("shard-vault-ideas_vault")).toBeVisible();
        await expect(card.getByTestId("shard-vault-papers")).toHaveCount(0);
        await expect(card.getByTestId("shard-detail-papers")).toHaveCount(0);      // 細かい数は普段は出さない
        await expectNoHorizontalOverflow(page);
        await shot(page, `knowledge-shards-${vp.name}-${scheme}`);
        await card.getByTestId("shard-state-law").getByRole("radio", { name: "休止" }).click();
        await expect(card.getByTestId("shard-count-law")).toHaveText("休止中");
        const put = state.calls.find((c) => c.method === "PUT" && c.path === "/knowledge/shards/law/state");
        expect(put?.body).toEqual({ state: "dormant" });
        await card.getByTestId("shard-state-economy").getByRole("radio", { name: "索引のみ" }).click();
        await expect(card.getByTestId("shard-count-economy")).toHaveText("0 件");
      });

      test("エキスパートを入にすると大きさと開閉が出て、分野を足せる", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await openSetting(page, "shards");
        const card = page.locator("section", { has: page.locator("#knowledge-shards") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("shards-expert")).toBeVisible();
        await expect(card.getByTestId("shard-detail-papers")).toContainText("索引");
        await expect(card.getByTestId("shard-detail-general")).toContainText("本体");
        await expectNoHorizontalOverflow(page);
        await card.getByTestId("shard-new-id").fill("biology");
        await card.getByTestId("shard-new-label").fill("生物");
        await card.getByTestId("shard-add").click();
        await expect(card.getByTestId("shard-biology")).toBeVisible();
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/knowledge/shards")?.body).toEqual({ id: "biology", label: "生物", vault: false });
        await card.getByTestId("shard-new-id").fill("secret_vault");
        await card.getByTestId("shard-add").click();
        await expect(card.getByTestId("shard-vault-secret_vault")).toBeVisible();
        await shot(page, `knowledge-shards-expert-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}
