/** PC の配置（docs/design-pc-layout.md）。
 *  目的: (1) 全部の画面が 320・390・1280・1700・1920px で横にはみ出さない（前後を比べる撮影もここで撮る）。
 *        (2) 今週: PC では分野のカードを横送りにせず全部見せる（切れない・矢印なし）。要点（全体の 3 行）は開かなくても読め、今朝｜今週を切り替えられ、
 *            全文と出典を板で読める。AI のまとめと見出しの一覧（AI なし）は印と形が違う。携帯は横送りのまま。
 *        (3) 出来事・物: 1280px 以上は一覧と 1 件の 2 列。一覧の絞り込みは 1 件を開いても残る。j / k で前後へ。h1 は 1 つ。携帯は 1 列のまま。
 *        (4) 「/」で上の検索欄へ。探すは PC で記事と物・資料が横に並ぶ。
 *  根拠: 利用者 2026-12-04「前画面はモバイルに最適化されたが、PC 向けにも並行して最適化して」「PC 版で画像のように半分切れてて、右側にまとめが出てるのが、
 *        PC に最適化されていないことがまるわかり」「まとめをいい感じにして」「まとめが、カードに入っていれば、なんなら不要かもしれない」。API は模擬（架空のデータだけ）。 */
import { expect, test, type Page } from "@playwright/test";
import { DIGEST_DAILY, mockApi, newState } from "./mock";
import { expectNoHorizontalOverflow, shot } from "./helpers";

const WIDTHS = [
  { name: "320", width: 320, height: 700 },
  { name: "390", width: 390, height: 844 },
  { name: "1280", width: 1280, height: 800 },
  { name: "1700", width: 1700, height: 1000 },
  { name: "1920", width: 1920, height: 1080 },
] as const;
const PAGES: [string, string][] = [
  ["news", "/"], ["find", "/find?q=llama"], ["analytics", "/analytics"], ["events", "/events"], ["event", "/events/1"], ["watch", "/watch"],
  ["entities", "/entities"], ["entity", "/entities/2"], ["map", "/map"], ["moc", "/moc"], ["sources", "/sources"], ["diagnostics", "/diagnostics"],
  ["parts", "/parts"], ["settings", "/settings"],
];

for (const vp of WIDTHS) {
  test.describe(`PC の配置 撮影 ${vp.name}px`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height }, hasTouch: vp.width < 768 });
    test("全部の画面を撮る・はみ出さない", async ({ page }) => {
      test.setTimeout(120_000);
      const state = newState();
      await mockApi(page, state);
      for (const [name, path] of PAGES) {
        await page.goto(path);
        await expect(page.locator("[data-shell-main]")).toBeVisible();
        await expect(page.getByTestId("loading-rows")).toHaveCount(0);
        await page.waitForTimeout(400);      // グラフ・地図の描き始めを待つ（撮影のため）
        await expectNoHorizontalOverflow(page);
        await shot(page, `pc-${name}-${vp.name}`);
      }
      expect(state.unhandled).toEqual([]);
    });
  });
}

/** 要素が、横に切れずに主の領域の中に入っているか。 */
const insideMain = (page: Page, testId: string) => page.evaluate((id) => {
  const main = document.querySelector("[data-shell-main]")!.getBoundingClientRect();
  return [...document.querySelectorAll(`[data-testid="${id}"]`)].every((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.left >= main.left - 1 && r.right <= main.right + 1; });
}, testId);

