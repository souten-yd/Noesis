/** 国会図書館のデータの取り除き（取得先の管理 → connector → 国会図書館のカードの詳細）の E2E。
 *  目的: ①国会図書館の 2 枚のカードの詳細にだけ「この取得先のデータを消す」が出る ②見積りの件数が出る ③名前を入れるまで「消す」が押せない
 *  ④消すと進み具合が出て完了になる・POST の body に dry_run=false と confirm:"ndl" が入る ⑤320 と 1280・ライト／ダークではみ出さない。
 *  根拠: 2026-12-12 利用者「国会図書館のデータは削除してよい」・司令塔の指示（画面の中の確認・名前の入力・進み具合）、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`ndl purge ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("国会図書館のカードだけに出る・見積り・名前の確認・進み具合・完了", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources");
        await page.getByTestId("news-tab-connector").click();
        const other = page.locator('[data-testid="connector-row"][data-id="openalex"]');
        await other.getByTestId("connector-open").click();
        await expect(other.getByTestId("purge-section")).toHaveCount(0);
        const cat = page.locator('[data-testid="connector-row"][data-id="ndl_catalog"]');
        await expect(cat.getByTestId("purge-section")).toHaveCount(0);      // 詳細を開くまでは隠れている
        await cat.getByTestId("connector-open").click();
        await expect(cat.getByTestId("purge-section")).toBeVisible();
        const row = page.locator('[data-testid="connector-row"][data-id="ndl_text"]');
        await row.getByTestId("connector-open").click();
        const sec = row.getByTestId("purge-section");
        await sec.scrollIntoViewIfNeeded();
        await expect(sec.getByTestId("purge-run")).toHaveCount(0);      // 見積りの前は消せない
        await sec.getByTestId("purge-estimate").click();
        const plan = sec.getByTestId("purge-plan");
        await expect(plan).toContainText("28,602");
        await expect(plan).toContainText("60");
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/connectors/ndl/purge")?.body).toEqual({ dry_run: true });
        const run = sec.getByTestId("purge-run");
        await expect(run).toBeDisabled();
        await sec.getByTestId("purge-name").fill("国会");
        await expect(run).toBeDisabled();
        await sec.getByTestId("purge-name").fill("国会図書館");
        await expect(run).toBeEnabled();
        await expectNoHorizontalOverflow(page);
        await shot(page, `ndl-purge-plan-${vp.name}-${scheme}`);
        await run.click();
        await expect.poll(() => state.calls.filter((c) => c.method === "POST" && c.path === "/connectors/ndl/purge").map((c) => c.body)).toContainEqual({ dry_run: false, confirm: "ndl" });
        const status = sec.getByTestId("purge-status");
        await expect(status).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `ndl-purge-running-${vp.name}-${scheme}`);
        await expect(status).toHaveAttribute("data-state", "done", { timeout: 15_000 });
        await expect(status).toContainText("完了");
        await expect(sec.getByTestId("purge-bar-books")).toContainText("28,602 / 28,602");
        await expectNoHorizontalOverflow(page);
        await shot(page, `ndl-purge-done-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}
