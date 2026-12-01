/** 正本と写しの同期の画面（設定 → 同期・写しの帯・要対応）の E2E。段 R4。
 *  目的: ①写しの画面の上に細い帯が出て、正本のときと独立のときは出ない（静か）②設定の同期の欄に、この機械と相手の役割・種類と名前・届いているか・遅れ・正本へ送る待ち・最後の同期が 1 枚で出る
 *  ③「いま切り替える」は確認（何が起きるか 1 行）つきで、押すと進み具合と「書き込みが止まっている」が出る ④好みの正本・自動の昇格の分が保存される ⑤昇格・食い違い・届かない・止まったままの印が要対応に出て、同期の欄へ飛べ、既読にできる
 *  ⑥世代・cluster_id・seq・floor・送り箱の失敗・突き合わせの結果・diverged の置き場はエキスパートだけ。320・390・1280 で横にはみ出さない。
 *  根拠: docs/REPLICATION.md 9・15 章、2026-12-02 利用者の要望（負担を最小に・堅牢に・マスター／スレーブの切り替え）、AGENTS.md「UI は普段使うものだけ・要対応の印は常に出す」。 */
import { expect, test, type Page } from "@playwright/test";
import { PEER_PAIRED, mockApi, newState, replScenario, type ReplScenario } from "./mock";
import { VIEWPORTS, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

async function setup(page: Page, scenario: ReplScenario, quiet = false) {
  const r = replScenario(scenario);
  const state = newState({ ...(quiet ? { noSkipped: true } : {}), repl: structuredClone({ state: r.state, banner: r.banner }), ...(r.peer ? { peer: structuredClone(PEER_PAIRED) } : {}) });
  await mockApi(page, state);
  return state;
}
const card = (page: Page) => page.locator("section", { has: page.locator("#replication-sync") });

for (const vp of VIEWPORTS) {
  test.describe(`同期 ${vp.name}px`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, hasTouch: vp.width < 768 });

    test("写し: 帯と同期の欄（役割・種類と名前・届いている・遅れ・送る待ち・最後の同期）", async ({ page }) => {
      const state = await setup(page, "outbox");
      await page.goto("/");
      const banner = page.getByTestId("replica-banner");
      await expect(banner).toContainText("この機械は写しです（正本: QNAP「qnap-nas」）。書き込みは正本へ送ります");
      await expect(banner).toContainText("送る待ち 3 件");
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-banner-${vp.name}`);
      await openSetting(page, "peer");
      const c = card(page);
      await expect(c.getByTestId("repl-me")).toContainText("Linux「pc-dev」");
      await expect(c.getByTestId("repl-me-role")).toHaveText("写し");
      await expect(c.getByTestId("repl-peer")).toContainText("QNAP「qnap-nas」");
      await expect(c.getByTestId("repl-peer-role")).toHaveText("正本");
      await expect(c.getByTestId("repl-peer-reach")).toHaveText("届いています");
      await expect(c.getByTestId("repl-lag")).toContainText("遅れ 12 件");
      await expect(c.getByTestId("repl-outbox")).toContainText("正本へ送る待ち 3 件");
      await expect(c.getByTestId("repl-last")).toContainText("最後に同期した時刻");
      await expect(c.getByTestId("repl-expert")).toHaveCount(0);      // エキスパートが切なら細かい数字は出ない
      await expect(c.getByTestId("repl-progress")).toHaveCount(0);
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-replica-${vp.name}`);
      expect(state.unhandled).toEqual([]);
    });

    test("いま切り替える: 確認（1 行の説明）→ 進み具合と書き込み停止 → 帯も切り替え中", async ({ page }) => {
      const state = await setup(page, "replica");
      await openSetting(page, "peer");
      const c = card(page);
      await c.getByTestId("repl-switch").click();
      const dlg = page.getByTestId("repl-confirm");
      await expect(dlg).toBeVisible();
      await expect(page.getByTestId("repl-confirm-text")).toContainText("この機械（Linux「pc-dev」）が正本になり");
      await expect(page.getByTestId("repl-confirm-text")).toContainText("相手（QNAP「qnap-nas」）が書き込みを止めます。データは失われません");
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-confirm-${vp.name}`);
      await dlg.getByRole("button", { name: "やめる" }).click();
      await expect(dlg).toHaveCount(0);
      expect(state.calls.some((x) => x.path === "/replication/switch")).toBe(false);
      await c.getByTestId("repl-switch").click();
      await page.getByTestId("repl-confirm-go").click();
      await expect.poll(() => state.calls.some((x) => x.method === "POST" && x.path === "/replication/switch")).toBe(true);
      await expect(c.getByTestId("repl-progress")).toContainText("切り替えています");
      await expect(c.getByTestId("repl-progress")).toContainText("書き込みが止まっています");
      await expect(c.getByTestId("repl-switch")).toBeDisabled();
      await expect(page.getByTestId("replica-banner")).toHaveAttribute("data-state", "switching");
      await expect(page.getByTestId("replica-banner")).toContainText("書き込みが止まっています");
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-switching-${vp.name}`);
    });

    test("好みの正本と自動の昇格の分が保存される", async ({ page }) => {
      const state = await setup(page, "replica");
      await openSetting(page, "peer");
      const c = card(page);
      await c.getByRole("radio", { name: "この機械" }).click();
      await expect.poll(() => state.calls.filter((x) => x.method === "PUT" && x.path === "/replication/settings").pop()?.body).toMatchObject({ preferred: "self" });
      const mins = c.getByTestId("repl-promote-minutes");
      await expect(mins).toHaveValue("10");
      await mins.fill("20");
      await mins.blur();
      await expect.poll(() => state.calls.filter((x) => x.method === "PUT" && x.path === "/replication/settings").pop()?.body).toMatchObject({ promote_minutes: 20 });
    });

    test("昇格の知らせ: 要対応に出て、押すと同期の欄へ飛び、既読で消える", async ({ page }) => {
      const state = await setup(page, "promoted", true);
      await page.goto("/");
      await expect(page.getByTestId("attention").first()).toBeVisible();
      await page.getByTestId("attention").first().click();
      const row = page.getByTestId("attention-item").filter({ hasText: "この Noesis が正本になりました（世代 3）" });
      await expect(row).toBeVisible();
      await shot(page, `repl-attention-${vp.name}`);
      await row.click();
      await expect(page).toHaveURL(/\/settings\/peer$/);
      const c = card(page);
      await expect(c.getByTestId("repl-me-role")).toHaveText("正本");
      await expect(c.getByTestId("repl-peer-reach")).toHaveText("届いていません");
      await expect(c.getByTestId("repl-notice")).toContainText("世代 3");
      await expect(page.getByTestId("replica-banner")).toHaveCount(0);      // 正本は静か
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-promoted-${vp.name}`);
      await c.getByTestId("repl-notice-dismiss").click();
      await expect.poll(() => state.calls.some((x) => x.method === "DELETE" && x.path === "/replication/notice")).toBe(true);
      await expect(c.getByTestId("repl-notice")).toHaveCount(0);
      const noticed = page.waitForResponse((r) => r.url().includes("/diagnostics/notice"));
      await page.goto("/");
      await noticed;
      await expect(page.getByTestId("attention")).toHaveCount(0);
    });

    test("食い違い: 足さなかった件数と diverged の置き場・期限はエキスパートだけ", async ({ page }) => {
      await setup(page, "diverged");
      await openSetting(page, "peer");
      const c = card(page);
      await expect(c.getByTestId("repl-notice")).toContainText("足さない種類の変更 17 件");
      await expect(c.getByTestId("repl-merge")).toHaveCount(0);
      await expertOn(page);
      await openSetting(page, "peer");
      await expect(c.getByTestId("repl-report")).toContainText("足さなかった（足さない種類の変更） 17 件");
      await expect(c.getByTestId("repl-report")).toContainText("設定の食い違い");
      await expect(c.getByTestId("repl-diverged")).toContainText("replication/diverged-20261201T210000-000123");
      await expect(c.getByTestId("repl-diverged")).toContainText("に消えます");
      await expect(c.getByTestId("repl-epoch")).toHaveText("3");
      await expect(c.getByTestId("repl-expert-body")).toContainText("cluster_id");
      await expect(c.getByTestId("repl-expert-body")).toContainText("floor");
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-diverged-${vp.name}`);
    });

    test("相手に届かない: 要約と要対応・自動の昇格までの案内", async ({ page }) => {
      await setup(page, "unreachable");
      await openSetting(page, "peer");
      const c = card(page);
      await expect(c.getByTestId("repl-peer-reach")).toHaveText("届いていません");
      await expect(c.getByTestId("repl-unreachable")).toContainText("10 分続くと、この機械が自動で正本になります");
      await expect(c.getByTestId("repl-switch")).toBeDisabled();
      await expect(c.getByTestId("repl-notice")).toHaveCount(0);      // 要約と二重に出さない
      await page.goto("/");
      await page.getByTestId("attention").first().click();
      await expect(page.getByTestId("attention-item").filter({ hasText: "7 分届いていません" })).toBeVisible();
      await shot(page, `repl-unreachable-${vp.name}`);
    });

    test("止まったまま（突き合わせで負けた側）: 帯が書き込み停止を知らせる", async ({ page }) => {
      await setup(page, "yield");
      await page.goto("/");
      const banner = page.getByTestId("replica-banner");
      await expect(banner).toHaveAttribute("data-state", "yield");
      await expect(banner).toContainText("書き込みが止まっています");
      await openSetting(page, "peer");
      await expect(card(page).getByTestId("repl-progress")).toContainText("書き込みが止まっています");
      await expect(card(page).getByTestId("repl-switch")).toBeDisabled();
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-yield-${vp.name}`);
    });

    test("送り箱の失敗: エキスパートに出て、確かめて消せる", async ({ page }) => {
      const state = await setup(page, "outbox");
      await expertOn(page);
      await openSetting(page, "peer");
      const c = card(page);
      await expect(c.getByTestId("repl-failed-op")).toContainText("正本で消えた記事への操作");
      await expect(c.getByTestId("repl-outbox-expert")).toContainText("送れなかった 1 件");
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-outbox-${vp.name}`);
      await c.getByRole("button", { name: "確かめた・消す" }).click();
      await expect.poll(() => state.calls.some((x) => x.method === "DELETE" && x.path === "/replication/outbox/op-1")).toBe(true);
      await expect(c.getByTestId("repl-failed-op")).toHaveCount(0);
    });

    test("正本: 帯は出ず、写しの遅れを見せる。独立なら同期の欄も帯も出ない（静か）", async ({ page }) => {
      await setup(page, "primary");
      await page.goto("/");
      await expect(page.getByTestId("replica-banner")).toHaveCount(0);
      await openSetting(page, "peer");
      const c = card(page);
      await expect(c.getByTestId("repl-me")).toContainText("QNAP「qnap-nas」");
      await expect(c.getByTestId("repl-me-role")).toHaveText("正本");
      await expect(c.getByTestId("repl-peer")).toContainText("Linux「pc-dev」");
      await expect(c.getByTestId("repl-lag")).toContainText("写しの遅れ 12 件");
      await expect(c.getByTestId("repl-switch")).toBeEnabled();
      await c.getByTestId("repl-switch").click();
      await expect(page.getByTestId("repl-confirm-text")).toContainText("相手（Linux「pc-dev」）が正本になり");
      await shot(page, `repl-primary-${vp.name}`);
    });

    test("独立: 同期の欄も帯も要対応も出ない", async ({ page }) => {
      await setup(page, "none", true);
      await page.goto("/");
      await expect(page.getByTestId("replica-banner")).toHaveCount(0);
      await expect(page.getByTestId("attention")).toHaveCount(0);
      await openSetting(page, "peer");
      await expect(page.locator("#replication-sync")).toHaveCount(0);
      await expect(page.getByTestId("peer-pair-form")).toBeVisible();
    });
  });
}

test.describe("同期 ダーク", () => {
  for (const w of [320, 1280]) {
    test.use({ colorScheme: "dark" });
    test(`写しの欄と帯（${w}px・ダーク）`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: w < 768 ? 700 : 800 });
      await setup(page, "diverged");
      await openSetting(page, "peer");
      await expect(page.getByTestId("replica-banner")).toBeVisible();
      await expectNoHorizontalOverflow(page);
      await shot(page, `repl-dark-${w}`);
    });
  }
});
