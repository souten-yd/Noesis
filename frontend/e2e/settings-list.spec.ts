/** 設定の一覧（普段／エキスパート）と、項目の画面（/settings/<項目>）の E2E（画面の作り直し 段 6）。
 *  目的: 設定を「普段」と「エキスパート」の 2 段にし、行を押すと項目の画面へ行けて、戻れること。普段の行は 12 行ほどで、エキスパートを入にしたときだけ細かい行が増えること。
 *  320・390・1280px × ライト・ダーク × エキスパート切・入で、横にはみ出さないこと。
 *  根拠: docs/UI-REDESIGN.md 2.3（エキスパート）・3.6（設定）・6 章の段 6・利用者の決定（2026-12-01）。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

const NORMAL_ROWS = ["channels", "sources", "taste", "translate", "display", "ai", "link", "peer", "rest", "archive", "backup", "update", "diagnostics"];
const EXPERT_ROWS = ["listen", "qnap", "shards", "migration", "map"];

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`設定の一覧 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("エキスパート切: 普段の行だけ。はみ出さない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/settings");
        await expect(page.getByTestId("settings-list")).toBeVisible();
        for (const id of NORMAL_ROWS) await expect(page.getByTestId(`setting-${id}`)).toBeVisible();
        for (const id of EXPERT_ROWS) await expect(page.getByTestId(`setting-${id}`)).toHaveCount(0);
        // 普段の行は 5 つのまとまりに 12 行。色とエキスパートは上の「すぐ変える」
        await expect(page.locator('[data-testid^="settings-group-"] .nh-row')).toHaveCount(NORMAL_ROWS.length);
        await expect(page.getByRole("radiogroup", { name: "テーマ" })).toBeVisible();
        await expect(page.getByTestId("expert-mode").getByRole("radio", { name: "切" })).toHaveAttribute("aria-checked", "true");
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-list-off-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("エキスパート入: 細かい行が出る。押すと項目の画面へ行き、戻れる", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        for (const id of [...NORMAL_ROWS, ...EXPERT_ROWS]) await expect(page.getByTestId(`setting-${id}`)).toBeVisible();
        await expect(page.locator('[data-testid^="settings-group-"] .nh-row')).toHaveCount(NORMAL_ROWS.length + EXPERT_ROWS.length);
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-list-on-${vp.name}-${scheme}`);
        // 行を押す → 項目の画面（見出しと戻る）→ 戻る → 一覧
        await page.getByTestId("setting-ai").click();
        await expect(page).toHaveURL(/\/settings\/ai$/);
        await expect(page.getByTestId("setting-title")).toHaveText("AI");
        await expect(page.getByTestId("key-status")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-item-ai-${vp.name}-${scheme}`);
        await page.getByRole("link", { name: "設定", exact: true }).filter({ hasText: "←" }).click();
        await expect(page.getByTestId("settings-list")).toBeVisible();
        // 診断・取得先へ行く行
        await page.getByTestId("setting-diagnostics").click();
        await expect(page.getByTestId("diag-page")).toBeVisible();
      });

      test("エキスパートが切でも、道を直接開けば項目の画面は開く（要対応から来るため）", async ({ page }) => {
        await mockApi(page, newState());
        await openSetting(page, "migration");
        await expect(page.getByTestId("setting-title")).toHaveText("データの移行");
        await expect(page.locator("#data-migration")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-item-migration-${vp.name}-${scheme}`);
      });
    });
  }
}

test.describe("設定の道", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  // 目的: 設定の組み替え（5 まとまり）の後も、前の道が全部、同じ中身か近い場所に着くこと。要対応・古い控えから来ても迷子にしない。知らない項目は一覧へ。
  // 根拠: 2026-12-26 利用者「設定の統廃合と整理整頓」。前の道は items.tsx の MOVED と今の項目の id。
  test("前の道が全部、正しい場所に着く", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    const cases: [string, RegExp, string][] = [
      ["/settings#app-update", /\/settings\/update$/, "#app-update"],
      ["/settings/display", /\/settings\/display$/, "#news-display"],
      ["/settings/channels", /\/settings\/channels$/, "#news-channels"],
      ["/settings/sources", /\/sources$/, "[data-testid=news-sources-page]"],
      ["/settings/taste", /\/settings\/taste$/, "#news-taste"],
      ["/settings/translate", /\/settings\/translate$/, "[data-testid=setting-page-translate]"],
      ["/settings/ai", /\/settings\/ai$/, "#ai-main"],
      ["/settings/key", /\/settings\/ai#news-key$/, "#news-key"],
      ["/settings/llm", /\/settings\/ai#news-llm$/, "#news-llm"],
      ["/settings/budget", /\/settings\/ai#news-budget$/, "#news-budget"],
      ["/settings/analysis", /\/settings\/ai#news-analysis$/, "#news-analysis"],
      ["/settings/measure", /\/settings\/ai#news-measure$/, "#news-measure"],
      ["/settings/assistant", /\/settings\/ai$/, "#ai-main"],
      ["/settings/link", /\/settings\/link$/, "#link-controldeck"],
      ["/settings/peer", /\/settings\/peer$/, "#peer-follow"],
      ["/settings/listen", /\/settings\/listen$/, "#news-listen"],
      ["/settings/qnap", /\/settings\/qnap$/, "[data-testid=setting-page-qnap]"],
      ["/settings/backup", /\/settings\/backup$/, "[data-testid=setting-page-backup]"],
      ["/settings/schedule", /\/sources\?tab=schedule$/, "#news-update"],
      ["/settings/body", /\/sources\?tab=body$/, "#news-body"],
      ["/settings/kinds", /\/sources\?tab=kinds$/, "#news-kinds"],
      ["/settings/connectors", /\/sources\?tab=connector$/, "[data-testid=connectors-panel]"],
      ["/settings/rest", /\/settings\/rest$/, "#news-rest"],
      ["/settings/archive", /\/settings\/archive$/, "#news-storage"],
      ["/settings/shards", /\/settings\/shards$/, "#knowledge-shards"],
      ["/settings/migration", /\/settings\/migration$/, "#data-migration"],
      ["/settings/update", /\/settings\/update$/, "#app-update"],
      ["/settings/diagnostics", /\/diagnostics$/, "[data-testid=diag-page]"],
      ["/settings/map", /\/settings\/map$/, "#news-map"],
      ["/settings/nothing-here", /\/settings$/, "[data-testid=settings-list]"],
    ];
    for (const [from, to, shown] of cases) {
      await page.goto(from);
      await expect(page, from).toHaveURL(to);
      await expect(page.locator(shown).first(), from).toBeVisible();
    }
  });

  // 目的: 「前のメニューに戻す」を消した後、端末に前の設定が残っている利用者でも新しいメニューで開くこと。効かない欄（ホームの記事の数・フィードの間隔）は出さないが、保存の値は残す。
  // 根拠: 2026-12-26 設定の組み替え（読み手の無い欄を消す。保存の形は変えない）。
  test("前のメニューの控えがあっても新しいメニュー。消した欄は無く、保存の値は残る", async ({ page }) => {
    const state = newState();
    state.prefs.ui.expert = true;
    await page.addInitScript(() => localStorage.setItem("nh-legacy-menu", "1"));
    await mockApi(page, state);
    await page.goto("/settings/display");
    await expect(page.getByTestId("section-switch")).toBeVisible();
    await expect(page.getByTestId("legacy-menu")).toHaveCount(0);
    await expect(page.getByLabel("ホームに出す記事の数")).toHaveCount(0);
    await page.goto("/sources?tab=schedule");
    await expect(page.getByLabel("取得の間隔")).toBeVisible();
    await expect(page.getByLabel("ホームのフィードの更新の間隔")).toHaveCount(0);
    // まとめの時刻は「動く時間」へ移した。取得先の画面には値と行き先だけ
    await expect(page.getByTestId("digest-times")).toContainText("日刊");
    await expect(page.getByLabel("日刊の時刻")).toHaveCount(0);
    await page.getByRole("link", { name: "動く時間で変える" }).click();
    await expect(page).toHaveURL(/\/settings\/rest#news-digest$/);
    await page.getByLabel("日刊の時刻").fill("07:45");
    await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByText("保存しました").first()).toBeVisible();
    const put = state.calls.find((c) => c.method === "PUT" && c.path === "/news/settings")!.body as { feed_refresh_minutes?: number };
    expect(put.feed_refresh_minutes).toBe(state.settings.feed_refresh_minutes);
  });

  // 目的: 普段の取得先の画面は一覧・追加・取り込みだけ。種類・更新のタイミング・本文の取り出し・コネクタは、エキスパートのときだけタブに出る。
  // 根拠: 2026-12-26 設定の組み替え（取得に関する設定を取得先の画面へ集める）。
  test("取得先の画面: くわしいタブはエキスパートのときだけ", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/sources");
    const tabs = page.getByRole("tablist", { name: "表示" }).getByRole("tab");
    await expect(tabs).toHaveText(["取得先の一覧", "追加・目録", "取り込み・書き出し"]);
    await expertOn(page);
    await page.goto("/sources");
    await expect(tabs).toHaveText(["取得先の一覧", "追加・目録", "取り込み・書き出し", "取得する種類", "更新のタイミング", "本文の取り出し", "コネクタ"]);
    await page.getByTestId("news-tab-kinds").click();
    await expect(page).toHaveURL(/tab=kinds$/);
    await expectNoHorizontalOverflow(page);
  });

  // 目的: 「AI」1 画面で、まとめて止める・行き先・モデル・作業ごとの入切ができ、その場で保存される。前の道（鍵・上限・分析）は新しい画面へ行く。
  // 根拠: 2026-12-23 利用者「LLM を使う作業の入り切りをまとめて設定」「OpenRouter の LLM も選べる」
  test("AI: まとめて止める・行き先・作業ごとの入切", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/settings/key");
    await expect(page).toHaveURL(/\/settings\/ai#news-key$/);
    await expect(page.getByTestId("ai-missing")).toContainText("OpenRouter の鍵");
    await page.getByTestId("ai-route-aonexis_first").click();
    await expect(page.getByTestId("ai-route-aonexis_first")).toBeChecked();
    await expect.poll(() => state.ai.route).toBe("aonexis_first");
    await page.getByTestId("ai-openrouter-model").fill("vendor/other:free");
    await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
    await expect.poll(() => state.ai.openrouter.model).toBe("vendor/other:free");
    await page.getByTestId("ai-task-prep").click();
    await expect.poll(() => state.ai.tasks.find((t) => t.id === "prep")!.enabled).toBe(false);
    await expect(page.getByTestId("ai-task-extract")).toBeDisabled();      // 親が切なら動かない
    await page.getByTestId("ai-power").click();
    await expect(page.getByText("すべて止めています")).toBeVisible();
    expect(state.ai.tasks.find((t) => t.id === "digest_daily")!.enabled).toBe(true);      // 作業ごとの入切は覚えている
    await expectNoHorizontalOverflow(page);
    await page.goto("/settings/budget");
    await expect(page).toHaveURL(/\/settings\/ai#news-budget$/);
    expect(state.unhandled).toEqual([]);
  });

  // 目的: 色は一覧の上で変えられ、色・動き・エキスパートは「表示」の画面にもそろっている（同じ部品）。
  test("色は一覧の上、色と動きは表示の画面で変えられる", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/settings");
    await page.getByRole("radiogroup", { name: "テーマ" }).getByRole("radio", { name: "ダーク" }).click();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.getByTestId("setting-display").click();
    await expect(page.getByRole("radiogroup", { name: "テーマ" }).getByRole("radio", { name: "ダーク" })).toHaveAttribute("aria-checked", "true");
    await expect(page.getByTestId("expert-mode")).toBeVisible();
    await page.getByTestId("reduce-motion").check();
    await expect.poll(() => state.prefs.display.reduce_motion).toBe(true);
  });

  // 目的: 用途ごとに違うモデルを選んでいるとき、代表の値を出さず「違います」と出し、まとめて上書きできること。値が 1 つのときは用途ごとの欄を出さない。
  // 根拠: 2026-12-26 設定の組み替え（同じ値の欄を 1 つにする）。前は代表の欄が下ごしらえの値だけを出し、実態と違っていた。
  test("AI: 用途ごとに違うモデルは代表の値を出さない", async ({ page }) => {
    const state = newState();
    state.prefs.ui.expert = true;
    state.ai.openrouter.digest_model = "vendor/other-digest:free";
    state.settings.llm.digest_model = "vendor/other-digest:free";
    await mockApi(page, state);
    await page.goto("/settings/ai");
    await expect(page.getByTestId("ai-models-differ")).toBeVisible();
    await expect(page.getByTestId("ai-openrouter-model")).toHaveValue("");
    await expect(page.getByLabel("まとめのモデル")).toHaveValue("vendor/other-digest:free");
    await expectNoHorizontalOverflow(page);
  });
});
