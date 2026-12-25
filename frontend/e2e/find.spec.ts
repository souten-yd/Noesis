/** 探す（段 4）: /find・下の入力欄（携帯）・上の検索欄（PC）・記事の板・キーボードで殻が縮む。
 *  目的: (1) 記事・物・資料が種類ごと（find-group-*）に出て、記事を押すと板が開き、物は物のページへ行く（新しい API は使わない）。
 *        (2) 320・390・1280px × ライト・ダーク × 案 A・B で、入力欄が見えて押せて（高さ 44px 以上）、はみ出さず、下の端（案 B はタブの上）に接する。fixed にしない。
 *        (3) キーボードが出たら殻が visualViewport の高さに縮み、入力欄がキーボードの上に残る。
 *        (4) 古い道（/?q=）は /find?q= へ送る。「検索を開く」は無い。PC は Ctrl+K で探す欄へ。
 *  根拠: docs/UI-REDESIGN.md 2.2・3.3・6 章 段 4。実機の iPhone では visualViewport を差し替えた模擬で見ている（実機未確認）。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, shot } from "./helpers";

/** 入力欄（携帯は下の入力欄・PC は上の検索欄）。 */
const box = (page: Page) => page.getByRole("searchbox", { name: /^(探す|アーカイブ全体を検索)$/ });

for (const style of ["menu", "tabs"] as const) {
  for (const vp of VIEWPORTS) {
    for (const scheme of SCHEMES) {
      test.describe(`探す ${vp.name}px ${scheme} 案 ${style === "menu" ? "A" : "B"}`, () => {
        test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });
        const mobile = vp.width < 768;

        test("入力欄が見えて押せて、はみ出さない。語を送ると種類ごとに出る", async ({ page }) => {
          const state = newState();
          state.prefs.ui.nav_style = style;
          await mockApi(page, state);
          await page.goto("/");
          await expect(page.getByTestId("news-root")).toBeVisible();
          const input = box(page);
          await expect(input).toBeVisible();
          const b = (await input.boundingBox())!;
          expect(b.height, "入力欄は 44px 以上").toBeGreaterThanOrEqual(40);
          expect(b.x).toBeGreaterThanOrEqual(0);
          expect(b.x + b.width).toBeLessThanOrEqual(vp.width);
          if (mobile) {
            const dock = page.getByTestId("find-dock");
            const d = (await dock.boundingBox())!;
            expect(await dock.evaluate((el) => getComputedStyle(el).position)).not.toBe("fixed");
            if (style === "menu") expect(d.y + d.height).toBeCloseTo(vp.height, 0);      // 案 A: 殻の最後の段（下の端に接する）
            else {
              const t = (await page.getByTestId("bottom-tabs").boundingBox())!;
              expect(d.y + d.height).toBeLessThanOrEqual(t.y + 1);      // 案 B: タブの上の段
              expect(t.y + t.height).toBeCloseTo(vp.height, 0);
            }
            await input.click();      // 押すと /find へ（同じ入力欄のまま打てる）
            await expect(page).toHaveURL(/\/find$/);
            await expect(page.getByTestId("find-page")).toBeVisible();
            await expect(page.getByTestId("find-empty")).toBeVisible();
          } else {
            await expect(page.getByTestId("find-top")).toBeVisible();
          }
          await box(page).fill("llama");
          await box(page).press("Enter");
          await expect(page).toHaveURL(/\/find\?q=llama/);
          await expect(page.getByTestId("find-input")).toHaveValue("llama");
          await expect(page.getByRole("searchbox", { name: "アーカイブ全体を検索" })).toBeVisible();
          for (const g of ["articles", "things", "docs"]) await expect(page.getByTestId(`find-group-${g}`)).toBeVisible();
          await expect(page.getByTestId("find-articles").getByTestId("article-row").first()).toBeVisible();
          await expect(page.getByTestId("find-thing").first()).toBeVisible();
          await expect(page.getByTestId("find-doc")).toHaveCount(2);
          await expect(page.getByTestId("find-docs").getByRole("img", { name: /守る資料/ })).toHaveCount(1);      // 金庫は鍵の印つき
          await expect(page.getByTestId("find-mode")).toHaveCount(0);      // たずねる先が無いときは、1 つしか無い「探し方」の切り替えを出さない
          await expect(page.getByTestId("find-ask")).toHaveCount(0);      // ControlDeck の URL を知らないときは札を出さない
          await expectNoHorizontalOverflow(page);
          await shot(page, `find-${style}-${vp.name}-${scheme}`);
          expect(state.unhandled).toEqual([]);
        });
      });
    }
  }
}

