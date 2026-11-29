/** 画面の共通の形（見出し・選ぶボタン・読み込み中・空・エラー・動き）。
 *  目的: (1) どのページも題（h1）が 1 つで、選ぶボタン（radio）と札が 44px 以上・横にはみ出さない（320・390・1280、ライト／ダーク）。
 *        (2) 読み込み中は骨組み（これから出る形）を見せ、読み込めなかったら「もう一度試す」でやり直せる。
 *        (3) 空の状態は、なぜ空か・次に何をするかを案内し、絞り込みが原因なら 1 回で外せる。
 *        (4) 動きを減らす設定でも、フェードと状態の点の明滅は残る（大きな動きだけをやめる）。
 *        (5) Things の種類の色は一覧と知識の地図で同じ・数値の変化は矢印つき（色だけに頼らない）。
 *  根拠: 利用者 2026-11-29「使いやすい UI/UX・見てて楽しくなるデザイン」。AGENTS.md「タップ 44px・320px・ライト／ダーク」。
 *        ControlDeck 2026-11-29「動きを全部止めると iPhone で一切動かない」（省電力で prefers-reduced-motion になる）。
 *        それまでは、選ぶボタンが 36〜40px・読み込み中は文字だけ・失敗してもやり直す手段が無かった。API は模擬。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, shot } from "./helpers";

const PAGES: [string, string, string][] = [
  ["analytics", "/analytics", "分析"], ["events", "/events", "イベント"], ["entities", "/entities", "Things"], ["watch", "/watch", "ウォッチ"],
  ["moc", "/moc", "主題の入口"], ["sources", "/sources", "取得先の管理"], ["diagnostics", "/diagnostics", "診断"], ["settings", "/settings", "設定"], ["map", "/map", "知識の地図"],
];

/** main の中の見えている選ぶボタン・札の高さの最小（px）。 */
const minTapHeight = (page: Page) => page.evaluate(() => {
  const els = [...document.querySelectorAll<HTMLElement>("[data-shell-main] [role=radio], [data-shell-main] [role=tab], [data-shell-main] a.nh-press, [data-shell-main] button.nh-press")];
  const hs = els.filter((el) => el.offsetParent !== null).map((el) => el.getBoundingClientRect().height);
  return hs.length ? Math.round(Math.min(...hs) * 10) / 10 : 44;      // 小数の誤差（43.99998）を丸める
});

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`共通の形 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("どのページも題が 1 つ・選ぶボタンは 44px 以上・はみ出さない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        for (const [name, path, title] of PAGES) {
          await page.goto(path);
          await expect(page.getByRole("heading", { level: 1 })).toHaveText(title);
          await expect(page.getByTestId("loading-rows")).toHaveCount(0);
          await expectNoHorizontalOverflow(page);
          expect(await minTapHeight(page), `${name}: 押せる所が 44px より低い`).toBeGreaterThanOrEqual(44);
          await shot(page, `look-${name}-${vp.name}-${scheme}`);
        }
        await page.goto("/");
        await expect(page.getByTestId("news-root")).toBeVisible();
        await shot(page, `look-news-${vp.name}-${scheme}`);
        await page.goto("/entities/2");
        await expect(page.getByRole("heading", { level: 1 })).toHaveText("Qwen 3.5");
        await expectNoHorizontalOverflow(page);
        await shot(page, `look-entity-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("読み込み中・空・エラー", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("読み込み中は骨組み、失敗したら「もう一度試す」でやり直せる", async ({ page }) => {
    await mockApi(page, newState());
    let fail = true;
    await page.route("**/api/v1/entities?*", async (route) => {
      if (!fail) return route.fallback();
      await new Promise((r) => setTimeout(r, 300));
      return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "見本の失敗" }) });
    });
    await page.goto("/entities");
    await expect(page.getByTestId("loading-rows")).toBeVisible();      // 文字だけでなく、これから出る形
    await expect(page.getByTestId("loading-rows")).toHaveAttribute("aria-busy", "true");
    const alert = page.getByTestId("entities-page").getByRole("alert");
    await expect(alert).toContainText("読み込めませんでした");
    await shot(page, "look-error-390");
    fail = false;
    await alert.getByRole("button", { name: "もう一度試す" }).click();
    await expect(page.getByTestId("entity-row")).toHaveCount(6);
    await expect(page.getByRole("alert")).toHaveCount(0);
  });

  test("空の状態: 絞り込みが原因なら案内と「条件をすべて外す」。ウォッチは次の一手を案内", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/entities");
    await page.getByLabel("Thingsを探す").fill("zzz");
    const empty = page.getByTestId("entities-empty");
    await expect(empty).toContainText("この条件に合うThingsはありません");
    await expect(empty.locator("svg")).toBeVisible();      // 絵つき
    await shot(page, "look-empty-entities-390");
    await empty.getByRole("button", { name: "条件をすべて外す" }).click();
    await expect(page.getByTestId("entity-row")).toHaveCount(6);
    await expect(page.getByLabel("Thingsを探す")).toHaveValue("");
    await page.goto("/watch");
    await expect(page.getByTestId("watch-empty")).toContainText("上で足してください");
    await shot(page, "look-empty-watch-390");
  });

  test("Things の一覧: 種類の色は地図と同じ・期間を選ぶと数が切り替わる・新しい動きに点が灯る", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/entities");
    const first = page.getByTestId("entity-row").first();
    await expect(first).toContainText("llama.cpp");
    await expect(first).toContainText("42");
    await expect(first.getByTestId("entity-fresh")).toBeVisible();      // 1 時間前に出た
    // 種類（ソフト）の色は、知識の地図の点の色（ライト #0f8f84）と同じ
    expect(await first.evaluate((el) => getComputedStyle(el).getPropertyValue("--tc").trim())).toBe("#0f8f84");
    await page.getByTestId("entity-days").getByRole("radio", { name: "7 日" }).click();
    await expect(page.getByTestId("entities-total")).toContainText("直近 7 日");
    await expect(page.getByTestId("entity-row").first()).toContainText("/ 42 件");
  });

  test("取得先の管理: 状態ごとの数を押すと、その状態で一覧を絞る（もう一度で外す）", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/sources");
    await expect(page.getByTestId("news-src-row").first()).toBeVisible();
    const all = await page.getByTestId("news-src-row").count();
    const tile = page.getByTestId("news-src-health-failing");
    const n = Number(await tile.locator("span").first().innerText());
    await tile.click();
    await expect(tile).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("news-src-row")).toHaveCount(n);
    await expect(page.getByTestId("news-src-status")).toHaveValue("failing");
    await tile.click();
    await expect(page.getByTestId("news-src-row")).toHaveCount(all);
  });

  test("分析: 数字の札に変化の向き（矢印つき）、ウォッチの数値にも", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/analytics");
    const delta = page.getByTestId("card-ratio").getByTestId("delta");
    await expect(delta).toHaveAttribute("data-dir", "up");      // ×1.24
    await expect(delta).toContainText("▲");
    await expect(delta).toContainText("24%");
    await page.goto("/watch");
    await page.getByTestId("watch-search").fill("llama");
    await page.getByTestId("watch-add-btn").first().click();
    await expect(page.getByTestId("watch-metrics").getByTestId("delta")).toHaveAttribute("data-dir", "up");
  });
});

