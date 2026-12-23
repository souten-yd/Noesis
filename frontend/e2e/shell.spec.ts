/** 画面の殻（段 1）: 案 A（メニュー）・案 B（下のタブ）・指に付いて出るメニュー・折りたためるサイドバー（PC）・要対応の印・ダーク / ライト・名前（ロゴは文字だけ）。
 *  目的: 行き先 9 → 5（今週・探す・知識・動き・設定。探すは段 4）にして、携帯は案 A（既定）か案 B を設定で切り替えられ、どの幅・どの色でもはみ出さず重ならないこと。
 *  根拠: docs/UI-REDESIGN.md 2.1・2.2・7 章 1（利用者の決定 2026-12-01）。案 A のとき下のタブが無いこと（2026-11 の決まり）は試験として残す。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, isDark, openSetting, shot, touchSession } from "./helpers";

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`殻 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("ニュースが開き、名前が文字で出て、はみ出さない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/");
        await expect(page.getByTestId("news-root")).toBeVisible();
        await expect(page.locator('[data-testid="brand"]:visible').first()).toHaveText("Noesis");
        expect(await isDark(page)).toBe(scheme === "dark");
        await expect(page.locator("img[alt='Noesis'], header img, aside img")).toHaveCount(0);      // ロゴは文字だけ
        await expectNoHorizontalOverflow(page);
        await shot(page, `shell-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("案 B（下のタブ）: タブが 5 つ。携帯は下の端に並び、PC では出ない。はみ出さない", async ({ page }) => {
        const state = newState();
        state.prefs.ui.nav_style = "tabs";
        await mockApi(page, state);
        await page.goto("/");
        await expect(page.getByTestId("news-root")).toBeVisible();
        const tabs = page.getByTestId("bottom-tabs");
        if (vp.width >= 768) {
          await expect(tabs).toBeHidden();      // PC は案に関係なく左の帯
          await expect(page.locator("[data-shell-sidebar]")).toBeVisible();
        } else {
          await expect(tabs.getByRole("link")).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
          const b = (await tabs.boundingBox())!;
          expect(b.y + b.height).toBeCloseTo(vp.height, 0);      // 下の端に接している（fixed ではなく、縦の flex の最後の段）
          expect(await tabs.evaluate((el) => getComputedStyle(el).position)).not.toBe("fixed");
          for (const h of await tabs.getByRole("link").evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) expect(h).toBeGreaterThanOrEqual(44);
          const main = (await page.locator("[data-shell-main]").boundingBox())!;
          expect(main.y + main.height).toBeLessThanOrEqual(b.y + 1);      // 主の領域とタブが重ならない
        }
        await expectNoHorizontalOverflow(page);
        await shot(page, `shell-tabs-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("携帯の ☰ メニュー（案 A）", () => {
  test.use({ viewport: { width: 320, height: 700 }, hasTouch: true });

  test("☰ で左から出て、5 つの行き先があり、選ぶと閉じる。下部ナビは無い", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    const drawer = page.getByTestId("nav-drawer");
    await expect(drawer).toHaveAttribute("inert", "");
    const menu = page.getByRole("button", { name: "メニューを開く" });
    await menu.click();
    await expect(drawer).not.toHaveAttribute("inert", "");
    await expect.poll(async () => (await drawer.boundingBox())?.x ?? -999).toBeGreaterThanOrEqual(-1);      // 左から出ている（動きが終わるまで待つ）
    const links = drawer.getByRole("link");
    await expect(links).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
    await shot(page, "drawer-320");
    // 案 A: 画面の下端に固定のナビ・下のタブが無い
    await expect(page.getByTestId("bottom-tabs")).toHaveCount(0);
    const bottomFixed = await page.evaluate(() => [...document.querySelectorAll("nav, footer")].filter((el) => {
      const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      return (cs.position === "fixed" || cs.position === "sticky") && r.bottom >= window.innerHeight - 2 && r.height > 0 && r.top > window.innerHeight / 2 && !el.closest("[data-testid=nav-drawer]");
    }).length);
    expect(bottomFixed).toBe(0);
    await page.keyboard.press("Escape");
    await expect(drawer).toHaveAttribute("inert", "");
    await menu.click();
    await drawer.getByRole("link", { name: "設定" }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(drawer).toHaveAttribute("inert", "");
    await expect(page.getByRole("heading", { name: "設定", level: 1 })).toBeVisible();
  });

  test("知識・動き・設定は、ページの上の選ぶ並び 1 つで中を切り替える（道は変わらない）", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/map");
    const sw = page.getByTestId("section-switch");
    await expect(sw.getByRole("link")).toHaveText(["地図", "物", "出来事", "主題の入口"]);
    await expect(sw.getByRole("link", { name: "地図" })).toHaveAttribute("aria-current", "page");
    await sw.getByRole("link", { name: "物" }).click();
    await expect(page).toHaveURL(/\/entities$/);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("物");
    await sw.getByRole("link", { name: "出来事" }).click();
    await expect(page).toHaveURL(/\/events$/);
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("出来事");
    await page.goto("/watch");
    await expect(page.getByTestId("section-switch").getByRole("link")).toHaveText(["見張り", "話題の動き", "掲示板"]);
    await page.getByTestId("section-switch").getByRole("link", { name: "話題の動き" }).click();
    await expect(page).toHaveURL(/\/analytics$/);
    await page.goto("/");
    await expect(page.getByTestId("section-switch")).toHaveCount(0);      // 今週には選ぶ並びが無い
  });

  test("テーマは設定で切り替えるとダークになり、読み直しても覚えている", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/settings");
    await page.getByRole("radio", { name: "ダーク" }).click();
    expect(await isDark(page)).toBe(true);
    await page.reload();
    expect(await isDark(page)).toBe(true);
    await page.getByRole("radio", { name: "ライト" }).click();
    expect(await isDark(page)).toBe(false);
  });

  // 目的: ログアウトを利用者の行のメニューへ移した（段 1）。メニューの中の 1 手で出られて、押すまで何も起きない。
  test("利用者の行のメニューにログアウトがある", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    await page.getByRole("button", { name: "メニューを開く" }).click();
    await expect(page.getByRole("button", { name: "ログアウト" })).toHaveCount(0);      // 最初から出ていない
    await page.getByRole("button", { name: "利用者のメニュー" }).click();
    await expect(page.getByRole("menuitem", { name: "ログアウト" })).toBeVisible();
    await shot(page, "user-menu-320");
  });
});

// 目的: メニューが指に付いて動き、離した位置と速さで開閉が決まること（半分を越えたら開く・途中で離すと戻る・速く払えば短くても開く・端 20px は始点にしない）。
// 根拠: docs/UI-REDESIGN.md 2.2（利用者 2026-11-24「閾値だけのフリックは不評」・Claude アプリの動き）。実機の指ではなく本物の touch イベントで確かめる。
test.describe("指に付いて出るメニュー", () => {
  test.use({ viewport: { width: 390, height: 800 }, hasTouch: true });
  const x0 = (page: import("@playwright/test").Page) => page.getByTestId("nav-drawer").evaluate((el) => el.getBoundingClientRect().x);

  test("右へ引くと指に付いて出る。途中で離すと戻り、半分を越えると開く", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    const drawer = page.getByTestId("nav-drawer");
    const t = await touchSession(page);
    // 100px 引いた間は、メニューの左端が指に付いて 100px 分だけ出ている
    await t.down(100, 500);
    await t.move(100, 500, 200, 500, 12, 40);
    const w = (await drawer.boundingBox())!.width;
    expect(await x0(page)).toBeCloseTo(-w + 100, -1);
    await shot(page, "drawer-dragging-390");
    await page.waitForTimeout(150);      // 指を止めてから離す（速さは 0）
    await t.up();
    await expect(drawer).toHaveAttribute("inert", "");      // 100/288 は半分に届かない → 戻る
    await expect.poll(() => x0(page)).toBeLessThanOrEqual(-w + 1);
    // 200px 引く（半分を越える）→ 開く
    await t.down(100, 500);
    await t.move(100, 500, 300, 500, 12, 40);
    await page.waitForTimeout(150);
    await t.up();
    await expect(drawer).not.toHaveAttribute("inert", "");
    await expect.poll(() => x0(page)).toBeCloseTo(0, 0);
  });

  test("短くても速く払えば開き、開いているメニューは左へ引いて閉じる", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    const drawer = page.getByTestId("nav-drawer");
    const t = await touchSession(page);
    await t.down(100, 500);
    await t.move(100, 500, 160, 500, 3, 0);      // 60px・待たずに払う
    await t.up();
    await expect(drawer).not.toHaveAttribute("inert", "");
    await t.down(250, 500);
    await t.move(250, 500, 40, 500, 12, 40);      // 210px 戻す（半分より多く閉じる）
    await page.waitForTimeout(150);
    await t.up();
    await expect(drawer).toHaveAttribute("inert", "");
  });

  test("左右の端 20px からは始めない。縦の動きでは何も起きない", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    const drawer = page.getByTestId("nav-drawer");
    const t = await touchSession(page);
    await t.down(8, 500);      // 端（iPhone の「戻る」と取り合う）
    await t.move(8, 500, 260, 500, 6, 0);
    await t.up();
    await expect(drawer).toHaveAttribute("inert", "");
    await t.down(120, 400);
    await t.move(120, 400, 128, 640, 6, 0);      // ほぼ縦
    await t.up();
    await expect(drawer).toHaveAttribute("inert", "");
  });
});

// 目的: 案 B を設定で選ぶと下のタブが出て、押すと移れて、読み直しても残る。メニュー（☰）と要対応の印は案 B でも残る。
test.describe("案 B（下のタブ）", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("設定の「移動の仕方」で切り替えると下のタブが出て、押すと移り、読み直しても残る。メニューも残る", async ({ page }) => {
    const state = newState({ diagProblems: true });
    await mockApi(page, state);
    await openSetting(page, "display");      // 移動の仕方は「文字の大きさ」の項目の画面
    await expect(page.getByTestId("bottom-tabs")).toHaveCount(0);      // 既定は案 A
    await page.getByTestId("nav-style").getByRole("radio", { name: "下のタブ" }).click();
    await expect.poll(() => state.prefs.ui.nav_style).toBe("tabs");
    const tabs = page.getByTestId("bottom-tabs");
    await expect(tabs.getByRole("link")).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
    await tabs.getByRole("link", { name: "知識" }).click();
    await expect(page).toHaveURL(/\/map$/);
    await expect(tabs.getByRole("link", { name: "知識" })).toHaveAttribute("aria-current", "page");
    await tabs.getByRole("link", { name: "動き" }).click();
    await expect(page).toHaveURL(/\/watch$/);
    await page.reload();
    await expect(page.getByTestId("bottom-tabs")).toBeVisible();      // 読み直しても残る
    await expect(page.getByTestId("attention")).toBeVisible();      // 要対応の印は上の行に残る
    await page.getByRole("button", { name: "メニューを開く" }).click();      // ☰ のメニューも残る
    await expect(page.getByTestId("nav-drawer").getByRole("link")).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
    await page.keyboard.press("Escape");
    await page.getByRole("link", { name: "設定" }).last().click();
    await page.getByTestId("setting-display").click();
    await page.getByTestId("nav-style").getByRole("radio", { name: "メニュー" }).click();
    await expect(page.getByTestId("bottom-tabs")).toHaveCount(0);      // 案 A へ戻せる
    expect(state.unhandled).toEqual([]);
  });

  // 目的: 下の Safe Area は --cd-safe-area-bottom の分だけ空け、WebView が短い状態では 0 にする（ControlDeck #434・#437 と同じ対処・docs 2.2）。
  test("下の Safe Area は変数の分だけ空き、殻は innerHeight に合う", async ({ page }) => {
    const state = newState();
    state.prefs.ui.nav_style = "tabs";
    await mockApi(page, state);
    await page.goto("/");
    const tabs = page.getByTestId("bottom-tabs");
    await expect(tabs).toBeVisible();
    expect(await page.evaluate(() => Math.round(document.getElementById("root")!.getBoundingClientRect().height) - window.innerHeight)).toBe(0);
    await page.evaluate(() => document.documentElement.style.setProperty("--cd-safe-area-bottom", "20px"));
    expect(await tabs.evaluate((el) => getComputedStyle(el).paddingBottom)).toBe("20px");
    const b = (await tabs.boundingBox())!;
    expect(b.y + b.height).toBeCloseTo(844, 0);      // 余白の分、タブは高くなるだけで切れない
  });

  test("ホーム画面のアプリで画面より短い WebView のときは、下の余白が 0", async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "standalone", { get: () => true });
      Object.defineProperty(window.screen, "height", { get: () => 932 });      // 画面は 932・viewport は 844（873/932 の不具合と同じ形）
      Object.defineProperty(window.screen, "width", { get: () => 430 });
    });
    const state = newState();
    state.prefs.ui.nav_style = "tabs";
    await mockApi(page, state);
    await page.goto("/");
    await expect(page.getByTestId("bottom-tabs")).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-short-webview", "");
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--cd-safe-area-bottom").trim())).toBe("0px");
  });
});

// 目的: 1 版のあいだ、エキスパートに「前のメニューに戻す」を置く（段 1 の戻し方）。切のときは出ない。
test.describe("前のメニューに戻す", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("エキスパートのときだけ出て、入れると 9 つのメニューに戻る", async ({ page }) => {
    await mockApi(page, newState());
    await openSetting(page, "display");
    await expect(page.getByTestId("legacy-menu")).toHaveCount(0);
    await expertOn(page);
    await openSetting(page, "display");
    await page.getByTestId("legacy-menu").check();
    await expect(page.getByTestId("section-switch")).toHaveCount(0);
    await page.getByRole("button", { name: "メニューを開く" }).click();
    await expect(page.getByTestId("nav-drawer").getByRole("link")).toHaveText(["ニュース", "分析", "出来事", "物", "見張り", "知識の地図", "取得先の管理", "診断", /^設定/]);
    await page.keyboard.press("Escape");
    await page.getByTestId("legacy-menu").uncheck();
    await page.getByRole("button", { name: "メニューを開く" }).click();
    await expect(page.getByTestId("nav-drawer").getByRole("link")).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
  });
});

test.describe("PC のサイドバー", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("☰ で折りたたみ・開き、読み直しても覚えている。携帯の上の行は出ない", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    const side = page.locator("[data-shell-sidebar]");
    await expect(side).toBeVisible();
    await expect(page.locator("[data-shell-topbar]")).toBeHidden();
    expect((await side.boundingBox())!.width).toBeGreaterThan(200);
    await page.getByRole("button", { name: "サイドバーを閉じる" }).click();
    await expect.poll(async () => (await side.boundingBox())!.width).toBeLessThan(80);
    await shot(page, "sidebar-collapsed-1280");
    await page.reload();
    await expect.poll(async () => (await side.boundingBox())!.width).toBeLessThan(80);
    await page.getByRole("button", { name: "サイドバーを開く" }).click();
    await expect.poll(async () => (await side.boundingBox())!.width).toBeGreaterThan(200);
    await expect(side.getByRole("link")).toHaveText(["今週", "探す", "知識", "動き", /^設定/]);
    await side.getByRole("link", { name: "設定" }).click();
    await page.getByTestId("section-switch").getByRole("link", { name: "取得先の管理" }).click();
    await expect(page).toHaveURL(/\/sources$/);
  });

  // 目的: PC の上の行（探す欄）の右に、要対応があるときだけ印を出す（0 件なら出さない）。メニューの「設定」の行と設定のいちばん上にも出る。
  test("要対応の印は右上・設定の行・設定の上に出る（無ければ出ない）", async ({ page }) => {
    await mockApi(page, newState({ noSkipped: true }));
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toBeVisible();
    await expect(page.getByTestId("attention")).toHaveCount(0);
    await expect(page.locator("[data-shell-pcbar]")).toBeVisible();      // PC の上の行には探す欄が常にある（段 4）。要対応の印だけ無い
    const bad = await page.context().newPage();
    await mockApi(bad, newState({ diagProblems: true, noSkipped: true }));
    await bad.setViewportSize({ width: 1280, height: 800 });
    await bad.goto("/");
    await expect(bad.getByTestId("attention")).toBeVisible();
    await expect(bad.locator("[data-shell-sidebar]").getByTestId("nav-attention")).toBeVisible();
    await expectNoHorizontalOverflow(bad);
    await shot(bad, "attention-pc-1280");
    await bad.goto("/settings");
    await expect(bad.getByTestId("attention-inline-item").first()).toContainText("止まった可能性");
  });
});
