/** 画面の軽量化と統廃合（2026-12-25・高速化の E 班）。
 *  目的: 軽くした所が元に戻らないこと（画面ごとの分割・使わない API を呼ばない・長い一覧を少しずつ描く・打っている間の問い合わせの間引きと取り消し・前の結果を残す）と、
 *        統廃合した所（1 つしか無い切り替え・2 か所にあったスイッチ・ルートマップの全体の表）が約束どおりであること。
 *  根拠: 利用者の依頼（2026-12-25）「無駄な処理をなくして極力軽量高効率、検索の効率化、高速化」「処理の統廃合」「画面は見直し」。
 *        実測（写しのデータ）: 入口の JS 756KB → 336KB・取得先の管理の要素 50,550 個 → 約 2,900 個・今週のホームの /news/home（初回 613ms）は使っていなかった。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { expertOn, openSetting } from "./helpers";

test.describe("画面の軽量化", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("今週のホームは、放送用の /news/home を呼ばず、分析と地図の描画の部品（echarts・sigma）も読まない。行き先の画面は手が空いたら先に読む", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    const scripts: string[] = [];
    page.on("request", (r) => { if (/\/assets\/.*\.js$/.test(new URL(r.url()).pathname)) scripts.push(new URL(r.url()).pathname); });
    await page.goto("/");
    await expect(page.getByTestId("week-home")).toBeVisible();
    await expect.poll(() => scripts.some((s) => /\/Find-/.test(s)), { message: "探すの画面を先読みする" }).toBe(true);
    expect(state.calls.some((c) => c.path === "/news/home"), "今週は /news/home を使わない").toBe(false);
    expect(scripts.filter((s) => /echarts|sigma|graphology/.test(s)), "開いていない画面の重い部品").toEqual([]);
    // 分野の並びは /news/channels から（/news/home が無くても新着の絞り込みに出る）
    await page.getByRole("tab", { name: "新着" }).click();
    await expect(page.getByRole("group", { name: "分野" }).getByRole("button").nth(1)).toBeVisible();
    expect(state.unhandled).toEqual([]);
  });

  test("古いデザイン（放送局）を選んでいるときは /news/home を読んで出す", async ({ page }) => {
    const state = newState();
    state.prefs.display.design = "broadcast";
    await mockApi(page, state);
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toHaveAttribute("data-design", "broadcast");
    await expect.poll(() => state.calls.some((c) => c.path === "/news/home")).toBe(true);
    await expect(page.locator(".nw-onair, [data-testid=onair]").first()).toBeVisible();
  });

  test("取得先の管理: 300 件あっても最初は 40 行だけ描き、下へ行くと続きが出る。数と絞り込みは全件に働く", async ({ page }) => {
    await mockApi(page, newState({ manySources: 300 }));
    await page.goto("/sources");
    await expect(page.getByTestId("news-src-row").first()).toBeVisible();
    await expect(page.getByTestId("news-src-row")).toHaveCount(40);
    await expect(page.getByTestId("news-sources-summary")).toContainText("全 303 件");
    await expect(page.getByTestId("news-src-count")).toContainText("303 件（先頭の 40 件を表示中）");
    await page.getByTestId("news-src-more").scrollIntoViewIfNeeded();      // 下の端が近づくと自動で足す
    await expect.poll(() => page.getByTestId("news-src-row").count()).toBeGreaterThan(40);
    // 絞り込みは描いていない行にも効く（最後の 1 件を名前で探す）
    await page.getByTestId("news-src-search").fill("量の見本 300");
    await expect(page.getByTestId("news-src-row")).toHaveCount(1);
    await expect(page.getByTestId("news-src-count")).toHaveText("1 件");
    // まとめての操作は、選んだときだけ出す
    await expect(page.getByTestId("news-bulk-enable")).toHaveCount(0);
    await page.getByTestId("news-pick-all").check();
    await expect(page.getByTestId("news-picked")).toHaveText("1 件を選択中");
    await expect(page.getByTestId("news-bulk-enable")).toBeEnabled();
  });

  test("探す: 語を打ち直すと、次の結果が届くまで前の結果を薄く残す（骨組みに戻さない）。途中の問い合わせは取り消す", async ({ page }) => {
    await mockApi(page, newState());
    const aborted: string[] = [];
    page.on("requestfailed", (r) => { if (r.failure()?.errorText.includes("ABORTED")) aborted.push(new URL(r.url()).search); });
    // 「Qwen」の物の検索だけ遅くする（遅いサーバーの代わり）
    await page.route(/\/api\/v1\/entities\?.*q=(Qwen|slow)/, async (route) => { await new Promise((r) => setTimeout(r, 1500)); await route.fallback().catch(() => undefined); });
    await page.goto("/find?q=llama");
    await expect(page.getByTestId("find-thing").first()).toBeVisible();
    await page.getByTestId("find-input").fill("slow");
    await expect(page).toHaveURL(/\/find\?q=slow/);
    const things = page.getByTestId("find-group-things");
    await expect(things).toHaveAttribute("data-stale", "true");
    await expect(things.getByTestId("find-thing").first()).toBeVisible();      // 前の結果が残っている
    await expect(things.getByTestId("loading-rows")).toHaveCount(0);
    // 届く前に打ち直す → 前の問い合わせは取り消される
    await page.getByTestId("find-input").fill("Qwen");
    await expect(page).toHaveURL(/\/find\?q=Qwen/);
    await expect.poll(() => aborted.some((s) => s.includes("q=slow"))).toBe(true);
    await expect(things).not.toHaveAttribute("data-stale", "true");      // 届いたら元の濃さ
  });

  test("見張り: 開いただけでは物の名前を引かない。打っている間は間引いて 1 回だけ引く", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/watch");
    await expect(page.getByTestId("watch-page")).toBeVisible();
    await page.waitForLoadState("networkidle");
    const n = () => state.calls.filter((c) => c.path === "/entities").length;
    expect(n()).toBe(0);
    await page.getByTestId("watch-search").pressSequentially("llama", { delay: 30 });
    await expect(page.getByTestId("watch-found")).toBeVisible();
    await expect(page.getByTestId("watch-add-btn").first()).toBeVisible();
    expect(n()).toBe(1);
  });
});

test.describe("画面の統廃合", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("設定の表示: 「動きを減らす」は表示の画面の 1 か所だけ。古いデザイン専用の項目はエキスパートのときだけ出す", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/settings");
    await expect(page.getByTestId("reduce-motion")).toHaveCount(0);
    await openSetting(page, "display");
    await expect(page.getByLabel("文字の大きさ")).toBeVisible();
    await expect(page.getByText("画像を出す")).toBeVisible();
    await expect(page.getByTestId("reduce-motion")).toHaveCount(1);
    await expect(page.getByText("テロップを出す")).toHaveCount(0);
    await expect(page.getByLabel("アクセント色")).toHaveCount(0);
    await expertOn(page);
    await openSetting(page, "display");
    await expect(page.getByText("テロップを出す")).toBeVisible();
    await expect(page.getByLabel("アクセント色")).toBeVisible();
    await expect(page.getByTestId("reduce-motion")).toHaveCount(1);
  });

  test("ルートマップ: 流れの段 × 通り道の表で全体が見え、行を押すとその段だけ・語で絞れる", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/diagnostics");
    await page.getByTestId("routemap-fold").locator("summary").click();
    const matrix = page.getByTestId("routemap-matrix");
    await expect(matrix).toContainText("抽出");
    await expect(matrix.getByRole("columnheader", { name: "外部への通信" })).toBeVisible();
    await expect(matrix.getByRole("row", { name: /同期（横）/ })).toContainText("1");      // 作成中 1
    await page.getByTestId("routemap-stage-extract").click();
    await expect(page.getByTestId("route-llm-openrouter")).toBeVisible();
    await expect(page.getByTestId("route-ui-auth")).toHaveCount(0);
    await page.getByTestId("routemap-stage-extract").click();      // もう一度で戻す
    await expect(page.getByTestId("route-ui-auth")).toBeVisible();
    await page.getByTestId("routemap-filter").fill("approval");      // 守りの名前で絞る
    await expect(page.getByTestId("route-peer-link")).toBeVisible();
    await expect(page.getByTestId("route-ui-auth")).toHaveCount(0);
  });

  test("診断: 直す画面が別にある知らせは、押すとそこへ行く", async ({ page }) => {
    await mockApi(page, newState({ diagProblems: true }));
    await page.goto("/diagnostics");
    await page.getByTestId("diag-problems").getByRole("link", { name: /取得が止まった可能性/ }).click();
    await expect(page).toHaveURL(/\/sources$/);
  });
});
