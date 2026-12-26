import { expect, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import path from "node:path";

export const VIEWPORTS = [
  { name: "320", width: 320, height: 700 },
  { name: "390", width: 390, height: 844 },
  { name: "1280", width: 1280, height: 800 },
] as const;
export const SCHEMES = ["light", "dark"] as const;

/** 撮影。test-results/shots/ と、NOESIS_SHOTS_DIR（あれば）の両方へ写す。
 *  現れる動き（下から上がる・フェード）の途中を撮らないよう、動きは終わりの状態にして撮る。 */
export async function shot(page: Page, name: string): Promise<void> {
  const file = `${name}.png`;
  const dirs = [path.join("test-results", "shots"), process.env.NOESIS_SHOTS_DIR ?? ""].filter(Boolean);
  for (const dir of dirs) {
    mkdirSync(dir, { recursive: true });
    await page.screenshot({ path: path.join(dir, file), fullPage: false, animations: "disabled" });
  }
}

/** 横にはみ出していないこと（320px で崩れていないか）。 */
export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const over = await page.evaluate(() => {
    const doc = document.documentElement;
    const main = document.querySelector("[data-shell-main]") as HTMLElement | null;
    return { page: doc.scrollWidth - doc.clientWidth, main: main ? main.scrollWidth - main.clientWidth : 0 };
  });
  expect(over.page, "ページが横にはみ出している").toBeLessThanOrEqual(1);
  expect(over.main, "main が横にはみ出している").toBeLessThanOrEqual(1);
}

export const isDark = (page: Page) => page.evaluate(() => document.documentElement.classList.contains("dark"));

/** 指（touch）の操作を本物の touch イベントで送る（Chrome DevTools Protocol）。Playwright の touchscreen は tap しかできないため、
 *  メニューを引く・途中で止める・離す、を試すのに使う。hasTouch: true の文脈で使う。 */
export async function touchSession(page: Page) {
  const cdp = await page.context().newCDPSession(page);
  const send = (type: "touchStart" | "touchMove" | "touchEnd", x?: number, y?: number) =>
    cdp.send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x: x!, y: y!, id: 1 }] });
  return {
    down: (x: number, y: number) => send("touchStart", x, y),
    /** (x0,y0) から (x1,y1) へ steps 回に分けて動かす。stepMs ずつ待つ（ゆっくり動かす）。 */
    async move(x0: number, y0: number, x1: number, y1: number, steps = 8, stepMs = 0) {
      for (let i = 1; i <= steps; i++) {
        await send("touchMove", x0 + ((x1 - x0) * i) / steps, y0 + ((y1 - y0) * i) / steps);
        if (stepMs) await page.waitForTimeout(stepMs);
      }
    },
    up: () => send("touchEnd"),
  };
}

/** 新着・アーカイブの記事の行を押して、記事の板（article-sheet）を開く。板の中に移った部品（物・出来事・翻訳）は、これで開いてから探す。 */
export async function openArticle(page: Page, text: string) {
  await page.getByTestId("article-row").filter({ hasText: text }).first().click();
  const sheet = page.getByTestId("article-sheet");
  await expect(sheet).toBeVisible();
  return sheet;
}

/** 設定の 1 項目の画面（/settings/<項目>）へ直接行き、画面が出るまで待つ（設計書 3.6）。カードの中身はその画面にある。 */
export async function openSetting(page: Page, item: string) {
  await page.goto(`/settings/${item}`);
  await expect(page.getByTestId(`setting-page-${item}`)).toBeVisible();
}

/** エキスパートモードを入にする（設定の一覧でスイッチを押す。あなたのアカウントに保存される）。
 *  ページを開き直すので、項目を開く前（openSetting の前）に呼ぶ。以前は各カードの「詳細（エキスパート）」を 1 つずつ開いていた。 */
export async function expertOn(page: Page) {
  await page.goto("/settings");
  const on = page.getByTestId("expert-mode").getByRole("radio", { name: "入" });
  await on.click();
  await expect(on).toHaveAttribute("aria-checked", "true");
  await expect(page.getByTestId("setting-listen")).toBeVisible();      // エキスパートの行が出るまで
}
