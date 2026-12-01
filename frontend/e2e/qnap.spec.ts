/** QNAP の機械（QnapAssistant）の設定画面と、診断の「QNAP の機械の負荷」の E2E。
 *  目的: つなぐ（住所＋ペアリング番号）→ 状態（つながっている・QNAP の版・最後の同期）→「更新を確かめる」→ 確認つきで更新 → 更新中の表示 → エキスパート（記録の状態・モデル・履歴）→ つなぎを解く（確認つき）と、
 *  診断の負荷の要約（今日の CPU・メモリ）・詳細・JSON の書き出しが、320 と 1280・ライト／ダークではみ出さず、操作が API へ正しく送られること（更新は confirm=true つきの 1 回だけ）。
 *  根拠: 2026-11-30 利用者「QNAP の更新を外部から操作できるように。推論 PC からデータ取得や同期も。負荷計測やその結果の計測も」。AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」「UI は普段使うものだけ・詳細はエキスパート」。 */
import { expect, test } from "@playwright/test";
import { QNAP_PAIRED, mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`QNAP の機械 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("つなぐ → 更新を確かめる → 確認して更新 → エキスパート → つなぎを解く", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);      // QNAP の機械はエキスパートの項目。細かい欄（記録・モデル・履歴）もエキスパートのときだけ
        await openSetting(page, "qnap");
        const card = page.locator("section", { has: page.locator("#qnap-machine") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("qnap-pair-form")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-form-${vp.name}-${scheme}`);
        await expect(card.getByRole("button", { name: "つなぐ", exact: true })).toBeDisabled();
        await card.getByTestId("qnap-url").fill("http://qnap.example.test:11435");
        await card.getByTestId("qnap-code").fill("482913");
        await card.getByRole("button", { name: "つなぐ", exact: true }).click();
        await expect(card.getByTestId("qnap-state")).toContainText("つながっています");
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/qnap/pair")?.body).toMatchObject({ url: "http://qnap.example.test:11435", code: "482913" });
        await expect(card.getByTestId("qnap-last")).toContainText("v0.6.0");
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-status-${vp.name}-${scheme}`);
        await card.getByRole("button", { name: "更新を確かめる" }).click();
        await expect(card.getByTestId("qnap-update-go")).toContainText("v0.7.0");
        await card.getByTestId("qnap-update-go").click();
        await expect(page.getByTestId("qnap-confirm")).toBeVisible();
        expect(state.calls.some((c) => c.method === "POST" && c.path === "/qnap/update")).toBe(false);      // 確認の前には送らない
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-confirm-${vp.name}-${scheme}`);
        await page.getByTestId("qnap-confirm").getByRole("button", { name: "更新する" }).click();
        await expect(card.getByTestId("qnap-updating")).toContainText("Downloading");
        expect(state.calls.filter((c) => c.method === "POST" && c.path === "/qnap/update")).toHaveLength(1);
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/qnap/update")?.body).toMatchObject({ confirm: true });
        await expect(card.getByTestId("qnap-expert")).toBeVisible();
        await expect(card.getByTestId("qnap-recorder")).toContainText("まとめ書き 60 分ごと");
        await expect(card.getByTestId("qnap-models")).toContainText("gemma-4-e2b.gguf");
        await expect(card.getByTestId("qnap-history")).toContainText("ConnectError");
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-expert-${vp.name}-${scheme}`);
        await card.getByRole("button", { name: "つなぎを解く" }).click();
        await page.getByTestId("qnap-confirm").getByRole("button", { name: "解く" }).click();
        await expect(card.getByTestId("qnap-pair-form")).toBeVisible();
      });

      test("診断に QNAP の機械の負荷（要約→詳細）が出る", async ({ page }) => {
        const state = newState({ qnap: structuredClone(QNAP_PAIRED) });
        await mockApi(page, state);
        await page.goto("/diagnostics");
        const card = page.locator("section", { has: page.locator("#diag-qnap-load") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("qnap-load-line")).toContainText("CPU 平均 4.1%");
        await expect(card.getByTestId("qnap-load-cpu")).toBeVisible();
        await expect(card.getByTestId("qnap-load-daily")).toHaveCount(0);      // 詳細はエキスパートのときだけ
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-load-${vp.name}-${scheme}`);
        await expertOn(page);
        await page.goto("/diagnostics");
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("qnap-load-daily")).toBeVisible();
        await expect(card.getByTestId("qnap-load-export")).toHaveAttribute("href", "/api/v1/qnap/load/export");
        await expectNoHorizontalOverflow(page);
      });

      test("つないでいなければ診断に QNAP の負荷は出ない", async ({ page }) => {
        await mockApi(page, newState());
        await page.goto("/diagnostics");
        await expect(page.getByTestId("diag-page")).toBeVisible();
        await expect(page.locator("#diag-qnap-load")).toHaveCount(0);
      });
    });
  }
}

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`QNAP のベンチマーク ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("住所だけで測る（鍵なし）→ 測定中 → 前回の結果 → エキスパート（設定・比較の表・取得）", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await openSetting(page, "qnap");
        const card = page.locator("section", { has: page.locator("#qnap-bench") });
        await card.scrollIntoViewIfNeeded();
        await expect(card.getByTestId("bench-address-form")).toBeVisible();      // ペアリングしていなくても住所だけで始められる
        await expectNoHorizontalOverflow(page);
        await card.getByTestId("bench-url").fill("http://qnap.example.test:11435");
        await card.getByRole("button", { name: "住所を決める" }).click();
        await expect(card.getByTestId("bench-last")).toContainText("gemma-4-E2B-it-Q4_K_M.gguf");
        await expect(card.getByTestId("bench-status")).toContainText("3.2 tok/s");
        await shot(page, `qnap-bench-idle-${vp.name}-${scheme}`);
        await card.getByTestId("bench-go").click();
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/qnap/bench")?.body).toMatchObject({ model: "", sets: ["short", "summary"], articles: 3 });
        await expect(card.getByTestId("bench-running")).toContainText("2/5");
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-bench-running-${vp.name}-${scheme}`);
        await expect(card.getByTestId("bench-last")).toContainText("完了", { timeout: 15000 });
        await expect(card.getByTestId("bench-status")).toContainText("4.4 tok/s");
        await expect(card.getByTestId("bench-expert")).toBeVisible();
        await card.getByTestId("bench-threads").fill("2");
        await card.getByTestId("bench-mtp").selectOption("mtp-gemma-4-E2B-it.gguf");
        await card.getByTestId("bench-set-translate").check();
        await card.getByRole("button", { name: "この設定で測る" }).click();
        const body = state.calls.filter((c) => c.method === "POST" && c.path === "/qnap/bench").at(-1)?.body as { settings: Record<string, unknown>; sets: string[] };
        expect(body.settings).toMatchObject({ threads: 2, spec_draft_model: "mtp-gemma-4-E2B-it.gguf", thinking: false });
        expect(body.sets).toContain("translate");
        await expect(card.getByTestId("bench-table")).toContainText("前の測定");
        await card.getByRole("button", { name: "前の測定" }).click();
        await expect(card.getByTestId("bench-detail")).toContainText("短い仕事");
        await expect(card.getByRole("button", { name: "取得する" })).toBeDisabled();
        await card.getByTestId("bench-hf-url").fill("https://huggingface.co/x/y/resolve/main/m.gguf");
        await card.getByTestId("bench-hf-name").fill("m.gguf");
        await card.getByTestId("bench-hf-sha").fill("a".repeat(64));
        await card.getByRole("button", { name: "取得する" }).click();
        expect(state.calls.find((c) => c.method === "POST" && c.path === "/qnap/bench/download")?.body).toMatchObject({ filename: "m.gguf", sha256: "a".repeat(64) });
        await expectNoHorizontalOverflow(page);
        await shot(page, `qnap-bench-expert-${vp.name}-${scheme}`);
      });
    });
  }
}
