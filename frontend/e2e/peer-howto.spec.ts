/** 同期（QNAP の Noesis）の画面の「どちらの機械で何をするか」の案内の E2E。
 *  目的: ①データを持つ機械（記事あり）では「番号を出す」ボタンと「つなぐ相手に許す範囲」が普段の表示で見え、番号を出すと 6 桁が出る ②空の機械（記事 0 件）では「受け取る側」と案内し、番号の出し方（どの画面か）を書く
 *  ③どちらも 320 と 1280・ライト／ダークではみ出さない。エキスパートを入れなくても見える。
 *  根拠: 2026-12-02 の実機の移行で、利用者が「番号を入れる欄」だけを見て番号の出し方・許す範囲の場所が分からなかった。AGENTS.md「UI は普段使うものだけ」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState, replScenario } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, openSetting, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 800 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`つなぎ方の案内 ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("データのある機械: 番号を出すボタンと許す範囲が普段の表示にある", async ({ page }) => {
        const r = replScenario("none");
        const state = newState({ repl: structuredClone({ state: r.state, banner: r.banner }) });
        await mockApi(page, state);
        await openSetting(page, "peer");
        const how = page.getByTestId("peer-howto");
        await expect(how).toBeVisible();
        await expect(page.getByTestId("peer-howto-lead")).toContainText("この機械は「番号を出す」側");
        const give = page.getByTestId("peer-howto-give");
        await expect(give.getByRole("button", { name: "つなぐ番号を出す" })).toBeVisible();
        await expect(give.getByTestId("link-scope-plain")).toBeVisible();
        await expect(give.getByTestId("link-allow-confidential")).toBeVisible();
        await expect(give.getByTestId("link-allow-vault")).toBeVisible();
        await expect(page.getByTestId("peer-howto-url")).toContainText("http://192.0.2.10:8790");
        await expect(how.getByTestId("peer-pair-form")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-howto-data-${vp.name}-${scheme}`);
        await give.getByRole("button", { name: "つなぐ番号を出す" }).click();
        await expect(give.getByTestId("link-code")).toHaveText("482913");
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-howto-code-${vp.name}-${scheme}`);
      });

      test("空の機械: 受け取る側と案内し、番号の出し方を書く", async ({ page }) => {
        const r = replScenario("none");
        r.state = { ...r.state, me: { ...r.state.me, items: 0 } };      // 見本は他の試験と共有なので書き換えない
        const state = newState({ repl: structuredClone({ state: r.state, banner: r.banner }) });
        await mockApi(page, state);
        await openSetting(page, "peer");
        await expect(page.getByTestId("peer-howto-lead")).toContainText("この機械は「受け取る」側");
        await expect(page.getByTestId("peer-howto-give")).toHaveCount(0);
        await expect(page.getByTestId("peer-howto-where")).toContainText("つなぐ番号を出す");
        await expect(page.getByTestId("peer-howto-where")).toContainText("機密・守る資料の金庫");
        await expect(page.getByTestId("peer-pair-form")).toBeVisible();
        await expectNoHorizontalOverflow(page);
        await shot(page, `peer-howto-empty-${vp.name}-${scheme}`);
      });
    });
  }
}
