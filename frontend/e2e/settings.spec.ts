/** 設定: チャンネル・表示・好み・OpenRouter の鍵（値は画面に出ない）・LLM（モデル・今日の呼び出し・上限）・まとめの重点・待ち受け。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, expertOn, openSetting, shot } from "./helpers";

// 見本の鍵は実行時に組み立てる（公開のリポジトリに鍵らしい値を書かない）
const FAKE_KEY = ["sk", "or", "v1", "e2e", "0123456789abcdef"].join("-");

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`設定 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("設定が開き、はみ出さない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await expertOn(page);
        await openSetting(page, "ai");
        await expect(page.getByTestId("key-status")).toContainText("未設定");
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-ai-${vp.name}-${scheme}`);
        await expect(page.getByTestId("llm-stats")).toContainText("14 / 800");      // 細かい値は同じ画面の下
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-llm-${vp.name}-${scheme}`);
        await page.goto("/sources?tab=body");
        await expect(page.getByTestId("body-limits-now")).toContainText("1 日 200 件");
        await expect(page.getByTestId("body-per-day")).toHaveValue("200");
        await expectNoHorizontalOverflow(page);
        await shot(page, `settings-body-${vp.name}-${scheme}`);
        await openSetting(page, "archive");
        await expect(page.getByTestId("compress-years")).toHaveValue("1");      // 圧縮の年数は「保存」の中
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("OpenRouter の鍵", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("鍵は伏せ字で入れ、保存したら入力欄を空にし、画面のどこにも値が出ない。消せる", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await openSetting(page, "ai");
    const input = page.locator('input[name="openrouter-key"]');
    await expect(input).toHaveAttribute("type", "password");
    await input.fill(FAKE_KEY);
    await expect(input).toHaveValue(FAKE_KEY);      // 入れている間だけ入力欄にある
    await page.getByRole("button", { name: "鍵を保存" }).click();
    await expect(page.getByTestId("key-status")).toContainText("鍵は入っています");
    await expect(input).toHaveValue("");
    expect(state.calls.find((c) => c.method === "PUT" && c.path === "/news/openrouter-key")?.body).toEqual({ key: FAKE_KEY });
    // 画面の文字・属性・保存先（localStorage）のどこにも値が残っていない
    expect(await page.evaluate(() => document.documentElement.outerHTML)).not.toContain(FAKE_KEY);
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }))).not.toContain(FAKE_KEY);
    expect(await page.locator("input").evaluateAll((els) => els.map((e) => (e as HTMLInputElement).value).join("|"))).not.toContain(FAKE_KEY);
    // 鍵の取得の応答は「入っているか」だけ
    expect(state.calls.filter((c) => c.method === "GET" && c.path === "/news/openrouter-key").length).toBeGreaterThan(0);
    await shot(page, "settings-key-saved-390");
    await page.getByRole("button", { name: "鍵を消す" }).click();
    await expect(page.getByTestId("key-status")).toContainText("未設定");
  });
});

test.describe("LLM・更新・表示・待ち受けの保存", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  test("モデル・上限・まとめの重点を保存でき、今日の呼び出しと失敗の理由が見える", async ({ page }) => {
    const state = newState();
    state.prefs.ui.expert = true;
    await mockApi(page, state);
    await openSetting(page, "ai");
    await expect(page.getByTestId("llm-stats")).toContainText("下ごしらえ 12");
    await expect(page.getByTestId("llm-stats")).toContainText("混み合っています");
    await page.getByTestId("split-models").click();
    await page.getByLabel("まとめのモデル").fill("example/other-model:free");
    await page.getByLabel("1 日の上限").fill("900");      // 割り当ての合計（800）より小さい上限はサーバーが断るので、帯でも保存できない
    await page.getByTestId("digest-focus").fill("AI 技術の最新動向");
    await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByText("保存しました").first()).toBeVisible();
    const put = state.calls.find((c) => c.method === "PUT" && c.path === "/news/settings")!.body as { llm: Record<string, unknown> };
    expect(put.llm).toMatchObject({ digest_model: "example/other-model:free", daily_limit: 900, digest_focus: "AI 技術の最新動向" });
    await expect(page.getByTestId("llm-stats")).toContainText("/ 900");
  });

  test("知識の地図の上限: 普段は今の値だけ・数の欄はエキスパートのときだけ、保存できる", async ({ page }) => {
    // 目的: 地図の点・線の上限が設定にあり（2026-11-29 利用者「点数制限を緩和・後から決める」）、普段は出ず、エキスパートを入にして変えられる
    const state = newState();
    await mockApi(page, state);
    await openSetting(page, "map");      // 道を直接開けば、エキスパートが切でも「いまの上限」は見える
    await expect(page.getByTestId("map-limits-now")).toContainText("点 10,000・線 30,000");
    await expect(page.getByTestId("map-limit-nodes")).toHaveCount(0);
    await expertOn(page);
    await openSetting(page, "map");
    await page.getByTestId("map-limit-nodes").fill("20000");
    await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByText("保存しました").first()).toBeVisible();
    const put = state.calls.find((c) => c.method === "PUT" && c.path === "/news/settings")!.body as { map: { limits: Record<string, number> } };
    expect(put.map.limits).toMatchObject({ nodes: 20000, edges: 30000 });
  });

  test("測定値（AI の画面の下）: 普段は今の設定だけ・切り替えはエキスパートのときだけ、保存できる", async ({ page }) => {
    // 目的: 測定値の取り出しの入切と 2 つの読む元（claims／measurements）を、設定の画面（エキスパート）から切り替えられる。MEASUREMENT.md 6.3
    const state = newState();
    await mockApi(page, state);
    await page.goto("/settings/measure");      // 前の道を直接開けば、エキスパートが切でも「いまの設定」は見える
    await expect(page.getByTestId("measure-now")).toContainText("取り出し 入");
    await expect(page.getByTestId("measure-read_compare")).toHaveCount(0);
    await expertOn(page);
    await openSetting(page, "ai");
    await page.getByTestId("measure-read_compare").selectOption("measurements");
    await page.getByRole("checkbox", { name: /数値の取り出し（規則）/ }).click();
    await page.getByTestId("save-bar").getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByText("保存しました").first()).toBeVisible();
    const put = state.calls.find((c) => c.method === "PUT" && c.path === "/news/settings")!.body as { measure: Record<string, unknown> };
    expect(put.measure).toEqual({ extract_enabled: false, read_compare: "measurements", read_entity: "claims" });
    await expect(page.getByTestId("measure-now")).toContainText("条件つきの比較は 測定の表");
  });

  test("表示のデザインを選ぶと保存され、ニュースの画面が変わる", async ({ page }) => {
    const state = newState();
    state.prefs.ui.expert = true;      // 古いデザインの選び方はエキスパートの中（段 2）
    await mockApi(page, state);
    await openSetting(page, "display");
    await page.locator("[data-design-option=newspaper]").click();
    await expect.poll(() => state.prefs.display.design).toBe("newspaper");
    await page.getByRole("link", { name: "今週" }).first().click();
    await expect(page.getByTestId("news-root")).toHaveAttribute("data-design", "newspaper");
  });

  test("好み: ミュートの語を足せる。チャットの話題の項目は無い", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await openSetting(page, "taste");
    await expect(page.getByText("チャットの話題を使う")).toHaveCount(0);
    await page.getByLabel("ミュートの語を追加").fill("広告");
    await page.getByLabel("ミュートの語を追加").press("Enter");
    await expect.poll(() => state.prefs.taste.mute_terms).toEqual(["広告"]);
  });

  test("待ち受けは保存すると再起動が要ると出る。ControlDeck 専用の項目（画像生成・RAG・CPU の LLM）は無い", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await openSetting(page, "listen");
    for (const gone of ["画像の無い記事のイメージ画像", "RAG", "CPU の LLM", "Models を開く"]) await expect(page.getByText(gone)).toHaveCount(0);
    await page.getByLabel("待ち受けるアドレス").selectOption("0.0.0.0");
    await page.locator("#news-listen").locator("xpath=..").getByRole("button", { name: "保存" }).click();
    await expect(page.getByText("再起動すると効きます")).toBeVisible();
    expect(state.calls.find((c) => c.method === "PUT" && c.path === "/auth/hub")?.body).toMatchObject({ host: "0.0.0.0" });
  });
});

test.describe("バックアップ・保存の帯・要対応の行き先", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  // 目的: 要対応の「置き場が未設定」から直せる画面へ行き、置き場を保存できる。保存できない理由は API の文のまま出る。「戻す」はエキスパートだけで、確認つき。
  // 根拠: 2026-12-26 設定の組み替えの仕上げ（API はあるのに画面が無かった）。
  test("バックアップ: 要対応から開いて置き場を保存し、戻すのはエキスパートだけ", async ({ page }) => {
    const state = newState({ extraNotices: [{ area: "backup", level: "warn", text: "世代のバックアップの置き場が未設定です" }, { area: "llm", level: "warn", text: "OpenRouter の鍵が未設定です" }] });
    await mockApi(page, state);
    await page.goto("/settings");
    await expect(page.getByRole("link", { name: /OpenRouter の鍵が未設定/ })).toHaveAttribute("href", "/settings/ai");
    await page.getByRole("link", { name: /置き場が未設定/ }).click();
    await expect(page).toHaveURL(/\/settings\/backup$/);
    await expect(page.getByRole("button", { name: "いま作る" })).toBeDisabled();
    await expect(page.getByTestId("save-bar")).toHaveCount(0);
    await page.getByTestId("backup-dir").fill("/same-disk");
    await page.getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByTestId("backup-error")).toContainText("別のディスク");
    await expect(page.getByTestId("backup-dir")).toHaveValue("/same-disk");      // 失敗しても入力は残る
    await page.getByTestId("backup-dir").fill("/mnt/other");
    await page.getByRole("button", { name: "変更を保存" }).click();
    await expect(page.getByTestId("save-bar")).toHaveCount(0);
    expect(state.backup.dir).toBe("/mnt/other");
    await page.getByRole("button", { name: "戻す試験をする" }).click();
    await expect(page.getByTestId("backup-error")).toContainText("試す世代がありません");
    await expect(page.getByTestId("backup-generations").getByRole("button")).toHaveCount(0);
    await expectNoHorizontalOverflow(page);
    await expertOn(page);
    await openSetting(page, "backup");
    page.once("dialog", (d) => void d.dismiss());
    await page.getByTestId("backup-generations").getByRole("button", { name: /戻す/ }).click();
    expect(state.calls.some((c) => c.path === "/backup/restore")).toBe(false);
    page.once("dialog", (d) => void d.accept());
    await page.getByTestId("backup-generations").getByRole("button", { name: /戻す/ }).click();
    await expect(page.getByTestId("backup-restart")).toContainText("再起動");
    expect(state.unhandled).toEqual([]);
  });

  // 目的: AI の画面で、上の入切を押しても下の未保存の入力が消えない。保存は画面の下の帯 1 つで、「元に戻す」で下書きを捨てる。
  // 根拠: 2026-12-26 不具合（入切の保存で設定を読み直し、下書きを上書きしていた）。
  test("AI: 上の入切を押しても下の入力は消えず、帯でまとめて保存・元に戻す", async ({ page }) => {
    const state = newState();
    state.prefs.ui.expert = true;
    await mockApi(page, state);
    await openSetting(page, "ai");
    await page.getByTestId("digest-focus").fill("残る下書き");
    await page.getByTestId("ai-openrouter-model").fill("vendor/draft:free");
    await page.getByTestId("ai-task-prep").click();
    await expect.poll(() => state.ai.tasks.find((t) => t.id === "prep")!.enabled).toBe(false);
    state.settings = { ...state.settings, llm: { ...state.settings.llm, minute_limit: 33 } };      // サーバー側で変わった値
    await page.getByTestId("ai-power").click();
    await expect(page.getByLabel("1 分の上限", { exact: true })).toHaveValue("33");      // 触っていない欄は新しい値
    await expect(page.getByTestId("digest-focus")).toHaveValue("残る下書き");
    await expect(page.getByTestId("ai-openrouter-model")).toHaveValue("vendor/draft:free");
    await expect(page.getByRole("button", { name: "保存", exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "元に戻す" }).click();
    await expect(page.getByTestId("save-bar")).toHaveCount(0);
    await expect(page.getByTestId("digest-focus")).not.toHaveValue("残る下書き");
  });

  // 目的: 設定の一覧の「取得先」の数は、取得先の管理の数（起動後にまだ取りに行っていなくても 0 にならない）。
  // 根拠: 2026-12-26 不具合（8 件あっても 0 と出た）。
  test("一覧の取得先の数は管理の一覧の数", async ({ page }) => {
    const state = newState();
    await mockApi(page, state);
    await page.goto("/sources");
    const total = (await page.getByTestId("news-sources-summary").innerText()).match(/全 (\d+) 件/)![1];
    expect(Number(total)).toBeGreaterThan(0);
    await page.goto("/settings");
    await expect(page.getByTestId("setting-sources")).toContainText(total);
  });
});
