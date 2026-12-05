/** つまずきの台帳の画面。E2E の目的: 一覧が「再発の多い順・状態・直し方」で出ること、直し方が無いものは無いと書くこと、空のときの案内、
 *  320 と 1280・ライト／ダークではみ出さないこと。根拠: ControlDeck docs/PLAN-board-and-skills.md 段 2・AGENTS.md「実画面」。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, shot } from "./helpers";

const ITEMS = [
  { fingerprint: "fp-aaaa111", symptom: "ImportError: cannot import name N from app.board.outbox", etype: "ImportError", count: 9, episodes: 5, repeats: 4, after_fix: 1, status: "reopened", files: ["backend/app/board/outbox.py", "backend/tests/test_board.py"], first_at: "2026-11-20T10:00:00Z", last_at: "2026-12-04T09:00:00Z",
    fix: { commit: "0123456789ab", pr: "#939", how: "公開する名前を戻して再エクスポート", cause: "改名の取りこぼし", at: "2026-12-01T00:00:00Z" }, sources: { gate: 6, test: 3 } },
  { fingerprint: "fp-bbbb222", symptom: "揺れの新顔 N 件（tests triage で担当とメモを付ける）", etype: "gate", count: 3, episodes: 3, repeats: 2, after_fix: 0, status: "open", files: [], first_at: "2026-12-01T10:00:00Z", last_at: "2026-12-03T09:00:00Z", fix: null, sources: { gate: 3 } },
  { fingerprint: "fp-cccc333", symptom: "タイムアウト: 応答待ち N 秒を超えました", etype: "TimeoutError", count: 2, episodes: 1, repeats: 0, after_fix: 0, status: "resolved", files: ["backend/app/x.py"], first_at: "2026-12-01T10:00:00Z", last_at: "2026-12-01T10:05:00Z",
    fix: { commit: "", pr: "#900", how: "待ち時間を設定へ", cause: "" , at: "2026-12-02T00:00:00Z" }, sources: { test: 2 } },
];
const TOTALS = { pitfalls: 3, occurrences: 14, episodes: 9, repeats: 6, after_fix: 1, unresolved: 2, resolved: 1 };

async function mock(page: Page, items: unknown[]) {
  const state = newState({});
  await mockApi(page, state);
  await page.route("**/api/v1/board/pitfalls/overview**", (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items, totals: TOTALS }) }));
}

for (const vp of [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const) {
  for (const scheme of SCHEMES) {
    test.describe(`つまずき ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("一覧に再発・状態・直し方が出て、はみ出さない", async ({ page }) => {
        await mock(page, ITEMS);
        await page.goto("/pitfalls");
        await expect(page.getByTestId("pitfalls-page")).toBeVisible();
        await expect(page.getByTestId("pitfall-item")).toHaveCount(3);
        await expect(page.getByTestId("pitfall-repeats").first()).toContainText("再発 4 回");
        await expect(page.getByTestId("pitfall-fix").first()).toContainText("PR #939");
        await expect(page.getByTestId("pitfall-fix").first()).toContainText("直した後に 1 回");
        await expect(page.getByTestId("pitfall-fix").nth(1)).toContainText("記録がありません");
        await expect(page.getByTestId("pitfall-totals")).toContainText("再発の合計");
        await expectNoHorizontalOverflow(page);
        await shot(page, `pitfalls-${vp.name}-${scheme}`);
      });

      test("記録が無いときは案内が出る", async ({ page }) => {
        await mock(page, []);
        await page.goto("/pitfalls");
        await expect(page.getByTestId("pitfalls-empty")).toBeVisible();
        await expectNoHorizontalOverflow(page);
      });
    });
  }
}
