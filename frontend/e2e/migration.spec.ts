/** データの移行の画面。E2E の目的: 設定の「データの移行」で、書き出し（鍵を含める選択）・取り込み（検査の結果と「置き換わる」警告を見せ、確認の前には予約しない）・予約の状態と取り消しが、
 *  320 と 1280・ライト／ダークではみ出さず、管理者の操作が API へ正しく送られること。
 *  根拠: 2026-11-29 利用者の依頼（デスクトップの全データを QNAP へ移す）、docs/ARCHITECTURE.md 14.5、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`データの移行 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("書き出しは選んだ「鍵を含める」を送る", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await openSetting(page, "migration");
        const card = page.locator("section", { has: page.locator("#data-migration") });
        await card.scrollIntoViewIfNeeded();
        const keys = card.getByRole("checkbox", { name: /暗号化の鍵・秘密・API トークンを含める/ });
        await expect(keys).toBeChecked();      // 既定は含める（移した先でそのまま使える）
        await keys.uncheck();
        await shot(page, `migration-card-${vp.name}-${scheme}`);
        await expectNoHorizontalOverflow(page);
        await card.getByTestId("migration-export").click();
        await expect.poll(() => state.calls.some((c) => c.path === "/migration/export")).toBe(true);
        expect(state.calls.find((c) => c.path === "/migration/export")?.body).toEqual({ include_secrets: false });
      });

      test("取り込み: 検査の結果と置き換えの警告を見せ、確認するまで予約しない。予約は取り消せる", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await openSetting(page, "migration");
        const card = page.locator("section", { has: page.locator("#data-migration") });
        await card.scrollIntoViewIfNeeded();
        await card.locator('input[type="file"]').setInputFiles({ name: "x.tar.gz", mimeType: "application/gzip", buffer: Buffer.from("x") });
        const confirm = card.getByTestId("migration-confirm");
        await expect(confirm).toContainText("5,538");
        await expect(confirm).toContainText("退避して、このファイルの中身に置き換わります");
        await expectNoHorizontalOverflow(page);
        await shot(page, `migration-confirm-${vp.name}-${scheme}`);
        const stage = card.getByTestId("migration-stage");
        await expect(stage).toBeDisabled();
        expect(state.calls.some((c) => c.path === "/migration/stage")).toBe(false);
        await confirm.getByRole("checkbox").check();
        await stage.click();
        await expect(card.getByTestId("migration-pending")).toContainText("まだ置き換わっていません");
        await expect(card.getByTestId("migration-pending")).toContainText("App Center");
        await shot(page, `migration-pending-${vp.name}-${scheme}`);
        await card.getByRole("button", { name: "予約を取り消す" }).click();
        await expect(card.getByTestId("migration-pending")).toHaveCount(0);
      });
    });
  }
}
