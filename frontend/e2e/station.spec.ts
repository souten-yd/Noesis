/** ニュースステーション（トップ画面の最上部）の画面。目的: 分野を選ぶ・1 枚目が「今週の流れ」・指（スワイプ）／矢印／キーでカードをめくれる・カードに元の記事・イベント・物へのリンクがある・
 *  過去の週へ切り替えられる・320px と PC 幅で横にはみ出さない（ライト・ダーク）。PC（1024px 以上）の新しい「今週」はめくらず格子で全部見せる（2026-12-04）。API は模擬（外へ通信しない）。
 *  根拠: 利用者 2026-11-30「分野ごとのカードを横にめくる（スマホは指・PC は矢印とキー）」・AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, shot } from "./helpers";

const SIZES = [{ name: "375", width: 375, height: 800 }, { name: "1280", width: 1280, height: 900 }] as const;

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`ステーション ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("カードをめくる: 1 枚目は今週の流れ・矢印とキーで次へ・分野を替えると 1 枚目に戻る・リンク", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/");
        const st = page.getByTestId("station");
        await expect(st).toBeVisible();
        await expect(st.getByTestId("station-flow")).toContainText("今週は月曜に");
        await expect(st.getByTestId("station-card")).toHaveCount(3);
        if (vp.width >= 1024) {
          // PC（1024px 以上。利用者 2026-12-04「半分切れてて…PC に最適化されていない」）: めくらず全部見せる。矢印・キーでの送りは無い（docs/design-pc-layout.md 3.1）
          await expect(st).toHaveAttribute("data-layout", "grid");
          await expect(st.getByRole("button", { name: "次のカード" })).toHaveCount(0);
          for (const name of ["見本の見出し 1", "見本の見出し 2", "見本の見出し 3"]) await expect(st.getByText(name)).toBeVisible();
          await expect(st.getByRole("link", { name: /元の記事/ }).first()).toHaveAttribute("href", "https://news.example.test/a/1");
          await expect(st.getByRole("link", { name: "Qwen 3.5" }).first()).toHaveAttribute("href", "/entities/2");
          await st.getByRole("tab", { name: "暗号資産" }).click();
          await expect(st.getByTestId("station-flow")).toContainText("ビットコイン");
          await expect(st.getByTestId("station-card")).toHaveCount(1);
          await expectNoHorizontalOverflow(page);
          await shot(page, `station-${vp.name}-${scheme}`);
          await page.getByTestId("week-menu-button").click();
          await page.getByRole("menuitem", { name: /11\/16 の週/ }).click();
          await expect(st.getByRole("tab")).toHaveCount(1);
          expect(state.unhandled).toEqual([]);
          return;
        }
        const track = st.getByTestId("station-track");
        await expect(track).toHaveCSS("transform", /matrix\(1, 0, 0, 1, 0, 0\)|none/);
        await st.getByRole("button", { name: "次のカード" }).or(st.getByTestId("station-track")).first().waitFor();
        if (vp.width >= 768) await st.getByRole("button", { name: "次のカード" }).click();
        else await st.getByRole("button", { name: "次のカード", includeHidden: true }).dispatchEvent("click");
        await expect(st.getByText("見本の見出し 1")).toBeInViewport();
        const link = st.getByRole("link", { name: /元の記事/ }).first();
        await expect(link).toHaveAttribute("href", "https://news.example.test/a/1");
        await expect(st.getByRole("link", { name: "Qwen 3.5" }).first()).toHaveAttribute("href", "/entities/2");
        await st.getByTestId("station-track").locator("..").focus();
        await page.keyboard.press("ArrowRight");
        await expect(st.getByText("見本の見出し 2")).toBeInViewport();
        await page.keyboard.press("ArrowLeft");
        await page.keyboard.press("ArrowLeft");
        await expect(st.getByTestId("station-flow")).toBeInViewport();
        await st.getByRole("tab", { name: "暗号資産" }).click();
        await expect(st.getByTestId("station-flow")).toContainText("ビットコイン");
        await expect(st.getByTestId("station-card")).toHaveCount(1);
        await expectNoHorizontalOverflow(page);
        await shot(page, `station-${vp.name}-${scheme}`);
        await page.getByTestId("week-menu-button").click();      // 週の選び方は上の「今週 ▾」のメニュー（段 2）
        await page.getByRole("menuitem", { name: /11\/16 の週/ }).click();
        await expect(st.getByRole("tab")).toHaveCount(1);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}

test.describe("ステーション 指でめくる（スマホ幅）", () => {
  test.use({ viewport: { width: 375, height: 800 }, hasTouch: true });

  test("横にずらすと次のカード（useSwipe の track）", async ({ page }) => {
    await mockApi(page, newState());
    await page.goto("/");
    const track = page.getByTestId("station-track");
    await expect(track).toBeVisible();
    const box = (await track.boundingBox())!;
    const y = box.y + 60;
    await page.evaluate(async ([x0, x1, yy]) => {
      const el = document.querySelector("[data-testid=station-track]")!;
      const fire = (type: string, x: number) => el.dispatchEvent(new PointerEvent(type, { pointerId: 1, pointerType: "touch", isPrimary: true, clientX: x, clientY: yy, bubbles: true, cancelable: true }));
      fire("pointerdown", x0);
      for (let i = 1; i <= 8; i++) { fire("pointermove", x0 + ((x1 - x0) * i) / 8); await new Promise((r) => setTimeout(r, 12)); }
      fire("pointerup", x1);
    }, [330, 60, y] as [number, number, number]);
    await expect(page.getByText("見本の見出し 1")).toBeInViewport();
  });
});
