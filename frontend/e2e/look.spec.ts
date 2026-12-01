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
  ["find", "/find", "探す"], ["analytics", "/analytics", "話題の動き"], ["events", "/events", "出来事"], ["entities", "/entities", "物"], ["watch", "/watch", "見張り"],
  ["moc", "/moc", "主題の入口"], ["sources", "/sources", "取得先の管理"], ["diagnostics", "/diagnostics", "診断"], ["settings", "/settings", "設定"], ["map", "/map", "知識の地図"],
];

/** main の中の見えている選ぶボタン・札の高さの最小（px）。細い帯（data-slim: 選ぶ並び・地図の型。利用者の指示 2026-12-01 で 36px 以下）は見た目が低く、押せる範囲は上下 4px ずつ広げてある（after）ので数えない。 */
const minTapHeight = (page: Page) => page.evaluate(() => {
  const els = [...document.querySelectorAll<HTMLElement>("[data-shell-main] [role=radio], [data-shell-main] [role=tab], [data-shell-main] a.nh-press, [data-shell-main] button.nh-press")].filter((el) => !el.closest("[data-slim]"));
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

/** 新しい部品（段 0 の土台: ListRow・Sheet・Menu・Attention・エキスパート・移動の仕方。見本は /parts）。
 *  目的: (1) 一覧の行は 52px 以上・板は携帯で下から・PC で右の欄・Esc で閉じて元の所へ focus が戻る。
 *        (2) メニューの行は 44px・画面の外へ出ない・危ない操作が赤で線の下・Esc で閉じる。
 *        (3) 要対応の印は、あるときだけ出て、押すと板に項目が並び、項目を押すとその画面へ行く（板は閉じる）。0 件なら何も出さない。
 *        (4) エキスパート・移動の仕方は /news/prefs の ui へ保存され、読み直しても残る。
 *  根拠: docs/UI-REDESIGN.md 5.4（部品）・2.3（エキスパート）・2.4（要対応）・6 の段 0。段 1 以降が全部この部品に乗るので、先に形を固定する。API は模擬。 */
for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`新しい部品 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("一覧の行・板・メニューの形と操作", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/parts");
        await expect(page.getByRole("heading", { level: 1 })).toHaveText("部品の見本");
        await expectNoHorizontalOverflow(page);
        const rows = page.getByTestId("parts-list").locator(".nh-row");
        await expect(rows).toHaveCount(3);
        for (const h of await rows.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(52);
        await page.getByTestId("parts-list").getByText("失敗している行").click();
        await expect(page.getByTestId("parts-picked")).toContainText("失敗");
        await shot(page, `parts-list-${vp.name}-${scheme}`);

        // 板: 携帯は下から（下端が画面の下）・PC は右の欄（右端が画面の右）。Esc で閉じ、押した所へ戻る
        const open = page.getByTestId("parts-sheet-open");
        await open.click();
        const sheet = page.getByTestId("sheet");
        await expect(sheet).toBeVisible();
        await expect(sheet).toBeFocused();
        await page.waitForTimeout(350);      // 入る動きが終わるのを待つ（位置を測る）
        const box = (await sheet.boundingBox())!;
        if (vp.width < 768) expect(Math.round(box.y + box.height)).toBe(vp.height);
        else { expect(Math.round(box.x + box.width)).toBe(vp.width); expect(box.height).toBeGreaterThanOrEqual(vp.height - 1); }
        await shot(page, `parts-sheet-${vp.name}-${scheme}`);
        await page.keyboard.press("Escape");
        await expect(sheet).toHaveCount(0);
        await expect(open).toBeFocused();
        await open.click();
        await page.getByTestId("sheet-scrim").click({ position: { x: 4, y: 4 } });      // 背景を押しても閉じる
        await expect(sheet).toHaveCount(0);

        // メニュー: 行 44px・画面の中・危ない操作は赤で線の下
        await page.getByTestId("menu-button").click();
        const menu = page.getByTestId("menu");
        await expect(menu).toBeVisible();
        const mb = (await menu.boundingBox())!;
        expect(mb.x).toBeGreaterThanOrEqual(0); expect(mb.x + mb.width).toBeLessThanOrEqual(vp.width + 1);
        for (const h of await menu.getByRole("menuitem").evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(44);
        const color = (id: string) => page.getByTestId(id).evaluate((el) => getComputedStyle(el).color);
        expect(await color("menu-hide")).not.toBe(await color("menu-save"));      // 危ない操作だけ赤（計算後の色の表記は環境で変わるので、ふつうの行との違いで見る）
        await expect(page.getByTestId("menu").locator("hr")).toHaveCount(1);      // 線で分ける
        await shot(page, `parts-menu-${vp.name}-${scheme}`);
        await page.keyboard.press("ArrowDown");
        await page.keyboard.press("Escape");
        await expect(menu).toHaveCount(0);
        await page.getByTestId("menu-button").click();
        await page.getByTestId("menu-copy").click();
        await expect(page.getByTestId("parts-picked")).toContainText("リンクを写す");
        await expect(menu).toHaveCount(0);
        expect(state.unhandled).toEqual([]);
      });

      test("要対応の印: 項目の板・押すとその画面へ", async ({ page }) => {
        const state = newState({ diagProblems: true });
        await mockApi(page, state);
        await page.goto("/parts");
        const attn = page.getByTestId("parts-attention");      // 見本の中の印（殻の上の行の印 attention とは別）
        await expect(attn).toBeVisible();
        expect(await attn.evaluate((el) => el.getBoundingClientRect().height)).toBe(32);
        await expect(attn).toContainText("要対応");
        await attn.click();
        const items = page.getByTestId("attention-item");
        await expect(page.getByTestId("attention-sheet")).toBeVisible();
        await expect(items.filter({ hasText: "取得が止まった可能性のある取得先が 1 件あります" })).toContainText("確認");      // 色だけでなく言葉でも
        await shot(page, `parts-attention-${vp.name}-${scheme}`);
        await items.filter({ hasText: "取得が止まった可能性" }).click();
        await expect(page).toHaveURL(/\/sources$/);      // 取得先の問題は取得先の管理へ
        await expect(page.getByTestId("attention-sheet")).toHaveCount(0);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("要対応の集め方・エキスパート・移動の仕方", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("何も無ければ印は出ない。承認待ち・移行・診断の知らせが集まり、赤・橙・青の順に並ぶ", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    // 取得を休んでいる取得先（模擬のデータにある）を空にして、「要対応が 0 件」の状態を作る
    await page.route("**/api/v1/news/sources", async (route) => route.request().method() === "GET"
      ? route.fulfill({ contentType: "application/json", body: JSON.stringify({ config: { sources: [] }, kinds: {}, reddit_key: false, limit: 100, sources: [], last: { finished: null, new: 0 }, running: false }) })
      : route.fallback());
    await page.goto("/parts");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("部品の見本");
    await page.waitForLoadState("networkidle");
    await expect(page.getByTestId("parts-attention")).toHaveCount(0);      // 0 件なら何も出さない
    state.link.pairing = { expires_at: new Date(Date.now() + 600_000).toISOString(), wrong: 0 };
    state.migPending = true;
    state.diagProblems = true;
    await page.reload();
    await page.getByTestId("parts-attention").click();
    const titles = await page.getByTestId("attention-item").allInnerTexts();
    expect(titles.length).toBeGreaterThanOrEqual(3);
    expect(titles.some((t) => t.includes("つなぐ相手の承認を待っています"))).toBe(true);
    expect(titles.some((t) => t.includes("データの移行が途中です"))).toBe(true);
    const rank = (t: string) => (t.includes("【失敗】") ? 0 : t.includes("【確認】") ? 1 : 2);
    expect(titles.map(rank)).toEqual([...titles.map(rank)].sort());      // 赤 → 橙 → 青
    expect(state.unhandled).toEqual([]);
  });

  test("エキスパート・移動の仕方は利用者ごとに /news/prefs の ui へ保存され、読み直しても残る", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/parts");
    const expert = page.getByTestId("parts-expert");
    await expect(expert.getByRole("radio", { name: "切" })).toHaveAttribute("aria-checked", "true");      // 既定は切
    await expect(page.getByTestId("parts-nav").getByRole("radio", { name: "メニュー" })).toHaveAttribute("aria-checked", "true");      // 既定はメニュー
    await expert.getByRole("radio", { name: "入" }).click();
    await page.getByTestId("parts-nav").getByRole("radio", { name: "下のタブ" }).click();
    await expect.poll(() => state.prefs.ui).toEqual({ expert: true, nav_style: "tabs" });
    expect(state.prefs.display.design).toBe("week");      // 保存で display・taste を壊さない
    await page.reload();
    await expect(page.getByTestId("parts-expert").getByRole("radio", { name: "入" })).toHaveAttribute("aria-checked", "true");
    await expect(page.getByTestId("parts-nav").getByRole("radio", { name: "下のタブ" })).toHaveAttribute("aria-checked", "true");
    expect(state.unhandled).toEqual([]);
  });
});