for (const width of [1280, 1700, 1920]) {
  test.describe(`今週 PC ${width}px`, () => {
    test.use({ viewport: { width, height: 1000 } });

    test("分野のカードは切れずに全部見える・矢印なし。要点は 3 行・切り替え・全文と出典", async ({ page }) => {
      const state = newState();
      await mockApi(page, state);
      await page.goto("/");
      await expect(page.getByTestId("week-home")).toHaveAttribute("data-layout", "wide");
      const st = page.getByTestId("station");
      await expect(st).toHaveAttribute("data-layout", "grid");
      await expect(st.getByTestId("station-card")).toHaveCount(3);
      await expect(st.getByRole("button", { name: "次のカード" })).toHaveCount(0);
      expect(await insideMain(page, "station-card"), "カードが横に切れている").toBe(true);
      expect(await insideMain(page, "station-flow")).toBe(true);
      // 今週の流れの 1 行は 70 字を超えない（段の幅 ÷ 字の大きさ）
      const perLine = await st.locator(".nw-st-flow").evaluate((el) => {
        const cs = getComputedStyle(el);
        const gap = parseFloat(cs.columnGap) || 0, want = parseFloat(cs.columnWidth) || el.clientWidth, most = Number(cs.columnCount) || 1;
        const cols = Math.max(1, Math.min(most, Math.floor((el.clientWidth + gap) / (want + gap))));
        return (el.clientWidth - gap * (cols - 1)) / cols / parseFloat(cs.fontSize);
      });
      expect(perLine).toBeLessThanOrEqual(70);
      // 要点: 開かなくても 3 行が全文で読める。出典の番号は元の記事へのリンク
      const brief = page.getByTestId("digests");
      await expect(brief).toHaveAttribute("data-kind", "ai");
      await expect(brief.getByTestId("digest-ai")).toBeVisible();
      await expect(brief.getByTestId("brief-lines").locator("li")).toHaveCount(3);
      await expect(brief.getByTestId("brief-lines")).toContainText("新しい量子化が公開され、軽いモデルが動かしやすくなった");
      await expect(brief.getByRole("link", { name: "[1]" })).toHaveAttribute("href", "https://news.example.test/a/1");
      await brief.getByTestId("brief-weekly").click();
      await expect(brief).toHaveAttribute("data-period", "weekly");
      await expect(brief.getByTestId("brief-lines").locator("li")).toHaveCount(3);
      await expectNoHorizontalOverflow(page);
      // 全文と出典は板で
      await brief.getByTestId("brief-full").click();
      const sheet = page.getByTestId("brief-sheet");
      await expect(sheet).toContainText("今週のまとめ");
      await expect(sheet.getByTestId("digest-topic").first()).toBeVisible();
      await sheet.getByText(/出典（2 件）/).click();
      await expect(sheet.getByRole("link", { name: "llama.cpp の新しい量子化が入りました" })).toBeVisible();
      await shot(page, `pc-brief-sheet-${width}`);
      await page.keyboard.press("Escape");
      await expect(sheet).toHaveCount(0);
      await st.getByRole("tab", { name: "暗号資産" }).click();
      await expect(st.getByTestId("station-card")).toHaveCount(1);
      expect(await insideMain(page, "station-card")).toBe(true);
      expect(state.unhandled).toEqual([]);
    });
  });
}

test.describe("今週の要点: 見出しの一覧（AI なし）・携帯", () => {
  test("AI なしのときは印が変わり、記事の題が元の記事へのリンクになる（PC）", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockApi(page, newState());
    const plain = { ...DIGEST_DAILY, fallback: true, model: "", body: "## AI・LLM\n- llama.cpp の新しい量子化が入りました（見本ニュース） [1]\n- NAS で動かす小さなサーバー（見本ニュース） [2]" };
    await page.route("**/api/v1/news/digests", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ latest: { daily: plain, weekly: null }, digests: [plain] }) }));
    await page.goto("/");
    const brief = page.getByTestId("digests");
    await expect(brief).toHaveAttribute("data-kind", "headlines");
    await expect(brief.getByTestId("digest-fallback")).toHaveText("見出しの一覧（AI なし）");
    await expect(brief.getByTestId("digest-ai")).toHaveCount(0);
    await expect(brief.getByTestId("brief-lines")).toHaveCount(0);
    await expect(brief.getByTestId("brief-headlines").getByRole("link").first()).toHaveAttribute("href", "https://news.example.test/a/1");
    await shot(page, "pc-brief-headlines-1280");
    await brief.getByTestId("brief-weekly").click();
    await expect(brief).toHaveAttribute("data-kind", "none");
    await expect(brief).toContainText("まだ作られていません");
  });

  test("携帯は要点が一番上・分野のカードは指でめくる形のまま", async ({ browser }) => {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
    const page = await ctx.newPage();
    await mockApi(page, newState());
    await page.goto("/");
    await expect(page.getByTestId("week-home")).toHaveAttribute("data-layout", "narrow");
    await expect(page.getByTestId("brief-lines").locator("li")).toHaveCount(3);
    await expect(page.getByTestId("station")).not.toHaveAttribute("data-layout", "grid");
    await expect(page.getByTestId("station").getByRole("button", { name: "次のカード", includeHidden: true })).toHaveCount(1);
    const order = await page.evaluate(() => document.querySelector('[data-testid="digests"]')!.getBoundingClientRect().top < document.querySelector('[data-testid="station"]')!.getBoundingClientRect().top);
    expect(order).toBe(true);
    await page.getByTestId("brief-full").click();
    await expect(page.getByTestId("brief-sheet").getByTestId("digest-three")).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await shot(page, "pc-brief-sheet-390");
    await ctx.close();
  });
});

