/** 新しい「今週」（トップ。段 2）の画面。
 *  目的: (1) 見出し「今週」・選ぶ並び（今週｜新着｜アーカイブ）・ステーション・まとめ・新着 3 件が出て、古いもの（ON AIR・テロップ・上の 4 つのアイコン・取得先へのリンク・古い帯）が出ない。
 *        (2) 320・390・1280px × ライト・ダークで、横にはみ出さず、殻と色が揃う（背景は殻の地のまま・カードは殻の「面」と同じ色）。
 *        (3) エキスパートが切のとき「本文あり」の印・作成に使った AI の名前・「今すぐ作り直す」を出さず、入のとき出す。「前のトップに戻す」で古いデザインへ戻れる。
 *        (4) 取り直す・週の選び方は「今週 ▾」のメニューの中。
 *  根拠: docs/UI-REDESIGN.md 3.1・6 章の段 2・利用者の決定 2026-12-01（既定は新しい形・古い 5 デザインはエキスパートで選ぶ）。AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。API は模擬。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState, type MockState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, shot } from "./helpers";

async function open(page: Page, state: MockState) {
  await mockApi(page, state);
  await page.goto("/");
  await expect(page.getByTestId("news-root")).toHaveAttribute("data-design", "week");
  await expect(page.getByTestId("station")).toBeVisible();
  await expect(page.getByTestId("week-item")).toHaveCount(3);
}

/** 計算された色（Tailwind v4 は oklch で返す）を、canvas で RGB に直して返す（rgba の透明は a=0）。 */
const toRgba = (page: Page, value: string) => page.evaluate((v) => {
  const c = document.createElement("canvas"); c.width = c.height = 1;
  const g = c.getContext("2d", { willReadFrequently: true })!;
  g.clearRect(0, 0, 1, 1); g.fillStyle = v; g.fillRect(0, 0, 1, 1);
  return Array.from(g.getImageData(0, 0, 1, 1).data);
}, value);
const rgb = async (page: Page, testId: string, prop: "backgroundColor" | "color" = "backgroundColor") =>
  toRgba(page, await page.getByTestId(testId).first().evaluate((el, p) => getComputedStyle(el)[p as "backgroundColor"], prop));
const near = (got: number[], want: number[]) => got.forEach((v, i) => expect(Math.abs(v - want[i])).toBeLessThanOrEqual(2));

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`今週 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("エキスパート切: 新しい形だけが出る・はみ出さない・殻と色が揃う", async ({ page }) => {
        const state = newState();
        await open(page, state);
        await expect(page.getByRole("heading", { level: 1, name: "今週" })).toBeVisible();
        await expect(page.getByRole("tab", { name: "今週" })).toHaveAttribute("aria-selected", "true");
        await expect(page.getByRole("tab", { name: "新着" })).toBeVisible();
        await expect(page.getByRole("tab", { name: "アーカイブ" })).toBeVisible();
        await expect(page.getByTestId("digests")).toBeVisible();
        for (const gone of ["onair-title", "ticker-track", "np-band", "numbers", "news-sources-link", "station-expert", "body-mark"]) await expect(page.getByTestId(gone)).toHaveCount(0);
        await expect(page.getByRole("button", { name: "取り直す", exact: true })).toHaveCount(0);      // 取り直すは「今週 ▾」の中
        await expect(page.getByText("今すぐ作り直す")).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
        // 色: 地（zinc-50 / zinc-950）をそのまま見せる。携帯は殻の地（body）で、値は素の zinc。
        // PC（768px〜・Lux）は舞台（.lx-stage）がその地で、zinc は Lux が染め直した値（lux.css）なので、同じ変数を解いた色と比べる
        const pc = vp.width >= 768;
        const token = async (v: string) => toRgba(page, await page.evaluate((val) => { const d = document.createElement("i"); d.style.color = val; document.body.append(d); const c = getComputedStyle(d).color; d.remove(); return c; }, v));
        if (pc) {
          near(await toRgba(page, await page.locator(".lx-stage").evaluate((el) => getComputedStyle(el).backgroundColor)), await token(scheme === "light" ? "var(--color-zinc-50)" : "var(--color-zinc-950)"));
          expect((await rgb(page, "station-flow"))[3]).toBe(0);      // PC の一面では分野のカードは面を持たない（面を持つ主役は要点だけ）。地が透ける
          near(await rgb(page, "station-flow", "color"), await token(scheme === "light" ? "var(--color-zinc-900)" : "var(--color-zinc-100)"));
        } else {
          near(await toRgba(page, await page.evaluate(() => getComputedStyle(document.body).backgroundColor)), scheme === "light" ? [250, 250, 250, 255] : [9, 9, 11, 255]);
          near(await rgb(page, "station-flow"), scheme === "light" ? [255, 255, 255, 255] : [24, 24, 27, 255]);      // カードは殻の面（white / zinc-900）と同じ
          near(await rgb(page, "station-flow", "color"), scheme === "light" ? [24, 24, 27, 255] : [244, 244, 245, 255]);
        }
        expect((await rgb(page, "news-root"))[3]).toBe(0);      // 今週の地は透明（地がそのまま見える）
        await shot(page, `week-${vp.name}-${scheme}-expert-off`);
        expect(state.unhandled).toEqual([]);
      });

      test("エキスパート入: 作り方と「前のトップに戻す」が出る", async ({ page }) => {
        const state = newState();
        state.prefs.ui.expert = true;
        await open(page, state);
        await expect(page.getByTestId("station-expert")).toBeVisible();
        await expect(page.getByTestId("back-to-old-top")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `week-${vp.name}-${scheme}-expert-on`);
        await page.getByTestId("back-to-old-top").click();
        await expect.poll(() => state.prefs.display.design).toBe("broadcast");
        await expect(page.getByTestId("onair-title")).toBeVisible();
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("今週 メニューと新着", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("「今週 ▾」から週を替える・取り直す。新着のタブには分野の札がある", async ({ page }) => {
    const state = newState();
    await open(page, state);
    await page.getByTestId("week-menu-button").click();
    await expect(page.getByTestId("week-menu").getByRole("menuitem").first()).toBeVisible();
    await page.getByRole("menuitem", { name: "取り直す（新着を集める）" }).click();
    await expect(page.getByText(/取り直しました（新着 2 件）/)).toBeVisible();
    expect(state.calls.some((c) => c.method === "POST" && c.path === "/news/refresh")).toBe(true);
    await page.getByRole("tab", { name: "新着" }).click();
    await expect(page.getByRole("group", { name: "分野" })).toBeVisible();
    await expect(page.getByRole("group", { name: "チャンネル" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "取り直す", exact: true })).toBeVisible();
    await expectNoHorizontalOverflow(page);
  });

  test("保存してある古いデザインは書き換えない（放送局のまま開く）", async ({ page }) => {
    const state = newState();
    state.prefs.display.design = "broadcast";
    await mockApi(page, state);
    await page.goto("/");
    await expect(page.getByTestId("news-root")).toHaveAttribute("data-design", "broadcast");
    expect(state.calls.some((c) => c.method === "PUT" && c.path === "/news/prefs")).toBe(false);
  });
});
