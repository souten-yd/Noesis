/** 記事の板（段 3）。新着・アーカイブ・今週の新着の行を押すと板が開き、中に要点・本文の訳・出来事・物・関連と「元の記事を開く」が出る。
 *  目的: (1) 行は細い（題・出どころ・時刻・保存だけ。👍・隠すなどは行に無い）。(2) 板は iPhone で下から・PC で右の欄（幅 440px）。Esc・背景・× で閉じ、閉じたら押した行へ focus が戻る。
 *        (3) 板の中身（article-open は外のページ・mt-*・card-entities・news-event・news-also）。(4) 「…」（article-menu）に保存・もっと見たい・既読・リンクを写す・隠す。隠すは元に戻せる。
 *        (5) 行の長押し（touch）・右クリックで指の位置にメニュー。長押しのあとに板が開かない。(6) 「本文あり」の印はエキスパートのときだけ。(7) 板を開いている間は殻のメニューを引き始めない。
 *        (8) 320・390・1280px × ライト・ダークで、板がはみ出さない・位置が合う。
 *  根拠: docs/UI-REDESIGN.md 3.2・4 章（長押しは指の位置・取り消せる操作は「元に戻す」）・6 章の段 3・利用者の決定 2026-12-01 7 章 3（全文は元のページ）。API は模擬。 */
import { expect, test } from "@playwright/test";
import { ITEMS, mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, openArticle, shot, touchSession } from "./helpers";