test.describe("一覧と詳細の 2 列（1280px 以上）", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("出来事: 一覧と 1 件が並ぶ・絞り込みが残る・j / k で前後・h1 は 1 つ", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/events");
    await expect(page.getByTestId("split-view")).toBeVisible();
    await expect(page.getByTestId("split-empty")).toBeVisible();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("出来事");
    await page.getByTestId("event-days").getByRole("radio", { name: "7 日" }).click();
    await page.getByTestId("event-link").first().click();
    await expect(page).toHaveURL(/\/events\/1$/);
    await expect(page.getByTestId("split-detail").getByTestId("event-page")).toBeVisible();
    await expect(page.getByTestId("split-list").getByTestId("events-page")).toBeVisible();
    await expect(page.getByTestId("event-days").getByRole("radio", { name: "7 日" })).toHaveAttribute("aria-checked", "true");      // 一覧は作り直されない
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
    await expect(page.getByTestId("event-link").first()).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("link", { name: /イベントの一覧/ })).toHaveCount(0);
    await page.keyboard.press("j");
    await expect(page).toHaveURL(/\/events\/2$/);
    await page.keyboard.press("k");
    await expect(page).toHaveURL(/\/events\/1$/);
    await expectNoHorizontalOverflow(page);
    expect(state.unhandled).toEqual([]);
  });

  test("物: 一覧と 1 件が並ぶ。「/」で検索欄へ", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/entities");
    await expect(page.getByTestId("split-empty")).toBeVisible();
    await page.getByTestId("entity-row").filter({ hasText: "Qwen 3.5" }).click();
    await expect(page.getByTestId("split-detail").getByTestId("entity-name")).toHaveText("Qwen 3.5");
    await expect(page.getByTestId("split-list").getByTestId("entity-row")).toHaveCount(6);
    await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
    await page.locator("body").click({ position: { x: 700, y: 400 } });
    await page.keyboard.press("/");
    await expect(page.getByTestId("top-search")).toBeFocused();
    await page.keyboard.type("a/b");      // 入力中の「/」は文字
    await expect(page.getByTestId("top-search")).toHaveValue("a/b");
  });

  test("探す: 記事の右に物と資料が並ぶ", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/find?q=llama");
    const a = await page.getByTestId("find-group-articles").boundingBox();
    const t = await page.getByTestId("find-group-things").boundingBox();
    expect(t!.x).toBeGreaterThan(a!.x + a!.width - 1);
    await page.getByTestId("find-kind").getByRole("radio", { name: "記事" }).click();
    await expect(page.getByTestId("find-group-things")).toHaveCount(0);
    await expectNoHorizontalOverflow(page);
  });
});

test.describe("一覧と詳細: 携帯は 1 列のまま", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  test("1 件のページに一覧は出ない・戻るリンクがある", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/events/1");
    await expect(page.getByTestId("event-page")).toBeVisible();
    await expect(page.getByTestId("split-view")).toHaveCount(0);
    await expect(page.getByTestId("events-page")).toHaveCount(0);
    await expect(page.getByRole("link", { name: /イベントの一覧/ })).toBeVisible();
  });
});