test.describe("動き", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });
  const anim = (page: Page, sel: string) => page.locator(sel).first().evaluate((el) => { const cs = getComputedStyle(el); return { name: cs.animationName, ms: parseFloat(cs.animationDuration) * 1000 }; });

  test("ふつうは下から上がって現れる", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/events");
    await expect(page.getByTestId("event-row").first()).toBeVisible();
    expect((await anim(page, "[data-testid=events-page] > *")).name).toBe("nh-rise");
  });

  test.describe("動きを減らす設定", () => {
    test.use({ contextOptions: { reducedMotion: "reduce" } });
    test("移動はやめるが、フェードと状態の点の明滅は残る（全部は止めない）", async ({ page }) => {
      await mockApi(page, newState());
      await page.goto("/events");
      await expect(page.getByTestId("event-row").first()).toBeVisible();
      const enter = await anim(page, "[data-testid=events-page] > *");
      expect(enter.name).toBe("nh-fade");
      expect(enter.ms).toBeGreaterThanOrEqual(100);      // 0.01ms に潰していない
      await page.goto("/diagnostics");
      const dot = await anim(page, "[data-testid=diag-ok] .nh-live");
      expect(dot.name).toBe("nh-blink");
      expect(dot.ms).toBeGreaterThanOrEqual(1000);
    });
  });
});
