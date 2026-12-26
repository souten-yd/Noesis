/** 取得先の管理の「connector」の節の E2E。
 *  目的: connector の一覧（種類・入切・利用条件の状態）・今日の使用（件数と通信量）・予算で止めている知らせ・利用条件の詳細（ライセンス・保存・再配布・レート・公式の URL・確かめた日）・
 *  保存の段（L0〜L4）の数・くわしく残す条件・未確認の connector は確認の明示がないと入れられないこと・鍵の値が画面に残らないことが、320 と 1280・ライト／ダークではみ出さず、API へ正しく送られること。
 *  根拠: 利用者の指示（v0.7 前半・2026-11-25「取得先の管理の画面に connector の節」）、ControlDeck の PLAN-integrated-knowledge 8 章、AGENTS.md「実画面（320px と PC の幅、ライト・ダーク）」。 */
import { expect, test } from "@playwright/test";
import { mockApi, newState } from "./mock";
import { SCHEMES, expectNoHorizontalOverflow, shot } from "./helpers";

const SIZES = [{ name: "320", width: 320, height: 700 }, { name: "1280", width: 1280, height: 900 }] as const;
const SECRET = "ghp_" + "q".repeat(24);

for (const vp of SIZES) {
  for (const scheme of SCHEMES) {
    test.describe(`connector ${vp.name}px ${scheme}`, () => {
      test.use({ viewport: { width: vp.width, height: vp.height }, colorScheme: scheme, hasTouch: vp.width < 768 });

      test("一覧・予算の使用・止めている知らせ・段の数・昇格の規則", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        await expect(page.getByTestId("connector-row")).toHaveCount(12);
        const disc = page.locator('[data-testid="connector-row"][data-id="github_discover"]');
        await expect(disc.getByTestId("connector-budget-stop")).toContainText("1 日の件数の予算");
        await expect(disc.getByTestId("connector-usage-items")).toContainText("300 / 300 件");
        await expect(disc.getByTestId("connector-usage-mb")).toContainText("4.8 / 10 MB");
        await expect(page.locator('[data-testid="connector-row"][data-id="hn"]').getByTestId("connector-terms-status")).toContainText("未確認");
        await expect(page.getByTestId("connector-tier-0")).toHaveText("640");
        await expect(page.getByTestId("connector-tier-3")).toHaveText("880");
        await expect(page.getByTestId("connector-rule-surge")).toBeChecked();
        await expectNoHorizontalOverflow(page);
        await shot(page, `connectors-${vp.name}-${scheme}`);
        await page.getByTestId("connector-rule-hot").click();
        await expect.poll(() => state.calls.find((c) => c.method === "PUT" && c.path === "/connectors/promotion")?.body).toEqual({ hot: false });
        expect(state.unhandled).toEqual([]);
      });

      test("利用条件の詳細・予算の保存・鍵（値は残らない）", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        const row = page.locator('[data-testid="connector-row"][data-id="openalex"]');
        await row.getByTestId("connector-open").click();
        const terms = row.getByTestId("connector-terms");
        await expect(terms).toContainText("CC0");
        await expect(terms).toContainText("2026-11-25");
        await expect(terms.getByRole("link")).toHaveAttribute("href", "https://example.test/terms/api");
        await expectNoHorizontalOverflow(page);
        await shot(page, `connector-terms-${vp.name}-${scheme}`);
        await row.getByTestId("connector-daily-items").fill("50");
        await row.getByTestId("connector-save-budget").click();
        await expect.poll(() => state.calls.find((c) => c.method === "PUT" && c.path === "/connectors/openalex")?.body).toMatchObject({ daily_items: 50, daily_mb: 10, interval_minutes: 1440 });
        await row.getByLabel("OpenAlex（論文の書誌・引用数） の鍵").fill(SECRET);
        await row.getByTestId("connector-key").getByRole("button", { name: "保存" }).click();
        await expect(row.getByTestId("connector-key")).toContainText("入っています");
        expect(await page.locator("body").innerText()).not.toContain(SECRET);
        await expect(row.getByTestId("connector-key").locator('input[type="password"]')).toHaveValue("");
      });

      test("新しい connector が一覧に出て、鍵の要るものは「鍵が要る」と出て、鍵を入れるまで入れられない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        await expect(page.locator('[data-testid="connector-row"][data-id="boj"]')).toBeVisible();
        await expect(page.locator('[data-testid="connector-row"][data-id="boj"]').getByTestId("connector-key-badge")).toHaveCount(0);
        const row = page.locator('[data-testid="connector-row"][data-id="coingecko"]');
        await expect(row.getByTestId("connector-key-badge")).toHaveText("鍵が要る");
        await expect(row.getByTestId("connector-key-needed")).toContainText("鍵が要ります");
        await expect(row.getByTestId("connector-enabled")).toBeDisabled();
        await expectNoHorizontalOverflow(page);
        await shot(page, `connector-key-needed-${vp.name}-${scheme}`);
        await row.getByTestId("connector-open").click();
        await expect(row.getByTestId("connector-key")).toContainText("鍵（必須）");
        await row.getByLabel("CoinGecko（価格） の鍵").fill(SECRET);
        await row.getByTestId("connector-key").getByRole("button", { name: "保存" }).click();
        await expect(row.getByTestId("connector-key-badge")).toHaveText("鍵あり");
        await expect(row.getByTestId("connector-enabled")).toBeEnabled();
        await row.getByTestId("connector-enabled").click();
        await expect.poll(() => state.calls.find((c) => c.method === "PUT" && c.path === "/connectors/coingecko")?.body).toMatchObject({ enabled: true });
        expect(await page.locator("body").innerText()).not.toContain(SECRET);
        expect(state.unhandled).toEqual([]);
      });

      test("未確認の connector は確認の明示がないと入れられない", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        const row = page.locator('[data-testid="connector-row"][data-id="npm"]');
        await expect(row.getByTestId("connector-enabled")).toBeDisabled();
        await expect(row.getByTestId("connector-ack")).toBeVisible();
        await shot(page, `connector-ack-${vp.name}-${scheme}`);
        await row.getByTestId("connector-ack").locator("input").check();
        await row.getByTestId("connector-enabled").click();
        await expect.poll(() => state.calls.find((c) => c.method === "PUT" && c.path === "/connectors/npm")?.body).toMatchObject({ enabled: true, terms_ack: true });
        await expectNoHorizontalOverflow(page);
      });

      test("sitemap の候補（RSS の有る無しを問わない）を調べて追加できる・GDELT の関心の設定が出る", async ({ page }) => {
        const state = newState();
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        const row = page.locator('[data-testid="connector-row"][data-id="sitemap"]');
        await row.getByTestId("connector-open").click();
        await expect(row.getByTestId("sitemap-suggest-row")).toHaveCount(2);
        await expect(row.locator('[data-domain="b.example.test"]')).toContainText("RSS なし");
        const b = row.locator('[data-domain="b.example.test"]');
        await b.getByTestId("sitemap-probe").click();
        await expect(b.getByTestId("sitemap-probe-found")).toContainText("News sitemap");
        await expectNoHorizontalOverflow(page);
        await shot(page, `connector-sitemap-suggest-${vp.name}-${scheme}`);
        await b.getByTestId("sitemap-add").click();
        await expect.poll(() => state.calls.find((c) => c.method === "PUT" && c.path === "/connectors/sitemap")?.body).toMatchObject({ settings: { sites: [{ name: "見本のサイト" }, { name: "b.example.test", url: "https://b.example.test/" }] } });
        const a = row.locator('[data-domain="a.example.test"]');
        await a.getByTestId("sitemap-probe").click();
        await expect(a.getByTestId("sitemap-probe-none")).toContainText("見つかりませんでした");
        const g = page.locator('[data-testid="connector-row"][data-id="gdelt"]');
        await g.getByTestId("connector-open").click();
        await expect(g.getByTestId("connector-settings")).toContainText("チャンネルの語・ウォッチ（公開の物）からも問いを作る");
        await expect(g.getByTestId("connector-settings")).toContainText("関心から作る問いの数");
        expect(state.unhandled).toEqual([]);
      });

      test("OpenAlex は鍵が無いと案内（作り方のリンク）が出て、鍵を入れると入にできる", async ({ page }) => {
        const state = newState();
        state.connectors.find((c) => c.id === "openalex")!.has_key = false;
        state.connectors.find((c) => c.id === "openalex")!.enabled = false;
        await mockApi(page, state);
        await page.goto("/sources?tab=connector");
        await page.getByTestId("news-tab-connector").click();
        const row = page.locator('[data-testid="connector-row"][data-id="openalex"]');
        await expect(row.getByTestId("connector-key-needed")).toContainText("2026-02");
        await expect(row.getByTestId("connector-key-needed").getByRole("link")).toHaveAttribute("href", "https://example.test/openalex-key");
        await expect(row.getByTestId("connector-enabled")).toBeDisabled();
        await row.getByTestId("connector-key-inline").fill(SECRET);
        await row.getByTestId("connector-key-inline-save").click();
        await expect(row.getByTestId("connector-key-ready")).toContainText("「入」にできます");
        await expect(row.getByTestId("connector-enabled")).toBeEnabled();
        await expectNoHorizontalOverflow(page);
        await shot(page, `connector-openalex-key-${vp.name}-${scheme}`);
        expect(await page.locator("body").innerText()).not.toContain(SECRET);
        expect(state.unhandled).toEqual([]);
      });
    });
  }
}