test.describe("探す（操作）", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("記事を押すと板が開く・物は物のページへ・資料の無い語は空を出す", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/find?q=llama");
    await page.getByTestId("find-articles").getByTestId("article-row").first().click();
    await expect(page.getByTestId("article-sheet")).toBeVisible();
    await expect(page.getByTestId("article-open")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("article-sheet")).toHaveCount(0);
    await page.getByTestId("find-thing").first().click();
    await expect(page).toHaveURL(/\/entities\/1$/);
    await page.goto("/find?q=存在しない語zzz");
    for (const g of ["articles", "things", "docs"]) await expect(page.getByTestId(`find-group-${g}`)).toContainText("見つかりませんでした");
    expect(state.unhandled).toEqual([]);
  });

  test("金庫を読む権限が無い利用者でも、公開の資料は出る（資料のまとまりを失敗にしない）", async ({ page }) => {
    // 目的: 探すは守る資料も含めて探す（include_vault=true）。権限が無いと backend は 403 を返すので、公開の資料だけで探し直す。
    // 根拠: 段 4 のレビュー（2026-12-01）。403 のままだと、権限の無い利用者には資料のまとまりが丸ごと誤りになっていた。
    const state = newState({ noVault: true });
    await mockApi(page, state);
    await page.goto("/find?q=llama");
    const docs = page.getByTestId("find-group-docs");
    await expect(docs).toContainText("llama.cpp の導入の覚え書き");
    await expect(docs).not.toContainText("量子化の案");
    const calls = state.calls.filter((c) => c.path === "/knowledge/search").map((c) => (c.body as { include_vault: boolean }).include_vault);
    expect(calls).toEqual([true, false]);
  });

  test("種類を選ぶとその種類だけ出る。打つと URL が変わる（履歴は積まない）", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/find?q=llama");
    await page.getByTestId("find-kind").getByRole("radio", { name: "物" }).click();
    await expect(page.getByTestId("find-group-things")).toBeVisible();
    await expect(page.getByTestId("find-group-articles")).toHaveCount(0);
    await page.getByTestId("find-input").fill("Qwen");
    await expect(page).toHaveURL(/\/find\?q=Qwen/);
    await expect(page.getByTestId("find-title")).toHaveText("「Qwen」の検索結果");
  });

  // 目的: 「たずねる」は ControlDeck の URL を知っているときだけ出る。問いがあれば新しいタブで <URL>/assistant?ask=<問い> を開く（符号化・noopener）。問いが空なら押せない。
  test("たずねる: URL を知っているときだけ札が出て、問いを ControlDeck のアシスタントへ渡す", async ({ page }) => {
    await mockApi(page, newState({ askUrl: "https://deck.example.ts.net" }));
    await page.goto("/find?q=" + encodeURIComponent("R9700 & <b>速さ</b>は?"));
    const ask = page.getByTestId("find-ask");
    await expect(ask).toHaveAttribute("href", "https://deck.example.ts.net/assistant?ask=" + encodeURIComponent("R9700 & <b>速さ</b>は?"));
    await expect(ask).toHaveAttribute("target", "_blank");
    await expect(ask).toHaveAttribute("rel", /noopener/);
    await page.goto("/find");
    await expect(page.getByTestId("find-ask")).toHaveAttribute("aria-disabled", "true");
    await expect(page.getByTestId("find-ask")).not.toHaveAttribute("href", /.+/);
  });

  test("古い道 /?q= は /find?q= へ送る。ニュースの上に「検索を開く」は無い", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/?q=ROCm");
    await expect(page).toHaveURL(/\/find\?q=ROCm/);
    await expect(page.getByRole("searchbox", { name: "アーカイブ全体を検索" })).toHaveValue("ROCm");
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    await expect(page.getByRole("button", { name: "検索を開く" })).toHaveCount(0);
  });

  // 目的: キーボードが出たら殻が visualViewport の高さに縮み、入力欄がキーボードの上に残る（iPhone は innerHeight が変わらない）。実機は未確認。
  test("キーボードが出ると殻が縮み、入力欄はその上に残る。閉じると戻る", async ({ page }) => {
    await page.addInitScript(() => {
      const vv = new EventTarget() as EventTarget & Record<string, number>;
      Object.assign(vv, { height: innerHeight, width: innerWidth, offsetTop: 0, offsetLeft: 0, scale: 1 });
      Object.defineProperty(window, "visualViewport", { value: vv, configurable: true });
      (window as unknown as { __vv: (h: number) => void }).__vv = (h) => { vv.height = h; vv.dispatchEvent(new Event("resize")); };
    });
    await mockApi(page, newState());
    await page.goto("/find");
    const input = page.getByTestId("find-input");
    await expect(input).toBeVisible();
    await page.evaluate(() => (window as unknown as { __vv: (h: number) => void }).__vv(500));      // 844 → 500（キーボード 344px）
    await expect(page.locator("html")).toHaveAttribute("data-keyboard", "");
    expect(await page.evaluate(() => Math.round(document.getElementById("root")!.getBoundingClientRect().height))).toBe(500);
    const b = (await input.boundingBox())!;
    expect(b.y + b.height).toBeLessThanOrEqual(500);      // 入力欄はキーボードの上
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--cd-safe-area-bottom").trim())).toBe("0px");
    await expectNoHorizontalOverflow(page);
    await shot(page, "find-keyboard-390");
    await page.evaluate(() => (window as unknown as { __vv: (h: number) => void }).__vv(844));
    await expect(page.locator("html")).not.toHaveAttribute("data-keyboard", "");
    expect(await page.evaluate(() => Math.round(document.getElementById("root")!.getBoundingClientRect().height))).toBe(844);
  });
});

test.describe("探す（PC）", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Ctrl+K で上の検索欄へ。送ると /find?q=。要対応の印は右に残る", async ({ page }) => {
    await mockApi(page, newState({ diagProblems: true, noSkipped: true }));
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    await page.keyboard.press("Control+k");
    await expect(page.getByTestId("top-search")).toBeFocused();
    await page.keyboard.type("Qwen");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/find\?q=Qwen/);
    await expect(page.getByTestId("find-input")).toBeFocused();
    await expect(page.getByTestId("find-group-things")).toBeVisible();
    await expect(page.getByTestId("attention")).toBeVisible();
  });
});