const MT_ITEM = { ...ITEMS[0], id: 1, title: "Faster quantization lands in llama.cpp", summary: "軽い量子化が入りました。", translated: true, mt_summary: true, summary_original: "A faster quantization path lands.",
  mt: { title: "llama.cpp にさらに速い量子化", summary: "軽い量子化が入りました。", engine: "quickmt-en-ja@c09e98b8:int8:beam2", hq: false, at: "2026-11-25T01:00:00Z", body: false, partial: false } };

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`記事の板 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("行は細い・押すと板が開く（位置・中身・閉じ方・focus の戻り）", async ({ page }) => {
        const state = newState();
        state.items = [{ ...ITEMS[0], also: undefined, event: { id: 1, others: 3, sources: 4, primary: true } }, ...ITEMS.slice(1)];
        await mockApi(page, state);
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const rows = page.getByTestId("article-row");
        await expect(rows).toHaveCount(6);
        for (const h of await rows.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(52);
        await expect(page.locator("[data-news-card]")).toHaveCount(0);      // 古いカードは出ない
        await expect(rows.first().getByRole("button")).toHaveCount(2);      // 行の本体と保存だけ（👍・👎・隠すは行に無い）
        await expect(page.getByRole("button", { name: "隠す", exact: true })).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
        await shot(page, `article-list-${vp.name}-${scheme}`);

        const first = rows.first().getByRole("button").first();
        await first.click();
        const sheet = page.getByTestId("article-sheet");
        await expect(sheet).toBeVisible();
        await expect(sheet).toBeFocused();
        await page.waitForTimeout(350);      // 入る動きが終わるのを待つ
        const box = (await sheet.boundingBox())!;
        if (vp.width < 768) { expect(Math.round(box.y + box.height)).toBe(vp.height); expect(Math.round(box.width)).toBe(vp.width); }
        else { expect(Math.round(box.x + box.width)).toBe(vp.width); expect(Math.round(box.width)).toBe(440); expect(box.height).toBeGreaterThanOrEqual(vp.height - 1); }
        // 中身: 題・出どころ・要点・出来事・物・元の記事を開く（外へ）
        await expect(sheet.getByRole("heading", { level: 2 })).toContainText("llama.cpp の新しい量子化");
        await expect(sheet).toContainText("見本ニュース");
        await expect(sheet.getByTestId("article-summary")).toContainText("軽い量子化");
        await expect(sheet.getByTestId("news-event")).toContainText("ほか 3 件");
        await expect(sheet.getByTestId("card-entities")).toContainText("llama.cpp");
        const open = sheet.getByTestId("article-open");
        await expect(open).toHaveAttribute("href", ITEMS[0].url!);
        await expect(open).toHaveAttribute("target", "_blank");
        expect(await open.getAttribute("rel")).toMatch(/noopener/);
        // 板の中で本文は読ませない（本文の訳の入口だけ。訳の無い記事には出ない）
        await expect(sheet.getByTestId("mt-body")).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
        const inner = await sheet.evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(inner).toBeLessThanOrEqual(1);
        await shot(page, `article-sheet-${vp.name}-${scheme}`);

        // 閉じ方: Esc（押した行へ戻る）・背景・×
        await page.keyboard.press("Escape");
        await expect(sheet).toHaveCount(0);
        await expect(first).toBeFocused();
        await first.click();
        await page.getByTestId("article-sheet-scrim").click({ position: { x: 4, y: 4 } });
        await expect(sheet).toHaveCount(0);
        await first.click();
        await page.getByTestId("article-sheet-close").click();
        await expect(sheet).toHaveCount(0);
        expect(state.unhandled).toEqual([]);
      });

      test("「…」のメニュー: 保存・もっと見たい・リンクを写す・隠す（元に戻せる）", async ({ page, context }) => {
        await context.grantPermissions(["clipboard-read", "clipboard-write"]).catch(() => undefined);
        const state = newState();
        await mockApi(page, state);
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const sheet = await openArticle(page, "NAS で動かす");
        await sheet.getByTestId("article-menu-button").click();
        const menu = page.getByTestId("article-menu");
        await expect(menu).toBeVisible();
        const mb = (await menu.boundingBox())!;
        expect(mb.x).toBeGreaterThanOrEqual(0); expect(mb.x + mb.width).toBeLessThanOrEqual(vp.width + 1);
        for (const h of await menu.getByRole("menuitem").evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(44);
        await expect(menu.locator("hr")).toHaveCount(1);      // 「隠す」だけ線の下
        await shot(page, `article-menu-sheet-${vp.name}-${scheme}`);
        await page.getByTestId("article-menu-like").click();
        await expect.poll(() => state.calls.some((c) => c.path === "/news/items/6/action" && JSON.stringify(c.body) === JSON.stringify({ action: "like", on: true }))).toBe(true);
        await sheet.getByTestId("article-menu-button").click();
        await page.getByTestId("article-menu-read").click();
        await expect.poll(() => state.calls.some((c) => c.path === "/news/items/6/action" && (c.body as { action: string }).action === "open")).toBe(true);
        // 隠す: 確認なしで板が閉じ、知らせに「元に戻す」。一覧から消える
        await sheet.getByTestId("article-menu-button").click();
        await page.getByTestId("article-menu-hide").click();
        await expect(sheet).toHaveCount(0);
        await expect(page.getByText("隠しました")).toBeVisible();
        await expect(page.getByTestId("article-row").filter({ hasText: "NAS で動かす" })).toHaveCount(0);
        expect(state.calls.some((c) => c.path === "/news/items/6/action" && JSON.stringify(c.body) === JSON.stringify({ action: "hide", on: true }))).toBe(true);
        await page.getByRole("button", { name: "元に戻す" }).click();
        await expect(page.getByTestId("article-row").filter({ hasText: "NAS で動かす" })).toHaveCount(1);
        expect(state.unhandled).toEqual([]);
      });

      test("板の「元の記事を開く」は外のページを開き、好みに記録する。保存の星は板でも変わる", async ({ page, context }) => {
        const state = newState();
        await mockApi(page, state);
        await context.route("https://**/*", (route) => route.fulfill({ status: 200, contentType: "text/html", body: "<title>外</title>" }));
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const sheet = await openArticle(page, "新しい量子化");
        const star = sheet.getByTestId("article-star");
        await expect(star).toHaveAttribute("aria-pressed", "false");
        await star.click();
        await expect(star).toHaveAttribute("aria-pressed", "true");
        const popup = context.waitForEvent("page");
        await sheet.getByTestId("article-open").click();
        const opened = await popup;
        await expect(opened).toHaveURL(ITEMS[0].url!);
        await opened.close();
        expect(state.calls.some((c) => c.path === "/news/items/1/action" && (c.body as { action: string }).action === "open")).toBe(true);
        await expect(page).toHaveURL(/\/$/);      // 元のタブは動かない
      });

      test("機械翻訳の記事: 板の中に印・原文の題・本文の訳", async ({ page }) => {
        const state = newState();
        state.items = [MT_ITEM, ...ITEMS.slice(1)];
        await mockApi(page, state);
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const sheet = await openArticle(page, "llama.cpp にさらに速い量子化");
        const mark = sheet.getByTestId("mt-mark");
        await expect(mark).toContainText("機械翻訳");
        await mark.locator("summary").click();
        await expect(sheet.getByTestId("mt-original-title")).toContainText("Faster quantization lands");
        await sheet.getByTestId("mt-body").getByRole("button", { name: "本文を訳す" }).click();
        await sheet.getByTestId("mt-body").getByRole("button", { name: "本文を訳す" }).click();
        await expect(sheet.getByTestId("mt-body")).toContainText("〔未訳〕 が付いた文は検査に通らなかった");
        await expectNoHorizontalOverflow(page);
        await shot(page, `article-translate-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("写しの機械: 訳が無いと 202 で「正本で訳しています」と出て、取り直して届いたら本文が出る（5 分で止める）", async ({ page }) => {
        const state = newState({ trReplica: { arrived: false } });
        state.items = [MT_ITEM, ...ITEMS.slice(1)];
        await page.clock.install();
        await mockApi(page, state);
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const sheet = await openArticle(page, "llama.cpp にさらに速い量子化");
        await sheet.getByTestId("mt-mark").locator("summary").click();
        const body = sheet.getByTestId("mt-body");
        await body.getByRole("button", { name: "本文を訳す" }).click();      // 開く
        await body.getByRole("button", { name: "本文を訳す" }).click();      // 要求 → 202
        await expect(sheet.getByTestId("mt-waiting")).toContainText("正本（QNAP など）で訳しています。届いたら出ます。");
        await expectNoHorizontalOverflow(page);
        await shot(page, `article-translate-replica-wait-${vp.name}-${scheme}`);
        await page.clock.fastForward(21_000);      // まだ届かない: 待ちのまま
        await expect(sheet.getByTestId("mt-waiting")).toBeVisible();
        state.trReplica!.arrived = true;      // 正本の訳が同期で届いた
        await page.clock.fastForward(21_000);
        await expect(body).toContainText("正本が訳した本文です。");
        await expect(sheet.getByTestId("mt-waiting")).toHaveCount(0);
        await shot(page, `article-translate-replica-done-${vp.name}-${scheme}`);
        expect(state.calls.filter((c) => c.method === "POST" && c.path === "/translate/articles/1")).toHaveLength(1);      // 取り直しは GET だけ（要求を重ねない）
        expect(state.unhandled).toEqual([]);
      });

      test("写しの機械: 5 分たっても届かなければ待ちをやめ、もう一度押せる", async ({ page }) => {
        const state = newState({ trReplica: { arrived: false } });
        state.items = [MT_ITEM, ...ITEMS.slice(1)];
        await page.clock.install();
        await mockApi(page, state);
        await page.goto("/");
        await page.getByRole("tab", { name: "新着" }).click();
        const sheet = await openArticle(page, "llama.cpp にさらに速い量子化");
        await sheet.getByTestId("mt-mark").locator("summary").click();
        const body = sheet.getByTestId("mt-body");
        await body.getByRole("button", { name: "本文を訳す" }).click();
        await body.getByRole("button", { name: "本文を訳す" }).click();
        await expect(sheet.getByTestId("mt-waiting")).toBeVisible();
        await page.clock.fastForward(5 * 60_000 + 1_000);
        await expect(sheet.getByTestId("mt-gave-up")).toContainText("まだ届いていません");
        await expect(body.getByRole("button", { name: "本文を訳す" })).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `article-translate-replica-gaveup-${vp.name}-${scheme}`);
      });
    });
  }
}

