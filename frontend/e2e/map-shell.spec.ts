/** 知識の地図の作り直し（docs/UI-REDESIGN.md 3.4・段 5）: 地図が主の領域いっぱい・見え方の 4 つは歯車の板の中・選んだ物の板・殻の下の入力欄が「地図で探す」・エキスパートだけの部品。
 *  目的: ①地図が殻の上の行と下の入力欄の間をすきまなく埋め、横にも縦にもはみ出さない ②地図の上は歯車だけ・見え方（radiogroup）は歯車の板の中の絵つきカードで 320・390・1280 に収まる ③点を選ぶと板が出て（携帯は下・PC は右）、地図の操作を邪魔しない
 *  ④探す欄は殻の入力欄で、打つと点を探して強調する ⑤確かさ・孤立した点・光・力・zip の書き出しは、エキスパートを入にしたときだけ出る。320・390・1280px × ライト・ダークで確かめる。
 *  根拠: 利用者の決定 2026-12-01（画面の作り直し 段 5）・AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test, type Page } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, VIEWPORTS, expectNoHorizontalOverflow, shot } from "./helpers";

const tap = (page: Page, id: number) => page.evaluate((i) => (document.querySelector("[data-testid=map-canvas]") as unknown as { __tap(n: number): void }).__tap(i), id);
const box = async (page: Page, testId: string) => (await page.getByTestId(testId).boundingBox())!;

for (const vp of VIEWPORTS) {
  for (const scheme of SCHEMES) {
    test.describe(`知識の地図の殻 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("地図は主の領域いっぱい・歯車の板に見え方のカード・探す欄は「地図で探す」・点を選ぶと板（携帯は下・PC は右）", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/map");
        const cv = page.getByTestId("map-canvas");
        await expect(cv).toHaveAttribute("data-ready", "true");
        await expect(cv).toHaveAttribute("data-nodes", "7");
        // ①主の領域いっぱい: 地図の幅は主の領域と同じ・下の端は主の領域の下の端と同じ（下の入力欄の直前まで）。ページ全体はスクロールしない
        const main = (await page.locator("[data-shell-main]").boundingBox())!;
        const map = await box(page, "map-page");
        expect(Math.abs(map.width - main.width), "地図の幅が主の領域と違う").toBeLessThanOrEqual(1);
        expect(Math.abs(map.x + map.width - (main.x + main.width))).toBeLessThanOrEqual(1);
        expect(Math.abs(map.y + map.height - (main.y + main.height)), "地図の下に余白がある").toBeLessThanOrEqual(1);
        expect(map.height, "地図が低すぎる").toBeGreaterThan(vp.height * 0.55);
        const scroll = await page.evaluate(() => { const m = document.querySelector("[data-shell-main]") as HTMLElement; return m.scrollHeight - m.clientHeight; });
        expect(scroll, "地図の画面が縦にスクロールする").toBeLessThanOrEqual(1);
        // ②地図の上に残るのは歯車だけ（型の帯は無い）。見え方の 4 つは歯車の板の中の絵つきカード
        await expect(page.getByTestId("map-preset")).toHaveCount(0);
        const gear = page.getByRole("button", { name: "地図の設定" });
        await expect(gear).toHaveAttribute("data-testid", "map-settings-toggle");
        expect((await gear.boundingBox())!.height, "設定の丸ボタンが太い").toBeLessThanOrEqual(36);
        const sw = page.getByTestId("section-switch");
        expect((await sw.boundingBox())!.height, "選ぶ並びが太い").toBeLessThanOrEqual(36);
        await expect(page.getByTestId("map-count")).toContainText("銀河 · 点");
        await shot(page, `map-full-${vp.name}-${scheme}`);
        await gear.click();
        const panelBox = (await page.getByTestId("map-settings").boundingBox())!;
        const radios = page.getByTestId("map-preset").getByRole("radio");
        await expect(radios).toHaveCount(4);
        for (const [i, n] of ["銀河", "星座", "恒星系", "天の川"].entries()) {
          await expect(radios.nth(i)).toContainText(n);
          await expect(radios.nth(i)).toBeVisible();
          const b = (await radios.nth(i).boundingBox())!;
          expect(b.x, "カードが板からはみ出す").toBeGreaterThanOrEqual(panelBox.x - 1);
          expect(b.x + b.width, "カードが板からはみ出す").toBeLessThanOrEqual(panelBox.x + panelBox.width + 1);
          expect(b.y).toBeGreaterThanOrEqual(panelBox.y - 1);
        }
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-presets-${vp.name}-${scheme}`);
        await radios.nth(1).click();
        await expect(radios.nth(1)).toHaveAttribute("aria-checked", "true");
        await expect(page.getByTestId("map-count")).toContainText("星座 · 点");
        await radios.nth(3).click();      // 天の川: 札の名前が変わり、はみ出さない
        await expect(radios.nth(3)).toHaveAttribute("aria-checked", "true");
        await expect(page.getByTestId("map-count")).toContainText("天の川 · 点");
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-milkyway-${vp.name}-${scheme}`);
        await radios.nth(0).click();
        await gear.click();      // 板を閉じる
        await expect(page.getByTestId("map-settings")).toHaveCount(0);
        // ④探す欄は殻の入力欄（携帯は下・PC は上）で、名前は「地図で探す」
        const search = page.getByTestId("map-search");
        await expect(search).toHaveAttribute("aria-label", "地図で探す");
        await expect(search).toHaveAttribute("placeholder", /地図で探す/);
        const sb = (await search.boundingBox())!;
        if (vp.width < 768) expect(sb.y, "携帯は下の入力欄").toBeGreaterThan(map.y + map.height - 1);
        else expect(sb.y + sb.height, "PC は上の検索欄").toBeLessThanOrEqual(map.y + 1);
        await search.fill("qwen");
        await expect(page.getByTestId("map-hits")).toContainText("一致 1 件");
        await expect(cv).toHaveAttribute("data-hits", "1");
        await search.fill("");
        await expect(cv).toHaveAttribute("data-hits", "0");
        await expect(page.getByTestId("map-hits")).toHaveCount(0);      // 打っていないときは出さない
        // ③点を選ぶと板が出る。背景で覆わず（scrim なし）、別の点もそのまま選べる
        await tap(page, 2);
        const sheet = page.getByTestId("map-sheet");
        await expect(sheet).toBeVisible();
        await expect(page.getByTestId("map-sheet")).toContainText("Qwen 3.5");
        await expect(page.getByTestId("map-sheet-scrim")).toHaveCount(0);
        await expect(page.getByTestId("map-open-card")).toBeVisible();
        await expect(page.getByTestId("map-local-open")).toBeVisible();
        await expect(page.getByTestId("map-expand")).toBeVisible();
        // 板は下（PC は右）から滑り込むので、動きが終わった位置を測る
        if (vp.width < 768) {
          await expect.poll(async () => { const b = (await sheet.boundingBox())!; return Math.abs(b.y + b.height - vp.height); }, { message: "携帯の板は下" }).toBeLessThanOrEqual(1);
          const sh = (await sheet.boundingBox())!;
          expect(Math.abs(sh.width - vp.width)).toBeLessThanOrEqual(1);
          expect(sh.height, "板が大きすぎる").toBeLessThan(vp.height * 0.5);
        } else {
          await expect.poll(async () => { const b = (await sheet.boundingBox())!; return Math.abs(b.x + b.width - vp.width); }, { message: "PC の板は右" }).toBeLessThanOrEqual(1);
          expect((await sheet.boundingBox())!.width).toBeLessThanOrEqual(441);
        }
        await tap(page, 1);
        await expect(page.getByTestId("map-sheet")).toContainText("llama.cpp");
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-selected-${vp.name}-${scheme}`);
        // 板を閉じても地図の絵は残り、×で閉じる。もう一度点を押すと開く
        await page.getByTestId("map-sheet-close").click();
        await expect(sheet).toHaveCount(0);
        await tap(page, 2);
        await expect(sheet).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(sheet).toHaveCount(0);
        // 「周りだけ見る」を押すと板は閉じて、ローカルの絵と深さのつまみが見える
        await tap(page, 2);
        await page.getByTestId("map-local-open").click();
        await expect(cv).toHaveAttribute("data-view", "local");
        await expect(sheet).toHaveCount(0);
        await expect(page.getByTestId("map-depth")).toBeVisible();
        await shot(page, `map-local-shell-${vp.name}-${scheme}`);
        await page.getByTestId("map-back").click();
        await expect(cv).toHaveAttribute("data-view", "overview");
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-full-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("つまみ: ふだんは見かた・まとまり・表示・色・絞り込み。確かさ・孤立した点・光・力・書き出しはエキスパートだけ", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/map");
        await expect(page.getByTestId("map-canvas")).toHaveAttribute("data-ready", "true");
        await expect(page.getByTestId("map-settings")).toHaveCount(0);
        await page.getByTestId("map-settings-toggle").click();
        const knob = page.getByTestId("map-settings");
        await expect(knob).toBeVisible();
        for (const id of ["map-howto", "map-groups", "map-filters", "map-color-cluster", "legend-uses", "map-set-size", "map-set-edge", "map-set-labels", "map-preset-name"]) await expect(page.getByTestId(id), id).toBeVisible();
        const kb = (await knob.boundingBox())!, main = (await page.locator("[data-shell-main]").boundingBox())!;
        expect(kb.x).toBeGreaterThanOrEqual(0);
        expect(kb.x + kb.width).toBeLessThanOrEqual(vp.width + 1);
        expect(kb.y + kb.height).toBeLessThanOrEqual(main.y + main.height + 1);
        for (const id of ["map-iso", "map-set-glow", "map-set-center", "map-set-repel", "map-set-dist", "map-set-reset", "export-form", "export-button"]) await expect(page.getByTestId(id), `${id} はエキスパートだけ`).toHaveCount(0);
        await expect(page.getByTestId("map-filters").getByLabel("確かさ")).toHaveCount(0);
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-knob-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });

      test("エキスパートを入にすると、つまみに確かさ・孤立した点・光・力・書き出しが出る", async ({ page }) => {
        const state = newState();
        state.prefs.ui.expert = true;
        await mockApi(page, state);
        await page.goto("/map");
        await expect(page.getByTestId("map-canvas")).toHaveAttribute("data-ready", "true");
        await page.getByTestId("map-settings-toggle").click();
        for (const id of ["map-iso", "map-set-glow", "map-set-center", "map-set-repel", "map-set-dist", "map-set-reset", "export-form", "export-button"]) await expect(page.getByTestId(id), id).toBeAttached();
        await expect(page.getByTestId("map-filters").getByLabel("確かさ")).toBeVisible();
        await page.getByTestId("map-set-reset").scrollIntoViewIfNeeded();
        await expectNoHorizontalOverflow(page);
        await shot(page, `map-knob-expert-${vp.name}-${scheme}`);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

for (const scheme of SCHEMES) {
  test.describe(`知識の地図 板が出たら選んだ点を寄せる 390px ${scheme}`, () => {
    test.use({ viewport: { width: 390, height: 844 }, colorScheme: scheme, hasTouch: true });

    // 目的: 携帯で点を選ぶと下から板が出て点が隠れていた（段 5 の続き）。板が出たら、選んだ点が板の上の見える領域の中央へ寄ること。
    // 根拠: 利用者の指摘（段 6 の依頼 7）。点の画面上の位置を sigma から読み、板の上端より上・見える領域の中央付近にあることを確かめる。
    test("点を選ぶと、点は板の上の見える領域の中央に来る", async ({ page }) => {
      await mockApi(page, newState());
      await page.goto("/map");
      const cv = page.getByTestId("map-canvas");
      await expect(cv).toHaveAttribute("data-ready", "true");
      for (const id of [1, 2, 3]) {
        await tap(page, id);
        const sheet = page.getByTestId("map-sheet");
        await expect(sheet).toBeVisible();
        await page.waitForTimeout(600);      // 板の動きとカメラの寄せ（250ms）が終わるまで
        const r = await page.evaluate((i) => {
          const el = document.querySelector("[data-testid=map-canvas]") as unknown as HTMLElement & { __sigma: { graphToViewport(p: { x: number; y: number }): { x: number; y: number } }; __graph: { getNodeAttributes(k: string): { x: number; y: number } } };
          const a = el.__graph.getNodeAttributes(String(i));
          const p = el.__sigma.graphToViewport({ x: a.x, y: a.y });
          const c = el.getBoundingClientRect();
          const top = (document.querySelector("[data-testid=map-sheet]") as HTMLElement).getBoundingClientRect().top;
          return { y: c.top + p.y, x: c.left + p.x, canvasTop: c.top, sheetTop: top };
        }, id);
        expect(r.y, `点 ${id} が板の下に隠れている`).toBeLessThan(r.sheetTop - 8);
        const mid = r.canvasTop + (r.sheetTop - r.canvasTop) / 2;
        expect(Math.abs(r.y - mid), `点 ${id} が見える領域の中央から遠い`).toBeLessThanOrEqual(24);
        expect(r.x).toBeGreaterThan(0);
        expect(r.x).toBeLessThan(390);
        if (id === 2) await shot(page, `map-select-390-${scheme}`);
        await page.getByTestId("map-sheet-close").click();
      }
    });
  });
}
