import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";

// 目的: 常駐を更新したあと、開いたままの画面（iPhone のホーム画面のアプリ）が古い版のまま壊れないこと。
// 根拠: 2026-12-01 利用者「推論 PC で動いていた Noesis が開かなくなった」。同じ日に常駐を 4 回作り直し、
// 古いファイルは消えていた。画面に戻ってきたとき新しい版なら読み直し、部品の読み込みに失敗したら 1 回だけ読み直す。

async function becomeVisible(page: import("@playwright/test").Page) {
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
}

test.describe("更新のあとの読み直し", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("戻ってきたとき入口のファイル名が変わっていれば読み直す。同じなら読み直さない", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "今週" }).first()).toBeVisible();
    let loads = 0;
    page.on("load", () => { loads += 1; });

    await becomeVisible(page);                       // 同じ版: 読み直さない
    await page.waitForTimeout(800);
    expect(loads).toBe(0);

    let served = false;
    await page.route((url) => url.pathname === "/", async (route) => {
      if (route.request().resourceType() !== "fetch") return route.fallback();
      served = true;
      const res = await route.fetch();
      const html = (await res.text()).replace(/\/assets\/index-[^"']+\.js/, "/assets/index-NEWER000.js");
      return route.fulfill({ response: res, body: html });
    });
    // 60 秒に 1 回の制限を越えるため、時計を進めてから戻ってくる
    await page.evaluate(() => { const now = Date.now; Date.now = () => now() + 120_000; });
    const reloaded = page.waitForEvent("load");
    await becomeVisible(page);
    await reloaded;
    expect(served).toBe(true);
  });

  test("文字を入れている間は、新しい版でも読み直さない", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/find");
    await page.route((url) => url.pathname === "/", async (route) => {
      if (route.request().resourceType() !== "fetch") return route.fallback();
      const res = await route.fetch();
      return route.fulfill({ response: res, body: (await res.text()).replace(/\/assets\/index-[^"']+\.js/, "/assets/index-NEWER000.js") });
    });
    let loads = 0;
    page.on("load", () => { loads += 1; });
    await page.getByTestId("find-input").first().click();
    await page.evaluate(() => { const now = Date.now; Date.now = () => now() + 120_000; });
    await becomeVisible(page);
    await page.waitForTimeout(800);
    expect(loads).toBe(0);
  });
});