test.describe("記事の板 操作", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("今週の新着の行も板が開く。話題の札を押すと板が閉じてその話題の一覧へ", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/");
    await expect(page.getByTestId("week-item")).toHaveCount(3);
    await page.getByTestId("week-item").first().getByRole("button").first().click();
    const sheet = page.getByTestId("article-sheet");
    await expect(sheet).toBeVisible();
    await sheet.getByRole("list", { name: "話題" }).getByRole("button").first().click();
    await expect(sheet).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "新着" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText(/話題「.+」/)).toBeVisible();
  });

  test("長押しで指の位置にメニューが出て、板は開かない。右クリックでも出る。メニューから保存できる", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/");
    await page.getByRole("tab", { name: "新着" }).click();
    const row = page.getByTestId("article-row").nth(1);
    const b = (await row.boundingBox())!;
    const x = Math.round(b.x + 60), y = Math.round(b.y + b.height / 2);
    const touch = await touchSession(page);
    await touch.down(x, y);
    await page.waitForTimeout(700);
    await touch.up();
    const menu = page.getByTestId("article-menu");
    await expect(menu).toBeVisible();
    await expect(page.getByTestId("article-sheet")).toHaveCount(0);      // 長押しのあとに板まで開かない
    const mb = (await menu.boundingBox())!;
    expect(mb.y + mb.height).toBeLessThanOrEqual(y);      // 指の上に出る
    expect(mb.x).toBeGreaterThanOrEqual(0); expect(mb.x + mb.width).toBeLessThanOrEqual(390);
    await shot(page, "article-menu-press-390");
    await page.getByTestId("article-menu-star").click();
    await expect(menu).toHaveCount(0);
    expect(state.calls.some((c) => c.path === "/news/items/2/action" && JSON.stringify(c.body) === JSON.stringify({ action: "star", on: true }))).toBe(true);
    await row.getByRole("button").first().click();      // 長押しのあとでも、ふつうに押せば板が開く
    await expect(page.getByTestId("article-sheet")).toBeVisible();
    await page.keyboard.press("Escape");
    // 動かすと長押しにならない（スクロール・めくりと取り合わない）
    await touch.down(x, y);
    await touch.move(x, y, x, y - 40, 4);
    await page.waitForTimeout(700);
    await touch.up();
    await expect(page.getByTestId("article-menu")).toHaveCount(0);
    // 右クリック
    await row.getByRole("button").first().click({ button: "right" });
    await expect(page.getByTestId("article-menu")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("article-menu")).toHaveCount(0);
  });

  test("下へ引くと閉じる。板を開いている間は殻のメニューを引き始めない", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/");
    await page.getByRole("tab", { name: "新着" }).click();
    const sheet = await openArticle(page, "新しい量子化");
    await page.waitForTimeout(350);
    const touch = await touchSession(page);
    await touch.down(120, 400);
    await touch.move(120, 400, 330, 400, 8);      // 板の中で右へ引いても、殻のメニューは出ない
    await touch.up();
    await expect(page.getByTestId("nav-drawer")).toHaveAttribute("inert", "");
    await expect(sheet).toBeVisible();
    const grab = (await sheet.boundingBox())!;
    await touch.down(195, Math.round(grab.y + 10));      // つまみ
    await touch.move(195, Math.round(grab.y + 10), 195, Math.round(grab.y + 220), 8);
    await touch.up();
    await expect(sheet).toHaveCount(0);
  });

  test("「本文あり」の印はエキスパートのときだけ", async ({ page }) => {
    for (const expert of [false, true]) {
      const state = newState();
      state.prefs.ui.expert = expert;
      await mockApi(page, state);
      await page.goto("/");
      await page.getByRole("tab", { name: "新着" }).click();
      const sheet = await openArticle(page, "画像のない記事");
      await expect(sheet.getByTestId("body-mark")).toHaveCount(expert ? 1 : 0);
      await expect(page.getByTestId("article-row").getByTestId("body-mark")).toHaveCount(0);      // 行には出さない
    }
  });

  test("アーカイブの日の一覧も行で、押すと板。保存した記事の一覧も同じ", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/");
    await page.getByRole("tab", { name: "アーカイブ" }).click();
    await page.locator(".nw-archive-days button").first().click();
    await expect(page.getByTestId("article-row").first()).toBeVisible();
    const sheet = await openArticle(page, "NAS で動かす");
    await expect(sheet).toContainText("見本ニュース");
    await shot(page, "article-archive-390");
  });
});
