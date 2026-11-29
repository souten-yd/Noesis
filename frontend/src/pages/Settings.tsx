import { PageHeader } from "../components/ui";
import { NewsSettings } from "../features/news/NewsSettings";

/** 設定。チャンネル・ソース・更新・OpenRouter の鍵・LLM・表示・好み・アーカイブ・待ち受け。 */
export default function SettingsPage() {
  return (
    <div className="nh-page mx-auto max-w-3xl space-y-4 p-3 md:p-6">
      <PageHeader title="設定" />
      <NewsSettings />
    </div>
  );
}
