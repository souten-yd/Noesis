/** PC の画面の型「Lux」（docs/design-lux-desktop.md）。
 *  目的: (1) 広い幅（1440・1920・2560）で、どの画面も中央で止まらず幅を使い、横にはみ出さず、JS のエラーが出ない。
 *        (2) 殻: 左の棒に行き先 5 つと近道（知識の入口・分野）、上の帯に切り替え・検索・要対応。要対応の印と利用者のメニューは畳んでも残る。
 *        (3) 選んでいない・探していないときも空にしない（探すの机・物と出来事のまとめ・地図の脇の案内）。
 *        (4) 設定: 入口で項目を探せる（手元で絞るだけ）。項目は 左＝分類・中＝設定・右＝目次。行き先は一覧と同じ。
 *        (5) 携帯（390px）には PC の部品（棒・机・脇の案内・設定の探す欄と 3 列）が出ない。
 *  根拠: 利用者の依頼（2026-12-26・PC の画面を姉妹アプリと同じ土台で作り直す。「中央寄せで止めて左右と下を大きく空けない。広い幅では列を増やす」
 *        「選んでいないときも右を空にしない」「携帯は前のまま」）。API は模擬（架空のデータだけ）。
 *  重なりの確認: 殻の折りたたみは shell.spec、今週の並びと一覧＋詳細の操作は pc-layout.spec、色は week.spec、44px は look.spec。ここは Lux で足した型だけを見る。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { expectNoHorizontalOverflow } from "./helpers";

const WIDE = [{ width: 1440, height: 900 }, { width: 1920, height: 1080 }, { width: 2560, height: 1440 }] as const;
const PAGES = ["/", "/find", "/find?q=llama", "/entities", "/events", "/map", "/moc", "/watch", "/analytics", "/board", "/sources", "/diagnostics", "/settings", "/settings/ai"];

async function open(page: Page, path: string) {
  const state = newState();
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await mockApi(page, state);
  await page.goto(path);
  await expect(page.locator("main")).toBeVisible();
  return { state, errors };
}

for (const vp of WIDE) {
  test.describe(`Lux ${vp.width}px`, () => {
    test.use({ viewport: vp });
    test("どの画面も幅を使い切り、はみ出さず、エラーが出ない", async ({ page }) => {
      test.slow();
      for (const path of PAGES) {
        const { errors } = await open(page, path);
        await expect(page.locator("main h1")).toHaveCount(1);
        await expectNoHorizontalOverflow(page);
        if (path !== "/map") {
          // 中身の右端が、舞台の右端の近くまで届いている（中央で止めて左右を空けていない）
          const used = await page.evaluate(() => {
            const main = document.querySelector("main")!.getBoundingClientRect();
            let right = 0;
            for (const el of document.querySelectorAll<HTMLElement>("main section, main article, main li, main [data-testid]")) {
              const r = el.getBoundingClientRect();
              if (r.width > 0 && r.height > 0 && r.right <= main.right + 1) right = Math.max(right, r.right);
            }
            return (right - main.left) / main.width;
          });
          expect(used, `${path} は幅の 8 割以上を使う`).toBeGreaterThan(0.8);
        }
        expect(errors, path).toEqual([]);
      }
    });
  });
}

test.describe("Lux の殻と、空にしない画面（1920px）", () => {
  test.use({ viewport: { width: 1920, height: 1080 } });

  test("左の棒: 行き先 5 つと近道。畳んでも要対応の印と利用者のメニューが残る", async ({ page }) => {
    await open(page, "/entities");
    const side = page.locator("[data-shell-sidebar]");
    await expect(side.locator("[data-primary]").getByRole("link")).toHaveCount(5);
    await expect(side.getByRole("link", { name: "知識の地図" })).toHaveAttribute("href", "/map");
    await expect(page.locator("[data-shell-pcbar]").getByTestId("section-switch")).toBeVisible();
    await expect(page.locator("[data-shell-pcbar]").getByTestId("find-top")).toBeVisible();
    await page.getByRole("button", { name: "サイドバーを閉じる" }).click();
    await expect(side).toHaveAttribute("data-collapsed", "true");
    await expect(side.getByRole("button", { name: "利用者のメニュー" })).toBeVisible();
    await expect(page.getByTestId("nav-attention").first()).toBeVisible();
    await page.getByRole("button", { name: "サイドバーを開く" }).click();
  });

  test("探す前は机、物と出来事は選ぶ前にまとめが出る", async ({ page }) => {
    await open(page, "/find");
    await expect(page.getByTestId("find-empty")).toBeVisible();
    await expect(page.getByTestId("find-empty").getByRole("link").first()).toBeVisible();      // 入口（分野・物・出来事）が並ぶ
    await open(page, "/entities");
    await expect(page.getByTestId("split-empty")).toBeVisible();
    await expect(page.getByTestId("split-empty").getByRole("link").first()).toBeVisible();
    await open(page, "/events");
    await expect(page.getByTestId("split-empty")).toBeVisible();
  });

  test("設定: 入口で探せる。項目は 左＝分類・中＝設定・右＝目次で、行き先は一覧と同じ", async ({ page }) => {
    await open(page, "/settings");
    await expect(page.getByTestId("setting-display")).toBeVisible();
    await page.getByTestId("settings-find").fill("翻訳");
    await expect(page.getByTestId("settings-found").getByTestId("setting-translate")).toBeVisible();
    await expect(page.getByTestId("setting-display")).toHaveCount(0);
    await page.getByTestId("settings-find").fill("");
    await page.getByTestId("setting-display").click();
    await expect(page).toHaveURL(/\/settings\/display$/);
    const desk = page.getByTestId("settings-desk");
    await expect(desk.getByRole("navigation", { name: "設定の分類" }).getByRole("link", { name: "表示" })).toHaveAttribute("aria-current", "page");
    await expect(desk.getByRole("complementary", { name: "この画面の目次" }).getByRole("button").first()).toBeVisible();
    await expect(page.getByTestId("setting-page-display")).toBeVisible();
    await desk.getByRole("navigation", { name: "設定の分類" }).getByRole("link", { name: "翻訳" }).click();
    await expect(page).toHaveURL(/\/settings\/translate$/);
    await expect(page.getByTestId("setting-title")).toHaveText("翻訳");
  });
});

test.describe("Lux の仕上げ（1920px）", () => {
  test.use({ viewport: { width: 1920, height: 1080 } });

  test("設定の入口に今の様子が出て、押すとその設定へ。保存は下の帯 1 つにまとまる（残す件数も）", async ({ page }) => {
    const { state } = await open(page, "/settings");
    const now = page.getByTestId("settings-now");
    await expect(now).toBeVisible();
    await expect(now.getByRole("link")).toHaveCount(6);
    await now.getByRole("link", { name: /残す件数/ }).click();
    await expect(page).toHaveURL(/\/settings\/archive$/);
    await expect(page.getByTestId("save-bar")).toHaveCount(0);      // 変えるまで帯は出ない
    await expect(page.getByRole("button", { name: "保存", exact: true })).toHaveCount(0);      // 自分の保存ボタンは持たない
    await page.getByLabel("残す件数").fill("30000");
    const bar = page.getByTestId("save-bar");
    await expect(bar).toBeVisible();
    await bar.getByRole("button", { name: "元に戻す" }).click();
    await expect(page.getByLabel("残す件数")).toHaveValue("20000");
    await expect(bar).toHaveCount(0);
    await page.getByLabel("残す件数").fill("30000");
    await bar.getByRole("button", { name: "変更を保存" }).click();
    await expect.poll(() => state.calls.some((c) => c.method === "PUT" && (c.body as { archive_keep?: number } | undefined)?.archive_keep === 30000)).toBe(true);
  });

  test("入切は切り替えの形（checkbox のまま）。地図の脇の案内は 1700px〜、最近探した語は消せる", async ({ page }) => {
    await open(page, "/settings/ai");
    const sw = page.getByTestId("ai-power");
    await expect(sw).toBeVisible();
    const box = (await sw.boundingBox())!;
    expect(box.width).toBeGreaterThan(box.height * 1.4);      // 四角い印ではなく、横長の切り替え
    await page.addInitScript(() => localStorage.setItem("nh-find-recent", JSON.stringify(["llama", "radeon"])));
    await open(page, "/find");
    await expect(page.getByTestId("find-recent").getByRole("link")).toHaveCount(2);
    await page.getByTestId("find-recent-clear").click();
    await expect(page.getByTestId("find-recent")).toHaveCount(0);
    expect(await page.evaluate(() => localStorage.getItem("nh-find-recent"))).toBeNull();
    await open(page, "/map");
    await expect(page.getByTestId("map-side")).toBeVisible();
    await page.setViewportSize({ width: 1600, height: 900 });
    await expect(page.getByTestId("map-side")).toBeHidden();
  });
});

test.describe("携帯には PC の部品が出ない（390px）", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  test("棒・机・設定の探す欄・設定の 3 列が無い", async ({ page }) => {
    await open(page, "/settings");
    await expect(page.locator("[data-shell-sidebar]")).toHaveCount(0);
    await expect(page.getByTestId("settings-find")).toBeHidden();
    await open(page, "/settings/display");
    await expect(page.getByTestId("settings-desk")).toHaveCount(0);
    await expect(page.getByTestId("setting-page-display")).toBeVisible();
    await open(page, "/map");
    await expect(page.getByTestId("map-side")).toBeHidden();
  });
});
