import { defineConfig } from "@playwright/test";

// ./hub.sh e2e は一時の置き場でバックエンドを起こして NOESIS_E2E_URL を渡す。
// ブラウザは PLAYWRIGHT_BROWSERS_PATH のものを使う（playwright install はしない）。
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 7_000 },
  // 失敗した試験の trace・画面写真は test-results/、一覧は playwright-report/ に残す
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: process.env.NOESIS_E2E_URL ?? "http://127.0.0.1:9",      // 既定を 8790 にしない（常駐の本番の画面を試験してしまう）。直に流すときは NOESIS_E2E_URL を渡す
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    browserName: "chromium",
    locale: "ja-JP",
    timezoneId: "Asia/Tokyo",
  },
});
